"""Empresas, partes de proveedor y órdenes de compra."""

from datetime import date
from decimal import Decimal

import pandas as pd
import streamlit as st
from sqlalchemy import func, select

from ..models import Company, Part, PurchaseOrder, PurchaseOrderLine, RequisitionLine, ServiceReceipt
from ..services import companies as csvc
from ..services import parts as psvc
from ..services import procurement as prc
from ..services import purchasing as posvc
from ..services import requisitions as rsvc
from ..status import OPEN_PO_CODES
from ..status import PurchaseOrderStatus as POS
from .common import act, allowed, db, money, pick_company, pick_cost_center, pick_location, pick_part, q, table
from .common import ROTATION_HELP, rotation_cells
from .movements import masterdata_importer
from .theme import doc_bar, form_section, page_header
from .tray import status_tray

COMPANY_KEYS = ["name", "tax_id", "description", "contact", "email", "phone", "website", "address", "currency"]
COMPANY_LABELS = {"name": "Nombre *", "tax_id": "NIT / identificación", "description": "Descripción",
                  "contact": "Contacto", "email": "Correo", "phone": "Teléfono", "website": "Sitio web",
                  "address": "Dirección", "currency": "Moneda (ISO)"}


def _company_form(key: str, c: Company | None = None):
    with st.form(key, clear_on_submit=c is None):
        cols = st.columns(3)
        data = {}
        for i, k in enumerate(COMPANY_KEYS):
            default = getattr(c, k) if c else ("COP" if k == "currency" else "")
            data[k] = cols[i % 3].text_input(COMPANY_LABELS[k], value=default or "")
        c1, c2 = st.columns(2)
        data["is_supplier"] = c1.checkbox("Proveedor", c.is_supplier if c else True)
        data["active"] = c2.checkbox("Activa", c.active if c else True)
        if st.form_submit_button("Guardar" if c else "Crear empresa", type="primary"):
            return data
    return None


def render_companies():
    s = db()
    page_header("Empresas", "Agregar / modificar")
    st.caption("Proveedores. Aquí se registran las partes de proveedor (SKU, empaque y costo).")
    if allowed("purchase"):
        with st.expander("➕ Nueva empresa"):
            data = _company_form("company_new")
            if data:
                act(lambda s, u: csvc.create_company(s, user=u, **data), f"Empresa «{data['name']}» creada.")
        with st.expander("📥 Importar varias empresas (Excel o CSV)"):
            masterdata_importer("empresas", "imp_com")
    cs = s.scalars(select(Company).order_by(Company.name)).all()
    cid = table([{"id": c.id, "Nombre": c.name, "NIT": c.tax_id, "Proveedor": "Sí" if c.is_supplier else "No",
                  "Contacto": c.contact,
                  "Correo": c.email, "Teléfono": c.phone, "Moneda": c.currency, "Activa": "Sí" if c.active else "No",
                  "Creada (ERP)": c.legacy_created.strftime("%d/%m/%Y") if c.legacy_created else ""}
                 for c in cs], key="company_table")
    if not cid:
        return
    c = s.get(Company, cid)
    st.divider()
    st.subheader(c.name)
    tabs = st.tabs(["Partes de proveedor", "Órdenes de compra", "Editar"])
    with tabs[0]:
        table([{"id": sp.id, "SKU": sp.SKU, "Parte": sp.part.full_name, "Empaque": sp.packaging, "Und. por empaque": q(sp.pack_quantity),
                "Costo por empaque": money(sp.base_cost, c.currency), "Principal": "Sí" if sp.primary else "",
                "Activa": "Sí" if sp.active else "No"} for sp in c.supplied_parts], key=f"sp_{cid}", select=False)
        if c.is_supplier and allowed("purchase"):
            with st.form(f"sp_new_{cid}", clear_on_submit=True):
                st.markdown("**Nueva parte de proveedor**")
                c1, c2 = st.columns([3, 2])
                with c1:
                    pid = pick_part("Parte", f"sp_part_{cid}", where=lambda p: p.purchaseable)
                sku = c2.text_input("SKU del proveedor *")
                c1, c2, c3, c4 = st.columns(4)
                pack = c1.number_input("Unidades por empaque", min_value=0.0, value=1.0,
                                       help="Ej.: caja de 100 tornillos → 100")
                packaging = c2.text_input("Empaque", placeholder="Caja x100")
                cost = c3.number_input(f"Costo por empaque ({c.currency})", min_value=0.0, value=None)
                lead = c4.number_input("Tiempo de entrega (días)", min_value=0, value=None, step=1)
                primary = st.checkbox("Proveedor principal de la parte")
                if st.form_submit_button("Agregar", type="primary") and pid:
                    act(lambda s, u: csvc.create_supplier_part(
                        s, s.get(Part, pid), s.get(Company, cid), sku, pack_quantity=pack, base_cost=cost,
                        packaging=packaging, lead_time_days=lead, primary=primary, user=u),
                        "Parte de proveedor creada.")
    with tabs[1]:
        pos = s.scalars(select(PurchaseOrder).where(PurchaseOrder.supplier_id == cid)
                        .order_by(PurchaseOrder.id.desc())).all()
        table([{"id": p.id, "Referencia": p.reference, "Estado": POS.label_of(p.status), "Descripción": p.description,
                "Total": money(posvc.order_total(p), c.currency)} for p in pos], key=f"cpo_{cid}", select=False)
    with tabs[2]:
        if allowed("purchase"):
            data = _company_form(f"company_edit_{cid}", c)
            if data:
                act(lambda s, u: csvc.update_company(s, s.get(Company, cid), user=u, **data), "Empresa actualizada.")


