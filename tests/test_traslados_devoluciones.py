"""Traslados entre bodegas (TB-…) y devoluciones a almacén (DV-…)."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from inventree_st.services import ledger
from inventree_st.services import movements as msvc
from inventree_st.services import reports as rep
from inventree_st.services import returns as dsvc
from inventree_st.services import stock as stsvc
from inventree_st.services import transfers as tsvc
from inventree_st.services.common import PermissionDenied, ValidationError
from inventree_st.status import MovementType
from inventree_st.status import WarehouseDocStatus as W

from conftest import buy

D = Decimal


@pytest.fixture
def wh2(session, base):
    """Segunda bodega propia con un estante."""
    wh = stsvc.create_location(session, "Insumos operativos", is_warehouse=True)
    shelf = stsvc.create_location(session, "Estante 1", wh.id)
    return dict(wh=wh, shelf=shelf)


@pytest.fixture
def consig(session, base):
    wh = stsvc.create_location(session, "Consignación", is_warehouse=True, consignment_supplier_id=base["sup"].id)
    shelf = stsvc.create_location(session, "Estante C", wh.id)
    return dict(wh=wh, shelf=shelf)


def _stock(session, part_id, loc_id):
    return msvc.available_quantity(session, part_id, loc_id)


# ---------------------------------------------------------------- traslados
def test_traslado_mueve_existencias_y_conserva_el_valor(session, base, wh2, people):
    buy(session, base, 6, 100, base["a"].id)
    buy(session, base, 4, 130, base["b"].id)
    total_before = ledger.part_balance(session, base["screw"].id)
    tr = tsvc.create_transfer(session, source_id=base["wh"].id, destination_id=wh2["shelf"].id, agency="Bogotá",
                              user=people["operator"])
    assert tr.reference == "TB-0001" and tr.status == W.CREATED
    tsvc.add_line(session, tr, base["screw"].id, 5, user=people["operator"])
    tsvc.add_line(session, tr, base["screw"].id, 3, user=people["operator"])  # se suma al mismo renglón
    assert len(tr.lines) == 1 and tr.lines[0].quantity == 8
    assert _stock(session, base["screw"].id, wh2["wh"].id) == 0  # creado: todavía no mueve nada

    tsvc.process_transfer(session, tr, user=people["operator"])
    assert tr.status == W.PROCESSED and tr.movement.reference.startswith("TRA-")
    assert tr.movement.type == MovementType.TRANSFER
    assert _stock(session, base["screw"].id, base["wh"].id) == 2
    assert _stock(session, base["screw"].id, wh2["shelf"].id) == 8
    assert ledger.part_balance(session, base["screw"].id) == total_before  # el costo viaja: el valor no cambia
    assert sum(ln.value for ln in tr.movement.lines) == 0
    with pytest.raises(ValidationError, match="ya no se puede modificar"):
        tsvc.add_line(session, tr, base["screw"].id, 1, user=people["operator"])


def test_traslado_no_supera_lo_disponible(session, base, wh2):
    buy(session, base, 5, 100, base["a"].id)
    tr = tsvc.create_transfer(session, source_id=base["wh"].id, destination_id=wh2["wh"].id)
    with pytest.raises(ValidationError, match="tiene 5"):
        tsvc.add_line(session, tr, base["screw"].id, 6)
    tsvc.add_line(session, tr, base["screw"].id, 5)
    # entre agregar y procesar, otra salida consume parte del saldo: procesar vuelve a revisar y no mueve nada
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=2, location_id=base["a"].id)],
                       received_by="Taller", cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError, match="insuficiente"):
        tsvc.process_transfer(session, tr)
    assert tr.status == W.CREATED and _stock(session, base["screw"].id, wh2["wh"].id) == 0


def test_traslado_reglas_de_bodegas(session, base, wh2, consig, people):
    with pytest.raises(ValidationError, match="misma bodega"):
        tsvc.create_transfer(session, source_id=base["a"].id, destination_id=base["b"].id)
    with pytest.raises(ValidationError, match="consignación"):
        tsvc.create_transfer(session, source_id=base["wh"].id, destination_id=consig["shelf"].id)
    with pytest.raises(ValidationError, match="consignación"):
        tsvc.create_transfer(session, source_id=consig["wh"].id, destination_id=wh2["wh"].id)
    with pytest.raises(ValidationError, match="estructural"):
        tsvc.create_transfer(session, source_id=wh2["wh"].id, destination_id=base["wh"].id)
    with pytest.raises(ValidationError, match="futura"):
        tsvc.create_transfer(session, source_id=base["wh"].id, destination_id=wh2["wh"].id,
                             date=datetime.now() + timedelta(days=1))
    with pytest.raises(PermissionDenied):
        tsvc.create_transfer(session, source_id=base["wh"].id, destination_id=wh2["wh"].id, user=people["requester"])
    tr = tsvc.create_transfer(session, source_id=base["wh"].id, destination_id=wh2["wh"].id)
    with pytest.raises(ValidationError, match="al menos un artículo"):
        tsvc.process_transfer(session, tr)
    tsvc.cancel_transfer(session, tr)
    assert tr.status == W.CANCELLED


# ---------------------------------------------------------------- devoluciones
def _exit(session, base, qty, loc_id=None):
    return msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=qty,
                                             location_id=loc_id or base["a"].id)],
                              received_by="Taller", cost_center_id=base["cc"].id, work_order="OT7")


def test_devolucion_reingresa_al_costo_de_la_salida(session, base, wh2, people):
    buy(session, base, 10, 100, base["a"].id)
    out = _exit(session, base, 6)
    buy(session, base, 10, 400, base["a"].id)  # el promedio sube a 325: la devolución debe volver a 100
    ret = dsvc.create_return(session, exit_movement_id=out.id, agency="Bogotá", user=people["operator"])
    assert ret.reference == "DV-0001" and len(ret.lines) == 1 and ret.lines[0].quantity == 0
    assert ret.lines[0].location_id == base["a"].id  # destino por defecto: la bodega de la que salió
    ln = ret.lines[0]
    dsvc.update_return(session, ret, return_type="no_consumo", lines={ln.id: (2, wh2["shelf"].id)},
                       user=people["operator"])
    before = ledger.part_balance(session, base["screw"].id)
    dsvc.process_return(session, ret, user=people["operator"])
    assert ret.status == W.PROCESSED and ret.movement.reference.startswith("DEV-")
    assert ret.movement.cost_center_id == base["cc"].id and ret.movement.work_order == "OT7"
    assert _stock(session, base["screw"].id, wh2["shelf"].id) == 2
    assert ledger.part_balance(session, base["screw"].id) == (before[0] + 2, before[1] + 200)

    # el consumo del centro de costo queda neto de lo devuelto
    detail = rep.consumption_detail(session, date.today(), date.today(), cost_center_id=base["cc"].id)
    assert detail["Cantidad"].sum() == 4 and detail["Valor"].sum() == 400
    summary = rep.consumption_by_cost_center(detail)
    assert summary.iloc[0]["Salidas"] == 1

    # lo que queda por devolver: 4; la segunda devolución completa y cuadra el valor exacto de la salida
    ret2 = dsvc.create_return(session, exit_movement_id=out.id)
    with pytest.raises(ValidationError, match="quedan 4"):
        dsvc.update_return(session, ret2, return_type="no_consumo", lines={ret2.lines[0].id: (5, base["a"].id)})
    dsvc.update_return(session, ret2, return_type="no_consumo", lines={ret2.lines[0].id: (4, base["a"].id)})
    dsvc.process_return(session, ret2)
    assert sum(ln.value for ln in ret.movement.lines + ret2.movement.lines) == -sum(ln.value for ln in out.lines)
    assert out not in dsvc.returnable_exits(session)
    with pytest.raises(ValidationError, match="por completo"):
        dsvc.create_return(session, exit_movement_id=out.id)


def test_devolucion_reglas(session, base, consig, people):
    buy(session, base, 10, 100, base["a"].id)
    out = _exit(session, base, 3)
    ret = dsvc.create_return(session, exit_movement_id=out.id)
    lid = ret.lines[0].id
    with pytest.raises(ValidationError, match="mismo dueño"):
        dsvc.update_return(session, ret, return_type="no_consumo", lines={lid: (1, consig["shelf"].id)})
    with pytest.raises(ValidationError, match="al menos un artículo"):
        dsvc.process_return(session, ret)
    with pytest.raises(ValidationError, match="anterior a la salida"):
        dsvc.update_return(session, ret, return_type="no_consumo", date=out.date - timedelta(days=1))
    with pytest.raises(ValidationError, match="salida de almacén"):
        dsvc.create_return(session, exit_movement_id=None)
    with pytest.raises(PermissionDenied):
        dsvc.create_return(session, exit_movement_id=out.id, user=people["viewer"])
    dsvc.cancel_return(session, ret)
    assert ret.status == W.CANCELLED
    # una devolución anulada no cuenta como devuelta
    assert out in dsvc.returnable_exits(session)


def test_devolucion_en_consignacion_vuelve_a_costo_cero(session, base, consig):
    msvc.register_entry(session, [dict(part_id=base["screw"].id, quantity=5, location_id=consig["shelf"].id)],
                        supplier_id=base["sup"].id)
    out = _exit(session, base, 5, consig["shelf"].id)
    ret = dsvc.create_return(session, exit_movement_id=out.id)
    dsvc.update_return(session, ret, return_type="no_consumo", lines={ret.lines[0].id: (2, consig["wh"].id)})
    dsvc.process_return(session, ret)
    assert ret.movement.lines[0].value == 0
    assert _stock(session, base["screw"].id, consig["wh"].id) == 2
    # el consumo en consignación (lo que se legaliza) queda neto: 3
    det = rep.consumption_detail(session, date.today(), date.today(), consignment_only=True)
    assert det["Cantidad"].sum() == 3
