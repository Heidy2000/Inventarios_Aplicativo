"""Ubicaciones, existencias, operaciones y trazabilidad."""

from decimal import Decimal

import streamlit as st
from sqlalchemy import func, select

from ..models import CostCenter, Part, StockItem, StockLocation
from ..services import costcenters as ccsvc
from ..services import stock as stsvc
from ..services.warehouses import warehouse_map
from ..status import StockHistoryCode, StockStatus
from .common import act, allowed, db, money, pick_company, pick_location, pick_own_company, pick_part, q, table
from .movements import masterdata_importer
from .theme import page_header

STATUS_OPTS = StockStatus.choices()


def _loc_options(none_label="— Raíz —"):
    locs = sorted(db().scalars(select(StockLocation)).all(), key=lambda x: x.pathstring)
    return {None: none_label, **{loc.id: loc.pathstring for loc in locs}}


def _item_rows(items):
    return [{"id": i.id, "Ítem": f"#{i.id}", "IPN": i.part.IPN or "", "Parte": i.part.name,
             "Ubicación": i.location.pathstring if i.location else "", "Cantidad": q(i.quantity), "Unidad": i.part.units,
             "Serie": i.serial or "", "Lote": i.batch, "Estado": StockStatus.label_of(i.status),
             "Vence": i.expiry_date or "", "OC": i.purchase_order.reference if i.purchase_order else ""} for i in items]


# ---------------------------------------------------------------- ubicaciones
def render_locations():
    s = db()
    page_header("Bodegas y ubicaciones", "Agregar / modificar")
    st.caption("Bodegas, zonas y estantes en jerarquía. Una **bodega** es la unidad de control de existencias y sus "
               "estantes le pertenecen. Una bodega de **consignación** guarda mercancía de un proveedor: entra y sale "
               "a costo cero y no suma al valor del inventario. Cada bodega es de una **empresa** (AL o ALSM): el "
               "costo se lleva por empresa y no hay traslados entre empresas. Una ubicación estructural solo agrupa.")
    counts = dict(s.execute(select(StockItem.location_id, func.count(StockItem.id))
                            .where(StockItem.quantity > 0).group_by(StockItem.location_id)).all())
    locs = sorted(s.scalars(select(StockLocation)).all(), key=lambda x: x.pathstring)
    whs = warehouse_map(s)
    lid = table([{"id": loc.id, "Ruta": loc.pathstring, "Descripción": loc.description,
                  "Empresa": (whs[loc.id].owner_company.code if whs.get(loc.id) is not None
                              and whs[loc.id].owner_company is not None else ""),
                  "Bodega": (whs[loc.id].name if whs.get(loc.id) else ""),
                  "Es bodega": "Sí" if loc.is_warehouse else "",
                  "Consignación de": loc.consignment_supplier.name if loc.consignment_supplier else "",
                  "Ítems directos": counts.get(loc.id, 0), "Estructural": "Sí" if loc.structural else "",
                  "Externa": "Sí" if loc.external else ""} for loc in locs], key="loc_table")
    if lid:
        loc = s.get(StockLocation, lid)
        st.subheader(loc.pathstring)
        t1, t2 = st.tabs(["Existencias (incluye sububicaciones)", "Editar"])
        with t1:
            items = stsvc.query_stock(s, location_id=lid)
            table(_item_rows(items), key=f"loc_items_{lid}", select=False)
        with t2:
            if allowed("stock"):
                opts = _loc_options()
                pids = [i for i in opts if i != lid]
                with st.form(f"loc_edit_{lid}"):
                    name = st.text_input("Nombre", loc.name)
                    desc = st.text_input("Descripción", loc.description)
                    parent = st.selectbox("Padre", pids, format_func=lambda i: opts[i],
                                          index=pids.index(loc.parent_id) if loc.parent_id in pids else 0)
                    c1, c2, c3 = st.columns(3)
                    structural = c1.checkbox("Estructural", loc.structural)
                    external = c2.checkbox("Externa", loc.external)
                    is_wh = c3.checkbox("Es bodega", loc.is_warehouse)
                    owner = pick_own_company("Empresa (solo bodegas)", f"loc_owner_{lid}",
                                             default=loc.owner_company_id)
                    consig = pick_company("Bodega de consignación de (vacío = propia)", f"loc_consig_{lid}",
                                          default=loc.consignment_supplier_id, allow_none=True)
                    if st.form_submit_button("Guardar", type="primary"):
                        act(lambda s, u: stsvc.update_location(s, s.get(StockLocation, lid), user=u, name=name,
                                                               description=desc, parent_id=parent,
                                                               structural=structural, external=external,
                                                               is_warehouse=is_wh, consignment_supplier_id=consig,
                                                               owner_company_id=owner if is_wh else None),
                            "Ubicación actualizada.")
    if allowed("stock"):
        with st.expander("➕ Nueva ubicación", expanded=not locs):
            opts = _loc_options()
            with st.form("loc_new", clear_on_submit=True):
                name = st.text_input("Nombre *")
                desc = st.text_input("Descripción")
                parent = st.selectbox("Padre", list(opts), format_func=lambda i: opts[i])
                c1, c2, c3 = st.columns(3)
                structural = c1.checkbox("Estructural")
                external = c2.checkbox("Externa")
                is_wh = c3.checkbox("Es bodega")
                owner = pick_own_company("Empresa (solo bodegas)", "loc_new_owner")
                consig = pick_company("Bodega de consignación de (vacío = propia)", "loc_new_consig", allow_none=True)
                if st.form_submit_button("Crear", type="primary"):
                    act(lambda s, u: stsvc.create_location(s, name, parent, desc, structural, external, user=u,
                                                           is_warehouse=is_wh, consignment_supplier_id=consig,
                                                           owner_company_id=owner if is_wh else None),
                        f"Ubicación «{name}» creada.")
        with st.expander("📥 Importar varias ubicaciones (Excel, CSV o lista)"):
            masterdata_importer("ubicaciones", "imp_loc")


