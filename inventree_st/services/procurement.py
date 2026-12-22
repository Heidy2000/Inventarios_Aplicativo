"""Cuánto falta por comprar de cada línea de requisición aprobada (regla «toda OC desde una requisición»).

Una línea de requisición se cubre de dos formas: entregando desde bodega (salidas enlazadas a la línea) o
pidiéndola en órdenes de compra o de servicio (líneas de OC enlazadas a la línea). Pendiente por comprar:

    pendiente = solicitado − entregado − pedido + entregado de lo pedido

- «pedido» cuenta lo pedido en órdenes abiertas y solo lo recibido en órdenes completadas o canceladas (lo que
  no llegó vuelve a quedar pendiente).
- «entregado de lo pedido» evita contar dos veces la misma unidad: si lo que llegó por la OC se entregó luego a la
  requisición, aparece como entregado y como pedido. Se estima como lo entregado DESPUÉS de la primera recepción
  de esas OC, sin pasar de lo recibido (por orden de registro de los documentos, no por la fecha escrita).

«solicitado» es la cantidad APROBADA de la línea (fase 4; antes de aprobar, la solicitada).
Las cantidades van en unidades del artículo (las OC se piden en empaques: se convierten con `pack_quantity`).
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import PurchaseOrder, PurchaseOrderLine, Requisition, RequisitionLine, StockMovementLine, SupplierPart
from ..status import OPEN_PO_CODES
from ..status import RequisitionStatus as R

# requisiciones de las que se puede comprar: aprobadas, ya con alguna OC o atendidas en parte desde bodega
PURCHASABLE_REQ_CODES = [R.APPROVED, R.ORDERED, R.PARTIAL]
_OPEN = [int(c) for c in OPEN_PO_CODES]


def delivered_by_line(session: Session, line_ids: list[int]) -> dict[int, Decimal]:
    """Entregado desde bodega por línea de requisición, según el libro (salidas enlazadas a la línea)."""
    if not line_ids:
        return {}
    rows = session.execute(select(StockMovementLine.requisition_line_id, func.sum(StockMovementLine.quantity))
                           .where(StockMovementLine.requisition_line_id.in_(line_ids))
                           .group_by(StockMovementLine.requisition_line_id)).all()
    return {rid: -Decimal(str(qv)) for rid, qv in rows}


def coverage(session: Session, line_ids: list[int]) -> dict[int, dict[str, Decimal]]:
    """Por línea de requisición: solicitado, entregado, pedido, recibido y pendiente por comprar."""
    session.flush()
    if not line_ids:
        return {}
    lines = {rl.id: rl for rl in session.scalars(select(RequisitionLine).where(RequisitionLine.id.in_(line_ids)))}
    delivered = delivered_by_line(session, list(lines))
    ordered: dict[int, Decimal] = defaultdict(Decimal)
    received: dict[int, Decimal] = defaultdict(Decimal)
    po_line_ids: dict[int, list[int]] = defaultdict(list)
    rows = session.execute(
        select(PurchaseOrderLine.id, PurchaseOrderLine.requisition_line_id, PurchaseOrderLine.quantity,
               PurchaseOrderLine.received, SupplierPart.pack_quantity, PurchaseOrder.status)
        .join(SupplierPart, PurchaseOrderLine.supplier_part_id == SupplierPart.id)
        .join(PurchaseOrder, PurchaseOrderLine.order_id == PurchaseOrder.id)
        .where(PurchaseOrderLine.requisition_line_id.in_(list(lines)))).all()
    for pol_id, rl_id, qty, rec, pack, status in rows:
        pack = Decimal(pack or 1)
        got = Decimal(rec or 0) * pack
        received[rl_id] += got
        ordered[rl_id] += Decimal(qty) * pack if status in _OPEN else got
        po_line_ids[rl_id].append(pol_id)
    out = {}
    for rl_id, rl in lines.items():
        overlap = Decimal(0)
        if received[rl_id] > 0:
            first = session.scalar(select(func.min(StockMovementLine.movement_id))
                                   .where(StockMovementLine.po_line_id.in_(po_line_ids[rl_id]),
                                          StockMovementLine.quantity > 0))
            if first is not None:
                after = session.scalar(select(func.coalesce(func.sum(StockMovementLine.quantity), 0))
                                       .where(StockMovementLine.requisition_line_id == rl_id,
                                              StockMovementLine.movement_id > first))
                overlap = min(-Decimal(str(after)), received[rl_id])
        qty = rl.effective_quantity  # la aprobada (si aún no se aprueba, la solicitada)
        dlv = delivered.get(rl_id, Decimal(0))
        out[rl_id] = {"solicitado": qty, "entregado": dlv, "pedido": ordered[rl_id], "recibido": received[rl_id],
                      "por_comprar": max(qty - dlv - ordered[rl_id] + overlap, Decimal(0))}
    return out


def to_purchase_by_line(session: Session, req: Requisition) -> dict[int, Decimal]:
    """Pendiente por comprar de cada línea de la requisición (0 si la requisición no está en estado de compra)."""
    if req.status not in PURCHASABLE_REQ_CODES:
        return {ln.id: Decimal(0) for ln in req.lines}
    cov = coverage(session, [ln.id for ln in req.lines])
    return {ln.id: cov[ln.id]["por_comprar"] for ln in req.lines}


def purchasable_lines(session: Session, kind: str | None = None) -> list[tuple[RequisitionLine, dict]]:
    """Bandeja de Compras: líneas de requisiciones aprobadas con algo pendiente por comprar, más antiguas primero."""
    q = (select(RequisitionLine).join(Requisition, RequisitionLine.requisition_id == Requisition.id)
         .where(Requisition.status.in_([int(c) for c in PURCHASABLE_REQ_CODES])))
    if kind:
        q = q.where(Requisition.kind == kind)
    lines = list(session.scalars(q.order_by(Requisition.id, RequisitionLine.id)))
    cov = coverage(session, [ln.id for ln in lines])
    return [(ln, cov[ln.id]) for ln in lines if cov[ln.id]["por_comprar"] > 0]


def open_orders_of(session: Session, req: Requisition) -> list[PurchaseOrder]:
    """Órdenes abiertas (pendientes, emitidas o en espera) con líneas de la requisición."""
    ids = [ln.id for ln in req.lines]
    if not ids:
        return []
    return list(session.scalars(
        select(PurchaseOrder).join(PurchaseOrderLine, PurchaseOrderLine.order_id == PurchaseOrder.id)
        .where(PurchaseOrderLine.requisition_line_id.in_(ids), PurchaseOrder.status.in_(_OPEN)).distinct()))


def reopen_if_unordered(session: Session, req: Requisition, user=None) -> None:
    """Tras cancelar una orden o quitarle líneas: si vuelve a faltar algo por comprar, la requisición vuelve a
    Compras (deja de estar Cerrada o con OC)."""
    from .requisitions import refresh_status

    refresh_status(session, req, user, "Órdenes canceladas o líneas quitadas: se recalcula lo pendiente")
