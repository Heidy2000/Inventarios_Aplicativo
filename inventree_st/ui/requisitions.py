"""Requisiciones y aprobaciones (funcionalidad propia, no existe en InvenTree)."""

from collections import Counter
from datetime import date, datetime
from decimal import Decimal

import pandas as pd
import streamlit as st
from sqlalchemy import select

from ..models import Part, Requisition, RequisitionAttachment, RequisitionLine, StockMovement
from ..services import parts as psvc
from ..services import procurement as prc
from ..services import requisitions as rsvc
from ..services.access import page_allowed
from ..services.purchasing import PURCHASE_TYPES
from ..status import DELIVERABLE_REQ_CODES, EDITABLE_REQ_CODES, Role, req_group
from ..status import RequisitionStatus as R
from .common import (
    ROTATION_COLUMNS, act, allowed, current_user, db, go_to, part_card, part_search, pick_cost_center,
    q, rotation_card, rotation_cells, table,
)
from .theme import doc_bar, form_section, page_header
from .tray import status_tray


def _req_rows(reqs):
    s = db()
    rows = []
    for r in reqs:
        last = rsvc.last_decision(r)
        rows.append({"id": r.id, "Referencia": r.reference, "Tipo": rsvc.KINDS.get(r.kind, r.kind),
                     "Área": r.department, "Centro de costo": r.cost_center.code if r.cost_center else "",
                     "Tipo de compra": PURCHASE_TYPES.get(r.purchase_type, r.purchase_type), "Solicitó": r.requested_by,
                     "Estado": req_group(r.status), "Etapa": R.label_of(r.status),
                     "Pendiente de": rsvc.pending_with(s, r), "Líneas": len(r.lines),
                     "Necesaria para": r.needed_by or "",
                     "Última decisión": f"{rsvc.ACTIONS.get(last.action, last.action)} · {last.user} · "
                                        f"{last.at:%Y-%m-%d %H:%M}" if last else "",
                     "OC": ", ".join(p.reference for p in rsvc.purchase_orders_of(r))})
    return rows


def _lines_table(req: Requisition, key: str):
    s = db()
    totals = psvc.stock_totals(s, req.company_id)
    done = rsvc.delivered_by_line(s, req)
    rot = rotation_cells(ln.part_id for ln in req.lines if not ln.part.virtual)
    rows = []
    for ln in req.lines:
        delivered = done.get(ln.id, Decimal(0))
        rows.append({"id": ln.id, "Código": ln.part.IPN or "", "Artículo": ln.part.name,
                     "Descripción": ln.part.description, "Unidad": ln.part.units, "Solicitado": q(ln.quantity),
                     "Aprobado": q(ln.approved_quantity) if ln.approved_quantity is not None else "",
                     "Entregado": q(delivered), "Pendiente": q(max(ln.effective_quantity - delivered, Decimal(0))),
                     "Stock al solicitar": q(ln.stock_at_request) if ln.stock_at_request is not None else "",
                     "Disponible hoy": q(totals.get(ln.part_id, 0)),
                     **rot.get(ln.part_id, {}),
                     "OC": ", ".join(sorted({p.order.reference for p in ln.po_lines})),
                     "Notas": ln.notes})
    table(rows, key=key, select=False)