# ---------------------------------------------------------------- existencias
def render_stock():
    s = db()
    page_header("Existencias", "Consultar y operar")
    st.caption("Cada fila es un ítem de stock: una cantidad de una parte en una ubicación, con su lote o serial.")

    if allowed("stock"):
        with st.expander("➕ Registrar existencia (entrada manual / inventario inicial)"):
            pid = pick_part("Parte", "new_stock_part", where=lambda p: not p.virtual)
            part = s.get(Part, pid) if pid else None
            if part:
                with st.form("new_stock", clear_on_submit=True):
                    c1, c2, c3 = st.columns(3)
                    qty = c1.number_input(f"Cantidad ({part.units})", min_value=0.0, value=1.0, step=1.0)
                    with c2:
                        loc = pick_location("Ubicación", "new_stock_loc", part.default_location_id)
                    status = c3.selectbox("Estado", list(STATUS_OPTS), format_func=STATUS_OPTS.get)
                    c1, c2, c3 = st.columns(3)
                    batch = c1.text_input("Lote")
                    expiry = c2.date_input("Vencimiento", value=None)
                    price = c3.number_input("Costo unitario", min_value=0.0, value=None)
                    serials = ""
                    if part.trackable:
                        serials = st.text_input("Seriales (opcional)",
                                                help=f"Ej.: 1-5, 8, A10. Siguiente libre: {stsvc.next_serial(s, part)}")
                    notes = st.text_input("Notas")
                    if st.form_submit_button("Registrar", type="primary"):
                        act(lambda s, u: stsvc.create_stock(s, s.get(Part, pid), Decimal(str(qty)), loc, batch=batch,
                                                            serials=serials, status=status, expiry_date=expiry,
                                                            purchase_price=price, tracking_notes=notes, user=u),
                            lambda items: f"{len(items)} ítem(s) registrados.")

    c1, c2, c3, c4 = st.columns([3, 3, 1, 1])
    text = c1.text_input("Buscar", placeholder="Parte, IPN, lote o serial")
    lopts = _loc_options("Todas las ubicaciones")
    loc = c2.selectbox("Ubicación", list(lopts), format_func=lopts.get)
    only_avail = c3.checkbox("Solo disponibles", help="Excluye cuarentena, dañados destruidos, perdidos, etc.")
    show_zero = c4.checkbox("Ver agotados", help="Incluye ítems en cero, despachados o consumidos (trazabilidad).")
    items = stsvc.query_stock(s, location_id=loc, text=text, in_stock_only=not show_zero, available_only=only_avail)
    st.caption(f"{len(items)} ítems. Selecciona uno para operar sobre él.")
    iid = table(_item_rows(items), key="stock_table")
    if iid:
        st.download_button("Descargar tabla (CSV)", _csv(_item_rows(items)), "existencias.csv", "text/csv")
        _stock_detail(s.get(StockItem, iid))
    elif items:
        st.download_button("Descargar tabla (CSV)", _csv(_item_rows(items)), "existencias.csv", "text/csv")


