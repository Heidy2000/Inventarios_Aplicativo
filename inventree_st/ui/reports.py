"""Módulo de reportes: consultar, filtrar y descargar (Excel y PDF).

Todo sale del libro de movimientos y de las requisiciones; esta página solo filtra y presenta.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import select

from ..models import CostCenter, PartCategory
from ..services import consignment as conssvc
from ..services import reports as rep
from ..status import MovementType
from ..status import RequisitionStatus as R
from .common import (
    allowed, cost_center_options, current_user, db, export_buttons, money, part_options, pick_company, pick_location,
    show_df,
)
from .theme import page_header

REPORTS = {
    "kardex": "Kardex por artículo",
    "actual": "Inventario actual",
    "mensual": "Inventario mensual (cierres)",
    "historico": "Histórico de movimientos",
    "analisis": "Análisis de existencias (stock bajo, agotados, rotación)",
    "consumo_cc": "Consumo por centro de costo (área o placa)",
    "consignacion": "Consumo en consignación (para validar la factura mensual)",
    "requisiciones": "Requisiciones",
    "por_aprobar": "Requisiciones por aprobar",
    "tiempos": "Tiempos de aprobación",
}

REQUISITION_REPORTS = ("requisiciones", "por_aprobar", "tiempos")


def _show(df: pd.DataFrame, height: int | None = None) -> None:
    if df.empty:
        st.info("Sin datos para los filtros seleccionados.")
        return
    show_df(df, height)


def _dates(key: str, days: int = 30, allow_empty: bool = False) -> tuple[date | None, date | None]:
    c1, c2 = st.columns(2)
    d1 = c1.date_input("Desde", None if allow_empty else date.today() - timedelta(days=days), key=f"{key}_d1",
                       format="YYYY-MM-DD")
    d2 = c2.date_input("Hasta", date.today(), key=f"{key}_d2", format="YYYY-MM-DD")
    if d1 and d2 and d1 > d2:
        st.error("La fecha inicial es posterior a la final.")
        st.stop()
    return d1, d2


def _company(key: str, col=None) -> tuple[int | None, str]:
    """Filtro de empresa propia (AL / ALSM). No se muestra mientras no haya empresas registradas."""
    from ..services import own_companies as ocsvc

    comps = ocsvc.list_companies(db())
    if not comps:
        return None, ""
    opts = {None: "Todas las empresas", **{c.id: f"{c.code} · {c.name}" for c in comps}}
    cid = (col or st).selectbox("Empresa", list(opts), format_func=opts.get, key=key)
    return cid, (next(c.code for c in comps if c.id == cid) if cid else "")


def _category(key: str) -> tuple[int | None, str]:
    cats = sorted(db().scalars(select(PartCategory)).all(), key=lambda c: c.pathstring)
    opts = {None: "Todas las categorías", **{c.id: c.pathstring for c in cats}}
    cid = st.selectbox("Categoría (incluye subcategorías)", list(opts), format_func=opts.get, key=key)
    return cid, opts[cid]


def _filters_text(**kw) -> str:
    parts = [f"{k}: {v}" for k, v in kw.items() if v not in (None, "", [], "Todas las categorías")]
    return " · ".join(parts) or "Sin filtros"


def _d(d):
    return d.strftime("%Y-%m-%d") if d else None


def render_reports():
    page_header("Reportes", "Consultar y descargar")
    st.caption("Consulta, filtra y descarga información de inventario y requisiciones. Cantidades y valores salen "
               "del libro de movimientos (la misma fuente que actualizan entradas, salidas, ajustes y cargas). "
               "Valoración PROVISIONAL a costo promedio ponderado de la mercancía propia (el método definitivo está "
               "pendiente de Contabilidad); la mercancía en consignación vale cero.")
    # Todos entran a Reportes (16-dic-2026); quien no consulta inventario (solicitante) solo ve los de requisiciones,
    # y esos ya vienen limitados a las requisiciones que el usuario puede ver.
    kinds = list(REPORTS) if allowed("inventory") else list(REQUISITION_REPORTS)
    kind = st.selectbox("Reporte", kinds, format_func=REPORTS.get, key="rep_kind")
    if kind not in kinds:  # selección guardada de otro usuario en la misma sesión del navegador
        return
    st.divider()
    {"kardex": _kardex, "actual": _current, "mensual": _monthly, "historico": _history, "analisis": _analysis,
     "requisiciones": _requisitions, "por_aprobar": _pending, "tiempos": _times, "consumo_cc": _consumption,
     "consignacion": _consignment}[kind]()


def _month_range(key: str) -> tuple[date, date]:
    """Por defecto el mes anterior completo (el periodo que se factura o se cierra)."""
    first_this = date.today().replace(day=1)
    last_prev = first_this - timedelta(days=1)
    c1, c2 = st.columns(2)
    d1 = c1.date_input("Desde", last_prev.replace(day=1), key=f"{key}_d1", format="YYYY-MM-DD")
    d2 = c2.date_input("Hasta", last_prev, key=f"{key}_d2", format="YYYY-MM-DD")
    if d1 > d2:
        st.error("La fecha inicial es posterior a la final.")
        st.stop()
    return d1, d2


def _consumption():
    s = db()
    st.subheader(REPORTS["consumo_cc"])
    st.caption("Salidas del periodo por área, vehículo u OT. El valor es el costo de la mercancía propia; lo que sale "
               "de bodegas en consignación vale cero en la salida y toma costo con la legalización mensual "
               "(columna «Consignación legalizada», por mes completo).")
    d1, d2 = _month_range("cc")
    opts = {None: "Todos", **cost_center_options()}
    c1, c2 = st.columns([3, 2])
    cc = c1.selectbox("Centro de costo o placa", list(opts), format_func=opts.get, key="cc_rep_sel")
    comp, comp_name = _company("cc_comp", c2)
    detail = rep.consumption_detail(s, d1, d2, cost_center_id=cc, company_id=comp)
    codes = {c.id: c.code for c in s.scalars(select(CostCenter))}
    leg = {codes.get(k, ""): v for k, v in conssvc.legalized_by_cost_center(s, d1, d2).items()}
    summary = rep.consumption_by_cost_center(detail, leg)
    services = rep.service_receipts(s, d1, d2)
    if not services.empty and cc:
        services = services[services["Centro de costo"] == codes.get(cc, "")]
    if not detail.empty:
        c = st.columns(3)
        c[0].metric("Centros de costo", len(summary))
        c[1].metric("Salidas", detail["Documento"].nunique())
        c[2].metric("Valor consumido (propio)", money(detail["Valor"].sum()))
    st.markdown("**Resumen por centro de costo**")
    _show(summary)
    st.markdown("**Detalle**")
    _show(detail)
    st.markdown("**Servicios recibidos a satisfacción** · valor antes de IVA, al precio de la orden de servicio")
    _show(services)
    flt = _filters_text(Desde=_d(d1), Hasta=_d(d2), Empresa=comp_name,
                        **{"Centro de costo": opts[cc] if cc else ""})
    export_buttons(summary, "Consumo por centro de costo", flt, "cc_exp",
                   {"Valor total": money(detail["Valor"].sum()) if not detail.empty else money(0)},
                   sheets={"Resumen": summary, "Detalle": detail, "Servicios": services})


def _consignment():
    s = db()
    st.subheader(REPORTS["consignacion"])
    st.caption("Lo que salió de las bodegas en consignación en el periodo, consolidado por proveedor y referencia, "
               "con el detalle por fecha, placa o centro de costo y OT. Compárelo con la factura mensual del "
               "proveedor.")
    d1, d2 = _month_range("cons")
    sup = pick_company("Proveedor (dueño de la consignación)", "cons_sup", allow_none=True)
    detail = rep.consumption_detail(s, d1, d2, consignment_only=True, supplier_id=sup)
    summary = rep.consignment_summary(detail)
    if not detail.empty:
        c = st.columns(3)
        c[0].metric("Referencias", len(summary))
        c[1].metric("Unidades", f"{detail['Cantidad'].sum():,.2f}")
        c[2].metric("Salidas", detail["Documento"].nunique())
    st.markdown("**Consolidado por proveedor y referencia**")
    _show(summary)
    st.markdown("**Detalle de salidas**")
    _show(detail)
    flt = _filters_text(Desde=_d(d1), Hasta=_d(d2), Proveedor="filtrado" if sup else "")
    export_buttons(summary, "Consumo en consignacion", flt, "cons_exp", sheets={"Consolidado": summary,
                                                                              "Detalle": detail})


# ---------------------------------------------------------------- inventario
def _kardex():
    s = db()
    st.subheader(REPORTS["kardex"])
    d1, d2 = _dates("kx", 90)
    c1, c2 = st.columns(2)
    popts = part_options()
    with c1:
        pids = st.multiselect("Referencias", list(popts), format_func=popts.get, key="kx_parts",
                              placeholder="Todas (escribe código o nombre para filtrar)")
    with c2:
        cid, cname = _category("kx_cat")
    types = MovementType.choices()
    c1, c2 = st.columns([3, 2])
    tsel = c1.multiselect("Tipos de movimiento", list(types), format_func=types.get, key="kx_types",
                          placeholder="Todos")
    comp, comp_name = _company("kx_comp", c2)
    df = rep.kardex(s, d1, d2, part_ids=pids or None, category_id=cid, types=tsel or None, company_id=comp)
    if not df.empty:
        moves = df[df["Tipo"] != "Saldo anterior"]
        c = st.columns(3)
        c[0].metric("Movimientos", len(moves))
        c[1].metric("Unidades que entraron", f"{moves['Entrada'].fillna(0).sum():,.0f}".replace(",", "."))
        c[2].metric("Unidades que salieron", f"{moves['Salida'].fillna(0).sum():,.0f}".replace(",", "."))
        st.caption("El saldo de cada fila incluye todos los movimientos del artículo, aunque filtres por tipo. "
                   "«Saldo anterior» es la existencia al inicio del periodo.")
    _show(df)
    export_buttons(df, "Kardex", _filters_text(Desde=_d(d1), Hasta=_d(d2), Categoría=cname, Empresa=comp_name,
                                               Referencias=len(pids) or "todas"), "kx_exp")


def _current():
    s = db()
    st.subheader(REPORTS["actual"])
    c1, c2, c3 = st.columns([2, 2, 1])
    with c1:
        cid, cname = _category("cur_cat")
    with c2:
        loc = pick_location("Ubicación (incluye sububicaciones)", "cur_loc", allow_none=True, storable_only=False)
    by_loc = c3.checkbox("Detallar por ubicación", key="cur_byloc")
    zero = c3.checkbox("Incluir agotados", key="cur_zero")
    comp, comp_name = _company("cur_comp")
    df = rep.current_inventory(s, category_id=cid, location_id=loc, by_location=by_loc, include_zero=zero,
                               company_id=comp)
    totals = {}
    if not df.empty:
        c = st.columns(3)
        c[0].metric("Referencias", df["Código"].nunique() if by_loc else len(df))
        c[1].metric("Valor del inventario", money(df["Valor"].sum()))
        if "Estado" in df:
            c[2].metric("Bajo mínimo o agotadas", int(df["Estado"].isin(["Bajo mínimo", "Agotado"]).sum()))
        totals = {"Valor total": money(df["Valor"].sum())}
    _show(df)
    export_buttons(df, "Inventario actual", _filters_text(Categoría=cname, Empresa=comp_name,
                                                          Ubicación=loc and "filtrada",
                                                          Detalle="por ubicación" if by_loc else ""), "cur_exp", totals)


def _monthly():
    s = db()
    st.subheader(REPORTS["mensual"])
    today = date.today()
    d1, d2 = _dates("mo", 180)
    cid, cname = _category("mo_cat")
    comp, comp_name = _company("mo_comp")
    df = rep.monthly_inventory(s, d1.replace(day=1), d2, category_id=cid, company_id=comp)
    if df.empty:
        _show(df)
        return
    summary = df.groupby("Mes").agg(Referencias=("Código", "count"), Unidades=("Existencia", "sum"),
                                    Valor=("Valor", "sum")).reset_index()
    st.markdown("**Valor del inventario al cierre de cada mes**")
    st.bar_chart(summary.set_index("Mes")["Valor"], height=220, y_label="Valor", x_label="Mes")
    if d2.year == today.year and d2.month == today.month:
        st.caption("El mes en curso se muestra con corte a hoy.")
    t1, t2 = st.tabs(["Resumen por mes", "Detalle por referencia"])
    with t1:
        _show(summary)
    with t2:
        _show(df)
    export_buttons(df, "Inventario mensual", _filters_text(Desde=_d(d1), Hasta=_d(d2), Categoría=cname,
                                                           Empresa=comp_name), "mo_exp",
                   sheets={"Resumen": summary, "Detalle": df})


def _history():
    s = db()
    st.subheader(REPORTS["historico"])
    d1, d2 = _dates("hi", 30)
    c1, c2 = st.columns(2)
    types = MovementType.choices()
    tsel = c1.multiselect("Tipos", list(types), format_func=types.get, key="hi_types", placeholder="Todos")
    resp = ["", *rep.responsibles(s)]
    who = c2.selectbox("Responsable (registró)", resp, format_func=lambda x: x or "Todos", key="hi_who")
    df = rep.movement_history(s, d1, d2, types=tsel or None, responsible=who)
    if not df.empty:
        c = st.columns(3)
        c[0].metric("Documentos", len(df))
        c[1].metric("Valor de entradas", money(df.loc[df["Valor"] > 0, "Valor"].sum()))
        c[2].metric("Valor de salidas", money(-df.loc[df["Valor"] < 0, "Valor"].sum()))
        st.caption("Consulta el detalle de cualquier documento en «Consultar movimiento» con su identificador.")
    _show(df)
    export_buttons(df, "Histórico de movimientos", _filters_text(Desde=_d(d1), Hasta=_d(d2), Responsable=who),
                   "hi_exp")


def _analysis():
    s = db()
    st.subheader(REPORTS["analisis"])
    d1, d2 = _dates("an", 90)
    cid, cname = _category("an_cat")
    comp, comp_name = _company("an_comp")
    df = rep.stock_analysis(s, d1, d2, category_id=cid, company_id=comp)
    if df.empty:
        _show(df)
        return
    c = st.columns(4)
    c[0].metric("Agotadas", int((df["Estado"] == "Agotado").sum()))
    c[1].metric("Bajo mínimo", int((df["Estado"] == "Bajo mínimo").sum()))
    c[2].metric("Sin salidas en el periodo", int((df["Salidas del periodo"] == 0).sum()))
    c[3].metric("Días del periodo", (d2 - d1).days + 1)
    st.caption("Salidas del periodo y días de cobertura (existencia ÷ salida diaria promedio) usan las fechas "
               "elegidas; cuentan como salida las entregas de bodega, no los traslados ni los ajustes. Rotación, días "
               "de rotación y antigüedad son a 12 meses al cierre de la fecha final, con el mismo método que se ve en "
               "requisiciones y órdenes de compra: rotación = costo de lo consumido ÷ inventario promedio "
               "valorizado; días de rotación = días de la ventana ÷ rotación.")
    view = st.radio("Mostrar", ["Todas", "Agotadas", "Bajo mínimo", "Mayor rotación (top 20)"], horizontal=True,
                    key="an_view")
    shown = {"Todas": df, "Agotadas": df[df["Estado"] == "Agotado"], "Bajo mínimo": df[df["Estado"] == "Bajo mínimo"],
             "Mayor rotación (top 20)": df[df["Rotación 12 meses"].fillna(0) > 0].sort_values(
                 "Rotación 12 meses", ascending=False).head(20)}[view]
    _show(shown)
    export_buttons(shown, "Análisis de existencias", _filters_text(Desde=_d(d1), Hasta=_d(d2), Categoría=cname,
                                                                   Empresa=comp_name, Vista=view), "an_exp")


# ---------------------------------------------------------------- requisiciones
def _req_filters(key: str, with_status: bool = True, with_dates: bool = True):
    s = db()
    d1 = d2 = None
    if with_dates:
        d1, d2 = _dates(key, 90)
    c1, c2, c3 = st.columns(3)
    me = current_user()  # las listas solo ofrecen áreas y solicitantes de requisiciones que el usuario puede ver
    dept = c1.selectbox("Área", ["", *rep.departments(s, me)], format_func=lambda x: x or "Todas", key=f"{key}_dept")
    who = c2.selectbox("Solicitante", ["", *rep.requesters(s, me)], format_func=lambda x: x or "Todos",
                       key=f"{key}_who")
    sts = []
    if with_status:
        choices = R.choices()
        sts = c3.multiselect("Estados", list(choices), format_func=choices.get, key=f"{key}_st", placeholder="Todos")
    return d1, d2, dept, who, sts


def _requisitions():
    s = db()
    st.subheader(REPORTS["requisiciones"])
    d1, d2, dept, who, sts = _req_filters("rq")
    df = rep.requisitions_report(s, d1, d2, statuses=sts or None, department=dept, requester=who,
                                user=current_user())
    summary = rep.requisitions_summary(df)
    c = st.columns(len(summary))
    for col, (k, v) in zip(c, summary.items()):
        col.metric(k, v)
    st.caption("Estados agrupados: «En compras» = aprobada por los dos niveles con algo pendiente por comprar; "
               "«Cerradas» = todo lo aprobado ya está en órdenes o entregado (incluye las atendidas). "
               "Fechas de creación en el "
               "rango elegido.")
    _show(df)
    export_buttons(df, "Requisiciones", _filters_text(Desde=_d(d1), Hasta=_d(d2), Área=dept, Solicitante=who,
                                                      Estados=", ".join(R.label_of(x) for x in sts)), "rq_exp",
                   {k: str(v) for k, v in summary.items()})


def _pending():
    s = db()
    st.subheader(REPORTS["por_aprobar"])
    st.caption("Requisiciones que esperan decisión, en cualquiera de los dos niveles (área o general), con quién "
               "la tiene pendiente. Las órdenes de compra no tienen paso de aprobación "
               "en el sistema actual, por eso no aparecen aquí.")
    _, _, dept, who, _ = _req_filters("pa", with_status=False, with_dates=False)
    df = rep.pending_approvals(s, department=dept, requester=who, user=current_user())
    if not df.empty:
        c = st.columns(2)
        c[0].metric("Pendientes", len(df))
        c[1].metric("Mayor espera (días)", f"{df['Días en espera'].max():.1f}")
    _show(df)
    export_buttons(df, "Requisiciones por aprobar", _filters_text(Área=dept, Solicitante=who), "pa_exp")


def _times():
    s = db()
    st.subheader(REPORTS["tiempos"])
    st.caption("Horas entre creación, radicación (envío a aprobación), decisión y atención completa. No existe un "
               "paso de «revisión» separado: la revisión ocurre entre la radicación y la decisión.")
    d1, d2, dept, who, _ = _req_filters("tm", with_status=False)
    df = rep.approval_times(s, d1, d2, department=dept, requester=who, user=current_user())
    if not df.empty:
        dec = df["Horas radicación → decisión"].dropna()
        att = df["Horas decisión → atención"].dropna()
        c = st.columns(4)
        c[0].metric("Decididas", len(dec))
        c[1].metric("Promedio radicación → decisión", f"{dec.mean():.1f} h" if len(dec) else "—")
        c[2].metric("Mediana radicación → decisión", f"{dec.median():.1f} h" if len(dec) else "—")
        c[3].metric("Promedio decisión → atención", f"{att.mean():.1f} h" if len(att) else "—")
    _show(df)
    export_buttons(df, "Tiempos de aprobación", _filters_text(Desde=_d(d1), Hasta=_d(d2), Área=dept,
                                                              Solicitante=who), "tm_exp")