def _approval_status(req: Requisition):
    """Etapa, quién tiene la acción, aprobaciones de cada nivel y última decisión."""
    s = db()
    approver = rsvc.area_approver(s, req)
    st.markdown(f"Estado: **{req_group(req.status)}** · Etapa: **{R.label_of(req.status)}** · "
                f"Pendiente de: **{rsvc.pending_with(s, req)}**")
    parts = []
    if req.area_approved_by:
        parts.append(f"Aprobó el área: **{req.area_approved_by}** el {req.area_approved_at:%d/%m/%Y %H:%M}")
    elif any(e.action == "omitir_area" for e in req.events):
        parts.append("Nivel del área omitido (quien solicita es el aprobador del área)")
    else:
        parts.append(f"Aprobador del área: **{approver.display if approver else 'sin asignar'}**")
    if req.general_approved_by:
        parts.append(f"Aprobación general: **{req.general_approved_by}** el {req.general_approved_at:%d/%m/%Y %H:%M}")
    st.caption(" · ".join(parts))
    last = rsvc.last_decision(req)
    if last is not None:
        text = f"Última decisión: {rsvc.ACTIONS.get(last.action, last.action)} por {last.user} el {last.at:%d/%m/%Y %H:%M}"
        if last.action == "devolver" and req.status == R.RETURNED:
            st.warning(f"{text}. Observación: {req.decision_notes}")
        elif last.action == "anular":
            st.error(f"{text}. Motivo: {req.cancel_reason}")
        else:
            st.caption(text + (f" · {last.notes}" if last.notes else ""))
    elif req.decided_by:  # aprobadas con la regla anterior (un solo nivel)
        verb = "Rechazó" if req.status == R.REJECTED else "Aprobó (regla anterior, un nivel)"
        st.caption(f"{verb}: {req.decided_by} el {req.decided_at:%d/%m/%Y %H:%M}"
                   + (f" · Nota: {req.decision_notes}" if req.decision_notes else ""))


def _header(req: Requisition):
    doc_bar([("Requisición No", req.reference), ("Estado", req_group(req.status)),
             ("Tipo", rsvc.KINDS.get(req.kind, req.kind))])
    st.markdown(f"Área que requiere: **{req.department}** · Centro de costo: "
                f"**{req.cost_center.label if req.cost_center else 'sin asignar'}**"
                + (f" · OT: {req.work_order}" if req.work_order else "")
                + f" · Elabora: {req.requested_by}")
    st.markdown(f"Tipo de compra: **{PURCHASE_TYPES.get(req.purchase_type, req.purchase_type)}** · "
                f"Presupuestado: **{'Sí' if req.budgeted else 'No'}** · "
                f"Fecha requerida: **{req.needed_by.strftime('%d/%m/%Y') if req.needed_by else '—'}**")
    if req.delivery_deadline:
        st.caption(f"Plazo de entrega límite: {req.delivery_deadline:%d/%m/%Y}"
                   + (f" · Agencia: {req.agency}" if req.agency else ""))
    if req.justification:
        st.markdown(f"Especificaciones u observaciones: {req.justification}")
    _approval_status(req)


def _traceability(req: Requisition):
    """Bitácora de estados y documentos de salida que la atendieron."""
    with st.expander("🔎 Trazabilidad de la requisición"):
        events = [{"id": e.id, "Fecha": e.at.strftime("%Y-%m-%d %H:%M:%S"),
                   "Acción": rsvc.ACTIONS.get(e.action, e.action) or "—", "Estado resultante": R.label_of(e.status),
                   "Usuario": e.user, "Observación": e.notes} for e in req.events]
        st.markdown("**Historial de movimientos** (quién, cuándo, acción y observación)")
        table(events, key=f"req_ev_{req.id}", select=False)
        exits = db().scalars(select(StockMovement).where(StockMovement.requisition_id == req.id)
                             .order_by(StockMovement.date)).all()
        st.markdown("**Entregas desde bodega**")
        table([{"id": m.id, "Documento": m.reference, "Fecha": m.date.strftime("%Y-%m-%d %H:%M"),
                "Entregó": m.delivered_by, "Recibió": m.received_by,
                "Artículos": ", ".join(f"{ln.part.IPN or ln.part.name} ×{q(-ln.quantity)}" for ln in m.lines)}
               for m in exits], key=f"req_mv_{req.id}", select=False)


