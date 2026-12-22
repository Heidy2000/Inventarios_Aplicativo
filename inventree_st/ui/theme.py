"""Ajustes visuales que el tema de Streamlit (.streamlit/config.toml) no cubre.

Colores y tipografía base están en config.toml; aquí solo va lo que no tiene opción de tema:
barra superior de módulos, encabezados de grupo del menú (vista móvil), ítem activo, tarjetas de indicadores,
antetítulo de cada página y pestañas tipo botón. La barra azul marino conserva sus colores; el área de trabajo usa
un solo acento (azul rey) y una sola familia tipográfica (Roboto).
Los selectores data-testid son internos de Streamlit: si una versión futura los cambia, la app sigue
funcionando con el tema base y solo se pierden estos detalles.
"""

from html import escape

import streamlit as st

NAVY, TEAL_BG, MINT = "#0b1b33", "#163e47", "#7de1dc"
INK, MUTED, BORDER, LABEL = "#172b45", "#56677e", "#dce5ef", "#8fa3bc"
# Acento del área de trabajo (botones primarios y pestaña activa). Debe coincidir con primaryColor de config.toml.
ACCENT, ACCENT_HOVER = "#0f47b0", "#1a5fe0"

CSS = f"""
<style>
/* ---- menú lateral ---- */
[data-testid="stSidebar"] {{ border-right: none; }}
[data-testid="stNavSectionHeader"], [data-testid="stNavSectionHeader"] span {{
  text-transform: uppercase; letter-spacing: .08em; font-size: .74rem !important;
  font-weight: 600 !important; color: {LABEL} !important;
}}
[data-testid="stSidebarNavLink"] {{ border-radius: 10px; padding: .55rem .9rem; margin: 1px 0; }}
[data-testid="stSidebarNavLink"] span {{ font-weight: 500; font-size: .98rem; color: #c6d6e7; }}
[data-testid="stSidebarNavLink"]:hover {{ background: rgba(255,255,255,.06); }}
[data-testid="stSidebarNavLink"][aria-current="page"] {{ background: {TEAL_BG}; }}
[data-testid="stSidebarNavLink"][aria-current="page"] span {{ color: {MINT} !important; font-weight: 600; }}

/* ---- barra superior de módulos (st.navigation position="top") ---- */
[data-testid="stHeader"] {{ background: {NAVY}; box-shadow: 0 1px 0 #1d3352; }}
[data-testid="stHeader"] [data-testid="stToolbar"] button,
[data-testid="stHeader"] [data-testid="stToolbar"] svg {{ color: #c6d6e7; }}
[data-testid="stTopNavLink"], [data-testid="stTopNavSection"] {{ border-radius: 8px; }}
[data-testid="stTopNavLink"] p, [data-testid="stTopNavSection"] p,
[data-testid="stTopNavSection"] svg {{ color: #c6d6e7 !important; font-weight: 500; }}
[data-testid="stTopNavLink"]:hover, [data-testid="stTopNavSection"]:hover,
[data-testid="stTopNavSection"][aria-expanded="true"] {{ background: rgba(255,255,255,.08); }}
[data-testid="stTopNavLink"][aria-current="page"] {{ background: {TEAL_BG}; }}
[data-testid="stTopNavLink"][aria-current="page"] p {{ color: {MINT} !important; font-weight: 600; }}
/* desplegables: lista compacta en tarjeta blanca, ícono a la izquierda, gris claro al pasar el cursor */
[data-testid="stTopNavPopoverBody"] {{
  background: #fff; border: 1px solid {BORDER}; border-radius: 10px; padding: .3rem;
  box-shadow: 0 8px 24px rgba(11, 27, 51, .12);
}}
[data-testid="stTopNavPopoverBody"] [data-testid="stTopNavLinkContainer"] {{ margin: 0; }}
[data-testid="stTopNavDropdownLink"] {{
  border-radius: 6px; padding: .22rem .6rem; min-height: 0; line-height: 1.25; gap: .55rem;
}}
[data-testid="stTopNavDropdownLink"] p {{ font-size: .92rem; color: {INK}; }}
[data-testid="stTopNavDropdownLink"]:hover {{ background: #eef2f7; }}
[data-testid="stTopNavDropdownLink"] [data-testid="stIconMaterial"] {{ color: {ACCENT}; font-size: 1.05rem; }}
[data-testid="stTopNavDropdownLink"][aria-current="page"] {{ background: {TEAL_BG}; }}
[data-testid="stTopNavDropdownLink"][aria-current="page"] p,
[data-testid="stTopNavDropdownLink"][aria-current="page"] [data-testid="stIconMaterial"] {{ color: {MINT} !important; font-weight: 600; }}
[data-testid="stHeader"] [data-testid="stExpandSidebarButton"],
[data-testid="stHeader"] [data-testid="stExpandSidebarButton"] svg {{ color: #c6d6e7; }}
/* las opciones arrancan alineadas con el borde izquierdo del contenido (no pegadas al borde).
   864px es el ancho desde el que Streamlit amplía el margen lateral del contenido (medido en 1.68). */
@media (min-width: 864px) {{ [data-testid="stTopNav"] {{ margin-left: 3.5rem; }} }}
/* el último desplegable (usuario) va a la derecha, como en la referencia */
[data-testid="stTopNav"] > div:nth-last-child(1 of :has(> [data-testid="stTopNavSection"])) {{ margin-left: auto; }}

/* ---- títulos: antetítulo en mayúsculas, título oscuro en negrita, descripción gris azulada ---- */
[data-testid="stMainBlockContainer"] {{ padding-top: 5.5rem; }}
.page-eyebrow {{
  text-transform: uppercase; letter-spacing: .08em; font-size: .78rem; font-weight: 600;
  color: {MUTED}; margin-bottom: -1.4rem;
}}
[data-testid="stMain"] h1 {{ color: {INK}; letter-spacing: -.01em; font-size: 2.3rem; }}
[data-testid="stMain"] h2, [data-testid="stMain"] h3, [data-testid="stMain"] h4 {{ color: {INK}; }}
/* Streamlit atenúa st.caption con opacidad; aquí se deja el gris azulado pleno, legible */
[data-testid="stMain"] [data-testid="stCaptionContainer"] {{ opacity: 1; }}
[data-testid="stMain"] [data-testid="stCaptionContainer"],
[data-testid="stMain"] [data-testid="stCaptionContainer"] p {{ color: {MUTED}; font-size: .92rem; }}

/* ---- pestañas tipo botón con borde; la activa en azul sólido ----
   Streamlit 1.68 usa [data-testid="stTab"]; las versiones anteriores, [data-baseweb="tab"]. Se cubren ambas. */
[data-testid="stTabs"] [role="tablist"] {{ gap: .6rem; flex-wrap: wrap; border: none; box-shadow: none; }}
[data-testid="stTabs"] [role="tablist"]::before, [data-testid="stTabs"] [role="tablist"]::after {{ display: none; }}
[data-testid="stTabs"] .react-aria-SelectionIndicator,
[data-testid="stTabs"] [data-baseweb="tab-highlight"], [data-testid="stTabs"] [data-baseweb="tab-border"] {{ display: none; }}
[data-testid="stTabs"] [role="tab"] {{
  background: #fff; border: 1px solid {BORDER}; border-radius: 8px; padding: .55rem 1.1rem; height: auto;
}}
[data-testid="stTabs"] [role="tab"] p {{ color: {INK}; font-weight: 500; font-size: .98rem; }}
[data-testid="stTabs"] [role="tab"]:hover {{ border-color: {ACCENT}; }}
[data-testid="stTabs"] [role="tab"][aria-selected="true"] {{ background: {ACCENT}; border-color: {ACCENT}; }}
[data-testid="stTabs"] [role="tab"][aria-selected="true"] p {{ color: #fff; }}
[data-testid="stTabs"] [role="tabpanel"] {{ padding-top: 1.1rem; }}

/* ---- botones primarios: azul rey, un tono más claro al pasar el cursor ---- */
[data-testid^="stBaseButton-primary"]:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}

/* ---- tarjetas de indicadores ---- */
[data-testid="stMetric"] {{
  background: #fff; border: 1px solid {BORDER}; border-radius: 12px; padding: 1.1rem 1.25rem;
}}
[data-testid="stMetricLabel"] p {{
  text-transform: uppercase; letter-spacing: .07em; font-size: .78rem; font-weight: 600; color: {MUTED};
}}
[data-testid="stMetricValue"] {{ color: {INK}; }}

/* ---- bloques plegables y formularios como tarjetas blancas ---- */
[data-testid="stExpander"] details {{ background: #fff; border-color: {BORDER}; border-radius: 12px; }}
[data-testid="stForm"] {{ background: #fff; border-color: {BORDER}; border-radius: 12px; }}
/* ---- documento tipo ERP (requisiciones): barra de número/estado y franjas de sección ---- */
.doc-bar {{
  background: #fff; border: 1px solid {BORDER}; border-left: 4px solid {ACCENT}; border-radius: 8px;
  padding: .6rem 1rem; color: {INK}; font-size: .95rem; margin-bottom: .3rem;
}}
.doc-bar b {{ font-weight: 700; }}
.doc-bar .sep {{ color: {LABEL}; margin: 0 .5rem; }}
/* ---- encabezado de página: ícono del módulo + título + acción en gris (como el ERP actual) ---- */
.page-head {{ display: flex; align-items: baseline; gap: .7rem; flex-wrap: wrap; margin: .2rem 0 .1rem; }}
.page-head .ph-icon {{
  font-family: "Material Symbols Rounded"; font-size: 2.3rem; line-height: 1; color: {ACCENT};
  align-self: center; font-weight: normal; font-style: normal; -webkit-font-feature-settings: "liga";
}}
.page-head h1 {{ margin: 0; padding: 0; font-size: 2.3rem; font-weight: 700; color: {INK}; letter-spacing: -.01em; }}
.page-head .ph-sub {{ color: {MUTED}; font-size: 1.15rem; font-weight: 400; }}
/* ---- campos de solo lectura en gris, para distinguirlos de los editables ---- */
[data-testid="stMain"] input:disabled, [data-testid="stMain"] textarea:disabled,
[data-testid="stMain"] [data-baseweb="input"]:has(input:disabled),
[data-testid="stMain"] [data-baseweb="select"] [aria-disabled="true"] {{ background: #eef2f7; }}
.form-section {{
  background: #eef2f7; color: {MUTED}; text-transform: uppercase; letter-spacing: .04em; font-size: .8rem;
  font-weight: 500; padding: .45rem .8rem; border-radius: 6px; margin: .6rem 0 .4rem;
}}
</style>
"""


