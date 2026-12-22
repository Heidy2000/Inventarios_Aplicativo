"""Inicio: lo que requiere atención hoy."""

import streamlit as st
from sqlalchemy import func, select

from ..models import Part, PurchaseOrder, Requisition, StockItem
from ..services import parts as psvc
from ..services import procurement as prc
from ..services import requisitions as rsvc
from ..services import stock as stsvc
from ..status import OPEN_PO_CODES, PurchaseOrderStatus, StockHistoryCode
from ..status import RequisitionStatus as R
from .common import allowed, current_user, db, q, table
from .theme import page_header


def render():
    s = db()
    page_header("Inicio", "Resumen operativo")
    st.caption("Resumen operativo: qué falta, qué está pendiente de aprobar y qué se ha movido.")

    me = current_user()
    if not allowed("inventory"):  # solicitantes: solo el seguimiento de las requisiciones que les corresponden
        _render_requisitions_only(s, me)
        return
    low = psvc.low_stock_parts(s)
    pending_req = rsvc.pending_for_approval(s, visible_to=me)  # las pendientes que el usuario puede ver
    mine = rsvc.pending_for_approval(s, me) if me is not None else pending_req
    open_po = s.scalar(select(func.count(PurchaseOrder.id)).where(
        PurchaseOrder.status.in_([int(c) for c in OPEN_PO_CODES]))) or 0
    po_to_receive = s.scalar(select(func.count(PurchaseOrder.id)).where(
        PurchaseOrder.status == int(PurchaseOrderStatus.PLACED))) or 0

    to_buy = {ln.requisition_id for ln, _ in prc.purchasable_lines(s)}
    if rsvc.visible_requisitions_filter(s, me) is not None:  # solo cuenta las que el usuario puede ver
        to_buy &= set(s.scalars(rsvc.visible(s, select(Requisition.id), me)))
    c1, c2, c5, c3, c4 = st.columns(5)
    c1.metric("Partes bajo el mínimo", len(low))
    c2.metric("Requisiciones por aprobar", len(pending_req), help=f"{len(mine)} esperan tu decisión")
    c5.metric("Requisiciones por comprar", len(to_buy))
    c3.metric("Órdenes de compra abiertas", open_po)
    c4.metric("Órdenes de compra por recibir", po_to_receive)

    st.subheader("Partes bajo el mínimo")
    st.caption("«Faltante neto» descuenta lo que ya está pedido en órdenes de compra abiertas. "
               "Si es mayor que cero, conviene crear una requisición.")
    table([{"id": p.id, "Parte": p.full_name, "Unidad": p.units, "Mínimo": q(p.minimum_stock),
            "Disponible": q(have), "En pedido": q(on_order),
            "Faltante neto": q(max(p.minimum_stock - have - on_order, 0))} for p, have, on_order in low],
          key="home_low", select=False)

    left, right = st.columns(2)
    with left:
        st.subheader("Pendientes de aprobación")
        table([{"id": r.id, "Referencia": r.reference, "Área": r.department, "Solicitó": r.requested_by,
                "Etapa": R.label_of(r.status), "Pendiente de": rsvc.pending_with(s, r),
                "Enviada": r.submitted_at.strftime("%Y-%m-%d %H:%M") if r.submitted_at else ""}
               for r in pending_req], key="home_req", select=False)
    with right:
        st.subheader("Órdenes de compra por recibir")
        pos = s.scalars(select(PurchaseOrder).where(PurchaseOrder.status == int(PurchaseOrderStatus.PLACED))
                        .order_by(PurchaseOrder.target_date)).all()
        table([{"id": p.id, "Referencia": p.reference, "Proveedor": p.supplier.name,
                "Fecha objetivo": p.target_date or "", "Líneas pendientes": sum(1 for ln in p.lines if ln.pending > 0)}
               for p in pos], key="home_po", select=False)

    st.subheader("Últimos movimientos")
    rows = []
    for t in stsvc.recent_tracking(s, 25):
        item = s.get(StockItem, t.item_id)
        part = s.get(Part, t.part_id)
        rows.append({"id": t.id, "Fecha": t.date.strftime("%Y-%m-%d %H:%M"), "Movimiento": StockHistoryCode.label_of(t.code),
                     "Parte": part.full_name if part else "", "Ítem": f"#{t.item_id}",
                     "Serie/Lote": (item.serial or item.batch) if item else "", "Usuario": t.user, "Notas": t.notes})
    table(rows, key="home_track", select=False)


def _render_requisitions_only(s, me):
    """Inicio de quien no consulta inventario ni compras: sus requisiciones en curso y lo que espera su decisión."""
    open_codes = [R.DRAFT, R.RETURNED, R.SUBMITTED, R.GENERAL, R.APPROVED, R.ORDERED, R.PARTIAL, R.CLOSED]
    q_ = (select(Requisition).where(Requisition.status.in_([int(c) for c in open_codes]))
          .order_by(Requisition.id.desc()))
    reqs = s.scalars(rsvc.visible(s, q_, me)).all()
    mine = rsvc.pending_for_approval(s, me)
    c1, c2, c3 = st.columns(3)
    c1.metric("Requisiciones en curso", len(reqs))
    returned = [r for r in reqs if r.status == R.RETURNED and r.requested_by == me.username]
    c2.metric("Devueltas para corregir", len(returned))
    c3.metric("Esperan tu decisión", len(mine))
    st.subheader("Requisiciones en curso")
    table([{"id": r.id, "Referencia": r.reference, "Área": r.department, "Solicitó": r.requested_by,
            "Etapa": R.label_of(r.status), "Pendiente de": rsvc.pending_with(s, r),
            "Necesaria para": r.needed_by} for r in reqs], key="home_myreq", select=False)