# ---------------------------------------------------------------- constructor de líneas (lista en memoria)
def _line_picker(key: str, on_add, kind: str = "elementos"):
    """Buscador + ficha del artículo + cantidad. Llama on_add(part_id, qty, notes).

    Solo ofrece servicios en una requisición de servicios y solo elementos en una de elementos.
    """
    services = kind == "servicios"
    pid = part_search("Servicio" if services else "Artículo", f"{key}_part",
                      where=lambda p: p.purchaseable and bool(p.virtual) == services)
    if not pid:
        st.caption("Escribe parte del código o del nombre y elige una coincidencia.")
        return
    part = db().get(Part, pid)
    part_card(part)
    if not services:
        rotation_card(part)
    c1, c2, c3 = st.columns([1, 3, 1])
    qty = c1.number_input(f"Cantidad ({part.units})", min_value=0.0, value=1.0, step=1.0, key=f"{key}_qty")
    notes = c2.text_input("Notas (uso, especificación…)", key=f"{key}_notes")
    c3.write("")
    if c3.button("➕ Agregar a la lista", key=f"{key}_add", type="primary"):
        if qty <= 0:
            st.error("La cantidad debe ser mayor que cero.")
        else:
            on_add(pid, qty, notes)


def _approver_text(req: Requisition | None, me) -> str:
    s = db()
    if req is not None and req.area_id:
        approver = rsvc.area_approver(s, req)
        return approver.display if approver else "Área sin aprobador asignado"
    area = me.area if me is not None else None
    if area is None:
        return "—"
    return area.approver.display if area.approver else "Área sin aprobador asignado"


