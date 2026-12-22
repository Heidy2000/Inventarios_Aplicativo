"""Utilidades de la capa de presentación (Streamlit)."""

from __future__ import annotations

import logging
import zlib
from decimal import Decimal
from typing import Callable

import pandas as pd
import streamlit as st
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from ..models import Company, Part, StockLocation, User
from ..services.common import ValidationError, can
from ..status import Role

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- sesión de BD y usuario
def db() -> Session:
    """Sesión SQLAlchemy de la ejecución actual (la crea y cierra app.py en cada rerun)."""
    return st.session_state["_db"]


def current_user() -> User | None:
    uid = st.session_state.get("user_id")
    if uid is None:
        return None
    u = db().get(User, uid)
    if u is None or not u.active:
        st.session_state.pop("user_id", None)
        return None
    return u


def allowed(perm: str) -> bool:
    return can(current_user(), perm)


def guard(perm: str, message: str = "Tu rol no permite esta acción.") -> bool:
    if allowed(perm):
        return True
    st.info(message)
    return False


# ---------------------------------------------------------------- acciones
def act(fn: Callable[[Session, User | None], object], success: str | Callable[[object], str] = "Guardado.") -> object:
    """Ejecuta una operación de servicio en una transacción y vuelve a pintar la página.

    Si la regla de negocio falla, revierte y muestra el error sin recargar.
    """
    s = db()
    try:
        result = fn(s, current_user())
        msg = success(result) if callable(success) else success
        s.commit()
    except ValidationError as e:
        s.rollback()
        st.error(str(e))
        return None
    except (IntegrityError, OperationalError) as e:
        # Otro usuario guardó lo mismo al mismo tiempo (consecutivo o dato único repetido, bloqueo cruzado).
        s.rollback()
        logger.warning("Conflicto al guardar: %s", e)
        st.error("No se pudo guardar porque otro usuario modificó los mismos datos al mismo tiempo, o el dato ya "
                 "existe. Revisa la información en pantalla e inténtalo de nuevo.")
        return None
    except Exception as e:  # error inesperado: revertir; el detalle técnico solo lo ve el administrador
        s.rollback()
        logger.exception("Error inesperado al guardar")
        st.error("Ocurrió un error inesperado y no se guardó nada. Si se repite, avisa al administrador.")
        if can(current_user(), "admin"):
            with st.expander("Detalle técnico"):
                st.exception(e)
        return None
    st.session_state["_flash"] = msg
    st.rerun()


def show_flash() -> None:
    msg = st.session_state.pop("_flash", None)
    if msg:
        st.toast(msg, icon="✅")


# ---------------------------------------------------------------- formato
def q(value) -> str:
    """Cantidad sin ceros sobrantes: 12.50000 → 12.5."""
    if value is None:
        return ""
    d = Decimal(str(value))
    if d == d.to_integral():
        return f"{int(d):,}".replace(",", ".")
    return f"{d.normalize():f}".replace(".", ",")


def money(value, currency: str = "") -> str:
    if value is None:
        return ""
    s = f"{Decimal(str(value)):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} {currency}".strip()


def num(value) -> float | None:
    return None if value is None else float(value)


# ---------------------------------------------------------------- tablas
def table(rows: list[dict], key: str, select: bool = True, height: int | None = None) -> int | None:
    """Tabla con selección de una fila. Devuelve el valor de la columna 'id' de la fila elegida."""
    if not rows:
        st.caption("Sin registros.")
        return None
    df = pd.DataFrame(rows)
    kwargs = dict(hide_index=True, column_config={"id": None})
    if height:
        kwargs["height"] = height
    if not select:
        st.dataframe(df, **kwargs)
        return None
    # La clave incluye los ids visibles: si la lista cambia (filtro, alta, aprobación), la selección se
    # reinicia en vez de apuntar por posición a otro registro.
    signature = zlib.crc32(",".join(str(r.get("id")) for r in rows).encode())
    ev = st.dataframe(df, on_select="rerun", selection_mode="single-row", key=f"{key}_{signature}", **kwargs)
    sel = ev.selection.rows if ev and ev.selection else []
    if not sel or sel[0] >= len(df):
        return None
    return int(df.iloc[sel[0]]["id"])


# ---------------------------------------------------------------- selectores
def _pick(label: str, options: dict[int | None, str], key: str, default=None, **kw):
    ids = list(options)
    index = ids.index(default) if default in ids else 0
    return st.selectbox(label, ids, index=index, format_func=lambda i: options[i], key=key, **kw)


def pick_location(label: str, key: str, default=None, allow_none: bool = False, storable_only: bool = True, **kw):
    locs = db().scalars(select(StockLocation)).all()
    opts = {loc.id: loc.pathstring + (" (estructural)" if loc.structural else "")
            for loc in sorted(locs, key=lambda x: x.pathstring) if not (storable_only and loc.structural)}
    if allow_none:
        opts = {None: "—", **opts}
    if not opts:
        st.warning("No hay ubicaciones. Créalas en «Ubicaciones».")
        return None
    return _pick(label, opts, key, default, **kw)


