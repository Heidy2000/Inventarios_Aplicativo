"""Libro de movimientos de inventario: fuente única para kardex, valoración y reportes.

Diseño:
- Cada operación que cambia cantidades crea (o reutiliza) un documento ``StockMovement`` con un identificador
  único por tipo (ENT-000001, SAL-000001, AJU-…) y uno o más renglones ``StockMovementLine`` con la cantidad
  con signo (+ entra, − sale), la ubicación y el valor.
- ``StockItem.quantity`` sigue siendo el saldo operativo (lotes, seriales, ubicaciones), pero solo cambia en las
  funciones de servicio que también escriben el libro, dentro de la misma transacción. ``reconcile`` comprueba
  que ambos coincidan por parte y ubicación.
- Valoración por costo promedio ponderado móvil por parte Y EMPRESA PROPIA (AL, ALSM; decisión del 21-dic-2026):
  costo promedio = Σ valor / Σ cantidad de las bodegas propias de esa empresa. Las bodegas sin empresa forman un
  grupo aparte (en una base sin empresas registradas equivale al promedio global de antes).
  Las salidas se valoran al promedio vigente. PROVISIONAL: el método definitivo (PEPS o promedio) está
  pendiente de confirmar con Contabilidad de Área Limpia.
- Entradas: cada renglón guarda el precio facturado antes de descuento (`list_price`), el % de descuento, el
  costo neto antes de IVA (`unit_cost`) y el IVA. El valor contable (`value`) es CON IVA por defecto, que es
  como contabiliza hoy Área Limpia (``tax_in_cost()``); `tax_in_value` deja constancia de la base usada.
- Consignación: todo renglón en una bodega en consignación vale cero y la mercancía en consignación no entra en
  el promedio de la propia (ver ``warehouses``).
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import MovementAttachment, StockItem, StockMovement, StockMovementLine, User
from ..status import MovementType
from .common import ValidationError, actor_name, non_negative
from .locks import lock
from .warehouses import company_id_of, consignment_location_ids, is_consignment, own_location_ids

CENT = Decimal("0.0001")
PCT = Decimal("0.000001")
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
ATTACHMENT_TYPES = {"pdf", "png", "jpg", "jpeg", "xlsx", "xls", "csv", "doc", "docx"}
ATTACHMENT_KINDS = {"orden_compra": "Orden de compra", "factura": "Factura", "otro": "Otro soporte"}


def tax_in_cost() -> bool:
    """¿El IVA hace parte del valor contable del inventario? Por defecto sí (decisión de Área Limpia, 10-dic-2026).

    Se desactiva con ``[inventario] iva_en_costo = false`` en secrets o la variable ``IVA_EN_COSTO=0``.
    Cambiarlo con movimientos ya registrados mezcla bases: cada renglón guarda la suya en `tax_in_value`.
    """
    env = os.environ.get("IVA_EN_COSTO")
    if env is not None:
        return env.strip().lower() in ("1", "true", "si", "sí", "yes")
    try:
        import streamlit as st

        return bool(st.secrets.get("inventario", {}).get("iva_en_costo", True))
    except Exception:
        return True


def _money(d: Decimal) -> Decimal:
    return Decimal(d).quantize(CENT)


def net_cost(list_price, discount_pct=0) -> Decimal:
    """Costo unitario neto antes de IVA = precio facturado × (1 − descuento %)."""
    price = non_negative(list_price, "precio unitario")
    pct = non_negative(discount_pct or 0, "descuento")
    if pct >= 100:
        raise ValidationError("El descuento debe ser menor que 100 %.")
    return _money(price * (1 - Decimal(pct) / 100))


# ---------------------------------------------------------------- documentos
def next_movement_reference(session: Session, mtype: MovementType) -> str:
    prefix = MovementType(mtype).prefix
    lock(session, keys=[f"ref:{prefix}"])  # dos documentos simultáneos no comparten número
    refs = session.scalars(select(StockMovement.reference).where(StockMovement.reference.like(f"{prefix}-%"))).all()
    nums = [int(m.group(1)) for r in refs if (m := re.fullmatch(rf"{prefix}-(\d+)", r))]
    return f"{prefix}-{(max(nums) + 1 if nums else 1):06d}"


HEADER_FIELDS = ("supplier_id", "purchase_order_id", "invoice_number", "invoice_date", "requisition_id",
                 "delivered_by", "received_by", "cost_center_id", "work_order")


def start_movement(session: Session, mtype: MovementType, user: User | None, *, date: datetime | None = None,
                   notes: str = "", **header) -> StockMovement:
    unknown = set(header) - set(HEADER_FIELDS)
    if unknown:
        raise TypeError(f"Campos desconocidos: {unknown}")
    if date is not None and date > datetime.now():
        raise ValidationError("La fecha del movimiento no puede ser futura.")
    mv = StockMovement(reference=next_movement_reference(session, mtype), type=int(mtype),
                       date=date or datetime.now(), created_by=actor_name(user), notes=notes or "",
                       **{k: (v if v is not None else ("" if k in ("invoice_number", "delivered_by", "received_by", "work_order")
                                                         else None)) for k, v in header.items()})
    session.add(mv)
    session.flush()
    return mv


def ensure_movement(session: Session, movement: StockMovement | None, mtype: MovementType, user: User | None,
                    notes: str = "", **header) -> StockMovement:
    return movement if movement is not None else start_movement(session, mtype, user, notes=notes, **header)


# ---------------------------------------------------------------- costos
ALL_COMPANIES = object()  # sin filtro de empresa: todo el inventario propio (consultas globales)


def _own(q, session: Session, company_id=ALL_COMPANIES):
    """Excluye los renglones de bodegas en consignación (no son inventario propio). Con `company_id`, se limita a
    las bodegas propias de esa empresa (None = bodegas sin empresa, más los renglones sin ubicación)."""
    if company_id is ALL_COMPANIES:
        consig = consignment_location_ids(session)
        if consig:
            q = q.where((StockMovementLine.location_id.is_(None)) | (StockMovementLine.location_id.not_in(consig)))
        return q
    ids = own_location_ids(session, company_id)
    cond = StockMovementLine.location_id.in_(ids or {0})
    if company_id is None:
        cond = cond | StockMovementLine.location_id.is_(None)
    return q.where(cond)


def part_balance(session: Session, part_id: int, company_id=ALL_COMPANIES) -> tuple[Decimal, Decimal]:
    """(cantidad, valor) de la parte PROPIA según el libro (sin bodegas en consignación), de una empresa o de todas."""
    qty, val = session.execute(_own(
        select(func.coalesce(func.sum(StockMovementLine.quantity), 0), func.coalesce(func.sum(StockMovementLine.value), 0))
        .where(StockMovementLine.part_id == part_id), session, company_id)).one()
    return Decimal(str(qty)), Decimal(str(val))


def average_cost(session: Session, part_id: int, company_id=ALL_COMPANIES) -> Decimal:
    """Costo promedio ponderado vigente (de una empresa o, sin indicarla, de todo lo propio). Sin existencia, el
    último costo de entrada conocido en ese mismo alcance (o 0)."""
    qty, val = part_balance(session, part_id, company_id)
    if qty > 0:
        return _money(val / qty)
    last = session.scalars(_own(select(StockMovementLine.unit_cost)
                                .where(StockMovementLine.part_id == part_id, StockMovementLine.quantity > 0),
                                session, company_id)
                           .order_by(StockMovementLine.id.desc()).limit(1)).first()
    return _money(Decimal(str(last))) if last is not None else Decimal(0)


# ---------------------------------------------------------------- renglones
def record(session: Session, movement: StockMovement, part_id: int, quantity, *, location_id: int | None,
           stock_item: StockItem | None = None, unit_cost=None, tax_rate=0, value=None,
           requisition_line_id: int | None = None, po_line_id: int | None = None,
           notes: str = "", list_price=None, discount_pct=0) -> StockMovementLine | None:
    """Escribe un renglón del libro. No modifica `StockItem`: lo hace la función de servicio que lo llama.

    - Entradas (+): costo = `list_price` neto de `discount_pct` si se indica; si no `unit_cost`; si no el
      promedio vigente (solo ajustes internos: las entradas por compra exigen el precio facturado).
    - Salidas (−): se valoran al promedio vigente. Si la salida deja la parte en cero se lleva el valor a cero
      exacto (evita residuos de redondeo).
    - `value` permite fijar el valor (traslados: la entrada en destino vale lo mismo que la salida en origen).
    """
    qty = Decimal(str(quantity))
    if qty == 0:
        return None
    rate = non_negative(tax_rate or 0, "tasa de IVA")
    if rate > 100:
        raise ValidationError("La tasa de IVA debe estar entre 0 y 100.")
    session.flush()
    tax = Decimal(0)
    pct = Decimal(0)
    tax_in = False
    if list_price not in (None, "") and qty > 0:
        pct = non_negative(discount_pct or 0, "descuento").quantize(PCT)
        unit_cost = net_cost(list_price, pct)
        list_price = _money(Decimal(str(list_price)))
    else:
        list_price = None
    company = company_id_of(session, location_id)  # el costo se lleva por empresa propia
    if is_consignment(session, location_id):
        # mercancía del proveedor: a costo cero, de entrada y de salida (el IVA se conoce con la factura mensual)
        value, unit_cost, rate, list_price, pct = Decimal(0), Decimal(0), Decimal(0), None, Decimal(0)
    if value is not None:
        val = _money(Decimal(str(value)))
        cost = _money(abs(val / qty))
    elif qty > 0:
        cost = average_cost(session, part_id, company) if unit_cost in (None, "") else \
            _money(non_negative(unit_cost, "costo unitario"))
        tax = _money(qty * cost * rate / 100)
        tax_in = tax_in_cost()
        val = _money(qty * cost + (tax if tax_in else 0))
    else:
        have_q, have_v = part_balance(session, part_id, company)
        cost = _money(have_v / have_q) if have_q > 0 else average_cost(session, part_id, company)
        val = -have_v if have_q + qty == 0 else _money(qty * cost)
    line = StockMovementLine(movement_id=movement.id, part_id=part_id, location_id=location_id,
                             stock_item_id=stock_item.id if stock_item is not None else None, quantity=qty,
                             unit_cost=cost, value=val, tax_rate=rate if qty > 0 else 0, tax_amount=tax,
                             list_price=list_price, discount_pct=pct, tax_in_value=tax_in,
                             requisition_line_id=requisition_line_id, po_line_id=po_line_id, notes=(notes or "")[:250])
    movement.lines.append(line)  # la cascada lo agrega a la sesión
    session.flush()
    return line


# ---------------------------------------------------------------- saldo inicial y conciliación
def _physical_filter(q):
    return q.where(StockItem.location_id.is_not(None))


def physical_stock(session: Session) -> dict[tuple[int, int], Decimal]:
    """Cantidad física en bodega por (parte, ubicación) según los ítems de stock."""
    rows = session.execute(_physical_filter(
        select(StockItem.part_id, StockItem.location_id, func.sum(StockItem.quantity))
        .group_by(StockItem.part_id, StockItem.location_id))).all()
    return {(p, loc): Decimal(str(qv)) for p, loc, qv in rows if Decimal(str(qv)) != 0}


def ledger_stock(session: Session) -> dict[tuple[int, int], Decimal]:
    rows = session.execute(select(StockMovementLine.part_id, StockMovementLine.location_id,
                                  func.sum(StockMovementLine.quantity))
                           .group_by(StockMovementLine.part_id, StockMovementLine.location_id)).all()
    return {(p, loc): Decimal(str(qv)) for p, loc, qv in rows if Decimal(str(qv)) != 0}


def reconcile(session: Session) -> list[dict]:
    """Diferencias entre el libro y los saldos de los ítems. Lista vacía = todo cuadra."""
    session.flush()
    phys, led = physical_stock(session), ledger_stock(session)
    out = []
    for key in sorted(set(phys) | set(led), key=lambda k: (k[0], k[1] or 0)):
        a, b = led.get(key, Decimal(0)), phys.get(key, Decimal(0))
        if a != b:
            out.append({"part_id": key[0], "location_id": key[1], "libro": a, "items": b, "diferencia": b - a})
    return out


def bootstrap_opening_balances(session: Session) -> StockMovement | None:
    """Si hay existencias pero el libro está vacío (bases creadas antes del libro), registra el saldo inicial.

    Es idempotente: no hace nada si el libro ya tiene renglones o si no hay existencias.
    """
    if session.scalar(select(func.count(StockMovementLine.id))):
        return None
    items = session.scalars(_physical_filter(select(StockItem).where(StockItem.quantity > 0))
                            .order_by(StockItem.id)).all()
    if not items:
        return None
    mv = start_movement(session, MovementType.OPENING, None,
                        notes="Saldo inicial generado a partir de las existencias registradas antes del libro.")
    for it in items:
        record(session, mv, it.part_id, it.quantity, location_id=it.location_id, stock_item=it,
               unit_cost=it.purchase_price if it.purchase_price is not None else 0)
    return mv


# ---------------------------------------------------------------- consultas y soportes
def get_movement(session: Session, reference: str) -> StockMovement | None:
    ref = (reference or "").strip().upper()
    if not ref:
        return None
    return session.scalars(select(StockMovement).where(func.upper(StockMovement.reference) == ref)).first()


def add_attachment(session: Session, movement: StockMovement, kind: str, filename: str, data: bytes,
                   content_type: str = "", user: User | None = None) -> MovementAttachment:
    if kind not in ATTACHMENT_KINDS:
        raise ValidationError("Tipo de soporte inválido.")
    name = (filename or "").strip()
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ATTACHMENT_TYPES:
        raise ValidationError(f"Formato de soporte no permitido: «{name}». Use: {', '.join(sorted(ATTACHMENT_TYPES))}.")
    if not data:
        raise ValidationError(f"El archivo «{name}» está vacío.")
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise ValidationError(f"«{name}» supera el máximo de {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.")
    att = MovementAttachment(movement_id=movement.id, kind=kind, filename=name[:255],
                             content_type=content_type or "application/octet-stream", size=len(data), data=data,
                             uploaded_by=actor_name(user))
    movement.attachments.append(att)
    session.flush()
    return att