def _tab_req(req: Requisition | None, kind: str, me, editable: bool, key: str):
    """Pestaña «Información general»: encabezado de la requisición, con el orden de campos del ERP actual."""
    form_section("Información inicial de la requisición")
    from ..services import own_companies as ocsvc

    c = st.columns(4)
    comps = ocsvc.list_companies(db(), active_only=True)
    company_id, agency = None, ""
    if comps:
        # empresa propia que requiere: define desde qué bodegas se atiende y en qué órdenes se compra (21-dic-2026)
        copts = {cp.id: f"{cp.code} · {cp.name}" for cp in comps}
        if req is not None and req.company_id and req.company_id not in copts and req.company is not None:
            copts = {req.company_id: f"{req.company.code} · {req.company.name}", **copts}
        cids = list(copts)
        company_id = c[0].selectbox("Empresa *", cids, format_func=copts.get, key=f"{key}_company",
                                    index=cids.index(req.company_id) if req is not None and req.company_id in cids
                                    else None, placeholder="Elige AL o ALSM", disabled=not editable)
    else:
        ags = rsvc.agencies()
        if req is not None and req.agency and req.agency not in ags:
            ags = [req.agency, *ags]
        agency = c[0].selectbox("Agencia *", ags, index=ags.index(req.agency) if req is not None and req.agency in ags
                                else 0, key=f"{key}_agency", disabled=not editable)
    created = req.created_at if req is not None and req.created_at else datetime.now()
    c[1].text_input("Fecha requisición", created.strftime("%d/%m/%Y %I:%M %p"), disabled=True, key=f"{key}_created")
    types = list(PURCHASE_TYPES)
    ptype = c[2].selectbox("Tipo de compra *", types, format_func=PURCHASE_TYPES.get, key=f"{key}_ptype",
                           index=types.index(req.purchase_type) if req is not None and req.purchase_type in types
                           else None, placeholder="Elige el tipo", disabled=not editable,
                           help="Obligatorio. Pasa a la orden de compra o de servicio.")
    # el área es la del usuario que crea la requisición (no se elige); el gasto se carga al centro de costo
    if req is not None:
        area_text = req.department or "—"
    else:
        area_text = me.area.label if me is not None and me.area is not None else "Sin área asignada"
    c[3].text_input("Área que requiere", area_text, disabled=True, key=f"{key}_area",
                    help="La de tu usuario. Si necesitas cargar el gasto a otra área o a una placa, usa el centro "
                         "de costo.")
    area_id = req.area_id if req is not None else None
    if req is None and me is not None and me.area is None:
        st.warning("Tu usuario no tiene área asignada: no puedes crear requisiciones hasta que el administrador te "
                   "la asigne.")
    c = st.columns(4)
    with c[0]:
        cc_id = pick_cost_center("Centro de costo *", f"{key}_cc", default=req.cost_center_id if req else None,
                                 disabled=not editable, help="Área o placa a la que se carga el consumo.")
    c[1].text_input("Tipo requisición *", f"Requisición de {rsvc.KINDS[kind].lower()}", disabled=True,
                    key=f"{key}_kind")
    ot = c[2].text_input("OT (opcional)", value=req.work_order if req else "", key=f"{key}_ot",
                         disabled=not editable, help="Orden de trabajo, si aplica.")

    form_section("Información adicional")
    c = st.columns([0.6, 1, 1, 1.2, 1.6])
    c[0].html('<div style="height:1.7rem"></div>')  # alinea la casilla con los campos de fecha
    budgeted = c[0].checkbox("¿Presupuestado?", value=bool(req.budgeted) if req else False, key=f"{key}_budget",
                             disabled=not editable)
    today = date.today()
    needed = c[1].date_input("Fecha requerida *", value=req.needed_by if req and req.needed_by else today,
                             key=f"{key}_needed", disabled=not editable, format="DD/MM/YYYY")
    deadline = c[2].date_input("Plazo de entrega límite *", key=f"{key}_deadline", disabled=not editable,
                               value=req.delivery_deadline if req and req.delivery_deadline else today,
                               format="DD/MM/YYYY")
    author = req.requested_by if req is not None else (me.display if me else "")
    c[3].text_input("Elabora", author, disabled=True, key=f"{key}_author")
    c[4].text_input("Aprobador del área", _approver_text(req, me), disabled=True, key=f"{key}_approver",
                    help="Primer nivel: el aprobador asignado al área. Después la revisa el aprobador general.")
    just = st.text_area("Especificaciones u observaciones *", value=req.justification if req else "", height=110,
                        key=f"{key}_just", disabled=not editable, placeholder="Agregue una observación.")
    if req is not None:
        _approval_status(req)

    st.write("")
    _, b1, b2 = st.columns([6, 1, 1])
    rid = req.id if req is not None else None
    if b1.button("Grabar", type="primary", key=f"{key}_save", disabled=not editable, width="stretch",
                 icon=":material/save:"):
        def save(s, u):
            target = s.get(Requisition, rid) if rid else None
            r = rsvc.save_requisition_header(
                s, target, kind=kind, agency=agency, company_id=company_id, purchase_type=ptype, area_id=area_id,
                cost_center_id=cc_id,
                budgeted=budgeted, needed_by=needed, delivery_deadline=deadline, justification=just,
                work_order=ot, user=u)
            st.session_state[f"req_open_{kind}"] = r.id  # queda abierta para seguir en «Suministro»
            return r
        act(save, lambda r: f"{r.reference} grabada. Agrega referencias y cantidades en «Suministro»."
            if rid is None else f"{r.reference} actualizada.")
    if b2.button("Ver lista", key=f"{key}_list", width="stretch", icon=":material/undo:"):
        _close(kind)


def _close(kind: str) -> None:
    st.session_state[f"req_open_{kind}"] = None
    st.session_state[f"req_list_n_{kind}"] = st.session_state.get(f"req_list_n_{kind}", 0) + 1
    st.rerun()


