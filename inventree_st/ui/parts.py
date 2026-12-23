"""Partes (artículos) y categorías."""

from decimal import Decimal

import streamlit as st
from sqlalchemy import func, select

from ..models import Part, PartCategory, StockLocation
from ..services import parts as psvc
from ..services import stock as stsvc
from ..status import UNITS, StockHistoryCode, StockStatus
from .common import act, allowed, db, money, pick_location, q, table
from .movements import masterdata_importer
from .theme import page_header


def _category_options(include_structural: bool = True, none_label: str = "— Sin categoría —"):
    cats = sorted(db().scalars(select(PartCategory)).all(), key=lambda c: c.pathstring)
    opts = {None: none_label}
    for c in cats:
        if include_structural or not c.structural:
            opts[c.id] = c.pathstring + (" (estructural)" if c.structural else "")
    return opts


def _part_form(prefix: str, part: Part | None = None) -> dict | None:
    p = part
    cats = _category_options(include_structural=False)
    with st.form(f"{prefix}_form", clear_on_submit=part is None):
        c1, c2, c3 = st.columns([3, 2, 1])
        name = c1.text_input("Nombre *", value=p.name if p else "")
        ipn = c2.text_input("Referencia interna (IPN)", value=(p.IPN or "") if p else "",
                            help="Código único de la empresa para esta parte.")
        rev = c3.text_input("Revisión", value=p.revision if p else "")
        desc = st.text_input("Descripción", value=p.description if p else "")
        c1, c2, c3 = st.columns(3)
        cat_ids = list(cats)
        cat = c1.selectbox("Categoría", cat_ids, format_func=lambda i: cats[i],
                           index=cat_ids.index(p.category_id) if p and p.category_id in cat_ids else 0)
        units = c2.selectbox("Unidad", UNITS, index=UNITS.index(p.units) if p and p.units in UNITS else 0)
        min_stock = c3.number_input("Existencia mínima", min_value=0.0,
                                    value=float(p.minimum_stock) if p else 0.0, step=1.0)
        keywords = st.text_input("Palabras clave", value=p.keywords if p else "")
        c1, c2, c3, c4 = st.columns([1, 1, 2, 2])
        tax_rate = c1.number_input("IVA %", min_value=0.0, max_value=100.0, step=1.0, value=(
            float(p.tax_rate) if p and p.tax_rate is not None else None),
            help="IVA habitual del artículo: se sugiere al registrar la entrada (manda la factura).")
        tax_exempt = c2.checkbox("Exento de IVA", value=p.tax_exempt if p else False, key=f"{prefix}_exempt")
        line = c3.text_input("Línea / marca", value=p.product_line if p else "", placeholder="SCANIA, MULTIMARCA…")
        bin_code = c4.text_input("Ubicación física", value=p.bin_code if p else "", placeholder="Estante, p. ej. G033")
        st.markdown("**Atributos**")
        f = st.columns(4)
        flags = {}
        for col, (k, label, default) in zip(f, [
            ("purchaseable", "Comprable", True), ("component", "Componente", True),
            ("trackable", "Rastreable (serial)", False), ("virtual", "Servicio (sin existencias)", False),
        ]):
            flags[k] = col.checkbox(label, value=getattr(p, k) if p else default, key=f"{prefix}_{k}")
        active = st.checkbox("Activa", value=p.active if p else True)
        notes = st.text_area("Notas", value=p.notes if p else "", height=80)
        if st.form_submit_button("Guardar" if p else "Crear parte", type="primary"):
            return dict(name=name, IPN=ipn, revision=rev, description=desc, category_id=cat, units=units,
                        minimum_stock=Decimal(str(min_stock)), keywords=keywords, active=active, notes=notes,
                        tax_rate=Decimal(str(tax_rate)) if tax_rate is not None else None, tax_exempt=tax_exempt,
                        product_line=line, bin_code=bin_code, **flags)
    return None


def render_parts():
    s = db()
    page_header("Partes", "Administrar")
    st.caption("Catálogo de productos, materias primas e insumos (equivale a «Parts» en InvenTree).")

    if allowed("stock"):
        with st.expander("➕ Nueva parte"):
            data = _part_form("new_part")
            if data:
                act(lambda s, u: psvc.create_part(s, user=u, **data), f"Parte «{data['name']}» creada.")
        with st.expander("📥 Importar varios artículos (Excel o CSV)"):
            masterdata_importer("articulos", "imp_part")

    c1, c2, c3 = st.columns([3, 3, 1])
    text = c1.text_input("Buscar", placeholder="Nombre, IPN, descripción o palabra clave")
    cats = _category_options(none_label="Todas las categorías")
    cat = c2.selectbox("Categoría", list(cats), format_func=lambda i: cats[i])
    inactive = c3.checkbox("Ver inactivas")
    parts = psvc.search_parts(s, text, cat, active_only=not inactive)
    totals, on_order = psvc.stock_totals(s), psvc.on_order_totals(s)
    rows = [{"id": p.id, "IPN": p.IPN or "", "Nombre": p.name, "Rev.": p.revision,
             "Categoría": p.category.pathstring if p.category else "", "Línea": p.product_line, "Unidad": p.units,
             "Disponible": q(totals.get(p.id, 0)), "En pedido": q(on_order.get(p.id, 0)),
             "Mínimo": q(p.minimum_stock),
             "Alerta": "⚠️ bajo mínimo" if p.minimum_stock and totals.get(p.id, 0) < p.minimum_stock else "",
             "Activa": "Sí" if p.active else "No"} for p in parts]
    st.caption(f"{len(rows)} partes. Selecciona una fila para ver el detalle.")
    pid = table(rows, key="parts_table")
    if pid:
        _part_detail(s.get(Part, pid))