def cost_center_options(include_inactive_id: int | None = None) -> dict[int, str]:
    """Centros de costo activos (y el indicado aunque esté inactivo, para no perderlo al editar)."""
    from ..models import CostCenter

    ccs = db().scalars(select(CostCenter).order_by(CostCenter.code)).all()
    return {c.id: c.label + ("" if c.active else " (inactivo)") for c in ccs
            if c.active or c.id == include_inactive_id}


def pick_cost_center(label: str, key: str, default=None, **kw):
    """Selector obligatorio de centro de costo o placa, con búsqueda por código o nombre."""
    opts = cost_center_options(default)
    if not opts:
        st.warning("No hay centros de costo. Créalos en «Centros de costo» (Almacén) o con la carga masiva.")
        return None
    ids = list(opts)
    return st.selectbox(label, ids, format_func=opts.get, index=ids.index(default) if default in ids else None,
                        key=key, placeholder="Escribe el código, la placa o el nombre", **kw)


def origin_options() -> dict[str, int]:
    """Orígenes de una salida: las bodegas (incluyen sus estantes) y las ubicaciones donde se guarda mercancía.

    Las bodegas de consignación se marcan para que quien despacha vea de quién es la mercancía.
    """
    from ..services.warehouses import warehouse_map

    whs = warehouse_map(db())
    locs = sorted(db().scalars(select(StockLocation)).all(), key=lambda x: x.pathstring)
    out = {}
    for loc in locs:
        wh = whs.get(loc.id)
        if loc.structural and not (wh is not None and wh.id == loc.id):
            continue
        tag = " · consignación" if wh is not None and wh.consignment_supplier_id else ""
        if wh is not None and wh.owner_company is not None:
            tag += f" · {wh.owner_company.code}"
        prefix = "Bodega: " if wh is not None and wh.id == loc.id else ""
        out[f"{prefix}{loc.pathstring}{tag}"] = loc.id
    return out


def pick_part(label: str, key: str, default=None, allow_none: bool = False, where=None, **kw):
    parts = db().scalars(select(Part).where(Part.active.is_(True)).order_by(Part.name)).all()
    if where:
        parts = [p for p in parts if where(p)]
    opts = {p.id: p.full_name for p in parts}
    if allow_none:
        opts = {None: "—", **opts}
    if not opts:
        st.warning("No hay partes que cumplan la condición.")
        return None
    return _pick(label, opts, key, default, **kw)


def pick_company(label: str, key: str, role: str = "supplier", default=None, allow_none=False, **kw):
    attr = {"supplier": Company.is_supplier, "customer": Company.is_customer}[role]
    cs = db().scalars(select(Company).where(attr.is_(True), Company.active.is_(True)).order_by(Company.name)).all()
    opts = {c.id: c.name for c in cs}
    if allow_none:
        opts = {None: "—", **opts}
    if not opts:
        st.warning("No hay empresas con ese rol. Créalas en «Empresas».")
        return None
    return _pick(label, opts, key, default, **kw)


def pick_own_company(label: str, key: str, default=None, **kw):
    """Empresa propia (AL / ALSM) dueña de una bodega. Sin empresas registradas no muestra nada y devuelve None."""
    from ..services import own_companies as ocsvc

    comps = ocsvc.list_companies(db(), active_only=True)
    if not comps:
        return None
    opts = {None: "—", **{c.id: f"{c.code} · {c.name}" for c in comps}}
    return _pick(label, opts, key, default, **kw)


def role_label(role: str) -> str:
    return Role.LABELS.get(role, role)


def status_badge(label: str) -> str:
    return f"**{label}**"


# ---------------------------------------------------------------- buscador de artículos y listas
def part_options(where=None) -> dict[int, str]:
    parts = db().scalars(select(Part).where(Part.active.is_(True)).order_by(Part.IPN, Part.name)).all()
    if where:
        parts = [p for p in parts if where(p)]
    return {p.id: f"{p.IPN or '(sin código)'} · {p.name}" + (f" — {p.description[:70]}" if p.description else "")
            for p in parts}


def part_search(label: str, key: str, where=None, **kw) -> int | None:
    """Buscador desplegable: se escribe el código o el nombre y muestra las coincidencias."""
    opts = part_options(where)
    if not opts:
        st.warning("No hay artículos que cumplan la condición.")
        return None
    return st.selectbox(label, list(opts), index=None, format_func=opts.get, key=key,
                        placeholder="Escribe el código o la referencia…", **kw)