def _tab_supply(req: Requisition, editable: bool, me):
    """Pestaña Suministro: referencias y cantidades; después, envío a aprobación y atención."""
    rid = req.id
    s = db()
    services = req.kind == "servicios"
    if editable:
        form_section("Agregar " + ("servicio" if services else "referencia"))
        _line_picker(f"reqd_{rid}", lambda pid, qty, notes: act(
            lambda s, u: rsvc.add_requisition_line(s, s.get(Requisition, rid), s.get(Part, pid), qty, notes=notes,
                                                   user=u), "Agregado a la requisición."), req.kind)
        form_section("Servicios solicitados" if services else "Referencias solicitadas")
        totals = psvc.stock_totals(s, req.company_id)
        rot = {} if services else rotation_cells(ln.part_id for ln in req.lines)
        df = pd.DataFrame([{"line_id": ln.id, "Código": ln.part.IPN or "", "Artículo": ln.part.name,
                            "Unidad": ln.part.units, "Disponible": float(totals.get(ln.part_id, 0)),
                            **({} if services else rot.get(ln.part_id, {})),
                            "Cantidad": float(ln.quantity), "Notas": ln.notes, "Quitar": False} for ln in req.lines])
        if df.empty:
            st.info("La requisición no tiene referencias. Búscalas arriba por código o nombre y agrégalas.")
        else:
            edited = st.data_editor(df, hide_index=True, key=f"reqd_editor_{rid}", width="stretch",
                                    disabled=["Código", "Artículo", "Unidad", "Disponible", *([] if services else ROTATION_COLUMNS)],
                                    column_config={"line_id": None, "Disponible": None if services else
                                                   st.column_config.NumberColumn(),
                                                   "Cantidad": st.column_config.NumberColumn(min_value=0.0, step=1.0),
                                                   "Quitar": st.column_config.CheckboxColumn(
                                                       help="Marca para eliminar")})
            changed = [(int(e["line_id"]), e) for (_, e), (_, o) in zip(edited.iterrows(), df.iterrows())
                       if e["Quitar"] or e["Cantidad"] != o["Cantidad"] or (e["Notas"] or "") != (o["Notas"] or "")]
            if changed and st.button("Guardar cambios de la lista", type="primary", key=f"reqd_save_{rid}"):
                def apply(s, u):
                    for lid, e in changed:
                        line = s.get(RequisitionLine, lid)
                        if e["Quitar"]:
                            rsvc.remove_requisition_line(s, line, user=u)
                        else:
                            rsvc.update_requisition_line(s, line, e["Cantidad"], e["Notas"] or "", user=u)
                act(apply, "Lista actualizada.")
            short = [ln.part.name for ln in req.lines if not ln.part.virtual
                     and Decimal(ln.quantity) > totals.get(ln.part_id, 0)]
            if short:
                st.caption("Sin existencia suficiente hoy (se podrá comprar tras la aprobación): " + ", ".join(short))
        c1, c2, _ = st.columns([1.3, 1.3, 4])
        label = "Reenviar a aprobación" if req.status == R.RETURNED else "Enviar a aprobación"
        if c1.button(label, type="primary", key=f"req_submit_{rid}", disabled=not req.lines, width="stretch"):
            act(lambda s, u: rsvc.submit_requisition(s, s.get(Requisition, rid), user=u),
                lambda r: f"{r.reference} enviada a {rsvc.pending_with(db(), r)}.")
    else:
        _lines_table(req, f"reql_{rid}")

    if rsvc.can_cancel(s, req, me):
        with st.expander("Anular requisición"):
            with st.form(f"req_cancel_{rid}", clear_on_submit=True):
                reason = st.text_area("Motivo de la anulación *", height=70)
                st.caption("La requisición no se borra: queda anulada con tu usuario, la fecha y el motivo.")
                if st.form_submit_button("Anular"):
                    act(lambda s, u: rsvc.cancel_requisition(s, s.get(Requisition, rid), reason, user=u),
                        "Requisición anulada.")

    if req.status in DELIVERABLE_REQ_CODES and allowed("stock") and not services:
        st.info("Para entregar desde bodega, registra una **Salida** y elige esta requisición: las cantidades "
                "pendientes se cargan solas.")
        if st.button("Registrar salida para esta requisición", key=f"req_to_exit_{rid}", icon=":material/outbox:"):
            go_to("salidas", exit_req_preset=rid)

    if req.status in prc.PURCHASABLE_REQ_CODES and allowed("purchase"):
        pending = prc.to_purchase_by_line(s, req)
        if any(v > 0 for v in pending.values()):
            st.info("Lo pendiente por comprar de esta requisición se pide desde **Compras → Órdenes de compra**, "
                    "pestaña «Requisiciones por comprar» (allí se pueden juntar varias requisiciones en una sola "
                    "orden).")
            if st.button("Ir a Órdenes de compra", key=f"req_to_buy_{rid}", icon=":material/shopping_cart:"):
                go_to("compras")

    pos = rsvc.purchase_orders_of(req)
    if pos:
        st.markdown("Órdenes relacionadas: " + ", ".join(f"**{p.reference}** ({p.supplier.name})" for p in pos))


