"""Carga masiva y reportes: los reportes deben reflejar exactamente lo que registran los procesos."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest

from inventree_st.services import bulk
from inventree_st.services import ledger
from inventree_st.services import movements as msvc
from inventree_st.services import parts as psvc
from inventree_st.services import reports as rep
from inventree_st.services import requisitions as rsvc
from inventree_st.services import stock as stsvc
from inventree_st.services.common import ValidationError
from inventree_st.status import MovementType
from inventree_st.status import RequisitionStatus as R

from conftest import buy, approve_both

D = Decimal


def _csv(text: str) -> pd.DataFrame:
    return bulk.read_file("carga.csv", text.encode("utf-8"))


# ---------------------------------------------------------------- carga masiva
def test_read_file_validates_structure():
    with pytest.raises(ValidationError, match="Faltan columnas"):
        _csv("codigo;precio\nT-1;3\n")
    with pytest.raises(ValidationError, match="Formato"):
        bulk.read_file("x.pdf", b"abc")
    df = _csv("Código;Cantidad;Ubicación\nT-1;5;A\n")  # alias con tildes y mayúsculas, separador ;
    assert list(df.columns[:3]) == ["fila", "codigo", "cantidad"] and df.loc[0, "fila"] == 2
    xls = bulk.read_file("plantilla.xlsx", bulk.template_bytes())
    assert len(xls) == 2


def test_bulk_count_mode_preview_and_apply(session, base, people):
    stsvc.create_stock(session, base["screw"], 10, base["a"].id, purchase_price=5)
    df = _csv("codigo,cantidad,ubicacion,costo_unitario\n"
              "T-1,4,Bodega / A,\n"          # actualización: 10 → 4 (sale 6)
              "t-1,7,B,\"6,5\"\n"             # nuevo en B (código sin distinguir mayúsculas, coma decimal)
              "X-9,1,A,\n"                   # código inexistente
              "T-1,abc,B,\n"                 # repetido y no numérico
              "M-1,1,A,\n"                   # serializado
              "T-1,-1,Bodega,\n")            # negativa + ubicación estructural
    rows = bulk.analyze(session, df, "conteo")
    res = {r["Fila"]: r["Resultado"] for r in rows}
    assert res == {2: bulk.UPDATE, 3: bulk.NEW, 4: bulk.ERROR, 5: bulk.ERROR, 6: bulk.ERROR, 7: bulk.ERROR}
    assert rows[0]["Movimiento"] == -6 and rows[1]["Movimiento"] == 7 and rows[1]["Costo unitario"] == D("6.5")
    assert "no existe" in rows[2]["Detalle"] and "serializado" in rows[4]["Detalle"]
    assert psvc.stock_totals(session)[base["screw"].id] == 10  # la vista previa no modifica nada
    mv, rows = bulk.apply(session, df, "conteo", user=people["operator"])
    assert mv.reference == "CAR-000001" and mv.type == MovementType.BULK_LOAD
    led = ledger.ledger_stock(session)
    assert led[(base["screw"].id, base["a"].id)] == 4 and led[(base["screw"].id, base["b"].id)] == 7
    # una segunda carga idéntica no cambia nada
    with pytest.raises(ValidationError, match="No hay filas válidas"):
        bulk.apply(session, df, "conteo", user=people["operator"])


def test_bulk_entry_mode_adds(session, base):
    stsvc.create_stock(session, base["screw"], 10, base["a"].id)
    df = _csv("codigo,cantidad,lote\nT-1,5,L1\n")
    rows = bulk.analyze(session, df, "entrada", default_location_id=base["a"].id)
    assert rows[0]["Resultado"] == bulk.UPDATE and rows[0]["Movimiento"] == 5
    bulk.apply(session, df, "entrada", default_location_id=base["a"].id)
    assert psvc.stock_totals(session)[base["screw"].id] == 15
    rows = bulk.analyze(session, _csv("codigo,cantidad\nT-1,0\n"), "entrada", base["a"].id)
    assert rows[0]["Resultado"] == bulk.ERROR


# ---------------------------------------------------------------- reportes
def _history(session, base, people):
    """Enero: entra 10 a 100. Febrero: entra 10 a 200, sale 5. Hoy: sale 3 por requisición."""
    today = date.today()
    jan = datetime(today.year - 1, 1, 15, 9)
    feb = datetime(today.year - 1, 2, 10, 9)
    buy(session, base, 10, 100, movement_date=jan)
    buy(session, base, 10, 200, movement_date=feb)
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=5, location_id=base["wh"].id)],
                       received_by="Ana",
                       movement_date=feb + timedelta(days=5), cost_center_id=base["cc"].id)
    req = rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=base["screw"].id, quantity=3)],
                                             submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    approve_both(session, req, people)
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=3, location_id=base["wh"].id)],
                       requisition_id=req.id,
                       received_by="Andrés", user=people["operator"])
    return jan, feb, req


def test_kardex_running_balance_and_opening(session, base, people):
    jan, feb, _ = _history(session, base, people)
    k = rep.kardex(session, feb.date(), None, part_ids=[base["screw"].id])
    assert k.iloc[0]["Tipo"] == "Saldo anterior" and k.iloc[0]["Saldo"] == 10 and k.iloc[0]["Saldo valorizado"] == 1000
    assert list(k["Saldo"]) == [10, 20, 15, 12]
    assert list(k["Saldo valorizado"]) == [1000, 3000, 2250, 1800]  # promedio 150: salidas a 150 c/u
    # filtrar por tipo oculta filas pero no altera el saldo real
    only_exits = rep.kardex(session, None, None, types=[int(MovementType.EXIT)])
    assert list(only_exits["Saldo"]) == [15, 12]


def test_current_and_monthly_inventory_match_system(session, base, people):
    jan, feb, _ = _history(session, base, people)
    cur = rep.current_inventory(session)
    row = cur[cur["Código"] == "T-1"].iloc[0]
    assert row["Existencia"] == float(psvc.stock_totals(session)[base["screw"].id]) == 12
    assert row["Valor"] == 1800 and row["Costo promedio"] == 150
    by_loc = rep.current_inventory(session, by_location=True)
    assert by_loc["Existencia"].sum() == 12
    m = rep.monthly_inventory(session, jan.date().replace(day=1), date(jan.year, 3, 31))
    t1 = m[m["Código"] == "T-1"].set_index("Mes")
    assert t1.loc[f"{jan.year}-01", "Existencia"] == 10 and t1.loc[f"{jan.year}-01", "Valor"] == 1000
    assert t1.loc[f"{jan.year}-02", "Existencia"] == 15 and t1.loc[f"{jan.year}-02", "Valor"] == 2250
    assert t1.loc[f"{jan.year}-03", "Existencia"] == 15


def test_requisition_reports_and_times(session, base, people):
    _, _, req = _history(session, base, people)
    other = rsvc.create_requisition_with_lines(session, "Producción", [dict(part_id=base["motor"].id, quantity=1)],
                                               submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    df = rep.requisitions_report(session)
    df = df[df["Área"] != "Compras"] if "Área" in df else df  # sin las requisiciones de apoyo de las compras
    summary = rep.requisitions_summary(df)
    assert summary["Creadas"] == 2 and summary["Pendientes de aprobación"] == 1 and summary["Atendidas"] == 1
    assert summary["Cerradas"] == 1  # la atendida cuenta como cerrada
    row = df[df["Referencia"] == req.reference].iloc[0]
    assert row["Estado"] == R.FULFILLED.label and row["% atendido"] == 100
    pend = rep.pending_approvals(session)
    assert list(pend["Referencia"]) == [other.reference] and pend.iloc[0]["Responsable (solicitó)"] == "solicitante"
    times = rep.approval_times(session).set_index("Referencia")
    assert times.loc[req.reference, "Horas radicación → decisión"] >= 0
    assert times.loc[req.reference, "Atendida"] is not None and pd.notna(times.loc[req.reference, "Horas totales"])


def test_movement_history_and_stock_analysis(session, base, people):
    jan, feb, _ = _history(session, base, people)
    h = rep.movement_history(session, None, None)
    assert len(h) == 4 and set(h["Tipo"]) == {"Entrada por orden de compra", "Salida"}
    ent = rep.movement_history(session, None, None, types=[int(MovementType.PO_RECEIPT)])
    assert len(ent) == 2 and ent["IVA"].sum() == 0
    a = rep.stock_analysis(session, jan.date(), date.today()).set_index("Código")
    assert a.loc["T-1", "Salidas del periodo"] == 8 and a.loc["T-1", "Existencia"] == 12
    assert a.loc["M-1", "Estado"] == "Agotado"
    # la rotación del reporte es la misma de requisiciones y OC (services.rotation), no una cifra propia
    from inventree_st.services.rotation import rotation_indicators

    r = rotation_indicators(session, [base["screw"].id])[base["screw"].id]
    assert a.loc["T-1", "Rotación 12 meses"] == pytest.approx(r["rotacion"])
    assert a.loc["T-1", "Antigüedad"] == r["antiguedad"] and a.loc["M-1", "Antigüedad"] == "Sin movimientos"


def test_exports_produce_files(session, base, people):
    _history(session, base, people)
    df = rep.kardex(session, None, None)
    xls = rep.to_excel({"Kardex": df}, "Kardex", "Todos")
    assert xls[:2] == b"PK" and len(pd.read_excel(__import__("io").BytesIO(xls), skiprows=3)) == len(df)
    pdf = rep.to_pdf(df, "Kardex → prueba", "Filtros: ninguno", totals={"Valor": "1.800"})
    assert pdf[:4] == b"%PDF"
    assert rep.to_pdf(pd.DataFrame(), "Vacío")[:4] == b"%PDF"


def test_exports_handle_missing_dates(session, base, people):
    """Requisiciones sin decisión tienen fechas vacías (NaT): la exportación no debe fallar."""
    rsvc.create_requisition_with_lines(session, "M", [dict(part_id=base["screw"].id, quantity=1)],
                                       user=people["requester"], cost_center_id=base["cc"].id)
    df = rep.requisitions_report(session)
    assert rep.to_pdf(df, "Requisiciones")[:4] == b"%PDF"
    assert rep.to_excel({"R": df})[:2] == b"PK"