def _part_detail(part: Part):
    s = db()
    st.divider()
    st.subheader(part.full_name)
    st.caption(part.description)
    info = [("IVA", f"{q(part.tax_rate)} %" if part.tax_rate is not None else ""),
            ("Exento de IVA", "Sí" if part.tax_exempt else ""), ("Línea", part.product_line),
            ("Ubicación física", part.bin_code), ("Id ERP anterior", part.legacy_id),
            ("Consecutivo de clase", part.legacy_class_seq),
            ("Creado en el ERP", part.legacy_created.strftime("%d/%m/%Y") if part.legacy_created else "")]
    if any(v for _, v in info):
        st.caption(" · ".join(f"**{k}:** {v}" for k, v in info if v))
    tabs = st.tabs(["Existencias", "Proveedores", "Historial", "Editar"])

    with tabs[0]:
        items = stsvc.query_stock(s, part_id=part.id)
        table([{"id": i.id, "Ubicación": i.location.pathstring if i.location else "", "Cantidad": q(i.quantity),
                "Serie": i.serial or "", "Lote": i.batch, "Estado": StockStatus.label_of(i.status),
                "Vence": i.expiry_date or ""} for i in items], key=f"pstock_{part.id}", select=False)
        st.caption("Para operar sobre una existencia (mover, contar, retirar) usa el módulo «Existencias».")

    with tabs[1]:
        table([{"id": sp.id, "Proveedor": sp.supplier.name, "SKU": sp.SKU, "Empaque": sp.packaging, "Und. por empaque": q(sp.pack_quantity),
                "Costo por empaque": money(sp.base_cost, sp.supplier.currency),
                "Principal": "Sí" if sp.primary else ""} for sp in part.supplier_parts],
              key=f"psup_{part.id}", select=False)
        st.caption("Las partes de proveedor se registran en «Empresas».")

    with tabs[2]:
        rows = [{"id": t.id, "Fecha": t.date.strftime("%Y-%m-%d %H:%M"), "Ítem": f"#{t.item_id}",
                 "Movimiento": StockHistoryCode.label_of(t.code), "Usuario": t.user, "Notas": t.notes,
                 "Detalle": ", ".join(f"{k}={v}" for k, v in (t.deltas or {}).items())}
                for t in stsvc.recent_tracking(s, 200, part.id)]
        table(rows, key=f"phist_{part.id}", select=False)

    with tabs[3]:
        if allowed("stock"):
            data = _part_form(f"edit_part_{part.id}", part)
            if data:
                act(lambda s, u: psvc.update_part(s, s.get(Part, part.id), user=u, **data), "Parte actualizada.")
        else:
            st.info("Tu rol es de solo lectura.")


def render_categories():
    s = db()
    page_header("Categorías", "Agregar / modificar")
    st.caption("Clasificación jerárquica de partes. Una categoría estructural solo agrupa subcategorías.")
    counts = dict(s.execute(select(Part.category_id, func.count(Part.id)).group_by(Part.category_id)).all())
    cats = sorted(s.scalars(select(PartCategory)).all(), key=lambda c: c.pathstring)
    rows = [{"id": c.id, "Ruta": c.pathstring, "Descripción": c.description, "Partes": counts.get(c.id, 0),
             "Estructural": "Sí" if c.structural else "",
             "Ubicación por defecto": s.get(StockLocation, c.default_location_id).pathstring
             if c.default_location_id else ""}
            for c in cats]
    cid = table(rows, key="cat_table")

    if not allowed("stock"):
        return
    parents = _category_options(none_label="— Raíz —")
    if cid:
        cat = s.get(PartCategory, cid)
        st.subheader(f"Editar «{cat.pathstring}»")
        with st.form(f"cat_edit_{cid}"):
            name = st.text_input("Nombre", cat.name)
            desc = st.text_input("Descripción", cat.description)
            pids = [i for i in parents if i != cid]
            parent = st.selectbox("Padre", pids, format_func=lambda i: parents[i],
                                  index=pids.index(cat.parent_id) if cat.parent_id in pids else 0)
            structural = st.checkbox("Estructural", cat.structural)
            loc = pick_location("Ubicación por defecto", f"cat_loc_{cid}", cat.default_location_id, allow_none=True)
            if st.form_submit_button("Guardar", type="primary"):
                act(lambda s, u: psvc.update_category(s, s.get(PartCategory, cid), user=u, name=name,
                                                      description=desc, parent_id=parent, structural=structural,
                                                      default_location_id=loc), "Categoría actualizada.")
        if st.button("Eliminar categoría", help="Sus partes y subcategorías pasan a la categoría padre."):
            act(lambda s, u: psvc.delete_category(s, s.get(PartCategory, cid), user=u), "Categoría eliminada.")
    with st.expander("➕ Nueva categoría", expanded=not cats):
        with st.form("cat_new", clear_on_submit=True):
            name = st.text_input("Nombre *")
            desc = st.text_input("Descripción")
            parent = st.selectbox("Padre", list(parents), format_func=lambda i: parents[i])
            structural = st.checkbox("Estructural")
            loc = pick_location("Ubicación por defecto", "cat_new_loc", allow_none=True)
            if st.form_submit_button("Crear", type="primary"):
                act(lambda s, u: psvc.create_category(s, name, parent, desc, structural, loc, user=u),
                    f"Categoría «{name}» creada.")
    with st.expander("📥 Importar varias categorías (Excel, CSV o lista)"):
        masterdata_importer("categorias", "imp_cat")