# Ícono (Material Symbols) de cada opción del menú, por url_path. None = sin ícono (enlaces sueltos de la barra).
# Una página nueva que no esté aquí recibe el ícono genérico, para que la lista no quede desalineada.
PAGE_ICONS = {
    "inicio": None,
    "entradas": "move_to_inbox", "salidas": "outbox", "existencias": "inventory_2", "partes": "widgets",
    "categorias": "account_tree", "ubicaciones": "warehouse", "centros-costo": "account_balance_wallet",
    "legalizacion": "fact_check", "traslados": "swap_horiz", "devoluciones": "assignment_return",
    "trazabilidad": "timeline", "movimiento": "manage_search", "carga-masiva": "upload_file",
    "compras": "receipt_long", "empresas": "business",
    "requisiciones": "edit_note", "requisiciones-servicios": "engineering", "aprobaciones": "thumb_up",
    "reportes": "bar_chart", "admin": "admin_panel_settings", "cuenta": "person",
    "cerrar-sesion": "logout",
}
DEFAULT_ICON = "description"


def page_icon(url_path: str) -> str | None:
    name = PAGE_ICONS.get(url_path, DEFAULT_ICON)
    return f":material/{name}:" if name else None


def apply_theme() -> None:
    st.html(CSS)


def eyebrow(text: str) -> None:
    """Antetítulo en mayúsculas sobre el título de la página (p. ej. «INVENTARIO»)."""
    st.html(f'<div class="page-eyebrow">{escape(text)}</div>')


