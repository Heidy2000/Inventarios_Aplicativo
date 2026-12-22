"""Rotación y antigüedad a 12 meses (metodología del tablero Inventarios ALDC) sobre el libro de movimientos."""

from datetime import date, datetime

import pytest

from inventree_st.services import movements as msvc
from inventree_st.services import rotation as rot

from conftest import buy


def test_without_movements_everything_is_sin_movimientos(session, base):
    ind = rot.rotation_indicators(session, [base["screw"].id, base["motor"].id])
    assert {v["antiguedad"] for v in ind.values()} == {rot.AGE_NONE}
    assert all(v["rotacion"] is None and v["dias_rotacion"] is None for v in ind.values())


def test_old_stock_with_little_consumption_is_older_than_12_months(session, base):
    """Enero del año pasado: entra 10 a 100. Febrero: entra 10 a 200 y salen 5. Este mes: salen 3.

    La ventana son los últimos 12 meses (hay más de 12 disponibles): 11 cierres a 2.250 y el de este mes a 1.800.
    """
    y = date.today().year - 1
    buy(session, base, 10, 100, movement_date=datetime(y, 1, 15, 9))
    buy(session, base, 10, 200, movement_date=datetime(y, 2, 10, 9))
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=5, location_id=base["wh"].id)],
                       received_by="Ana", movement_date=datetime(y, 2, 15, 9), cost_center_id=base["cc"].id)
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=3, location_id=base["wh"].id)],
                       received_by="Ana", cost_center_id=base["cc"].id)
    ind = rot.rotation_indicators(session, [base["screw"].id, base["motor"].id])
    t = ind[base["screw"].id]
    assert t["meses"] == 12
    assert t["inventario_promedio"] == pytest.approx((11 * 2250 + 1800) / 12)
    assert t["cmv"] == pytest.approx(450)  # 3 unidades a costo promedio 150; la salida de febrero quedó fuera
    assert t["rotacion"] == pytest.approx(450 / 2212.5)
    assert t["dias_rotacion"] == pytest.approx(360 / (450 / 2212.5))
    assert t["antiguedad"] == rot.AGE_12
    assert t["ultima_entrada"] == date(y, 2, 10) and t["dias_ultima_entrada"] == (date.today() - date(y, 2, 10)).days
    assert ind[base["motor"].id]["antiguedad"] == rot.AGE_NONE


def test_recent_item_uses_only_its_months(session, base):
    """Primer stock este mes: la ventana es solo este mes. Entra 10 a 100 y salen 4 → días = 30 ÷ (400/600)."""
    buy(session, base, 10, 100)
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=4, location_id=base["wh"].id)],
                       received_by="Ana", cost_center_id=base["cc"].id)
    t = rot.rotation_indicators(session, [base["screw"].id])[base["screw"].id]
    assert t["meses"] == 1 and t["inventario_promedio"] == pytest.approx(600) and t["cmv"] == pytest.approx(400)
    assert t["dias_rotacion"] == pytest.approx(45)
    assert t["antiguedad"] == rot.AGE_0_3


def test_stock_without_consumption_ages_by_months_since_first_stock(session, base):
    """Sin consumo: la antigüedad sale de los meses desde el primer stock (aquí 8 meses → 7 a 12)."""
    today = date.today()
    first = today.year * 12 + today.month - 7  # 8 meses contando el actual
    y, m = (first - 1) // 12, (first - 1) % 12 + 1
    buy(session, base, 5, 100, movement_date=datetime(y, m, 5, 9))
    t = rot.rotation_indicators(session, [base["screw"].id])[base["screw"].id]
    assert t["cmv"] == 0 and t["rotacion"] == 0 and t["dias_rotacion"] is None
    assert t["antiguedad"] == rot.AGE_7_12


def test_empty_list(session):
    assert rot.rotation_indicators(session, []) == {}