# ---------------------------------------------------------------- órdenes de compra
def render_purchase_orders():
    """Un solo ítem del menú (pedido de Hei, 14-dic-2026): lo aprobado por comprar y las órdenes, en pestañas."""
    page_header("Órdenes de compra", "Crear y/o modificar")
    tabs = st.tabs(["Requisiciones por comprar", "Órdenes de compra"])
    with tabs[0]:
        _to_purchase()
    with tabs[1]:
        _orders()


def _orders():
    s = db()
    st.caption("Órdenes de compra (OC, elementos que entran al almacén) y de servicio (OS, se reciben a "
               "satisfacción). Ciclo: Pendiente → Emitida → Completa. Se crean en la pestaña «Requisiciones por "
               "comprar»: toda orden sale de una requisición aprobada. Las OC de conciliación de consignación las "
               "crea la legalización mensual.")
    counts = dict(s.execute(select(PurchaseOrder.status, func.count()).group_by(PurchaseOrder.status)).all())
    sel = status_tray(POS.choices(), counts, OPEN_PO_CODES, key="po_tray")
    pos = s.scalars(select(PurchaseOrder).where(PurchaseOrder.status.in_(sel))
                    .order_by(PurchaseOrder.id.desc())).all()
    pid = table([{"id": p.id, "Referencia": p.reference, "Proveedor": p.supplier.name, "Estado": POS.label_of(p.status),
                  "Clase": {"servicio": "OS", "conciliacion": "Conciliación"}.get(p.order_type, "OC"),
                  "Tipo": posvc.PURCHASE_TYPES.get(p.purchase_type, p.purchase_type),
                  "Descripción": p.description, "Emitida": p.issue_date or "", "Objetivo": p.target_date or "",
                  "Avance": _progress(p), "Total": money(posvc.order_total(p), p.supplier.currency)} for p in pos],
                key="po_table")
    if pid:
        _po_detail(s.get(PurchaseOrder, pid))


def _progress(po: PurchaseOrder) -> str:
    total = sum((Decimal(ln.quantity) for ln in po.lines), Decimal(0))
    rec = sum((min(Decimal(ln.received or 0), Decimal(ln.quantity)) for ln in po.lines), Decimal(0))
    return f"{int(rec / total * 100)} %" if total else "—"


