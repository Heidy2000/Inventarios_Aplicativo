"""Legalización mensual de la consignación: factura del proveedor que da costo a lo consumido."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import select

from ..models import ConsignmentSettlement, Part
from ..services import consignment as cons
from ..services import ledger
from ..services import parts as psvc
from .common import act, db, export_buttons, guard, money, show_df, table
from .theme import page_header

IVA_RATES = [19.0, 5.0, 0.0]


def render_settlements():
    s = db()
    page_header("Legalizar consignación", "Registrar y consultar")
    st.caption("Al cierre del mes, registra la factura del proveedor por lo consumido desde sus bodegas en "
               "consignación. El costo se carga a cada centro de costo o placa según lo consumido; no mueve "
               "existencias ni el valor del inventario propio.")
    tabs = st.tabs(["Nueva legalización", "Legalizaciones registradas"])
    with tabs[1]:
        _history()
    with tabs[0]:
        if not guard("stock", "Tu rol no permite legalizar consignaciones."):
            return
        sups = cons.consignment_suppliers(s)
        if not sups:
            st.info("No hay bodegas de consignación. Márcalas en «Bodegas y ubicaciones».")
            return
        prev = date.today().replace(day=1) - timedelta(days=1)
        c1, c2, c3 = st.columns([2, 1, 1])
        sup = c1.selectbox("Proveedor", list(sups), format_func=sups.get, key="leg_sup")
        year = c2.number_input("Año", 2020, 2100, prev.year, key="leg_year")
        month = c3.selectbox("Mes", list(range(1, 13)), index=prev.month - 1, key="leg_month")
        period = cons.period_of(year, month)
        todo = cons.pending(s, sup, period)
        todo = todo[todo["Pendiente"] > 0]
        if todo.empty:
            st.info(f"No hay consumo en consignación pendiente de legalizar para {sups[sup]} en {period}.")
            return
        st.markdown(f"**Consumo pendiente de {period}** · por centro de costo, como se cargará")
        show_df(todo.drop(columns=["part_id", "cost_center_id", "Consumido", "Legalizado"]))
        arts = todo.groupby(["part_id", "Código", "Artículo", "Unidad"], dropna=False)["Pendiente"].sum().reset_index()
        st.markdown("**Precios de la factura** · por artículo; compara las cantidades con la factura antes de "
                    "registrar")
        rates = [float(psvc.suggested_tax_rate(s.get(Part, int(p)))) if pd.notna(p) else 19.0
                 for p in arts["part_id"]]
        edited = st.data_editor(
            pd.DataFrame({"part_id": arts["part_id"], "Código": arts["Código"], "Artículo": arts["Artículo"],
                          "Unidad": arts["Unidad"], "Cantidad": arts["Pendiente"], "Precio facturado": None,
                          "Descuento %": 0.0,
                          "IVA %": rates}),
            hide_index=True, width="stretch", key=f"leg_prices_{sup}_{period}",
            disabled=["Código", "Artículo", "Unidad", "Cantidad"],
            column_config={"part_id": None,
                           "Precio facturado": st.column_config.NumberColumn(
                               min_value=0.0, format="%.4f", help="Por unidad, antes de descuento e IVA"),
                           "Descuento %": st.column_config.NumberColumn(min_value=0.0, max_value=99.999999,
                                                                        format="%.6f"),
                           "IVA %": st.column_config.SelectboxColumn(
                               options=psvc.tax_options(IVA_RATES, rates), required=True)})
        prices, total = {}, 0.0
        for _, e in edited.iterrows():
            price = None if pd.isna(e["Precio facturado"]) else float(e["Precio facturado"])
            prices[int(e["part_id"])] = dict(list_price=price, discount_pct=float(e["Descuento %"] or 0),
                                             tax_rate=float(e["IVA %"]))
            if price:
                net = price * (1 - float(e["Descuento %"] or 0) / 100)
                total += float(e["Cantidad"]) * net * (1 + float(e["IVA %"]) / 100)
        st.metric("Total de la factura con IVA (estimado)", money(total))
        c1, c2 = st.columns(2)
        inv = c1.text_input("N.º de factura *", key="leg_inv")
        inv_date = c2.date_input("Fecha de factura *", value=None, key="leg_inv_date", max_value=date.today())
        st.caption("Al registrar se crea la **OC de conciliación** del mes con lo legalizado (única orden sin "
                   "requisición). Queda completa: no se recibe en Entradas.")
        notes = st.text_input("Observaciones", key="leg_notes")
        base = "con IVA" if ledger.tax_in_cost() else "antes de IVA"
        st.caption(f"Se legaliza exactamente lo consumido. Si la factura trae otras cantidades, acláralo con el "
                   f"proveedor antes de registrar. Valor contable: **{base}**.")
        if st.button("Registrar legalización", type="primary", key="leg_save"):
            act(lambda s, u: cons.register_settlement(s, sup, period, invoice_number=inv, invoice_date=inv_date,
                                                      prices=prices, notes=notes, user=u),
                lambda st_: f"Legalización {st_.reference} registrada ({len(st_.lines)} renglones) con la OC "
                            f"{st_.purchase_order.reference}.")


def _history():
    s = db()
    rows = s.scalars(select(ConsignmentSettlement).order_by(ConsignmentSettlement.id.desc())).all()
    sid = table([{"id": r.id, "Documento": r.reference, "Periodo": r.period, "Proveedor": r.supplier.name,
                  "Factura": r.invoice_number, "Fecha factura": r.invoice_date,
                  "OC": r.purchase_order.reference if r.purchase_order else "", "Registró": r.created_by,
                  "Subtotal": money(r.subtotal), "IVA": money(r.tax_total)} for r in rows], key="leg_hist")
    if sid:
        r = s.get(ConsignmentSettlement, sid)
        detail = cons.settlement_detail(r)
        st.subheader(f"{r.reference} · {r.supplier.name} · {r.period}")
        show_df(detail)
        export_buttons(detail, f"Legalización {r.reference}", f"Factura {r.invoice_number} · periodo {r.period}",
                       f"leg_exp_{sid}", {"Valor cargado": money(detail["Valor cargado"].sum())})
