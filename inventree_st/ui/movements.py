"""Entradas, salidas, consulta de movimientos por identificador y carga masiva."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pandas as pd
import streamlit as st
from sqlalchemy import select

from ..models import Part, PurchaseOrder, Requisition, StockLocation, User
from ..services import bulk, ledger
from ..services import masterdata as md
from ..services import movements as msvc
from ..services import parts as psvc
from ..services import reports as rep
from ..services import requisitions as rsvc
from ..services import warehouses as whsvc
from ..status import DELIVERABLE_REQ_CODES, ENTRY_TYPES, EXIT_TYPES, MovementType, PurchaseOrderStatus
from ..status import RequisitionStatus as R
from .common import (
    act, allowed, current_user, db, export_buttons, guard, money, origin_options, part_card, part_search, pick_cost_center,
    pick_location, q, show_df, table,
)
from .theme import form_section, page_header

IVA_RATES = [19.0, 5.0, 0.0]
NO_ORIGIN = "— Elegir bodega —"  # el sistema no elige entre bodegas (decisión de Área Limpia, 10-dic-2026)


def _txt(v) -> str:
    """Texto de una celda del editor: None y NaN (celdas vacías) se vuelven cadena vacía."""
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()


def _when(d: date) -> datetime:
    """Fecha del movimiento: hoy con la hora actual; días anteriores, al mediodía."""
    now = datetime.now()
    return now if d == now.date() else datetime.combine(d, time(12))


def _loc_paths(consignment_of: int | None = None) -> dict[str, int]:
    """Ubicaciones no estructurales: las propias o, con `consignment_of`, las de la consignación de ese proveedor."""
    s = db()
    whs = whsvc.warehouse_map(s)
    locs = s.scalars(select(StockLocation).where(StockLocation.structural.is_(False))).all()

    def ok(loc):
        owner = whs.get(loc.id).consignment_supplier_id if whs.get(loc.id) is not None else None
        return owner == consignment_of if consignment_of else owner is None
    return {loc.pathstring: loc.id for loc in sorted(locs, key=lambda x: x.pathstring) if ok(loc)}


def _attachments_input(key: str) -> list[tuple[str, str, bytes, str]]:
    types = sorted(ledger.ATTACHMENT_TYPES)
    c1, c2, c3 = st.columns(3)
    po_f = c1.file_uploader("Soporte de la orden de compra", type=types, key=f"{key}_po")
    inv_f = c2.file_uploader("Soporte de la factura", type=types, key=f"{key}_inv")
    other = c3.file_uploader("Otros soportes", type=types, key=f"{key}_oth", accept_multiple_files=True)
    out = []
    for kind, files in (("orden_compra", [po_f]), ("factura", [inv_f]), ("otro", other or [])):
        for f in files:
            if f is not None:
                out.append((kind, f.name, f.getvalue(), f.type or ""))
    st.caption(f"PDF, imagen, Excel o Word. Máximo {ledger.MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB por archivo; "
               "se guardan en la base de datos.")
    return out


def _num(v) -> float | None:
    return None if v is None or (isinstance(v, float) and pd.isna(v)) else float(v)


def _totals_preview(rows: list[dict]) -> None:
    """Totales como los calcula el libro: costo neto = precio × (1 − descuento %), redondeado a 4 decimales."""
    gross = disc = sub = tax = Decimal(0)
    for r in rows:
        qty, price = Decimal(str(r["qty"])), Decimal(str(r["price"] or 0))
        try:
            net = ledger.net_cost(price, r["disc"] or 0)
        except Exception:
            net = price
        gross += qty * price
        disc += qty * (price - net)
        sub += qty * net
        tax += (qty * net * Decimal(str(r["rate"] or 0)) / 100).quantize(ledger.CENT)
    c = st.columns(4)
    c[0].metric("Valor antes de descuento", money(gross))
    c[1].metric("Descuento", money(disc))
    c[2].metric("Subtotal neto (antes de IVA)", money(sub))
    c[3].metric("Total con IVA", money(sub + tax), help=f"IVA {money(tax)}")
    base = "con IVA" if ledger.tax_in_cost() else "antes de IVA"
    st.caption(f"Valor contable del inventario: **{base}** (configurable en `[inventario] iva_en_costo`).")


# ---------------------------------------------------------------- detalle de un documento
def show_movement(mv, key: str) -> None:
    s = db()
    st.subheader(f"{mv.reference} · {MovementType.label_of(mv.type)}")
    c = st.columns(4)
    c[0].metric("Fecha", mv.date.strftime("%Y-%m-%d"), help=f"Hora: {mv.date:%H:%M}")
    c[1].metric("Registró", mv.created_by)
    c[2].metric("Renglones", len(mv.lines))
    c[3].metric("Total con IVA" if mv.is_entry else "Valor", money(mv.total if mv.is_entry else mv.subtotal))
    info = [f"Hora: **{mv.date:%H:%M}**"]
    if mv.supplier:
        info.append(f"Proveedor: **{mv.supplier.name}**")
    if mv.purchase_order:
        info.append(f"Orden de compra: **{mv.purchase_order.reference}**")
    if mv.invoice_number:
        info.append(f"Factura: **{mv.invoice_number}**" + (f" del {mv.invoice_date}" if mv.invoice_date else ""))
    if mv.requisition:
        info.append(f"Requisición: **{mv.requisition.reference}** ({mv.requisition.department})")
    if mv.delivered_by:
        info.append(f"Entregó: **{mv.delivered_by}**")
    if mv.received_by:
        info.append(f"Recibió: **{mv.received_by}**")
    if info:
        st.markdown(" · ".join(info))
    if mv.notes:
        st.caption(mv.notes)
    detail = rep.movement_detail(s, mv)
    show_df(detail)
    if mv.is_entry:
        st.markdown(f"Subtotal **{money(mv.subtotal)}** · IVA **{money(mv.tax_total)}** · "
                    f"Total **{money(mv.total)}**")
    if mv.attachments:
        st.markdown("**Soportes**")
        cols = st.columns(min(len(mv.attachments), 4))
        for i, att in enumerate(mv.attachments):
            cols[i % len(cols)].download_button(f"📎 {ledger.ATTACHMENT_KINDS.get(att.kind, att.kind)}: {att.filename}",
                                                att.data, att.filename, att.content_type, key=f"{key}_att_{att.id}")
    filters = f"{MovementType.label_of(mv.type)} · {mv.date:%Y-%m-%d %H:%M} · registró {mv.created_by}"
    export_buttons(detail, f"Movimiento {mv.reference}", filters, f"{key}_exp")


def _recent(types: list[int], key: str) -> None:
    c1, c2 = st.columns(2)
    d1 = c1.date_input("Desde", date.today() - timedelta(days=30), key=f"{key}_d1")
    d2 = c2.date_input("Hasta", date.today(), key=f"{key}_d2")
    df = rep.movement_history(db(), d1, d2, types=types)
    if df.empty:
        st.caption("Sin movimientos en el periodo.")
        return
    df.insert(0, "id", range(len(df)))
    view = df.copy()
    view["Fecha"] = view["Fecha"].dt.strftime("%Y-%m-%d %H:%M") if hasattr(view["Fecha"], "dt") else view["Fecha"]
    picked = table(view.to_dict("records"), key=f"{key}_tbl")
    if picked is not None:
        mv = ledger.get_movement(db(), df.loc[picked, "Documento"])
        st.divider()
        show_movement(mv, f"{key}_det")


def _last_registered(key: str) -> None:
    ref = st.session_state.get(key)
    mv = ledger.get_movement(db(), ref) if ref else None
    if mv is None:
        return
    with st.expander(f"✅ Último registro: {mv.reference} (ver detalle, soportes y descargas)", expanded=True):
        show_movement(mv, key)
        if st.button("Cerrar", key=f"{key}_close"):
            st.session_state.pop(key, None)
            st.rerun()


# ---------------------------------------------------------------- entradas
def render_entries():
    s = db()
    page_header("Entradas", "Registrar y consultar")
    st.caption("Registra mercancía recibida, con su orden de compra, factura y costos. Cada entrada genera un "
               "identificador único (ENT-…), suma a las existencias y queda en el kardex.")
    tabs = st.tabs(["Nueva entrada", "Entradas registradas"])
    with tabs[1]:
        _recent([int(t) for t in ENTRY_TYPES], "ent_hist")
    with tabs[0]:
        if not guard("stock", "Tu rol no permite registrar entradas."):
            return
        _last_registered("ent_last")
        form_section("Información inicial de la entrada")
        mode = st.radio("Tipo de entrada", ["Compra (con orden de compra)", "Consignación"], horizontal=True,
                        key="ent_mode",
                        help="Compra: a bodega propia, contra una orden emitida y con su factura. Consignación: "
                             "mercancía del proveedor en su bodega de consignación, a costo cero.")
        with_po = mode.startswith("Compra")
        c1, c2, c3, c4 = st.columns(4)
        po_id = sup_id = None
        if with_po:
            pos = s.scalars(select(PurchaseOrder).where(PurchaseOrder.status == int(PurchaseOrderStatus.PLACED))
                            .order_by(PurchaseOrder.reference)).all()
            if not pos:
                st.info("No hay órdenes de compra emitidas con mercancía pendiente.")
                return
            opts = {p.id: f"{p.reference} · {p.supplier.name}" for p in pos}
            po_id = c1.selectbox("Orden de compra *", list(opts), format_func=opts.get, key="ent_po")
            c2.text_input("Proveedor", s.get(PurchaseOrder, po_id).supplier.name, disabled=True, key="ent_sup_ro")
            inv = c3.text_input("N.º de factura *", key="ent_inv")
            inv_date = c4.date_input("Fecha de factura *", value=None, key="ent_inv_date", max_value=date.today())
        else:
            owners = {wh.consignment_supplier_id: wh.consignment_supplier.name
                      for wh in s.scalars(select(StockLocation)
                                          .where(StockLocation.consignment_supplier_id.is_not(None)))}
            if not owners:
                st.info("No hay bodegas de consignación. Márcalas en «Bodegas y ubicaciones».")
                return
            sup_id = c1.selectbox("Proveedor de la consignación *", list(owners), format_func=owners.get,
                                  key="ent_sup")
            inv = c3.text_input("Remisión o factura", key="ent_inv",
                                help="Opcional: la factura de consignación llega al mes con el consumo.")
            inv_date = c4.date_input("Fecha del soporte", value=None, key="ent_inv_date", max_value=date.today())
        c1, c2 = st.columns([1, 3])
        mv_date = c1.date_input("Fecha de recepción", date.today(), key="ent_date", max_value=date.today())
        notes = c2.text_input("Observaciones", key="ent_notes")
        locs = _loc_paths(None if with_po else sup_id)
        if not locs:
            st.warning("No hay ubicaciones para este tipo de entrada. Créalas en «Bodegas y ubicaciones».")
            return

        form_section("Detalle de la entrada")
        if with_po:
            lines, preview = _po_lines_editor(s.get(PurchaseOrder, po_id), locs)
        else:
            lines, preview = _free_lines_editor(locs)
        if not lines:
            return
        form_section("Totales y soportes")
        if with_po:
            _totals_preview(preview)
        else:
            st.caption("Mercancía en consignación: entra a costo cero y no suma al inventario propio.")
        files = _attachments_input("ent_files")
        if st.button("Registrar entrada", type="primary", key="ent_save"):
            def done(mv):
                st.session_state.pop("ent_cart", None)
                st.session_state["ent_last"] = mv.reference
                return f"Entrada {mv.reference} registrada ({len(mv.lines)} renglones)."
            act(lambda s, u: msvc.register_entry(s, lines, supplier_id=sup_id, purchase_order_id=po_id,
                                                 invoice_number=inv, invoice_date=inv_date,
                                                 movement_date=_when(mv_date), notes=notes, attachments=files,
                                                 user=u), done)


def _po_lines_editor(po: PurchaseOrder, locs: dict[str, int]):
    default_loc = next((p for p, i in locs.items() if i == po.destination_id), next(iter(locs)))
    rows = []
    for ln in po.lines:
        if ln.pending <= 0 or ln.supplier_part.part.virtual:
            continue
        sp = ln.supplier_part
        unit = (Decimal(ln.purchase_price) / Decimal(sp.pack_quantity)) if ln.purchase_price is not None else Decimal(0)
        part_loc = next((p for p, i in locs.items() if i == (ln.destination_id or sp.part.default_location_id)),
                        default_loc)
        rows.append({"po_line_id": ln.id, "Código": sp.part.IPN or "", "Artículo": sp.part.name,
                     "SKU": sp.SKU, "Unid./empaque": float(sp.pack_quantity), "Pendiente (empaques)": float(ln.pending),
                     "Recibir (empaques)": float(ln.pending), "Precio OC (referencia)": float(unit),
                     "Precio facturado": None, "Descuento %": 0.0,
                     "IVA %": float(psvc.suggested_tax_rate(sp.part)), "Ubicación": part_loc, "Lote": "",
                     "Seriales": "" if sp.part.trackable else None})
    if not rows:
        st.info(f"{po.reference} no tiene líneas pendientes por recibir.")
        return [], []
    st.markdown("**Líneas pendientes de la orden** · ajusta lo que realmente llegó (0 = no llegó)")
    edited = st.data_editor(
        pd.DataFrame(rows), hide_index=True, width="stretch", key=f"ent_po_editor_{po.id}",
        disabled=["Código", "Artículo", "SKU", "Unid./empaque", "Pendiente (empaques)", "Precio OC (referencia)"],
        column_config={"po_line_id": None,
                       "Recibir (empaques)": st.column_config.NumberColumn(min_value=0.0, step=1.0),
                       "Precio OC (referencia)": st.column_config.NumberColumn(format="%.2f",
                                                                               help="Precio pactado, por unidad"),
                       "Precio facturado": st.column_config.NumberColumn(
                           min_value=0.0, format="%.4f",
                           help="Precio unitario de la factura, por unidad base, ANTES de descuento e IVA"),
                       "Descuento %": st.column_config.NumberColumn(min_value=0.0, max_value=99.999999,
                                                                    format="%.6f", help="Descuento comercial exacto"),
                       "IVA %": st.column_config.SelectboxColumn(
                           options=psvc.tax_options(IVA_RATES, [r["IVA %"] for r in rows]), required=True,
                           help="Sugerido según el artículo; corrígelo si la factura dice otro"),
                       "Ubicación": st.column_config.SelectboxColumn(options=list(locs), required=True),
                       "Seriales": st.column_config.TextColumn(help="Solo artículos serializados: 1-5, 8, A10")})
    lines, preview = [], []
    for _, e in edited.iterrows():
        packs = float(e["Recibir (empaques)"] or 0)
        if packs <= 0:
            continue
        lines.append({"po_line_id": int(e["po_line_id"]), "quantity": packs, "location_id": locs.get(e["Ubicación"]),
                      "list_price": _num(e["Precio facturado"]), "discount_pct": _num(e["Descuento %"]) or 0,
                      "tax_rate": e["IVA %"], "batch": _txt(e["Lote"]), "serials": _txt(e["Seriales"]) or None})
        preview.append({"qty": packs * float(e["Unid./empaque"]), "price": _num(e["Precio facturado"]),
                        "disc": _num(e["Descuento %"]), "rate": e["IVA %"]})
    if not lines:
        st.caption("Indica la cantidad recibida de al menos una línea.")
    elif any(r["list_price"] is None for r in lines):
        st.warning("Escribe el precio facturado de cada línea recibida: el sistema no lo toma de la OC.")
    return lines, preview


def _free_lines_editor(locs: dict[str, int]):
    cart: list[dict] = st.session_state.setdefault("ent_cart", [])
    st.markdown("**Artículos recibidos en consignación**")
    pid = part_search("Artículo", "ent_part", where=lambda p: not p.virtual)
    if pid:
        part = db().get(Part, pid)
        part_card(part)
        c1, c4 = st.columns([1, 2])
        qty = c1.number_input(f"Cantidad ({part.units})", min_value=0.0, value=1.0, key="ent_qty")
        default_loc = next((p for p, i in locs.items() if i == part.default_location_id), next(iter(locs)))
        loc = c4.selectbox("Ubicación", list(locs), index=list(locs).index(default_loc), key="ent_loc")
        if st.button("➕ Agregar a la entrada", key="ent_add"):
            if qty <= 0:
                st.error("La cantidad debe ser mayor que cero.")
            else:
                cart.append({"part_id": pid, "quantity": qty, "location": loc, "batch": "", "serials": ""})
                st.rerun()
    if not cart:
        st.info("Agrega uno o varios artículos.")
        return [], []
    parts = {p.id: p for p in db().scalars(select(Part).where(Part.id.in_([r["part_id"] for r in cart])))}
    df = pd.DataFrame([{"Código": parts[r["part_id"]].IPN or "", "Artículo": parts[r["part_id"]].name,
                        "Unidad": parts[r["part_id"]].units, "Cantidad": float(r["quantity"]),
                        "Ubicación": r["location"] if r["location"] in locs else next(iter(locs)), "Lote": r["batch"],
                        "Seriales": r["serials"] if parts[r["part_id"]].trackable else None, "Quitar": False}
                       for r in cart])
    edited = st.data_editor(
        df, hide_index=True, width="stretch", key=f"ent_cart_editor_{len(cart)}",
        disabled=["Código", "Artículo", "Unidad"],
        column_config={"Cantidad": st.column_config.NumberColumn(min_value=0.0),
                       "Ubicación": st.column_config.SelectboxColumn(options=list(locs), required=True),
                       "Seriales": st.column_config.TextColumn(help="Solo artículos serializados: 1-5, 8, A10")})
    for r, (_, e) in zip(cart, edited.iterrows()):
        r.update(quantity=float(e["Cantidad"] or 0), location=e["Ubicación"], batch=_txt(e["Lote"]),
                 serials=_txt(e["Seriales"]))
    if edited["Quitar"].any():
        st.session_state["ent_cart"] = [r for r, (_, e) in zip(cart, edited.iterrows()) if not e["Quitar"]]
        st.rerun()
    lines = [{"part_id": r["part_id"], "quantity": r["quantity"], "location_id": locs.get(r["location"]),
              "batch": r["batch"], "serials": r["serials"] or None} for r in cart]
    return lines, []


# ---------------------------------------------------------------- salidas
def render_exits():
    s = db()
    me = current_user()
    page_header("Salidas", "Registrar y consultar")
    st.caption("Registra entregas de bodega: qué sale, de qué bodega, cuánto, quién entrega y quién recibe, y a qué "
               "centro de costo o placa se carga. Cada salida genera un identificador único (SAL-…), descuenta "
               "existencias de la bodega elegida en orden FEFO/FIFO y nunca permite sacar más de lo disponible.")
    tabs = st.tabs(["Nueva salida", "Salidas registradas"])
    with tabs[1]:
        _recent([int(t) for t in EXIT_TYPES], "sal_hist")
    with tabs[0]:
        if not guard("stock", "Tu rol no permite registrar salidas."):
            return
        _last_registered("sal_last")
        form_section("Información inicial de la salida")
        reqs = s.scalars(select(Requisition).where(Requisition.status.in_([int(c) for c in DELIVERABLE_REQ_CODES]),
                                                   Requisition.kind != "servicios")  # servicios: orden de servicio
                         .order_by(Requisition.id)).all()
        ropts = {0: "— Sin requisición —", **{r.id: f"{r.reference} · {r.department} · {r.requested_by} · "
                                                      f"{R.label_of(r.status)}" for r in reqs}}
        # La selección se guarda aparte del widget para poder llegar con una requisición preseleccionada
        # desde la página de Requisiciones (el estado de un widget no sobrevive al cambio de página).
        preset = st.session_state.pop("exit_req_preset", None)
        if preset in ropts:
            st.session_state["sal_req_sel"] = preset
        ids = list(ropts)
        current = st.session_state.get("sal_req_sel", 0)
        req_id = st.selectbox("Requisición que origina la salida", ids, format_func=ropts.get,
                              index=ids.index(current) if current in ids else 0)
        st.session_state["sal_req_sel"] = req_id
        req = s.get(Requisition, req_id) if req_id else None
        c1, c2, c3 = st.columns(3)
        delivered = c1.text_input("Entrega *", value=me.display if me else "", key="sal_deliv")
        requester = s.scalars(select(User).where(User.username == req.requested_by)).first() if req else None
        received = c2.text_input("Recibe *", value=(requester.display if requester else req.requested_by) if req else "",
                                 key=f"sal_recv_{req_id}")
        mv_date = c3.date_input("Fecha de entrega", date.today(), key="sal_date", max_value=date.today())
        notes = st.text_input("Observaciones", key="sal_notes")
        if req is not None:
            cc_id, ot = req.cost_center_id, req.work_order
            st.caption(f"Centro de costo: **{req.cost_center.label if req.cost_center else 'sin asignar'}**"
                       + (f" · OT {ot}" if ot else "") + " (de la requisición)")
        else:
            c1, c2 = st.columns([3, 1])
            with c1:
                cc_id = pick_cost_center("Centro de costo o placa *", "sal_cc")
            ot = c2.text_input("OT (opcional)", key="sal_ot")
        locs = origin_options()
        form_section("Detalle de la salida")
        lines = _req_exit_editor(req, locs) if req else _free_exit_editor(locs)
        if not lines:
            return
        if st.button("Registrar salida", type="primary", key="sal_save"):
            def done(mv):
                st.session_state.pop("sal_cart", None)
                st.session_state["sal_last"] = mv.reference
                return f"Salida {mv.reference} registrada."
            act(lambda s, u: msvc.register_exit(s, lines, received_by=received, delivered_by=delivered,
                                                requisition_id=req_id or None, cost_center_id=cc_id, work_order=ot,
                                                movement_date=_when(mv_date), notes=notes, user=u), done)


def _req_exit_editor(req: Requisition, locs: dict[str, int]) -> list[dict]:
    s = db()
    pending = rsvc.pending_by_line(s, req)
    rows = []
    for ln in req.lines:
        pend = pending.get(ln.id, Decimal(0))
        if pend <= 0:
            continue
        by_origin = {label: msvc.available_quantity(s, ln.part_id, lid) for label, lid in locs.items()
                     if label.startswith("Bodega: ")}
        stocked = [label for label, qty in by_origin.items() if qty > 0]
        avail = msvc.available_quantity(s, ln.part_id)
        # solo se propone la bodega cuando es la única con existencia: el sistema no prioriza entre bodegas
        origin = stocked[0] if len(stocked) == 1 else NO_ORIGIN
        rows.append({"rl_id": ln.id, "part_id": ln.part_id, "Código": ln.part.IPN or "", "Artículo": ln.part.name,
                     "Unidad": ln.part.units, "Solicitado": float(ln.quantity), "Pendiente": float(pend),
                     "Disponible": float(avail),
                     "Existencia por bodega": ", ".join(f"{label[8:]}: {q(qty)}" for label, qty in by_origin.items()
                                                        if qty > 0) or "Sin existencia",
                     "Entregar": float(min(pend, avail)), "Origen": origin})
    if not rows:
        st.info(f"{req.reference} no tiene cantidades pendientes.")
        return []
    st.markdown(f"**Pendiente de {req.reference}** · ajusta lo que se entrega ahora (0 = no se entrega)")
    edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch",
                            key=f"sal_req_editor_{req.id}",
                            disabled=["Código", "Artículo", "Unidad", "Solicitado", "Pendiente", "Disponible",
                                      "Existencia por bodega"],
                            column_config={"rl_id": None, "part_id": None,
                                           "Entregar": st.column_config.NumberColumn(min_value=0.0),
                                           "Origen": st.column_config.SelectboxColumn(options=[NO_ORIGIN] + list(locs),
                                                                                      required=True)})
    lines, warn = [], []
    for _, e in edited.iterrows():
        qty = float(e["Entregar"] or 0)
        if qty <= 0:
            continue
        if qty > e["Pendiente"]:
            warn.append(f"{e['Artículo']}: entrega mayor a lo pendiente")
        if qty > e["Disponible"]:
            warn.append(f"{e['Artículo']}: entrega mayor a lo disponible")
        lines.append({"part_id": int(e["part_id"]), "quantity": qty, "requisition_line_id": int(e["rl_id"]),
                      "location_id": locs.get(e["Origen"])})
    for w in warn:
        st.error(w)
    if not lines:
        st.caption("Indica la cantidad a entregar de al menos un artículo.")
    return lines


def _free_exit_editor(locs: dict[str, int]) -> list[dict]:
    s = db()
    cart: list[dict] = st.session_state.setdefault("sal_cart", [])
    st.markdown("**Artículos que salen**")
    pid = part_search("Artículo", "sal_part", where=lambda p: not p.virtual)
    if pid:
        part = s.get(Part, pid)
        part_card(part, msvc.available_quantity(s, pid))
        c1, c2, c3 = st.columns([1, 2, 1])
        qty = c1.number_input(f"Cantidad ({part.units})", min_value=0.0, value=1.0, key="sal_qty")
        origin = c2.selectbox("Bodega de origen", [NO_ORIGIN] + list(locs), key="sal_origin")
        c3.write("")
        if c3.button("➕ Agregar a la salida", key="sal_add"):
            if qty <= 0:
                st.error("La cantidad debe ser mayor que cero.")
            else:
                cart.append({"part_id": pid, "quantity": qty, "origin": origin})
                st.rerun()
    if not cart:
        st.info("Agrega uno o varios artículos.")
        return []
    parts = {p.id: p for p in s.scalars(select(Part).where(Part.id.in_([r["part_id"] for r in cart])))}
    df = pd.DataFrame([{"Código": parts[r["part_id"]].IPN or "", "Artículo": parts[r["part_id"]].name,
                        "Unidad": parts[r["part_id"]].units,
                        "Disponible": float(msvc.available_quantity(s, r["part_id"], locs.get(r["origin"]))),
                        "Cantidad": float(r["quantity"]), "Origen": r["origin"], "Quitar": False} for r in cart])
    edited = st.data_editor(df, hide_index=True, width="stretch", key=f"sal_cart_editor_{len(cart)}",
                            disabled=["Código", "Artículo", "Unidad", "Disponible"],
                            column_config={"Cantidad": st.column_config.NumberColumn(min_value=0.0),
                                           "Origen": st.column_config.SelectboxColumn(options=[NO_ORIGIN] + list(locs),
                                                                                      required=True)})
    for r, (_, e) in zip(cart, edited.iterrows()):
        r.update(quantity=float(e["Cantidad"] or 0), origin=e["Origen"])
        if r["quantity"] > e["Disponible"]:
            st.error(f"{e['Artículo']}: la cantidad supera lo disponible ({q(e['Disponible'])}).")
    if edited["Quitar"].any():
        st.session_state["sal_cart"] = [r for r, (_, e) in zip(cart, edited.iterrows()) if not e["Quitar"]]
        st.rerun()
    return [{"part_id": r["part_id"], "quantity": r["quantity"], "location_id": locs.get(r["origin"])} for r in cart]


# ---------------------------------------------------------------- consulta por identificador
def render_lookup():
    s = db()
    page_header("Consultar movimiento", "Buscar por identificador")
    st.caption("Busca cualquier entrada, salida, ajuste, traslado o carga por su identificador (ENT-…, SAL-…, "
               "AJU-…, TRA-…, CAR-…, INI-…, PRD-…) o explora los más recientes.")
    ref = st.text_input("Identificador", placeholder="Ej.: ENT-000012", key="lk_ref")
    if ref:
        mv = ledger.get_movement(s, ref)
        if mv is None:
            st.warning(f"No existe un movimiento con identificador «{ref.strip().upper()}».")
        else:
            show_movement(mv, "lk")
        return
    types = MovementType.choices()
    sel = st.multiselect("Tipos", list(types), format_func=types.get, key="lk_types")
    _recent(sel or list(types), "lk_hist")


# ---------------------------------------------------------------- carga masiva
def render_bulk():
    page_header("Carga masiva", "Importar desde Excel o CSV")
    st.caption("Carga desde Excel o CSV artículos, categorías, ubicaciones, proveedores y existencias. Antes de "
               "aplicar verás una vista previa con los registros nuevos, las actualizaciones y los errores.")
    if not guard("stock", "Tu rol no permite cargas masivas."):
        return
    t1, t2 = st.tabs(["Catálogo y datos maestros", "Solo existencias"])
    with t1:
        _render_masterdata()
    with t2:
        _render_stock_bulk()


def _render_masterdata():
    opts = {"libro": "Libro completo (un Excel con varias hojas)",
            **{e: md.ENTITIES[e]["label"] for e in md.ORDER if allowed(md.entity_perm(e))}}
    what = st.selectbox("¿Qué vas a cargar?", list(opts), format_func=opts.get, key="md_what")
    st.caption("Cada fila se identifica por su clave (ruta, nombre, código o proveedor + SKU): si ya existe se "
               "actualiza, si no se crea. Las celdas vacías no cambian lo existente. El libro se procesa en orden: "
               "ubicaciones → categorías → empresas → artículos → partes de proveedor → existencias.")
    if not allowed("purchase"):
        st.caption("Las empresas (proveedores) y sus referencias las carga el perfil de Compras: el libro no debe traer "
                   "esas hojas.")
    masterdata_importer(None if what == "libro" else what, "md")


PASTE_HELP = ("Una por línea. Use « / » para los niveles, p. ej. «Materias primas / Tornillería»: los niveles que "
              "falten se crean. Opcional: una descripción después de un punto y coma (Tornillería; tornillos y tuercas).")


def _paste_frame(text: str) -> pd.DataFrame:
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        ruta, _, desc = line.partition(";")
        rows.append({"ruta": ruta.strip(), "descripcion": desc.strip() or None})
    return pd.DataFrame(rows, columns=["ruta", "descripcion"])


def masterdata_importer(entity: str | None, prefix: str) -> None:
    """Importación masiva con vista previa y confirmación (reutilizada en Carga masiva y en cada catálogo).

    entity=None acepta el libro completo. Categorías y ubicaciones admiten además pegar una lista."""
    s = db()
    k = lambda name: f"{prefix}_{name}"  # noqa: E731
    c1, c2 = st.columns([3, 1])
    c2.download_button("⬇️ Plantilla", md.template_bytes([entity] if entity else None),
                       f"plantilla_{entity or 'libro'}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key=k("tpl"))
    source = "archivo"
    if entity in ("categorias", "ubicaciones"):
        source = c1.radio("Origen", ["archivo", "lista"], horizontal=True, key=k("src"),
                          format_func={"archivo": "Archivo Excel o CSV", "lista": "Pegar una lista"}.get)
    if entity:
        with st.expander("Columnas del archivo"):
            show_df(pd.DataFrame([{"Columna": c, "Obligatoria": "sí" if c in md.REQUIRED[entity] else "",
                                   "Descripción": d} for c, d in md.ENTITIES[entity]["columns"].items()]))
    mode, default_loc = "conteo", None
    if entity in (None, "existencias"):
        c1, c2 = st.columns(2)
        mode = c1.radio("Existencias: modo", list(bulk.MODES), format_func=bulk.MODES.get, key=k("mode"))
        with c2:
            default_loc = pick_location("Existencias: ubicación por defecto", k("loc"), allow_none=True)

    sheets = None
    if source == "lista":
        text = st.text_area("Lista", key=k("paste"), height=180, help=PASTE_HELP,
                            placeholder="Materias primas\nMaterias primas / Tornillería; tornillos y tuercas\n"
                                        "Materias primas / Pinturas")
        st.caption(PASTE_HELP)
        if text.strip():
            sheets = {entity: _paste_frame(text)}
    else:
        up = st.file_uploader("Archivo", type=["xlsx", "csv"] if entity else ["xlsx"], key=k("file"))
        if up is not None:
            try:
                sheets = md.read_upload(up.name, up.getvalue(), entity)
            except Exception as e:
                st.error(str(e))
                return

    result = st.session_state.get(k("result"))
    if result and sheets is None:
        st.success(f"Última carga aplicada: {result['when']}")
        _md_results(pd.DataFrame(result["rows"]), k("res"))
        if st.button("Cerrar resumen", key=k("close")):
            st.session_state.pop(k("result"), None)
            st.rerun()
    if sheets is None:
        return
    for label, cols in md.unknown_columns(sheets).items():
        st.warning(f"{label}: estas columnas no se reconocen y se ignorarán: {', '.join(cols)}. "
                   "Revise los nombres en «Columnas del archivo» o descargue la plantilla.")
    try:
        rows = md.run(s, sheets, commit=False, stock_mode=mode, default_location_id=default_loc,
                      user=current_user())
    except Exception as e:
        st.error(str(e))
        return
    st.markdown("**Vista previa** (todavía no se ha guardado nada)")
    df = pd.DataFrame(rows)
    _md_results(df, k("prev"))
    valid = int(df["Resultado"].isin([bulk.NEW, bulk.UPDATE]).sum())
    if not valid:
        st.warning("No hay filas con cambios para aplicar.")
        return
    if st.button(f"Confirmar carga ({valid} filas con cambios)", type="primary", key=k("apply")):
        def done(res):
            st.session_state[k("result")] = {"when": datetime.now().strftime("%Y-%m-%d %H:%M"), "rows": res}
            st.session_state.pop(k("file"), None)
            st.session_state.pop(k("paste"), None)
            out = pd.DataFrame(res)
            return (f"Carga aplicada: {int((out['Resultado'] == bulk.NEW).sum())} nuevos, "
                    f"{int((out['Resultado'] == bulk.UPDATE).sum())} actualizados, "
                    f"{int((out['Resultado'] == bulk.ERROR).sum())} con error.")
        act(lambda s, u: md.run(s, sheets, commit=True, stock_mode=mode, default_location_id=default_loc, user=u),
            done)


def _md_results(df: pd.DataFrame, key: str) -> None:
    show_df(md.summarize(df.to_dict("records")))
    errs = df[df["Resultado"] == bulk.ERROR]
    only = st.checkbox("Ver solo filas con error", value=not errs.empty, key=f"{key}_only")
    show_df(errs if only else df)
    if not errs.empty:
        st.download_button("⬇️ Descargar errores (Excel)", rep.to_excel({"Errores": errs}), "errores_carga.xlsx",
                           key=f"{key}_err")


def _render_stock_bulk():
    s = db()
    st.caption("Carga rápida de existencias de artículos que ya existen. Lo cargado queda como un documento CAR-… "
               "en el kardex.")
    c1, c2 = st.columns([2, 1])
    mode = c1.radio("Modo", list(bulk.MODES), format_func=bulk.MODES.get, key="bulk_mode",
                    help="Conteo: la cantidad del archivo es la existencia real y se ajusta la diferencia. "
                         "Entrada: la cantidad del archivo se suma a lo existente.")
    c2.download_button("⬇️ Plantilla Excel", bulk.template_bytes(), "plantilla_existencias.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    default_loc = pick_location("Ubicación por defecto (filas sin ubicación)", "bulk_loc", allow_none=True)
    st.caption("Columnas: **codigo** y **cantidad** (obligatorias); **ubicacion**, **costo_unitario** (antes de IVA) "
               "y **lote** (opcionales). Los códigos deben existir en el catálogo; los artículos serializados se "
               "registran por Entradas.")
    up = st.file_uploader("Archivo", type=["xlsx", "csv"], key="bulk_file")
    result = st.session_state.get("bulk_result")
    if result and up is None:
        _bulk_result(result)
    if up is None:
        return
    try:
        df = bulk.read_file(up.name, up.getvalue())
        rows = bulk.analyze(s, df, mode, default_loc)
    except Exception as e:  # estructura inválida
        st.error(str(e))
        return
    summary = bulk.summarize(rows)
    c = st.columns(4)
    c[0].metric("Nuevos", summary[bulk.NEW])
    c[1].metric("Actualizaciones", summary[bulk.UPDATE])
    c[2].metric("Sin cambio", summary[bulk.SAME])
    c[3].metric("Con error", summary[bulk.ERROR])
    view = pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_")} for r in rows])
    only_err = st.checkbox("Ver solo filas con error", key="bulk_only_err", value=summary[bulk.ERROR] > 0)
    view = _numeric(view)
    shown = view[view["Resultado"] == bulk.ERROR] if only_err else view
    st.dataframe(shown.style.apply(lambda r: ["background-color: #fde8e8" if r["Resultado"] == bulk.ERROR else
                                              ("background-color: #e7f5ff" if r["Resultado"] == bulk.NEW else "")
                                              for _ in r], axis=1), hide_index=True, width="stretch")
    if summary[bulk.ERROR]:
        st.download_button("⬇️ Descargar errores (Excel)", rep.to_excel({"Errores": view[view["Resultado"] ==
                                                                                       bulk.ERROR]}),
                           "errores_carga.xlsx", key="bulk_err_dl")
    valid = summary[bulk.NEW] + summary[bulk.UPDATE]
    if not valid:
        st.warning("No hay filas válidas con cambios para cargar.")
        return
    note = st.text_input("Observación de la carga", key="bulk_note")
    if st.button(f"Confirmar carga de {valid} filas", type="primary", key="bulk_apply"):
        def done(res):
            mv, out = res
            st.session_state["bulk_result"] = {"ref": mv.reference, "rows": [
                {k: (float(v) if isinstance(v, Decimal) else v) for k, v in r.items() if not k.startswith("_")}
                for r in out]}
            st.session_state.pop("bulk_file", None)
            return f"Carga {mv.reference} aplicada."
        act(lambda s, u: bulk.apply(s, df, mode, default_loc, note, user=u), done)


def _numeric(df: pd.DataFrame) -> pd.DataFrame:
    """Columnas numéricas de la vista previa como números (las celdas vacías quedan en blanco, no «None»)."""
    for col in ("Cantidad archivo", "Existencia actual", "Movimiento", "Costo unitario"):
        df[col] = pd.to_numeric(df[col].map(lambda v: None if v is None else float(v)), errors="coerce")
    return df


def _bulk_result(result: dict) -> None:
    st.success(f"Última carga: **{result['ref']}**")
    df = _numeric(pd.DataFrame(result["rows"]))
    ok = df[df["Detalle"].str.contains("Aplicado", na=False)]
    err = df[df["Resultado"] == bulk.ERROR]
    c = st.columns(3)
    c[0].metric("Cargados correctamente", len(ok))
    c[1].metric("Con error (no cargados)", len(err))
    c[2].metric("Sin cambio", int((df["Resultado"] == bulk.SAME).sum()))
    show_df(df)
    export_buttons(df, f"Resumen carga {result['ref']}", "", "bulk_res")
    if st.button("Cerrar resumen", key="bulk_close"):
        st.session_state.pop("bulk_result", None)
        st.rerun()

