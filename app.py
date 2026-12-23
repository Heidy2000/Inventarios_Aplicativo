"""Punto de entrada de la aplicación Streamlit.

Ejecutar con:  streamlit run app.py
"""

import streamlit as st
from sqlalchemy.engine import make_url

from inventree_st.db import init_db, make_engine, make_session_factory, resolve_database_url, session_scope
from inventree_st.services.access import landing_page, page_allowed
from inventree_st.services.ledger import bootstrap_opening_balances
from inventree_st.ui import (
    admin, consignment, home, movements, parts, purchasing, reports, requisitions, stock, warehouse_docs,
)
from inventree_st.ui.common import PAGES, current_user, role_label, show_flash
from inventree_st.ui.theme import (
    DEFAULT_ICON, PAGE_ICONS, apply_theme, eyebrow, highlight_nav_section, nav_group_headers, page_icon,
)

st.set_page_config(page_title="Sistema de Inventarios ALDC", page_icon="📦", layout="wide")


@st.cache_resource(show_spinner="Conectando a la base de datos…")
def get_factory():
    """Se ejecuta una sola vez por proceso (no en cada rerun)."""
    url, source = resolve_database_url()
    engine = make_engine(url)
    init_db(engine)
    factory = make_session_factory(engine)
    with session_scope(factory) as s:  # bases anteriores al libro: registra su saldo inicial una sola vez
        bootstrap_opening_balances(s)
    safe = make_url(url).render_as_string(hide_password=True)
    return factory, source, safe


def main():
    factory, source, safe_url = get_factory()
    st.session_state["_db_source"], st.session_state["_db_url_safe"] = source, safe_url
    session = factory()
    st.session_state["_db"] = session
    apply_theme()
    try:
        if not admin.bootstrap_admin():
            st.navigation([st.Page(admin.render_setup, title="Configuración inicial")]).run()
            return
        user = current_user()
        if user is None:
            st.navigation([st.Page(admin.render_login, title="Ingresar")]).run()
            return

        # Cada página se crea solo si el rol la permite (services/access.py). Lo que no está en el menú tampoco se abre
        # escribiendo su dirección, y los servicios vuelven a validar cada operación.
        PAGES.clear()
        landing = landing_page(session, user)  # no todos los roles tienen Inicio: abre el primer módulo permitido

        def P(fn, title, url_path):
            """Página con su ícono (ui/theme.py, PAGE_ICONS), registrada en PAGES; None si el rol no la permite."""
            if not page_allowed(session, user, url_path):
                return None
            PAGES[url_path] = st.Page(fn, title=title, url_path=url_path, icon=page_icon(url_path),
                                      default=url_path == landing)
            return PAGES[url_path]

        # Menú superior por módulos (st.navigation position="top"): cada clave es un desplegable;
        # la clave "" deja «Inicio» como enlace suelto. El orden de las claves es el orden en la barra:
        # Inicio, Requisiciones, Compras, Almacén, Reportes, Config (orden pedido por Área Limpia, 15-dic-2026).
        account = user.display  # el último desplegable lleva el nombre del usuario, como en un ERP
        # Subgrupos del desplegable Almacén, en orden. Streamlit no anida secciones dentro de un desplegable,
        # así que el subtítulo y el separador se dibujan con CSS sobre la primera opción visible de cada grupo.
        almacen_groups = [
            ("Movimientos", [
                P(movements.render_entries, title="Entradas", url_path="entradas"),
                P(movements.render_exits, title="Salidas", url_path="salidas"),
                P(warehouse_docs.render_transfers, title="Traslados entre bodegas", url_path="traslados"),
                P(warehouse_docs.render_returns, title="Devoluciones a almacén", url_path="devoluciones"),
                P(consignment.render_settlements, title="Legalizar consignación", url_path="legalizacion"),
            ]),
            ("Inventario", [
                P(stock.render_stock, title="Existencias", url_path="existencias"),
                P(parts.render_parts, title="Partes", url_path="partes"),
                P(parts.render_categories, title="Categorías", url_path="categorias"),
            ]),
            ("Consultas", [
                P(stock.render_trace, title="Trazabilidad", url_path="trazabilidad"),
                P(movements.render_lookup, title="Consultar movimiento", url_path="movimiento"),
            ]),
            ("Configuración", [
                P(stock.render_locations, title="Bodegas y ubicaciones", url_path="ubicaciones"),
                P(stock.render_cost_centers, title="Centros de costo", url_path="centros-costo"),
                P(movements.render_bulk, title="Carga masiva", url_path="carga-masiva"),
            ]),
        ]
        pages = {
            "": [P(home.render, title="Inicio", url_path="inicio")],
            "Requisiciones": [
                P(requisitions.render_requisitions_elements, title="Requisiciones de elementos",
                  url_path="requisiciones"),
                P(requisitions.render_requisitions_services, title="Requisiciones de servicios",
                  url_path="requisiciones-servicios"),
                P(requisitions.render_approvals, title="Aprobaciones", url_path="aprobaciones"),
            ],
            "Compras": [
                P(purchasing.render_purchase_orders, title="Órdenes de compra", url_path="compras"),
                P(purchasing.render_companies, title="Empresas", url_path="empresas"),
            ],
            # Almacén se divide en subgrupos con subtítulo (ver almacen_groups más abajo)
            "Almacén": [p for _, group in almacen_groups for p in group],
            "Reportes": [P(reports.render_reports, title="Reportes", url_path="reportes")],
            "Config": [P(admin.render_admin, title="Administración", url_path="admin")],
            account: [P(admin.render_account, title="Mi cuenta", url_path="cuenta"),
                      P(admin.logout, title="Cerrar sesión", url_path="cerrar-sesion")],
        }
        pages = {g: [p for p in ps if p is not None] for g, ps in pages.items()}
        pages = {g: ps for g, ps in pages.items() if ps}

        # tras filtrar por rol: el subtítulo de cada subgrupo va en su primera opción visible
        visible = [(title, [p for p in group if p is not None]) for title, group in almacen_groups]
        nav_group_headers([(title, group[0].url_path) for title, group in visible if group])

        show_flash()
        page = st.navigation(pages, position="top")
        group = next((g for g, ps in pages.items() if any(p is page or p.url_path == page.url_path for p in ps)), "")
        if group:
            highlight_nav_section([g for g in pages if g].index(group) + 1)
        if group == account:
            group = f"Cuenta · {role_label(user.role)}"
        if group:
            eyebrow(group)
        if source.startswith("SQLite"):
            st.caption("⚠️ Base SQLite local: los datos no persisten en Streamlit Cloud.")
        # ícono para page_header: el del menú; Inicio no lleva ícono en la barra, pero en su encabezado va la casa
        # (la página por defecto llega con url_path vacío: se busca su ruta real en PAGES)
        path = next((k for k, p in PAGES.items() if p.url_path == page.url_path), "inicio")
        st.session_state["_page_icon"] = "home" if path == "inicio" else PAGE_ICONS.get(path, DEFAULT_ICON)
        page.run()
    finally:
        session.close()
        st.session_state.pop("_db", None)


main()
