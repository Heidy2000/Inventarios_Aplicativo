"""Órdenes de compra y recepción de mercancía (equivale a order.PurchaseOrder de InvenTree).

Ciclo de estados: Pendiente → Emitida → (En espera) → Completa, o Cancelada.
La recepción solo es posible con la orden Emitida y genera existencias en la ubicación indicada,
con trazabilidad «Recibido contra orden de compra».
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_CEILING, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    Company, Part, PurchaseOrder, PurchaseOrderLine, RequisitionLine, ServiceReceipt, StockMovement, SupplierPart, User,
)
from ..status import PurchaseOrderStatus as S
from ..status import MovementType, RequisitionStatus, StockHistoryCode, StockStatus
from . import ledger
from .common import ValidationError, actor_name, next_reference, non_negative, positive, require, require_text
from .locks import lock
from .stock import create_stock


# Tipo de compra del ERP actual. SUPUESTO (pregunta Q del análisis): solo clasifica; no cambia aprobaciones ni plazos.
# En el orden pedido por Área Limpia (14-dic-2026). «Especializada» es nueva: los registros anteriores no cambian.
PURCHASE_TYPES = {"especializada": "Especializada", "estrategica": "Estratégica", "urgente": "Urgente",
                  "otros": "Otros"}
# Órdenes de compra (OC, elementos que entran al almacén) y de servicio (OS, se reciben a satisfacción).
ORDER_TYPES = {"compra": "Orden de compra", "servicio": "Orden de servicio"}
# OC de conciliación: la crea la legalización mensual de la consignación (lo ya consumido). Es la única orden sin
# requisición (decisión de Área Limpia, 14-dic-2026) y no se recibe en Entradas.
CONCILIATION = "conciliacion"
ALL_ORDER_TYPES = {**ORDER_TYPES, CONCILIATION: "OC de conciliación (consignación)"}


def create_purchase_order(session: Session, supplier: Company, *, description: str = "",
                          supplier_reference: str = "", destination_id: int | None = None,
                          target_date: date | None = None, reference: str | None = None,
                          purchase_type: str = "estrategica", order_type: str = "compra",
                          company_id: int | None = None, user: User | None = None,
                          _skip_perm: bool = False) -> PurchaseOrder:
    """`company_id`: empresa propia que compra (la de sus requisiciones; si se omite, la toma la primera línea)."""
    if not _skip_perm:
        require(user, "purchase")
    if not supplier.is_supplier or not supplier.active:
        raise ValidationError(f"«{supplier.name}» no es un proveedor activo.")
    if order_type not in ALL_ORDER_TYPES:
        raise ValidationError("Tipo de orden inválido: compra o servicio.")
    if order_type == CONCILIATION:
        from .consignment import consignment_suppliers

        if supplier.id not in consignment_suppliers(session):
            raise ValidationError(f"«{supplier.name}» no tiene bodegas de consignación: sus compras van con requisición.")
    if purchase_type not in PURCHASE_TYPES:
        raise ValidationError(f"Tipo de compra inválido. Opciones: {', '.join(PURCHASE_TYPES.values())}.")
    _check_destination_company(session, company_id, destination_id)
    prefix = "OS" if order_type == "servicio" else "OC"
    po = PurchaseOrder(reference=reference or next_reference(session, PurchaseOrder, prefix), supplier_id=supplier.id,
                       description=description, supplier_reference=supplier_reference,
                       destination_id=destination_id, target_date=target_date, created_by=actor_name(user),
                       status=int(S.PENDING), purchase_type=purchase_type, order_type=order_type,
                       company_id=company_id or None)
    session.add(po)
    session.flush()
    return po


def _check_destination_company(session: Session, company_id: int | None, destination_id: int | None) -> None:
    """La ubicación de recepción debe ser de la empresa que compra (cada empresa lleva su inventario)."""
    if company_id and destination_id:
        from .warehouses import company_id_of

        if company_id_of(session, destination_id) != company_id:
            raise ValidationError("La ubicación de recepción es de otra empresa: elija una bodega de la empresa que "
                                  "compra.")


def _editable(po: PurchaseOrder) -> None:
    if po.status not in (S.PENDING, S.ON_HOLD):
        raise ValidationError("Solo se pueden modificar líneas de órdenes Pendientes o En espera.")


def add_line(session: Session, po: PurchaseOrder, supplier_part: SupplierPart, quantity, *, purchase_price=None,
             destination_id: int | None = None, notes: str = "", requisition_line_id: int | None = None,
             user: User | None = None, _skip_perm: bool = False) -> PurchaseOrderLine:
    """Agrega una línea a la orden. Toda línea sale de una línea de requisición aprobada (regla del 13-dic-2026).

    Solo se pide lo pendiente por comprar de esa línea, convertido a empaques del proveedor (se admite el redondeo
    hacia arriba al empaque, nada más) y del mismo artículo. Excepción: las OC de conciliación de consignación.
    """
    if not _skip_perm:
        require(user, "purchase")
    rl = session.get(RequisitionLine, requisition_line_id) if requisition_line_id else None
    lock(session, rows=[po, rl.requisition if rl is not None else None])
    _editable(po)
    qty = positive(quantity)
    if po.order_type == CONCILIATION:
        if rl is not None:
            raise ValidationError("Una OC de conciliación no lleva líneas de requisición.")
    else:
        _check_requisition_line(session, po, supplier_part, rl, requisition_line_id, qty)
    if supplier_part.supplier_id != po.supplier_id:
        raise ValidationError("La parte de proveedor no pertenece al proveedor de la orden.")
    if not supplier_part.active:
        raise ValidationError("La parte de proveedor está inactiva.")
    is_service = bool(supplier_part.part.virtual)
    if is_service != (po.order_type == "servicio"):
        raise ValidationError(f"«{supplier_part.part.name}» es {'un servicio' if is_service else 'un elemento'}: va "
                              f"en una {'orden de servicio' if is_service else 'orden de compra'}.")
    if purchase_price in (None, ""):
        purchase_price = supplier_part.base_cost
    line = PurchaseOrderLine(order_id=po.id, supplier_part_id=supplier_part.id, quantity=qty,
                             purchase_price=None if purchase_price is None else non_negative(purchase_price, "precio"),
                             destination_id=destination_id, notes=notes, requisition_line_id=requisition_line_id)
    po.lines.append(line)  # la cascada lo agrega a la sesión (session.add antes del append lo duplicaba en memoria)
    session.flush()
    return line


def _check_requisition_line(session: Session, po: PurchaseOrder, supplier_part: SupplierPart,
                            rl: RequisitionLine | None, rl_id: int | None, qty: Decimal) -> None:
    from .procurement import PURCHASABLE_REQ_CODES, coverage

    if rl is None:
        if rl_id:
            raise ValidationError("La línea de requisición no existe.")
        raise ValidationError("Toda línea de una orden debe salir de una requisición aprobada. Agrégala desde "
                              "Compras → Órdenes de compra → «Requisiciones por comprar».")
    req = rl.requisition
    if req.status not in PURCHASABLE_REQ_CODES:
        raise ValidationError(f"{req.reference} está «{RequisitionStatus.label_of(req.status)}»: solo se compra lo "
                              "de requisiciones aprobadas.")
    if (req.kind == "servicios") != (po.order_type == "servicio"):
        raise ValidationError(f"{req.reference} es de {req.kind}: va en una "
                              f"{'orden de servicio' if req.kind == 'servicios' else 'orden de compra'}.")
    if supplier_part.part_id != rl.part_id:
        raise ValidationError(f"La línea de {req.reference} es «{rl.part.name}»: la orden debe pedir el mismo artículo.")
    # una orden es de una sola empresa propia: la de sus requisiciones (21-dic-2026)
    if po.company_id is None and not po.lines and req.company_id:
        _check_destination_company(session, req.company_id, po.destination_id)
        po.company_id = req.company_id
    if (req.company_id or None) != po.company_id:
        raise ValidationError(f"{req.reference} es de {req.company.code if req.company else 'otra empresa'} y "
                              f"{po.reference} de {po.company.code if po.company else 'ninguna empresa'}: una orden "
                              "no mezcla empresas.")
    need = coverage(session, [rl.id])[rl.id]["por_comprar"]
    pack = Decimal(supplier_part.pack_quantity or 1)
    allowed_packs = (need / pack).to_integral_value(rounding=ROUND_CEILING)
    if qty > allowed_packs:
        raise ValidationError(f"«{rl.part.name}» ({req.reference}): faltan por comprar {need} {rl.part.units}, es "
                              f"decir, hasta {allowed_packs} empaques de {pack}. Se intentan pedir {qty}.")


def supplier_part_for(session: Session, supplier: Company, part: Part, user: User | None = None,
                      _skip_perm: bool = False) -> SupplierPart:
    """Referencia del proveedor para el artículo: la activa existente o, si no hay, una nueva por unidad.

    La nueva usa el código interno del artículo como referencia (SKU) y no fija costo, para que la orden no
    dependa de haber cargado antes la hoja «proveedores».
    """
    for sp in session.scalars(select(SupplierPart).where(SupplierPart.supplier_id == supplier.id,
                                                         SupplierPart.part_id == part.id,
                                                         SupplierPart.active.is_(True))
                              .order_by(SupplierPart.pack_quantity, SupplierPart.id)):
        return sp
    if not part.active:
        raise ValidationError(f"«{part.name}» está inactivo.")
    from .companies import create_supplier_part

    sku = (part.IPN or f"ART-{part.id}").strip()
    taken = set(session.scalars(select(SupplierPart.SKU).where(SupplierPart.supplier_id == supplier.id)))
    base, n = sku, 2
    while sku in taken:
        sku, n = f"{base}-{n}", n + 1
    return create_supplier_part(session, part, supplier, sku, pack_quantity=1, user=user, _skip_perm=_skip_perm)


def add_part_line(session: Session, po: PurchaseOrder, part: Part, quantity, *, purchase_price=None,
                  notes: str = "", requisition_line_id: int | None = None,
                  user: User | None = None) -> PurchaseOrderLine:
    """Agrega un artículo por su código, sin exigir que exista antes la referencia del proveedor."""
    require(user, "purchase")
    _editable(po)
    sp = supplier_part_for(session, po.supplier, part, user=user)
    return add_line(session, po, sp, quantity, purchase_price=purchase_price, notes=notes,
                    requisition_line_id=requisition_line_id, user=user)


def remove_line(session: Session, line: PurchaseOrderLine, user: User | None = None) -> None:
    require(user, "purchase")
    lock(session, rows=[line.order])
    _editable(line.order)
    if Decimal(line.received or 0) > 0:
        raise ValidationError("La línea ya tiene recepciones.")
    req = line.requisition_line.requisition if line.requisition_line is not None else None
    line.order.lines.remove(line)
    session.delete(line)
    session.flush()
    _reopen(session, [req], user)


def _reopen(session: Session, reqs, user: User | None) -> None:
    from .procurement import reopen_if_unordered

    for req in {r.id: r for r in reqs if r is not None}.values():
        reopen_if_unordered(session, req, user)


def _reqs_of(po: PurchaseOrder):
    return [ln.requisition_line.requisition for ln in po.lines if ln.requisition_line is not None]


def place_order(session: Session, po: PurchaseOrder, user: User | None = None) -> PurchaseOrder:
    require(user, "purchase")
    lock(session, rows=[po])
    if po.status not in (S.PENDING, S.ON_HOLD):
        raise ValidationError("Solo se pueden emitir órdenes Pendientes o En espera.")
    if not po.lines:
        raise ValidationError("La orden no tiene líneas.")
    po.status = int(S.PLACED)
    po.issue_date = po.issue_date or date.today()
    session.flush()
    return po


def hold_order(session: Session, po: PurchaseOrder, user: User | None = None) -> PurchaseOrder:
    require(user, "purchase")
    lock(session, rows=[po])
    if po.status not in (S.PENDING, S.PLACED):
        raise ValidationError("Solo se pueden poner en espera órdenes Pendientes o Emitidas.")
    po.status = int(S.ON_HOLD)
    session.flush()
    return po


def cancel_order(session: Session, po: PurchaseOrder, user: User | None = None) -> PurchaseOrder:
    require(user, "purchase")
    lock(session, rows=[po])
    if po.status in (S.COMPLETE, S.CANCELLED):
        raise ValidationError("La orden ya está cerrada.")
    po.status = int(S.CANCELLED)
    session.flush()
    _reopen(session, _reqs_of(po), user)  # lo que no llegó vuelve a quedar pendiente por comprar
    return po


def complete_order(session: Session, po: PurchaseOrder, force: bool = False, user: User | None = None):
    require(user, "purchase")
    lock(session, rows=[po])
    if po.status != S.PLACED:
        raise ValidationError("Solo se pueden completar órdenes Emitidas.")
    if not force and any(line.pending > 0 for line in po.lines):
        raise ValidationError("Hay líneas con cantidades pendientes. Confirme el cierre forzado si corresponde.")
    po.status = int(S.COMPLETE)
    po.complete_date = date.today()
    session.flush()
    return po


def receive_line(session: Session, line: PurchaseOrderLine, quantity, location_id: int | None = None, *,
                 batch: str = "", serials: list[str] | str | None = None, status: int = StockStatus.OK,
                 expiry_date: date | None = None, notes: str = "", allow_over_receive: bool = False,
                 user: User | None = None, movement: StockMovement | None = None, unit_cost=None, tax_rate=0,
                 list_price=None, discount_pct=0):
    """Recibe `quantity` empaques de la línea y crea las existencias correspondientes.

    Queda en el libro como entrada por OC (documento ENT-…); `movement` permite agrupar varias líneas en un
    mismo documento. `unit_cost` es el costo por unidad base antes de IVA (por defecto, el precio de la línea).

    Diferencia con InvenTree: por defecto se bloquea recibir más de lo pedido (InvenTree lo permite);
    usar ``allow_over_receive=True`` para aceptarlo.
    """
    require(user, "stock")
    po = line.order
    lock(session, rows=[po])  # lo recibido se relee con el bloqueo tomado
    if po.status != S.PLACED:
        raise ValidationError("Solo se puede recibir contra órdenes Emitidas.")
    if po.order_type == CONCILIATION:
        raise ValidationError(f"{po.reference} es de conciliación de consignación: la mercancía ya se recibió "
                              "en la bodega de consignación y se consumió.")
    qty = positive(quantity)
    if not allow_over_receive and qty > line.pending:
        raise ValidationError(f"Se intenta recibir {qty} y la línea solo tiene {line.pending} pendientes.")
    sp = line.supplier_part
    part = sp.part
    location_id = location_id or line.destination_id or po.destination_id or part.default_location_id
    stock_qty = qty * Decimal(sp.pack_quantity)
    unit_price = (Decimal(line.purchase_price) / Decimal(sp.pack_quantity)) if line.purchase_price is not None \
        else None
    if unit_cost not in (None, ""):
        unit_price = non_negative(unit_cost, "costo unitario")
    items = []
    if not part.virtual:
        mv = ledger.ensure_movement(session, movement, MovementType.PO_RECEIPT, user,
                                    notes=notes or f"Recepción {po.reference}", purchase_order_id=po.id,
                                    supplier_id=po.supplier_id)
        items = create_stock(session, part, stock_qty, location_id, batch=batch, serials=serials, status=status,
                             expiry_date=expiry_date, purchase_price=unit_price, supplier_part_id=sp.id,
                             purchase_order_id=po.id, tracking_code=StockHistoryCode.RECEIVED_AGAINST_PURCHASE_ORDER,
                             tracking_notes=notes or f"Recepción {po.reference}", user=user, _skip_perm=True,
                             movement=mv, tax_rate=tax_rate, po_line_id=line.id, list_price=list_price,
                             discount_pct=discount_pct)
        for it in items:
            it.packaging = sp.packaging
    line.received = Decimal(line.received or 0) + qty
    session.flush()
    # InvenTree: PURCHASEORDER_AUTO_COMPLETE (activado por defecto)
    if all(ln.pending <= 0 for ln in po.lines):
        po.status = int(S.COMPLETE)
        po.complete_date = date.today()
        session.flush()
    return items


def receive_service(session: Session, line: PurchaseOrderLine, quantity, *, received_by: str,
                    received_on: date | None = None, cost_center_id: int | None = None, notes: str = "",
                    user: User | None = None) -> ServiceReceipt:
    """Recibido a satisfacción de una línea de orden de servicio. No mueve inventario.

    SUPUESTOS (pregunta N): lo registra quien tiene permiso de compras, indicando quién recibe a satisfacción;
    se admite recibir por partes; el costo va al centro de costo de la requisición de origen o, si la orden no
    viene de una requisición, al que se indique aquí (obligatorio).
    """
    require(user, "purchase")
    po = line.order
    lock(session, rows=[po])  # lo recibido se relee con el bloqueo tomado
    if po.order_type != "servicio":
        raise ValidationError("Las órdenes de compra se reciben en Almacén → Entradas.")
    if po.status != S.PLACED:
        raise ValidationError("Solo se reciben órdenes Emitidas.")
    qty = positive(quantity)
    if qty > line.pending:
        raise ValidationError(f"Se intenta recibir {qty} y la línea solo tiene {line.pending} pendientes.")
    received_by = require_text(received_by, "Quién recibe a satisfacción")
    received_on = received_on or date.today()
    if received_on > date.today():
        raise ValidationError("La fecha de recibido no puede ser futura.")
    if line.requisition_line is not None:
        cost_center_id = line.requisition_line.requisition.cost_center_id
    from .costcenters import check_active

    cc = check_active(session, cost_center_id)
    rec = ServiceReceipt(po_line_id=line.id, quantity=qty, received_on=received_on, received_by=received_by,
                         cost_center_id=cc.id, notes=notes or "", created_by=actor_name(user))
    session.add(rec)
    line.received = Decimal(line.received or 0) + qty
    session.flush()
    if all(ln.pending <= 0 for ln in po.lines):
        po.status = int(S.COMPLETE)
        po.complete_date = date.today()
        session.flush()
    if line.requisition_line is not None:
        from .requisitions import refresh_service_requisition

        refresh_service_requisition(session, line.requisition_line.requisition, user=user)
    return rec


def order_total(po: PurchaseOrder) -> Decimal:
    return sum((Decimal(ln.quantity) * Decimal(ln.purchase_price) for ln in po.lines if ln.purchase_price is not None),
               Decimal(0))