def _csv(rows):
    import pandas as pd

    return pd.DataFrame(rows).drop(columns=["id"]).to_csv(index=False).encode("utf-8-sig")


def _stock_detail(item: StockItem):
    st.divider()
    st.subheader(f"Ítem #{item.id} · {item.part.full_name}")
    c = st.columns(4)
    c[0].metric("Cantidad", f"{q(item.quantity)} {item.part.units}")
    c[1].metric("Ubicación", item.location.pathstring if item.location else "—")
    c[2].metric("Estado", StockStatus.label_of(item.status))
    c[3].metric("Serie / lote", item.serial or item.batch or "—")
    extra = []
    if item.purchase_order:
        extra.append(f"Origen: orden de compra **{item.purchase_order.reference}**")
        reqs = sorted({ln.requisition_line.requisition.reference for ln in item.purchase_order.lines
                       if ln.requisition_line and ln.supplier_part_id == item.supplier_part_id})
        if reqs:
            extra.append("Requisición de origen: " + ", ".join(f"**{r}**" for r in reqs))
    if item.parent_id:
        extra.append(f"Separado del ítem **#{item.parent_id}**")
    if item.purchase_price is not None:
        extra.append(f"Costo unitario: {money(item.purchase_price)}")
    if extra:
        st.markdown(" · ".join(extra))

    names = ["Historial"]
    if allowed("stock") and item.in_stock:
        names = ["Mover", "Entrada", "Salida", "Conteo", "Dividir", "Estado"] + \
                (["Serializar"] if item.part.trackable and not item.serial else []) + names
    tabs = dict(zip(names, st.tabs(names)))
    iid = item.id

    def op_form(name, body):
        with tabs[name], st.form(f"op_{name}_{iid}", clear_on_submit=True):
            body()

    if "Mover" in tabs:
        def mover():
            loc = pick_location("Destino", f"mv_loc_{iid}")
            qty = None
            if not item.serial:
                qty = st.number_input("Cantidad a mover (vacío = todo)", min_value=0.0, value=None)
            notes = st.text_input("Notas", key=f"mv_n_{iid}")
            if st.form_submit_button("Mover", type="primary"):
                act(lambda s, u: stsvc.move_stock(s, s.get(StockItem, iid), loc, qty, notes, user=u), "Ítem movido.")
        op_form("Mover", mover)

        def entrada():
            if item.serial:
                st.info("Un ítem serializado siempre tiene cantidad 1.")
                st.form_submit_button("—", disabled=True)
                return
            qty = st.number_input("Cantidad a agregar", min_value=0.0, value=1.0)
            notes = st.text_input("Motivo", key=f"add_n_{iid}")
            if st.form_submit_button("Agregar", type="primary"):
                act(lambda s, u: stsvc.add_stock(s, s.get(StockItem, iid), qty, notes, user=u), "Entrada registrada.")
        op_form("Entrada", entrada)

        def salida():
            qty = st.number_input("Cantidad a retirar", min_value=0.0, value=float(item.quantity) if item.serial else 1.0)
            notes = st.text_input("Motivo (consumo, merma, ajuste...)", key=f"rm_n_{iid}")
            if st.form_submit_button("Retirar", type="primary"):
                act(lambda s, u: stsvc.remove_stock(s, s.get(StockItem, iid), qty, notes, user=u), "Salida registrada.")
        op_form("Salida", salida)

        def conteo():
            qty = st.number_input("Cantidad contada", min_value=0.0, value=float(item.quantity))
            notes = st.text_input("Notas", key=f"ct_n_{iid}")
            if st.form_submit_button("Registrar conteo", type="primary"):
                act(lambda s, u: stsvc.count_stock(s, s.get(StockItem, iid), qty, notes, user=u), "Conteo registrado.")
        op_form("Conteo", conteo)

        def dividir():
            qty = st.number_input("Cantidad a separar en un ítem nuevo", min_value=0.0, value=1.0)
            notes = st.text_input("Notas", key=f"sp_n_{iid}")
            if st.form_submit_button("Dividir", type="primary"):
                act(lambda s, u: stsvc.split_stock(s, s.get(StockItem, iid), qty, notes, user=u),
                    lambda child: f"Creado el ítem #{child.id}.")
        op_form("Dividir", dividir)

        def estado():
            ids = list(STATUS_OPTS)
            status = st.selectbox("Nuevo estado", ids, format_func=STATUS_OPTS.get, index=ids.index(item.status))
            notes = st.text_input("Motivo", key=f"st_n_{iid}")
            if st.form_submit_button("Cambiar estado", type="primary"):
                act(lambda s, u: stsvc.change_status(s, s.get(StockItem, iid), status, notes, user=u),
                    "Estado actualizado.")
        op_form("Estado", estado)

    if "Serializar" in tabs:
        def serializar():
            st.caption(f"Siguiente serial libre: {stsvc.next_serial(db(), item.part)}")
            serials = st.text_input("Seriales", placeholder="1-5, 8")
            notes = st.text_input("Notas", key=f"sr_n_{iid}")
            if st.form_submit_button("Serializar", type="primary"):
                act(lambda s, u: stsvc.serialize_stock(s, s.get(StockItem, iid), serials, notes, user=u),
                    lambda items: f"{len(items)} ítems serializados.")
        op_form("Serializar", serializar)

    with tabs["Historial"]:
        _history_table(item)