def _attachments_list(req: Requisition, key: str, can_delete: bool = False):
    if not req.attachments:
        st.caption("Sin archivos adjuntos.")
        return
    for att in req.attachments:
        c1, c2, c3 = st.columns([4, 3, 1])
        c1.download_button(f"{att.filename} ({att.size // 1024 + 1} KB)", att.data, att.filename, att.content_type,
                           key=f"{key}_dl_{att.id}", icon=":material/attach_file:")
        c2.caption(f"{att.description or 'Sin descripción'} · {att.uploaded_by} · "
                   f"{att.uploaded_at:%d/%m/%Y %H:%M}" if att.uploaded_at else att.description)
        if can_delete and c3.button("Quitar", key=f"{key}_rm_{att.id}"):
            act(lambda s, u, aid=att.id: rsvc.remove_requisition_attachment(s, s.get(RequisitionAttachment, aid),
                                                                           user=u), "Archivo eliminado.")


def render_requisitions(kind: str = "elementos"):
    s = db()
    me = current_user()
    title = "Requisiciones de servicios" if kind == "servicios" else "Requisiciones de elementos"
    page_header(title, "Crear y/o modificar")
    st.caption("Graba la «Información general», agrega referencias y cantidades en «Suministro» y envía a "
               "aprobación: primero la aprueba el aprobador de tu área y después el aprobador general. Aprobada, "
               "se atiende " +
               ("con una orden de servicio y un recibido a satisfacción." if kind == "servicios"
                else "desde bodega (Salidas) o con órdenes de compra."))
    state_key = f"req_open_{kind}"
    preset = st.session_state.pop(f"req_preset_{kind}", None)
    if preset:
        st.session_state[state_key] = preset
    opened = st.session_state.get(state_key)
    if opened is None:
        _list(kind, me)
        return
    req = None if opened == "new" else s.get(Requisition, opened)
    if opened != "new" and (req is None or req.kind != kind or not rsvc.can_view(s, req, me)):
        st.session_state[state_key] = None  # una selección guardada no salta la regla de visibilidad
        st.rerun()
    owner = me is None or me.role == Role.ADMIN or (req is not None and req.requested_by == me.username)
    editable = allowed("request") and (req is None or (req.status in EDITABLE_REQ_CODES and owner))
    doc_bar([("Requisición No", req.reference if req else "(sin grabar)"),
             ("Estado", req_group(req.status) if req else "Creada"),
             ("Etapa", R.label_of(req.status) if req else "Creada")])
    tabs = st.tabs(["Información general", "Suministro"])
    key = f"rq_{kind}_{req.id if req else 'new'}"
    with tabs[0]:
        _tab_req(req, kind, me, editable, key)
    for tab in tabs[1:]:
        if req is None:
            with tab:
                st.info("Graba primero la pestaña «Información general».")
    if req is None:
        return
    with tabs[1]:
        _tab_supply(req, editable, me)
        _traceability(req)  # antes estaba en la pestaña «Reportes», que se quitó


