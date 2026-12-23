"""Traslados entre bodegas y devoluciones a almacén, con la estructura de documento del ERP actual.

Encabezado (título + acción), barra «No · Estado», campos en 4 columnas, pestaña «Detalle» con la tabla de
artículos, observación y botones abajo a la derecha. Los colores son los de la aplicación.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time

import pandas as pd
import streamlit as st
from sqlalchemy import select

from ..models import StockLocation, StockMovement, WarehouseReturn, WarehouseTransfer
from ..services import requisitions as rsvc
from ..services import returns as dsvc
from ..services import transfers as tsvc
from ..services import warehouses as whsvc
from ..status import WarehouseDocStatus as W
from .common import act, allowed, db, money, part_search, q, table
from .theme import doc_bar, form_section, page_header
from .tray import status_tray


# ---------------------------------------------------------------- utilidades
def _when(d: date) -> datetime:
    """Fecha del documento: hoy con la hora actual; días anteriores, al mediodía."""
    now = datetime.now()
    return now if d == now.date() else datetime.combine(d, time(12))


def _own_warehouses() -> dict[int, str]:
    """Bodegas propias (las de consignación no se trasladan)."""
    whs = {w.id: w for w in whsvc.warehouse_map(db()).values() if w is not None and not w.consignment_supplier_id}
    return {w.id: w.pathstring for w in sorted(whs.values(), key=lambda w: w.pathstring)}


def _storage_locations(own_only: bool = False) -> dict[int, str]:
    """Ubicaciones que guardan existencias (no estructurales), con la marca de consignación."""
    s = db()
    whs = whsvc.warehouse_map(s)
    out = {}
    for loc in sorted(s.scalars(select(StockLocation).where(StockLocation.structural.is_(False))),
                      key=lambda x: x.pathstring):
        consig = whs.get(loc.id) is not None and bool(whs[loc.id].consignment_supplier_id)
        if own_only and consig:
            continue
        out[loc.id] = loc.pathstring + (" · consignación" if consig else "")
    return out


def _agency(key: str, current: str | None, disabled: bool, col) -> str:
    ags = rsvc.agencies(db())
    if current and current not in ags:
        ags = [current, *ags]
    return col.selectbox("Agencia *", ags, index=ags.index(current) if current in ags else 0, key=key,
                         disabled=disabled)


def _doc_bar(label: str, doc, default_status: str = "Creado") -> None:
    parts = [(label, doc.reference if doc else "(sin grabar)"),
             ("Estado", W.label_of(doc.status) if doc else default_status)]
    if doc is not None and doc.movement is not None:
        parts.append(("Movimiento", doc.movement.reference))
    doc_bar(parts)


def _footer_caption(doc) -> None:
    if doc is None:
        return
    txt = f"Elaboró: {doc.created_by}"
    if doc.processed_at:
        txt += f" · Procesó: {doc.processed_by} el {doc.processed_at:%d/%m/%Y %H:%M}"
    st.caption(txt)


def _buttons(key: str, doc, editable: bool, save_label: str):
    """Botones abajo a la derecha, como en el ERP: grabar/actualizar, procesar, anular y volver a la lista."""
    _, c1, c2, c3, c4 = st.columns([4, 1.1, 1.1, 1, 1])
    saved = doc is not None
    save = c1.button(save_label if not saved else "Actualizar", key=f"{key}_save", disabled=not editable,
                     width="stretch", icon=":material/save:")
    process = c2.button("Procesar", type="primary", key=f"{key}_proc", disabled=not (editable and saved),
                        width="stretch", icon=":material/task_alt:",
                        help="Mueve las existencias y escribe el movimiento en el kardex. No se puede deshacer.")
    cancel = c3.button("Anular", key=f"{key}_cancel", disabled=not (editable and saved), width="stretch",
                       icon=":material/block:", help="Descarta el documento. Solo mientras no se haya procesado.")
    back = c4.button("Ver lista", key=f"{key}_list", width="stretch", icon=":material/undo:")
    return save, process, cancel, back


def _float(v) -> float:
    """Celda numérica del editor: vacía (NaN) cuenta como 0."""
    return 0.0 if v is None or pd.isna(v) else float(v)


def _open_state(state_key: str):
    return st.session_state.get(state_key)


# ---------------------------------------------------------------- traslados
TR_KEY = "tb_open"


def render_transfers():
    page_header("Traslado entre bodegas", "Agregar / Modificar")
    opened = _open_state(TR_KEY)
    if opened is None:
        _transfer_list()
        return
    s = db()
    tr = None if opened == "new" else s.get(WarehouseTransfer, opened)
    if opened != "new" and tr is None:
        st.session_state[TR_KEY] = None
        st.rerun()
    _transfer_form(tr)


def _transfer_list():
    st.caption("Traslada existencias de una bodega propia a otra. El documento se graba en estado Creado, se "
               "agregan los artículos y al procesarlo se mueven las existencias (movimiento TRA-… en el kardex). "
               "El costo viaja con la mercancía: el valor del inventario no cambia.")
    if allowed("stock") and st.button("Nuevo traslado", type="primary", key="tb_new", icon=":material/add:"):
        st.session_state[TR_KEY] = "new"
        st.rerun()
    docs = tsvc.list_transfers(db())
    sel = status_tray(W.choices(), Counter(t.status for t in docs), [W.CREATED], key="tb_tray")
    rows = [{"id": t.id, "Traslado No": t.reference, "Fecha": t.date.strftime("%d/%m/%Y %H:%M"),
             "Bodega origen": t.source.pathstring, "Bodega destino": t.destination.pathstring,
             "Artículos": len(t.lines), "Estado": W.label_of(t.status),
             "Movimiento": t.movement.reference if t.movement else "", "Elaboró": t.created_by}
            for t in docs if t.status in sel]
    st.caption("Elige una fila para abrir el traslado.")
    tid = table(rows, key="tb_table")
    if tid:
        st.session_state[TR_KEY] = tid
        st.rerun()


def _transfer_form(tr: WarehouseTransfer | None):
    editable = allowed("stock") and (tr is None or tr.status == W.CREATED)
    key = f"tb_{tr.id if tr else 'new'}"
    _doc_bar("Id traslado", tr)
    own = _own_warehouses()
    dests = _storage_locations(own_only=True)
    c = st.columns(4)
    agency = _agency(f"{key}_agency", tr.agency if tr else None, not editable, c[0])
    when = c[1].date_input("Fecha *", tr.date.date() if tr else date.today(), key=f"{key}_date",
                           max_value=date.today(), format="DD/MM/YYYY", disabled=not editable)
    src_ids = list(own)
    src = c[2].selectbox("Bodega origen *", src_ids, format_func=own.get, key=f"{key}_src", disabled=not editable,
                         index=src_ids.index(tr.source_id) if tr and tr.source_id in src_ids else None,
                         placeholder="Elige la bodega")
    if tr is not None and tr.destination_id not in dests:
        dests = {tr.destination_id: tr.destination.pathstring, **dests}
    dst_ids = list(dests)
    dst = c[3].selectbox("Bodega destino *", dst_ids, format_func=dests.get, key=f"{key}_dst",
                         disabled=not editable, placeholder="Elige bodega o estante",
                         index=dst_ids.index(tr.destination_id) if tr and tr.destination_id in dst_ids else None,
                         help="La bodega o el estante donde queda la mercancía.")

    (tab,) = st.tabs(["Detalle"])
    with tab:
        form_section("Detalle de artículos y cantidades a trasladar")
        if tr is None:
            st.info("Graba primero el encabezado; luego agrega los artículos.")
        else:
            if editable:
                _transfer_line_adder(tr, key)
            _transfer_lines(tr, key, editable)
    notes = st.text_area("Observación", tr.notes if tr else "", key=f"{key}_notes", height=90,
                         disabled=not editable)
    _footer_caption(tr)
    save, process, cancel, back = _buttons(key, tr, editable, "Grabar")
    tid = tr.id if tr else None
    header = dict(source_id=src, destination_id=dst, date=_when(when), agency=agency, notes=notes)
    if save:
        def do_save(s, u):
            if tid is None:
                t = tsvc.create_transfer(s, **header, user=u)
            else:
                t = tsvc.update_transfer(s, s.get(WarehouseTransfer, tid), **header, user=u)
            st.session_state[TR_KEY] = t.id
            return t
        act(do_save, lambda t: f"{t.reference} grabado. Agrega los artículos y procésalo." if tid is None
            else f"{t.reference} actualizado.")
    if process:
        def do_process(s, u):
            t = tsvc.update_transfer(s, s.get(WarehouseTransfer, tid), **header, user=u)
            return tsvc.process_transfer(s, t, user=u)
        act(do_process, lambda t: f"{t.reference} procesado: movimiento {t.movement.reference} en el kardex.")
    if cancel:
        act(lambda s, u: tsvc.cancel_transfer(s, s.get(WarehouseTransfer, tid), user=u),
            lambda t: f"{t.reference} anulado.")
    if back:
        st.session_state[TR_KEY] = None
        st.rerun()


def _transfer_line_adder(tr: WarehouseTransfer, key: str):
    st.markdown("**Seleccione los artículos a trasladar:**")
    c = st.columns([4, 1.3, 1.3, 1.1], vertical_alignment="bottom")
    with c[0]:
        pid = part_search("Artículo", f"{key}_part", where=lambda p: not p.virtual)
    n = st.session_state.get(f"{key}_n", 0)  # cambia tras agregar para limpiar la cantidad
    qty = c[1].number_input("Cantidad *", min_value=0.0, step=1.0, format="%g", key=f"{key}_qty_{n}")
    have = tsvc.available(db(), pid, tr.source_id) if pid else 0
    c[2].text_input("Stock actual", q(have), disabled=True, key=f"{key}_have_{pid}_{n}",
                    help=f"Disponible en {tr.source.pathstring} (incluye sus estantes).")
    if c[3].button("Adicionar", type="primary", key=f"{key}_add", icon=":material/add_box:", width="stretch"):
        tid = tr.id

        def add(s, u):
            ln = tsvc.add_line(s, s.get(WarehouseTransfer, tid), pid, qty, user=u)
            st.session_state[f"{key}_n"] = n + 1
            return ln
        act(add, lambda ln: f"«{ln.part.name}» agregado.")


def _transfer_lines(tr: WarehouseTransfer, key: str, editable: bool):
    rows = [{"id": ln.id, "ID": i, "Bodega origen": tr.source.pathstring, "Bodega destino": tr.destination.pathstring,
             "Artículo": f"[{ln.part.IPN}] {ln.part.name}" if ln.part.IPN else ln.part.name,
             "Cantidad": q(ln.quantity), "U.M": ln.part.units} for i, ln in enumerate(tr.lines, 1)]
    if editable and rows:
        st.caption("Elige un renglón para quitarlo.")
    picked = table(rows, key=f"{key}_lines_{len(rows)}", select=editable)
    if picked and editable:
        tid = tr.id
        if st.button("Quitar renglón", key=f"{key}_rm", icon=":material/delete:"):
            act(lambda s, u: tsvc.remove_line(s, s.get(WarehouseTransfer, tid), picked, user=u), "Renglón quitado.")


# ---------------------------------------------------------------- devoluciones
DV_KEY = "dv_open"


def render_returns():
    page_header("Devoluciones a almacén", "Agregar / Modificar")
    opened = _open_state(DV_KEY)
    if opened is None:
        _return_list()
        return
    s = db()
    ret = None if opened == "new" else s.get(WarehouseReturn, opened)
    if opened != "new" and ret is None:
        st.session_state[DV_KEY] = None
        st.rerun()
    _return_form(ret)


def _return_list():
    st.caption("Registra lo que vuelve a la bodega de una salida ya entregada. Se elige la salida (SAL-…), se indica "
               "cuánto vuelve de cada artículo y a qué bodega; al procesarla reingresa a existencias al costo con que "
               "salió (movimiento DEV-…) y descuenta el consumo del centro de costo de la salida.")
    if allowed("stock") and st.button("Nueva devolución", type="primary", key="dv_new", icon=":material/add:"):
        st.session_state[DV_KEY] = "new"
        st.rerun()
    docs = dsvc.list_returns(db())
    sel = status_tray(W.choices(), Counter(r.status for r in docs), [W.CREATED], key="dv_tray")
    rows = [{"id": r.id, "Devolución No": r.reference, "Fecha": r.date.strftime("%d/%m/%Y %H:%M"),
             "Salida": r.exit_movement.reference,
             "Tipo": dsvc.RETURN_TYPES.get(r.return_type, r.return_type),
             "Centro de costo": r.exit_movement.cost_center.code if r.exit_movement.cost_center else "",
             "Unidades": q(sum(ln.quantity for ln in r.lines)), "Estado": W.label_of(r.status),
             "Movimiento": r.movement.reference if r.movement else "", "Elaboró": r.created_by}
            for r in docs if r.status in sel]
    st.caption("Elige una fila para abrir la devolución.")
    rid = table(rows, key="dv_table")
    if rid:
        st.session_state[DV_KEY] = rid
        st.rerun()


def _exit_label(mv: StockMovement) -> str:
    cc = f" · {mv.cost_center.code}" if mv.cost_center else ""
    req = f" · {mv.requisition.reference}" if mv.requisition else ""
    return f"Salida {mv.reference}, Fecha: {mv.date:%d/%m/%Y}{cc}{req} · recibió {mv.received_by}"


def _return_form(ret: WarehouseReturn | None):
    s = db()
    editable = allowed("stock") and (ret is None or ret.status == W.CREATED)
    key = f"dv_{ret.id if ret else 'new'}"
    _doc_bar("Id devolución", ret)
    c = st.columns(4)
    agency = _agency(f"{key}_agency", ret.agency if ret else None, not editable, c[0])
    types = list(dsvc.RETURN_TYPES)
    rtype = c[1].selectbox("Tipo devolución *", types, format_func=dsvc.RETURN_TYPES.get, key=f"{key}_type",
                           index=types.index(ret.return_type) if ret and ret.return_type in types else 0,
                           disabled=not editable)
    if ret is None:
        exits = {mv.id: _exit_label(mv) for mv in dsvc.returnable_exits(s)}
        exit_id = c[2].selectbox("Código salida *", list(exits), format_func=exits.get, key=f"{key}_exit",
                                 index=None, placeholder="Elige la salida", disabled=not editable)
    else:
        exit_id = ret.exit_movement_id
        c[2].text_input("Código salida *", _exit_label(ret.exit_movement), disabled=True, key=f"{key}_exit_ro")
    when = c[3].date_input("Fecha *", ret.date.date() if ret else date.today(), key=f"{key}_date",
                           max_value=date.today(), format="DD/MM/YYYY", disabled=not editable)

    edits = None
    (tab,) = st.tabs(["Detalle"])
    with tab:
        form_section("Detalle de artículos")
        if ret is None:
            if exit_id:
                _exit_preview(s.get(StockMovement, exit_id))
            st.info("Graba la devolución para indicar las cantidades que vuelven y su bodega destino.")
        else:
            edits = _return_lines(ret, key, editable)
    notes = st.text_area("Observación", ret.notes if ret else "", key=f"{key}_notes", height=90,
                         disabled=not editable)
    _footer_caption(ret)
    save, process, cancel, back = _buttons(key, ret, editable, "Grabar")
    rid = ret.id if ret else None
    header = dict(return_type=rtype, date=_when(when), agency=agency, notes=notes)
    if save:
        def do_save(s, u):
            if rid is None:
                r = dsvc.create_return(s, exit_movement_id=exit_id, **header, user=u)
            else:
                r = dsvc.update_return(s, s.get(WarehouseReturn, rid), **header, lines=edits, user=u)
            st.session_state[DV_KEY] = r.id
            return r
        act(do_save, lambda r: f"{r.reference} grabada. Indica las cantidades a devolver y procésala."
            if rid is None else f"{r.reference} actualizada.")
    if process:
        def do_process(s, u):
            r = dsvc.update_return(s, s.get(WarehouseReturn, rid), **header, lines=edits, user=u)
            return dsvc.process_return(s, r, user=u)
        act(do_process, lambda r: f"{r.reference} procesada: movimiento {r.movement.reference} en el kardex.")
    if cancel:
        act(lambda s, u: dsvc.cancel_return(s, s.get(WarehouseReturn, rid), user=u),
            lambda r: f"{r.reference} anulada.")
    if back:
        st.session_state[DV_KEY] = None
        st.rerun()


def _exit_preview(mv: StockMovement | None):
    if mv is None:
        return
    s = db()
    done = dsvc.returned(s, mv)
    rows = []
    for pid, d in dsvc.exit_summary(s, mv).items():
        loc = s.get(StockLocation, d["location_id"]) if d["location_id"] else None
        rows.append({"Artículo": f"[{d['part'].IPN}] {d['part'].name}" if d["part"].IPN else d["part"].name,
                     "Bodega origen": loc.pathstring if loc else "", "Cant. salida": q(d["qty"]),
                     "Cant. devuelta": q(done.get(pid, (0, 0))[0]), "U.M": d["part"].units})
    table(rows, key=f"dv_prev_{mv.id}", select=False)


def _return_lines(ret: WarehouseReturn, key: str, editable: bool) -> dict[int, tuple] | None:
    """Tabla del detalle. Editable: cantidad a devolver y bodega destino. Devuelve {renglón: (cantidad, destino)}."""
    s = db()
    locs = _storage_locations()
    names = {v: k for k, v in locs.items()}
    rows = dsvc.line_rows(s, ret)
    df = pd.DataFrame([{
        "ID": i,
        "Artículo": f"[{r['line'].part.IPN}] {r['line'].part.name}" if r["line"].part.IPN else r["line"].part.name,
        "Bodega origen": r["origin"].pathstring if r["origin"] else "",
        "Bodega destino": locs.get(r["line"].location_id, r["line"].location.pathstring),
        "Cant. salida": float(r["out"]), "Cant. devuelta": float(r["returned"]),
        "Cant. a devolver": float(r["line"].quantity), "U.M": r["line"].part.units,
        "Costo unitario": float(r["unit_cost"]),
    } for i, r in enumerate(rows, 1)])
    if df.empty:
        st.caption("Sin renglones.")
        return None
    cfg = {"ID": st.column_config.NumberColumn(width="small"),
           "Bodega destino": st.column_config.SelectboxColumn(options=list(locs.values()), required=True),
           "Cant. salida": st.column_config.NumberColumn(format="localized"),
           "Cant. devuelta": st.column_config.NumberColumn(format="localized",
                                                           help="Ya devuelto en devoluciones procesadas."),
           "Cant. a devolver": st.column_config.NumberColumn(min_value=0, format="localized"),
           "Costo unitario": st.column_config.NumberColumn(format="localized",
                                                           help="Costo con que salió, en pesos.")}
    if not editable:
        st.dataframe(df, hide_index=True, column_config=cfg)
        total = sum(float(r["line"].quantity) * float(r["unit_cost"]) for r in rows)
        st.markdown(f"Valor devuelto: **{money(total)}**")
        return None
    out = st.data_editor(df, hide_index=True, column_config=cfg, key=f"{key}_editor",
                         disabled=[c for c in df.columns if c not in ("Bodega destino", "Cant. a devolver")])
    total = float((out["Cant. a devolver"].fillna(0) * out["Costo unitario"]).sum())
    st.markdown(f"Valor a devolver: **{money(total)}** (al costo de la salida)")
    return {r["line"].id: (_float(out.iloc[i]["Cant. a devolver"]), names.get(out.iloc[i]["Bodega destino"]))
            for i, r in enumerate(rows)}