def part_card(part: Part, available: Decimal | None = None, extra: dict[str, str] | None = None) -> None:
    """Descripción y existencias del artículo elegido."""
    from ..services import ledger
    from ..services import parts as psvc

    avail = available if available is not None else psvc.stock_totals(db()).get(part.id, Decimal(0))
    c = st.columns(4)
    c[0].metric("Disponible", f"{q(avail)} {part.units}")
    c[1].metric("Mínimo", f"{q(part.minimum_stock)} {part.units}")
    if allowed("inventory"):  # los solicitantes no ven costos
        c[2].metric("Costo promedio", money(ledger.average_cost(db(), part.id)))
    else:
        c[2].metric("Unidad", part.units)
    c[3].metric("Categoría", part.category.name if part.category else "—")
    st.caption((part.description or "Sin descripción.") + (" · " + " · ".join(f"{k}: {v}" for k, v in extra.items())
                                                             if extra else ""))
    if avail <= 0:
        st.warning("Sin existencias disponibles.")
    elif part.minimum_stock and avail < part.minimum_stock:
        st.warning("Existencia por debajo del mínimo.")


ROTATION_HELP = ("Antigüedad y rotación a 12 meses (método del tablero Inventarios ALDC): rotación = costo de lo "
                 "consumido ÷ inventario promedio valorizado; días de rotación = días de la ventana ÷ rotación. "
                 "La antigüedad agrupa esos días en 0–3, 4–6, 7–12 o más de 12 meses; sin consumo, cuenta los meses "
                 "desde el primer stock.")


ROTATION_COLUMNS = ["Antigüedad", "Rotación", "Días de rotación"]


def rotation_cells(part_ids) -> dict[int, dict[str, str]]:
    """Columnas «Antigüedad», «Rotación» y «Días de rotación» por artículo, ya formateadas para una tabla."""
    from ..services.rotation import rotation_indicators

    out = {}
    for pid, r in rotation_indicators(db(), list(part_ids)).items():
        out[pid] = {"Antigüedad": r["antiguedad"],
                    "Rotación": "" if r["rotacion"] is None else f"{r['rotacion']:.2f}".replace(".", ","),
                    "Días de rotación": "" if r["dias_rotacion"] is None else q(round(r["dias_rotacion"]))}
    return out


def rotation_card(part: Part) -> None:
    """Antigüedad, rotación, días de rotación y última entrada del artículo elegido (debajo de part_card)."""
    from ..services.rotation import rotation_indicators

    r = rotation_indicators(db(), [part.id])[part.id]
    c = st.columns(4)
    c[0].metric("Antigüedad", r["antiguedad"], help=ROTATION_HELP)
    c[1].metric("Rotación 12 meses", "—" if r["rotacion"] is None else f"{r['rotacion']:.2f}".replace(".", ","))
    c[2].metric("Días de rotación", "—" if r["dias_rotacion"] is None else q(round(r["dias_rotacion"])))
    c[3].metric("Última entrada", r["ultima_entrada"].strftime("%d/%m/%Y") if r["ultima_entrada"] else "—",
                help=f"Hace {r['dias_ultima_entrada']} días" if r["ultima_entrada"] else None)
    if r["meses"] and r["meses"] < 12 and r["antiguedad"] != "Sin movimientos":
        st.caption(f"Ventana de cálculo: {r['meses']} mes(es). Con menos de 12 meses el resultado es orientativo.")


def export_buttons(df: pd.DataFrame, title: str, filters: str, key: str, totals: dict[str, str] | None = None,
                   sheets: dict[str, pd.DataFrame] | None = None) -> None:
    from ..services import reports as rep

    import unicodedata

    base = unicodedata.normalize("NFKD", title.lower()).encode("ascii", "ignore").decode().replace(" ", "_")
    c1, c2, _ = st.columns([1, 1, 4])
    c1.download_button("⬇️ Excel", rep.to_excel(sheets or {title: df}, title, filters), f"{base}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key=f"{key}_xls",
                       disabled=df.empty)
    c2.download_button("⬇️ PDF", rep.to_pdf(df, title, filters, totals), f"{base}.pdf", "application/pdf",
                       key=f"{key}_pdf", disabled=df.empty)


# ---------------------------------------------------------------- navegación entre páginas
PAGES: dict[str, object] = {}  # url_path → st.Page; lo llena app.py en cada ejecución


def go_to(url_path: str, **state) -> None:
    """Cambia de página dejando valores en la sesión (p. ej. una requisición preseleccionada)."""
    st.session_state.update(state)
    page = PAGES.get(url_path)
    if page is None:
        st.warning("No tienes acceso a esa página.")
        return
    st.switch_page(page)


def show_df(df: pd.DataFrame, height: int | None = None) -> None:
    """Tabla de solo lectura con números en formato local y fechas legibles (columnas siguen siendo ordenables)."""
    cfg = {}
    df = df.copy()
    for c in df.columns:
        if df[c].dtype == object and df[c].notna().any():  # números mezclados con vacíos (None)
            conv = pd.to_numeric(df[c], errors="coerce")
            if conv.notna().sum() == df[c].notna().sum():
                df[c] = conv
        if pd.api.types.is_datetime64_any_dtype(df[c]):
            cfg[c] = st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm")
        elif pd.api.types.is_numeric_dtype(df[c]):
            cfg[c] = st.column_config.NumberColumn(format="localized")
    kw = {"height": height} if height else {}
    st.dataframe(df, hide_index=True, width="stretch", column_config=cfg, **kw)