def _list(kind: str, me):
    s = db()
    if allowed("request"):
        if st.button("Nueva requisición", type="primary", key=f"req_new_{kind}", icon=":material/add:"):
            st.session_state[f"req_open_{kind}"] = "new"
            st.rerun()
    q_ = select(Requisition).where(Requisition.kind == kind).order_by(Requisition.id.desc())
    if rsvc.visible_requisitions_filter(s, me) is not None:
        st.caption(_scope_text(s, me))
    all_reqs = s.scalars(rsvc.visible(s, q_, me)).all()
    sel = status_tray(R.choices(), Counter(r.status for r in all_reqs),
                      [R.DRAFT, R.RETURNED, R.SUBMITTED, R.GENERAL, R.APPROVED, R.ORDERED, R.PARTIAL],
                      key=f"req_tray_{kind}")
    reqs = [r for r in all_reqs if r.status in sel]
    st.caption("Elige una fila para abrir la requisición.")
    rid = table(_req_rows(reqs), key=f"req_table_{kind}_{st.session_state.get(f'req_list_n_{kind}', 0)}")
    if rid:
        st.session_state[f"req_open_{kind}"] = rid
        st.rerun()


def _scope_text(s, me) -> str:
    """Explica al usuario qué parte de las requisiciones está viendo."""
    parts = ["las que creaste", "las que has decidido"]
    if rsvc.is_area_approver(s, me):
        parts.append("las enviadas de las áreas que apruebas")
    if me.role == Role.APPROVER:
        parts.append("las que esperan aprobación general")
    return "Ves " + ", ".join(parts[:-1]) + " y " + parts[-1] + "."


def render_requisitions_elements():
    render_requisitions("elementos")


def render_requisitions_services():
    render_requisitions("servicios")


def render_approvals():
    s = db()
    me = current_user()
    page_header("Aprobaciones", "Aprobar, devolver o anular")
    st.caption("Primero aprueba el aprobador del área de quien solicita; después, el aprobador general. Cada nivel "
               "puede bajar la cantidad aprobada (nunca subirla), devolver al solicitante con una observación o "
               "anular con un motivo. Nadie decide su propia requisición. Si el aprobador del área es también el aprobador "
               "general, su aprobación cubre los dos niveles.")
    if not page_allowed(s, me, "aprobaciones"):
        st.info("Este módulo es para los roles Aprobador de área y Aprobador general.")
        return
    is_admin = me is not None and me.role == Role.ADMIN
    # el administrador no aprueba (todo pasa por el Aprobador general), pero ve todas las pendientes para poder
    # devolver o anular una atascada
    pending = rsvc.pending_for_approval(s, None if is_admin else me)
    counts = Counter(r.status for r in pending)
    st.markdown(f"{'Pendientes' if is_admin else 'Pendientes de tu decisión'}: **{len(pending)}** · nivel del área: "
                f"{counts.get(R.SUBMITTED, 0)} · aprobación general: {counts.get(R.GENERAL, 0)}")
    if is_admin:
        st.caption("Como administrador puedes devolver o anular una requisición atascada, pero no aprobarla.")
    rid = table(_req_rows(pending), key="appr_table")
    if me is not None and me.role == Role.AREA_APPROVER and not rsvc.is_area_approver(s, me):
        st.warning("Todavía no tienes un área asignada para aprobar. Pide al administrador que te asigne en "
                   "Config → Administración → Áreas y aprobadores.")
    if is_admin:
        general = rsvc.general_approvers(s)
        if len(general) < 2:
            st.warning(f"Hay {len(general)} usuario(s) activo(s) con rol Aprobador general. Se necesitan al menos 2: "
                       "nadie decide su propia requisición y el administrador no aprueba. Asígnalos en "
                       "Configuración → Administración → Usuarios.")
        stuck = [r for r in rsvc.pending_for_approval(s) if r.status == R.SUBMITTED and rsvc.area_approver(s, r) is None]
        if stuck:
            st.warning(f"{len(stuck)} requisición(es) esperan a un área sin aprobador: "
                       + ", ".join(r.reference for r in stuck) + ". Asígnalo en Configuración → Administración → "
                       "Áreas y aprobadores.")
    if rid:
        _decision_panel(s.get(Requisition, rid), me)
    st.subheader("Decisiones recientes")
    from ..models import RequisitionEvent

    q_ = (select(RequisitionEvent).join(Requisition, RequisitionEvent.requisition_id == Requisition.id)
          .where(RequisitionEvent.action.in_(rsvc.DECISIONS)))
    q_ = rsvc.visible(s, q_, me)  # solo decisiones sobre requisiciones que el usuario puede ver
    events = s.scalars(q_.order_by(RequisitionEvent.id.desc()).limit(30)).all()
    table([{"id": e.id, "Fecha": e.at.strftime("%Y-%m-%d %H:%M"), "Requisición": e.requisition.reference,
            "Área": e.requisition.department, "Acción": rsvc.ACTIONS.get(e.action, e.action), "Usuario": e.user,
            "Observación": e.notes} for e in events], key="appr_hist", select=False)