def _po_detail(po: PurchaseOrder):
    s = db()
    poid = po.id
    st.divider()
    doc_bar([("Orden No", po.reference), ("Estado", POS.label_of(po.status)), ("Proveedor", po.supplier.name)])
    st.markdown(f"Creada por {po.created_by or '—'} · "
                f"Recepción en: {po.destination.pathstring if po.destination else 'ubicación por defecto de la parte'}")
    reqs = sorted({ln.requisition_line.requisition.reference for ln in po.lines if ln.requisition_line})
    if reqs:
        st.markdown(("Origen: requisiciones " if len(reqs) > 1 else "Origen: requisición ")
                    + ", ".join(f"**{r}**" for r in reqs))
    cur = po.supplier.currency
    form_section("Detalle de la orden")
    table([{"id": ln.id, "Requisición": ln.requisition_line.requisition.reference if ln.requisition_line else "",
            "SKU": ln.supplier_part.SKU, "Parte": ln.supplier_part.part.full_name,
            "Empaque": ln.supplier_part.packaging or f"x{q(ln.supplier_part.pack_quantity)}",
            "Pedido": q(ln.quantity), "Recibido": q(ln.received), "Pendiente": q(ln.pending),
            "Precio": money(ln.purchase_price, cur),
            "Subtotal": money(Decimal(ln.quantity) * Decimal(ln.purchase_price) if ln.purchase_price is not None
                              else None, cur), "Notas": ln.notes} for ln in po.lines], key=f"pol_{poid}", select=False)
    st.markdown(f"**Total: {money(posvc.order_total(po), cur)}**")
    if not allowed("purchase"):
        return

    cols = st.columns(5)
    if po.status in (POS.PENDING, POS.ON_HOLD) and cols[0].button("Emitir orden", type="primary", key=f"place_{poid}"):
        act(lambda s, u: posvc.place_order(s, s.get(PurchaseOrder, poid), user=u), "Orden emitida.")
    if po.status in (POS.PENDING, POS.PLACED) and cols[1].button("Poner en espera", key=f"hold_{poid}"):
        act(lambda s, u: posvc.hold_order(s, s.get(PurchaseOrder, poid), user=u), "Orden en espera.")
    if po.status == POS.PLACED:
        force = cols[3].checkbox("Cerrar con pendientes", key=f"force_{poid}")
        if cols[2].button("Completar", key=f"complete_{poid}"):
            act(lambda s, u: posvc.complete_order(s, s.get(PurchaseOrder, poid), force=force, user=u),
                "Orden completada.")
    if po.status not in (POS.COMPLETE, POS.CANCELLED) and cols[4].button("Cancelar orden", key=f"cancel_{poid}"):
        act(lambda s, u: posvc.cancel_order(s, s.get(PurchaseOrder, poid), user=u), "Orden cancelada.")

    if po.status in (POS.PENDING, POS.ON_HOLD) and po.order_type != posvc.CONCILIATION:
        kind = "servicios" if po.order_type == "servicio" else "elementos"  # una OS lleva servicios; una OC, elementos
        pend = prc.purchasable_lines(s, kind)
        if not pend:
            st.caption("No hay líneas de requisiciones aprobadas pendientes por comprar para agregar.")
        else:
            opts = {ln.id: f"{ln.requisition.reference} · {ln.part.full_name} · faltan {q(c['por_comprar'])} "
                           f"{ln.part.units}" for ln, c in pend}
            with st.form(f"pol_new_{poid}", clear_on_submit=True):
                st.markdown("**Agregar línea de una requisición aprobada**")
                c1, c2, c3 = st.columns([3, 1, 1])
                rl_id = c1.selectbox("Línea pendiente (requisición · artículo)", list(opts), format_func=opts.get)
                qty = c2.number_input("Cantidad (empaques)", min_value=0.0, value=None,
                                      help="Vacío = lo pendiente, redondeado al empaque del proveedor")
                price = c3.number_input("Precio por empaque", min_value=0.0, value=None,
                                        help="Vacío = costo registrado del proveedor")
                if st.form_submit_button("Agregar línea", type="primary"):
                    act(lambda s, u: _add_requisition_line(s, poid, rl_id, qty, price, u), "Línea agregada.")
            if po.lines:
                lopts = {ln.id: f"{ln.supplier_part.SKU} · {q(ln.quantity)}" for ln in po.lines}
                c1, c2 = st.columns([3, 1])
                rm = c1.selectbox("Quitar línea", list(lopts), format_func=lopts.get, key=f"pol_rm_{poid}")
                if c2.button("Quitar", key=f"pol_rm_btn_{poid}"):
                    act(lambda s, u: posvc.remove_line(s, s.get(PurchaseOrderLine, rm), user=u), "Línea quitada.")

    if po.status == POS.PLACED:
        if po.order_type == "servicio":
            _service_receipt(po)
        elif any(ln.pending > 0 for ln in po.lines):
            # una sola vía de recepción: Entradas exige factura, precio facturado, descuento e IVA (fase 3)
            st.info(f"La mercancía de {po.reference} se recibe en **Almacén → Entradas**, con su factura.")