DELTA_LABELS = {"quantity": "cantidad", "location": "ubicación", "origin": "desde", "batch": "lote",
                "serial": "serial", "added": "agregado", "removed": "retirado", "previous": "anterior",
                "status": "estado", "stockitem": "ítem relacionado", "purchaseorder": "OC (id)",
                "salesorder": "OV (id)", "customer": "cliente (id)", "buildorder": "OP (id)"}


def _fmt_delta(key, value):
    if key in ("quantity", "added", "removed") or (key == "previous" and str(value).replace(".", "").isdigit()):
        try:
            return q(value)
        except Exception:
            return value
    if key == "status":
        return StockStatus.label_of(value)
    if key == "stockitem":
        return f"#{value}"
    return value


def _history_table(item: StockItem):
    s = db()
    rows = []
    for t in reversed(item.tracking):
        d = dict(t.deltas or {})
        for k in ("location", "origin"):
            if d.get(k):
                loc = s.get(StockLocation, d[k])
                d[k] = loc.pathstring if loc else d[k]
        rows.append({"id": t.id, "Fecha": t.date.strftime("%Y-%m-%d %H:%M"),
                     "Movimiento": StockHistoryCode.label_of(t.code), "Usuario": t.user, "Notas": t.notes,
                     "Detalle": ", ".join(f"{DELTA_LABELS.get(k, k)}: {_fmt_delta(k, v)}" for k, v in d.items())})
    table(rows, key=f"hist_{item.id}", select=False)