def _decision_panel(req: Requisition, me):
    rid = req.id
    st.divider()
    _header(req)
    if req.attachments:
        st.markdown("**Archivos adjuntos**")
        _attachments_list(req, f"appr_files_{rid}")
    form_section(f"Decisión · {R.label_of(req.status)}")
    if req.status == R.SUBMITTED and rsvc.covers_both_levels(db(), req, me):
        st.info("Apruebas esta área y también la aprobación general: al aprobar, la requisición pasa directo a Compras.")
    st.caption("Ajusta la columna «Aprobado» solo si apruebas menos de lo pedido (0 excluye la línea).")
    # existencia y rotación al decidir: lo disponible en las bodegas de la empresa de la requisición
    services = req.kind == "servicios"
    totals = psvc.stock_totals(db(), req.company_id)
    stock_col = f"Disponible {req.company.code}" if req.company is not None else "Disponible"
    rot = {} if services else rotation_cells(ln.part_id for ln in req.lines)
    df = pd.DataFrame([{"line_id": ln.id, "Código": ln.part.IPN or "", "Artículo": ln.part.name, "Unidad": ln.part.units,
                        **({} if services else {stock_col: float(totals.get(ln.part_id, 0)),
                                                "Stock al solicitar": (float(ln.stock_at_request)
                                                                       if ln.stock_at_request is not None else None),
                                                **rot.get(ln.part_id, {})}),
                        "Solicitado": float(ln.quantity), "Aprobado": float(ln.effective_quantity),
                        "Notas": ln.notes} for ln in req.lines])
    info_cols = [] if services else [stock_col, "Stock al solicitar", *ROTATION_COLUMNS]
    edited = st.data_editor(df, hide_index=True, key=f"appr_qty_{rid}", width="stretch",
                            disabled=["Código", "Artículo", "Unidad", *info_cols, "Solicitado", "Notas"],
                            column_config={"line_id": None, "Aprobado": st.column_config.NumberColumn(
                                min_value=0.0, step=1.0, help="Solo a la baja")})
    quantities = {int(e["line_id"]): e["Aprobado"] for (_, e), (_, o) in zip(edited.iterrows(), df.iterrows())
                  if e["Aprobado"] != o["Aprobado"]}
    with st.form(f"appr_form_{rid}", clear_on_submit=True):
        notes = st.text_area("Observación (obligatoria para devolver o anular)", height=80)
        c1, c2, c3 = st.columns(3)
        ok = c1.form_submit_button("Aprobar", type="primary", disabled=not rsvc.can_decide(db(), req, me))
        back = c2.form_submit_button("Devolver al solicitante")
        cancel = c3.form_submit_button("Anular", disabled=not rsvc.can_cancel(db(), req, me))
        if ok:
            act(lambda s, u: rsvc.approve_requisition(s, s.get(Requisition, rid), notes, user=u,
                                                      quantities=quantities),
                lambda r: f"{r.reference} aprobada: queda «{R.label_of(r.status)}».")
        if back:
            act(lambda s, u: rsvc.return_requisition(s, s.get(Requisition, rid), notes, user=u),
                f"{req.reference} devuelta a {req.requested_by}.")
        if cancel:
            act(lambda s, u: rsvc.cancel_requisition(s, s.get(Requisition, rid), notes, user=u),
                f"{req.reference} anulada.")