def _add_requisition_line(s, poid: int, rl_id: int, qty, price, user):
    po = s.get(PurchaseOrder, poid)
    rl = s.get(RequisitionLine, rl_id)
    sp = posvc.supplier_part_for(s, po.supplier, rl.part, user=user)
    if qty in (None, 0):
        qty = rsvc.packs_needed(prc.coverage(s, [rl.id])[rl.id]["por_comprar"], sp.pack_quantity)
    return posvc.add_line(s, po, sp, qty, purchase_price=price, requisition_line_id=rl.id,
                          notes=f"{rl.requisition.reference}: {rl.notes}".strip(": "), user=user)


# ---------------------------------------------------------------- bandeja de Compras
def _to_purchase():
    """Requisiciones aprobadas con algo pendiente por comprar: de aquí salen todas las órdenes."""
    s = db()
    st.caption("Solo aparecen requisiciones con las dos aprobaciones (área y general). Pendiente por comprar = "
               "cantidad aprobada − entregado desde bodega − ya pedido en órdenes (lo de órdenes "
               "canceladas vuelve a quedar pendiente). Cuando todo lo aprobado queda pedido, la requisición pasa a "
               "«Cerrada» y sale de esta lista. Elige líneas de una o varias requisiciones para un mismo "
               "proveedor y crea la orden.")
    kind = st.radio("Tipo", ["elementos", "servicios"], format_func=rsvc.KINDS.get, horizontal=True,
                    key="tp_kind")
    pend = prc.purchasable_lines(s, kind)
    if not pend:
        st.success("No hay requisiciones aprobadas pendientes por comprar.")
        return
    totals = psvc.stock_totals(s)
    rot = {} if kind == "servicios" else rotation_cells(ln.part_id for ln, _ in pend)
    rows = [{"id": ln.id, "Requisición": ln.requisition.reference, "Área": ln.requisition.department,
             "Centro de costo": ln.requisition.cost_center.code if ln.requisition.cost_center else "",
             "Tipo de compra": posvc.PURCHASE_TYPES.get(ln.requisition.purchase_type, ""),
             "Aprobada": (ln.requisition.general_approved_at or ln.requisition.decided_at).strftime("%Y-%m-%d")
             if (ln.requisition.general_approved_at or ln.requisition.decided_at) else "",
             "Aprobó": ln.requisition.general_approved_by or ln.requisition.decided_by or "",
             "Código": ln.part.IPN or "", "Artículo": ln.part.name, "Unidad": ln.part.units,
             "Disponible": float(totals.get(ln.part_id, 0)), **rot.get(ln.part_id, {}),
             "Solicitado": float(ln.quantity), "Aprobado": float(c["solicitado"]), "Entregado": float(c["entregado"]), "Pedido": float(c["pedido"]),
             "Por comprar": float(c["por_comprar"]),
             "Proveedor recomendado": ln.supplier_part.supplier.name if ln.supplier_part else ""} for ln, c in pend]
    df = pd.DataFrame(rows)
    ev = st.dataframe(df, hide_index=True, column_config={"id": None, "Antigüedad": st.column_config.TextColumn(
                          help=ROTATION_HELP)}, on_select="rerun",
                      selection_mode="multi-row", key=f"tp_sel_{kind}_{len(rows)}")
    picked = [int(df.iloc[i]["id"]) for i in (ev.selection.rows if ev and ev.selection else []) if i < len(df)]
    if not allowed("purchase"):
        return
    if not picked:
        st.caption("Selecciona en la tabla las líneas que vas a pedir al mismo proveedor.")
        return
    lines = [s.get(RequisitionLine, i) for i in picked]
    rec = next((ln.supplier_part.supplier_id for ln in lines if ln.supplier_part), None)
    form_section(f"Nueva {'orden de servicio' if kind == 'servicios' else 'orden de compra'} · {len(lines)} líneas")
    with st.form(f"tp_new_{kind}"):
        c1, c2, c3 = st.columns(3)
        with c1:
            sup = pick_company("Proveedor *", f"tp_sup_{kind}", default=rec)
        with c2:
            dest = pick_location("Ubicación de recepción", f"tp_dest_{kind}", allow_none=True)
        types = {r.purchase_type or "estrategica" for r in {ln.requisition for ln in lines}}
        ptypes = list(posvc.PURCHASE_TYPES)
        ptype = c3.selectbox("Tipo de compra", ptypes, format_func=posvc.PURCHASE_TYPES.get,
                             index=ptypes.index(types.pop()) if len(types) == 1 else 0)
        c1, c2 = st.columns(2)
        sref = c1.text_input("Referencia del proveedor (cotización)")
        target = c2.date_input("Fecha objetivo", value=None)
        qty_df = pd.DataFrame([{"id": ln.id, "Requisición": ln.requisition.reference, "Artículo": ln.part.full_name,
                                "Por comprar": rows[[r["id"] for r in rows].index(ln.id)]["Por comprar"],
                                "Disponible": float(totals.get(ln.part_id, 0)),
                                "Antigüedad": rot.get(ln.part_id, {}).get("Antigüedad", ""),
                                "Empaques": float("nan"), "Precio por empaque": float("nan")} for ln in lines])
        edited = st.data_editor(qty_df, hide_index=True,
                                disabled=["Requisición", "Artículo", "Por comprar", "Disponible", "Antigüedad"],
                                column_config={"id": None,
                                               "Empaques": st.column_config.NumberColumn(
                                                   min_value=0.0, help="Vacío = lo pendiente, redondeado al empaque"),
                                               "Precio por empaque": st.column_config.NumberColumn(
                                                   min_value=0.0, help="Vacío = costo registrado del proveedor")},
                                key=f"tp_qty_{kind}")
        if st.form_submit_button("Crear orden", type="primary") and sup:
            items = [dict(requisition_line_id=int(e["id"]),
                          quantity=None if pd.isna(e["Empaques"]) else e["Empaques"],
                          purchase_price=None if pd.isna(e["Precio por empaque"]) else e["Precio por empaque"])
                     for _, e in edited.iterrows()]
            act(lambda s, u: rsvc.create_order_from_requisition_lines(
                    s, sup, items, destination_id=dest, purchase_type=ptype, supplier_reference=sref,
                    target_date=target, user=u),
                lambda po: f"Orden {po.reference} creada en estado Pendiente. Revísala y emítela en la pestaña "
                           "«Órdenes de compra».")