# ---------------------------------------------------------------- trazabilidad
def render_trace():
    s = db()
    page_header("Trazabilidad", "Seriales y lotes")
    st.caption("Busca por número de serie o lote exactos. Muestra de dónde vino cada ítem, en qué se dividió y "
               "a dónde fue, incluidos los ítems ya agotados.")
    text = st.text_input("Serial o lote", placeholder="Ej.: 1005, L2026-10")
    if not text:
        return
    found = stsvc.trace(s, text)
    if not found:
        st.warning("No se encontraron ítems con ese serial o lote.")
        return
    iid = table(_item_rows(found) if found else [], key="trace_table")
    item = s.get(StockItem, iid) if iid else (found[0] if len(found) == 1 else None)
    if item is None:
        st.caption("Selecciona un ítem para ver su recorrido.")
        return
    st.subheader(f"Recorrido del ítem #{item.id} · {item.part.full_name}")
    ancestors, descendants = stsvc.lineage(item)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Ítems de origen (padres)**")
        table(_item_rows(ancestors), key=f"anc_{item.id}", select=False)
    with c2:
        st.markdown("**Ítems derivados (hijos)**")
        table(_item_rows(descendants), key=f"desc_{item.id}", select=False)
    st.markdown("**Historial completo**")
    _history_table(item)


# ---------------------------------------------------------------- centros de costo
def render_cost_centers():
    s = db()
    page_header("Centros de costo", "Agregar / modificar")
    st.caption("Áreas, vehículos (placas) y otros destinos a los que se carga un consumo. Toda requisición y toda "
               "salida llevan uno, elegido de esta lista.")
    ccs = s.scalars(select(CostCenter).order_by(CostCenter.code)).all()
    inactive = st.checkbox("Ver inactivos", key="cc_inactive")
    cid = table([{"id": c.id, "Código": c.code, "Nombre": c.name, "Tipo": ccsvc.KINDS.get(c.kind, c.kind),
                  "Área": c.area.label if c.area else "", "Centro contable": c.accounting_center,
                  "Activo": "Sí" if c.active else "No"}
                 for c in ccs if c.active or inactive], key="cc_table")
    areas = {None: "—", **{c.id: c.label for c in ccs if c.kind == "area"}}

    def form(key: str, cc: CostCenter | None = None):
        with st.form(key, clear_on_submit=cc is None):
            c1, c2, c3 = st.columns([1, 2, 1])
            code = c1.text_input("Código o placa *", value=cc.code if cc else "")
            name = c2.text_input("Nombre *", value=cc.name if cc else "")
            kinds = list(ccsvc.KINDS)
            kind = c3.selectbox("Tipo", kinds, format_func=ccsvc.KINDS.get,
                                index=kinds.index(cc.kind) if cc and cc.kind in kinds else 0)
            ids = [i for i in areas if cc is None or i != cc.id]
            area = st.selectbox("Pertenece al área (para vehículos)", ids, format_func=areas.get,
                                index=ids.index(cc.area_id) if cc and cc.area_id in ids else 0)
            c1, c2 = st.columns([1, 3])
            acc = c1.text_input("Centro contable", value=cc.accounting_code if cc else "",
                                help="Centro de costo contable (DB…). Vacío = el del área a la que pertenece.")
            active = c2.checkbox("Activo", value=cc.active if cc else True)
            if st.form_submit_button("Guardar" if cc else "Crear", type="primary"):
                return dict(code=code, name=name, kind=kind, area_id=area, active=active, accounting_code=acc)
        return None

    if cid and allowed("stock"):
        cc = s.get(CostCenter, cid)
        st.subheader(cc.label)
        data = form(f"cc_edit_{cid}", cc)
        if data:
            act(lambda s, u: ccsvc.update_cost_center(s, s.get(CostCenter, cid), user=u, **data),
                "Centro de costo actualizado.")
    if allowed("stock"):
        with st.expander("➕ Nuevo centro de costo", expanded=not ccs):
            data = form("cc_new")
            if data:
                act(lambda s, u: ccsvc.create_cost_center(s, user=u, **data), f"Centro de costo {data['code']} creado.")
        with st.expander("📥 Importar centros de costo y placas (Excel, CSV o lista)"):
            masterdata_importer("centros_costo", "imp_cc")
