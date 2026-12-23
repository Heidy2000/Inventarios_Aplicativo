"""Entradas y salidas de inventario como documentos (ENT-…, SAL-…).

Ambos procesos usan las mismas funciones de existencias que el resto del sistema (`create_stock`,
`receive_line`, `remove_stock`), así que actualizan saldos, historial por ítem y libro de movimientos en la
misma transacción. Todo se valida antes de modificar: si una línea falla, no se registra nada.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    Company, Part, PurchaseOrder, PurchaseOrderLine, Requisition, RequisitionLine, StockItem, StockMovement, User,
)
from ..status import DELIVERABLE_REQ_CODES, MovementType, PurchaseOrderStatus
from ..status import RequisitionStatus as R
from . import ledger
from . import requisitions as rsvc
from .common import ValidationError, actor_name, non_negative, positive, require, require_text
from .costcenters import check_active
from .locks import lock
from .purchasing import receive_line
from .stock import available_items_fifo, create_stock, remove_stock
from .warehouses import company_id_of, warehouse_of


def _check_date(d: datetime | date | None, label: str) -> None:
    if d is None:
        return
    today = date.today()
    if (d.date() if isinstance(d, datetime) else d) > today:
        raise ValidationError(f"La {label} no puede ser futura.")


# ---------------------------------------------------------------- entradas
def _price(ln: dict):
    """Precio facturado antes de descuento. `unit_cost` se acepta como nombre anterior del mismo dato."""
    v = ln.get("list_price")
    return ln.get("unit_cost") if v in (None, "") else v


def _entry_location(session: Session, ln: dict, po: PurchaseOrder | None) -> int | None:
    if ln.get("location_id"):
        return ln["location_id"]
    if po is not None:
        pol = session.get(PurchaseOrderLine, ln["po_line_id"])
        return pol.destination_id or po.destination_id or pol.supplier_part.part.default_location_id
    part = session.get(Part, ln["part_id"])
    return part.default_location_id if part else None


def register_entry(session: Session, lines: list[dict], *, supplier_id: int | None = None,
                   purchase_order_id: int | None = None, invoice_number: str = "", invoice_date: date | None = None,
                   movement_date: datetime | None = None, notes: str = "",
                   attachments: list[tuple[str, str, bytes, str]] | None = None,
                   user: User | None = None) -> StockMovement:
    """Registra una entrada (documento ENT-…).

    Reglas de Área Limpia (10-dic-2026):
    - A bodega propia: solo contra una orden de compra emitida, con número y fecha de factura, y con el precio
      facturado de cada línea escrito por quien registra (nunca un costo predeterminado). Se guarda el precio
      antes de descuento, el % de descuento, el costo neto antes de IVA y el IVA.
    - A bodega de consignación: del proveedor dueño de esa bodega, sin OC ni costo (vale cero).
    - Un documento no mezcla bodegas propias y de consignación.

    Con `purchase_order_id`, cada línea es ``{po_line_id, quantity (empaques), location_id, list_price,
    discount_pct, tax_rate, batch, expiry_date, serials}``. Sin OC (solo consignación), ``{part_id, quantity,
    location_id, batch, expiry_date, serials}``. `list_price` es por unidad de la parte, antes de descuento e IVA.
    `attachments` = [(tipo, nombre_archivo, bytes, content_type)], tipo ∈ orden_compra | factura | otro.
    """
    require(user, "stock")
    if not lines:
        raise ValidationError("Agregue al menos un artículo a la entrada.")
    _check_date(movement_date, "fecha del movimiento")
    _check_date(invoice_date, "fecha de la factura")
    invoice_number = (invoice_number or "").strip()
    po = None
    if purchase_order_id:
        po = session.get(PurchaseOrder, purchase_order_id)
        if po is None:
            raise ValidationError("La orden de compra no existe.")
        lock(session, rows=[po])  # dos recepciones simultáneas de la misma OC no superan lo pedido
        if po.status != PurchaseOrderStatus.PLACED:
            raise ValidationError(f"{po.reference} no está Emitida: solo se recibe contra órdenes emitidas.")
        if supplier_id and supplier_id != po.supplier_id:
            raise ValidationError("El proveedor no coincide con el de la orden de compra.")
        supplier_id = po.supplier_id
    if supplier_id:
        sup = session.get(Company, supplier_id)
        if sup is None:
            raise ValidationError("El proveedor no existe.")
    # validación previa de líneas
    consig = set()
    for i, ln in enumerate(lines, 1):
        positive(ln.get("quantity"), f"cantidad (línea {i})")
        if po is not None:
            pol = session.get(PurchaseOrderLine, ln.get("po_line_id") or 0)
            if pol is None or pol.order_id != po.id:
                raise ValidationError(f"La línea {i} no pertenece a {po.reference}.")
        elif ln.get("po_line_id"):
            raise ValidationError("Para recibir líneas de una OC, seleccione la orden de compra.")
        elif session.get(Part, ln.get("part_id") or 0) is None:
            raise ValidationError(f"La línea {i} no tiene un artículo válido.")
        loc_id = _entry_location(session, ln, po)
        if loc_id is None:
            raise ValidationError(f"Línea {i}: indique la bodega o ubicación de destino.")
        wh = warehouse_of(session, loc_id)
        is_consig = bool(wh is not None and wh.consignment_supplier_id)
        if po is not None and po.company_id and (wh.owner_company_id if wh is not None else None) != po.company_id:
            raise ValidationError(f"Línea {i}: {po.reference} es de {po.company.code}; reciba en una bodega de esa "
                                  "empresa.")
        consig.add(is_consig)
        if is_consig:
            if supplier_id != wh.consignment_supplier_id:
                raise ValidationError(f"Línea {i}: {wh.name} es consignación de {wh.consignment_supplier.name}; "
                                      "la entrada debe ser de ese proveedor.")
        else:
            price = _price(ln)
            if price in (None, ""):
                raise ValidationError(f"Línea {i}: escriba el precio unitario facturado (antes de descuento e IVA).")
            if non_negative(price, f"precio unitario (línea {i})") <= 0:
                raise ValidationError(f"Línea {i}: el precio facturado debe ser mayor que cero.")
            ledger.net_cost(price, ln.get("discount_pct") or 0)
    if len(consig) > 1:
        raise ValidationError("Una entrada no puede mezclar bodegas propias y de consignación: "
                              "regístrelas por separado.")
    own = consig == {False}
    if own:
        if po is None:
            raise ValidationError("Las entradas a bodegas propias se reciben contra una orden de compra emitida.")
        if not invoice_number or invoice_date is None:
            raise ValidationError("Indique el número y la fecha de la factura.")
    elif not supplier_id:
        raise ValidationError("Indique el proveedor dueño de la mercancía en consignación.")
    if invoice_number and supplier_id:
        lock(session, keys=[f"factura:{supplier_id}:{invoice_number.upper()}"])  # misma factura en dos pantallas
        dup = session.scalars(select(StockMovement).where(StockMovement.supplier_id == supplier_id,
                                                          StockMovement.invoice_number == invoice_number)).first()
        if dup is not None:
            raise ValidationError(f"La factura {invoice_number} de este proveedor ya se registró en {dup.reference}.")

    part_ids = [session.get(PurchaseOrderLine, ln["po_line_id"]).supplier_part.part_id if po is not None
                else ln.get("part_id") for ln in lines]
    lock(session, parts=part_ids)
    mtype = MovementType.PO_RECEIPT if po is not None else MovementType.ENTRY
    mv = ledger.start_movement(session, mtype, user, date=movement_date, notes=notes, supplier_id=supplier_id,
                               purchase_order_id=po.id if po else None, invoice_number=invoice_number,
                               invoice_date=invoice_date)
    for ln in lines:
        common = dict(batch=ln.get("batch") or "", serials=ln.get("serials") or None,
                      expiry_date=ln.get("expiry_date"), user=user)
        price = dict(list_price=_price(ln), discount_pct=ln.get("discount_pct") or 0,
                     tax_rate=ln.get("tax_rate") or 0) if own else {}
        if po is not None:
            receive_line(session, session.get(PurchaseOrderLine, ln["po_line_id"]), ln["quantity"],
                         _entry_location(session, ln, po), notes=notes or f"{mv.reference} · {po.reference}",
                         movement=mv, **price, **common)
        else:
            part = session.get(Part, ln["part_id"])
            create_stock(session, part, ln["quantity"], _entry_location(session, ln, po),
                         tracking_notes=notes or mv.reference, movement=mv, **common)
    for kind, name, data, ctype in attachments or []:
        ledger.add_attachment(session, mv, kind, name, data, ctype, user=user)
    session.flush()
    return mv


def _available(session: Session, part_id: int, location_id: int | None) -> list[StockItem]:
    return available_items_fifo(session, part_id, location_id)


def available_quantity(session: Session, part_id: int, location_id: int | None = None) -> Decimal:
    return sum((Decimal(i.quantity) for i in _available(session, part_id, location_id)), Decimal(0))


def plan_fifo(items: list[StockItem], qty: Decimal) -> tuple[list[tuple[StockItem, Decimal]], Decimal]:
    """Reparte `qty` entre los ítems (ya ordenados FEFO/FIFO). Devuelve (plan, faltante)."""
    plan, left = [], qty
    for it in items:
        if left <= 0:
            break
        have = Decimal(it.quantity)
        if it.serial:
            if left < have:
                continue
            take = have
        else:
            take = min(have, left)
        plan.append((it, take))
        left -= take
    return plan, left


def register_exit(session: Session, lines: list[dict], *, received_by: str, delivered_by: str = "",
                  requisition_id: int | None = None, cost_center_id: int | None = None, work_order: str = "",
                  movement_date: datetime | None = None, notes: str = "",
                  user: User | None = None) -> StockMovement:
    """Registra una salida (documento SAL-…) descontando existencias de la bodega indicada en orden FEFO/FIFO.

    Cada línea es ``{part_id, quantity, location_id, requisition_line_id (opcional)}``. La bodega (o ubicación)
    de origen es obligatoria: el sistema no elige entre bodegas, en particular entre una propia y una de
    consignación (decisión de Área Limpia, 10-dic-2026).
    Con requisición, todas las líneas deben pertenecer a ella y no superar lo pendiente por entregar; el centro de
    costo y la OT se toman de la requisición. Sin requisición, el centro de costo es obligatorio.
    Nunca se permite sacar más de lo disponible.
    """
    require(user, "stock")
    if not lines:
        raise ValidationError("Agregue al menos un artículo a la salida.")
    received_by = require_text(received_by, "Recibe")
    delivered_by = (delivered_by or "").strip() or (user.display if user else actor_name(user))
    _check_date(movement_date, "fecha del movimiento")
    req = session.get(Requisition, requisition_id) if requisition_id else None
    # Antes de leer pendientes y saldos: bloquea la requisición y los artículos (dos despachos a la vez)
    lock(session, rows=[req], parts=[ln.get("part_id") for ln in lines if isinstance(ln.get("part_id"), int)])
    pending: dict[int, Decimal] = {}
    if requisition_id:
        if req is None:
            raise ValidationError("La requisición no existe.")
        if req.kind == "servicios":
            raise ValidationError(f"{req.reference} es de servicios: se atiende con una orden de servicio, no con "
                                  "una salida de almacén.")
        if req.status not in DELIVERABLE_REQ_CODES:
            raise ValidationError(f"{req.reference} está «{R.label_of(req.status)}»: solo se atienden requisiciones "
                                  "aprobadas por los dos niveles (en compras o cerradas en OC).")
        pending = rsvc.pending_by_line(session, req)
        if not req.cost_center_id:
            raise ValidationError(f"{req.reference} no tiene centro de costo: asígnelo antes de despachar.")
        cost_center_id, work_order = req.cost_center_id, req.work_order
    cost_center_id = check_active(session, cost_center_id).id

    # 1) validar todo antes de modificar
    demand: dict[tuple[int, int | None], Decimal] = defaultdict(Decimal)
    per_req_line: dict[int, Decimal] = defaultdict(Decimal)
    clean = []
    for i, ln in enumerate(lines, 1):
        part = session.get(Part, ln.get("part_id") or 0)
        if part is None:
            raise ValidationError(f"La línea {i} no tiene un artículo válido.")
        qty = positive(ln.get("quantity"), f"cantidad (línea {i})")
        rl_id = ln.get("requisition_line_id")
        if req is not None:
            if not rl_id:
                matches = [rl for rl in req.lines if rl.part_id == part.id]
                if len(matches) != 1:
                    raise ValidationError(f"«{part.name}» no corresponde a una línea de {req.reference}.")
                rl_id = matches[0].id
            rl = session.get(RequisitionLine, rl_id)
            if rl is None or rl.requisition_id != req.id or rl.part_id != part.id:
                raise ValidationError(f"La línea {i} no corresponde a {req.reference}.")
            per_req_line[rl_id] += qty
        elif rl_id:
            raise ValidationError("Para atender líneas de una requisición, seleccione la requisición.")
        loc = ln.get("location_id") or None
        if loc is None:
            raise ValidationError(f"Línea {i} («{part.name}»): indique la bodega de la que sale.")
        if req is not None and req.company_id and company_id_of(session, loc) != req.company_id:
            raise ValidationError(f"Línea {i} («{part.name}»): {req.reference} es de {req.company.code}; despache desde "
                                  "una bodega de esa empresa.")
        demand[(part.id, loc)] += qty
        clean.append((part, qty, loc, rl_id))
    for rl_id, qty in per_req_line.items():
        if qty > pending.get(rl_id, Decimal(0)):
            rl = session.get(RequisitionLine, rl_id)
            raise ValidationError(f"«{rl.part.name}»: se intenta entregar {qty} y la requisición tiene "
                                  f"{pending.get(rl_id, 0)} pendientes.")
    short = []
    for (pid, loc), qty in demand.items():
        _, left = plan_fifo(_available(session, pid, loc), qty)
        if left > 0:
            part = session.get(Part, pid)
            short.append(f"«{part.name}»: solicitado {qty}, disponible {qty - left} {part.units}")
    if short:
        raise ValidationError("Existencia insuficiente. " + "; ".join(short))

    # 2) registrar
    mv = ledger.start_movement(session, MovementType.EXIT, user, date=movement_date, notes=notes,
                               requisition_id=req.id if req else None, delivered_by=delivered_by,
                               received_by=received_by, cost_center_id=cost_center_id,
                               work_order=(work_order or "").strip()[:64])
    for part, qty, loc, rl_id in clean:
        plan, left = plan_fifo(_available(session, part.id, loc), qty)
        if left > 0:  # dos líneas de la misma parte con seriales pueden fragmentarse distinto
            raise ValidationError(f"Existencia insuficiente para «{part.name}».")
        for it, take in plan:
            remove_stock(session, it, take, notes or f"{mv.reference} · recibe {received_by}", user=user,
                         _skip_perm=True, movement=mv, requisition_line_id=rl_id)
    if req is not None:
        rsvc.refresh_fulfillment(session, req, user=user, reference=mv.reference)
    session.flush()
    return mv