def highlight_nav_section(position: int) -> None:
    """Marca en la barra superior el desplegable del módulo de la página actual.

    Streamlit no expone qué desplegable contiene la página activa, así que se resalta por posición
    (1 = primer desplegable, sin contar enlaces sueltos como «Inicio»).
    """
    sel = (f'[data-testid="stTopNav"] > div:nth-child({int(position)} of :has(> [data-testid="stTopNavSection"]))'
           ' > [data-testid="stTopNavSection"]')
    st.html(f"<style>{sel} {{ background: {TEAL_BG}; }} {sel} p, {sel} svg {{ color: {MINT} !important; }}</style>")


def nav_group_headers(groups: list[tuple[str, str]]) -> None:
    """Subtítulos dentro de un módulo del menú: pares (subtítulo, url_path de la primera opción del grupo).

    Streamlit no permite subsecciones dentro de un desplegable; el subtítulo se dibuja con CSS antes de esa
    opción, tanto en el desplegable de la barra superior como en el menú lateral de la vista móvil. La opción se
    ubica por su enlace y no por posición, para que nada se corra si un rol oculta opciones. Cada grupo salvo el
    primero lleva una línea divisoria encima.
    """
    top = '[data-testid="stTopNavPopover"] > div:has(> [data-testid="stTopNavLinkContainer"] > a[href$="/{}"])'
    side = '[data-testid="stSidebarNavItems"] li:has(> [data-testid="stSidebarNavLinkContainer"] > a[href$="/{}"])'
    rules = [
        ('[data-testid="stTopNavPopover"] > div::before, [data-testid="stSidebarNavItems"] li::before {'
         ' display: block; text-transform: uppercase; letter-spacing: .07em; font-size: .68rem; font-weight: 600; }'),
        f'[data-testid="stTopNavPopover"] > div::before {{ padding: .3rem .6rem .15rem; color: {MUTED}; }}',
        f'[data-testid="stSidebarNavItems"] li::before {{ padding: .35rem .9rem .1rem; color: {LABEL}; opacity: .8; }}',
    ]
    for i, (title, url_path) in enumerate(groups):
        label = title.replace("\\", "").replace('"', "")
        t, sd = top.format(url_path), side.format(url_path)
        rules.append(f'{t}::before, {sd}::before {{ content: "{label}"; }}')
        if i:
            rules.append(f"{t} {{ border-top: 1px solid {BORDER}; margin-top: .3rem; padding-top: .3rem; }}")
            rules.append(f"{sd} {{ border-top: 1px solid rgba(255,255,255,.08); margin-top: .3rem; padding-top: .2rem; }}")
    st.html(f"<style>{' '.join(rules)}</style>")


def doc_bar(parts: list[tuple[str, str]]) -> None:
    """Barra superior de un documento: pares (etiqueta, valor), p. ej. número y estado de la requisición."""
    body = '<span class="sep">||</span>'.join(f"{escape(k)}: <b>{escape(v)}</b>" for k, v in parts)
    st.html(f'<div class="doc-bar">{body}</div>')


def page_header(title: str, subtitle: str = "", icon: str | None = None) -> None:
    """Encabezado de página: ícono del módulo, título y la acción en gris («Crear y/o modificar»).

    Sin `icon` usa el ícono que app.py dejó para la página actual (el mismo del menú), así título y menú coinciden.
    """
    name = icon if icon is not None else st.session_state.get("_page_icon")
    ico = f'<span class="ph-icon" aria-hidden="true">{escape(name)}</span>' if name else ""
    sub = f'<span class="ph-sub">{escape(subtitle)}</span>' if subtitle else ""
    st.html(f'<div class="page-head">{ico}<h1>{escape(title)}</h1>{sub}</div>')


def form_section(title: str) -> None:
    """Franja gris que separa grupos de campos de un formulario («Información adicional»…)."""
    st.html(f'<div class="form-section">{escape(title)}</div>')