def _service_receipt(po: PurchaseOrder):
    """Recibido a satisfacción de una orden de servicio (no mueve inventario)."""
    s = db()
    poid = po.id
    pending = [ln for ln in po.lines if ln.pending > 0]
    if pending:
        st.markdown("### Recibido a satisfacción")
        lopts = {ln.id: f"{ln.supplier_part.part.full_name} — pendiente {q(ln.pending)}" for ln in pending}
        with st.form(f"svc_rcv_{poid}", clear_on_submit=True):
            lid = st.selectbox("Servicio", list(lopts), format_func=lopts.get)
            c1, c2, c3 = st.columns(3)
            qty = c1.number_input("Cantidad recibida", min_value=0.0, value=1.0)
            who = c2.text_input("Recibe a satisfacción *", help="Nombre de quien recibe el servicio")
            when = c3.date_input("Fecha", date.today(), max_value=date.today())
            line = s.get(PurchaseOrderLine, lid)
            cc_id = None
            if line.requisition_line is None:
                cc_id = pick_cost_center("Centro de costo o placa *", f"svc_cc_{poid}",
                                         help="La orden no viene de una requisición: indica a quién se carga.")
            else:
                st.caption(f"Se carga a {line.requisition_line.requisition.cost_center.label} "
                           f"({line.requisition_line.requisition.reference}).")
            notes = st.text_input("Observaciones (acta, novedades)")
            if st.form_submit_button("Registrar recibido", type="primary"):
                act(lambda s, u: posvc.receive_service(s, s.get(PurchaseOrderLine, lid), qty, received_by=who,
                                                       received_on=when, cost_center_id=cc_id, notes=notes, user=u),
                    "Recibido a satisfacción registrado.")
    recs = s.scalars(select(ServiceReceipt).join(PurchaseOrderLine, ServiceReceipt.po_line_id == PurchaseOrderLine.id)
                     .where(PurchaseOrderLine.order_id == poid).order_by(ServiceReceipt.id)).all()
    if recs:
        st.markdown("**Recibidos registrados**")
        table([{"id": r.id, "Fecha": r.received_on, "Servicio": r.po_line.supplier_part.part.full_name,
                "Cantidad": q(r.quantity), "Recibió": r.received_by,
                "Centro de costo": r.cost_center.code if r.cost_center else "", "Registró": r.created_by,
                "Observaciones": r.notes} for r in recs], key=f"svc_recs_{poid}", select=False)
