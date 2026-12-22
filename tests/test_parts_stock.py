from decimal import Decimal

import pytest

from inventree_st.models import StockItem
from inventree_st.services import parts as psvc
from inventree_st.services import stock as stsvc
from inventree_st.services.common import PermissionDenied, ValidationError, parse_serials
from inventree_st.status import StockHistoryCode as H
from inventree_st.status import StockStatus


def codes(item):
    return [t.code for t in item.tracking]


# ---------------------------------------------------------------- categorías y partes
def test_category_cycle_rejected(session, base):
    child = psvc.create_category(session, "Hija", base["cat"].id)
    with pytest.raises(ValidationError):
        psvc.update_category(session, base["cat"], parent_id=child.id)


def test_duplicate_category_name_same_level(session, base):
    with pytest.raises(ValidationError):
        psvc.create_category(session, "tornillería")  # raíz, sin distinguir mayúsculas


def test_ipn_unique_and_structural_category(session, base):
    with pytest.raises(ValidationError):
        psvc.create_part(session, name="Otro", IPN="t-1")
    s = psvc.create_category(session, "Estructural", structural=True)
    with pytest.raises(ValidationError):
        psvc.create_part(session, name="X", category_id=s.id)


def test_invalid_unit(session):
    with pytest.raises(ValidationError):
        psvc.create_part(session, name="X", units="parsecs")


def test_delete_category_moves_parts_to_parent(session, base):
    child = psvc.create_category(session, "Hija", base["cat"].id)
    p = psvc.create_part(session, name="En hija", category_id=child.id)
    psvc.delete_category(session, child)
    assert p.category_id == base["cat"].id


def test_search_includes_subcategories(session, base):
    child = psvc.create_category(session, "Hija", base["cat"].id)
    psvc.create_part(session, name="Arandela", category_id=child.id)
    names = [p.name for p in psvc.search_parts(session, category_id=base["cat"].id)]
    assert "Arandela" in names and "Tornillo" in names


# ---------------------------------------------------------------- existencias
def test_cannot_store_in_structural_location(session, base):
    with pytest.raises(ValidationError):
        stsvc.create_stock(session, base["screw"], 5, base["wh"].id)


def test_create_and_operations_keep_history(session, base):
    [it] = stsvc.create_stock(session, base["screw"], 100, base["a"].id, batch="L1")
    stsvc.add_stock(session, it, 20)
    stsvc.remove_stock(session, it, 50)
    stsvc.count_stock(session, it, 65)
    assert it.quantity == Decimal(65)
    assert codes(it) == [H.CREATED, H.STOCK_ADD, H.STOCK_REMOVE, H.STOCK_COUNT]
    assert it.tracking[-1].deltas["previous"] == "70"


def test_remove_more_than_available(session, base):
    [it] = stsvc.create_stock(session, base["screw"], 10, base["a"].id)
    with pytest.raises(ValidationError):
        stsvc.remove_stock(session, it, 11)
    assert it.quantity == 10


def test_partial_move_splits(session, base):
    [it] = stsvc.create_stock(session, base["screw"], 100, base["a"].id, batch="L1")
    moved = stsvc.move_stock(session, it, base["b"].id, quantity=30)
    assert moved.id != it.id and moved.parent_id == it.id
    assert (it.quantity, moved.quantity) == (Decimal(70), Decimal(30))
    assert moved.location_id == base["b"].id and moved.batch == "L1"
    # el hijo hereda la historia del padre y agrega sus propios eventos
    assert codes(moved)[0] == H.CREATED and H.SPLIT_FROM_PARENT in codes(moved) and codes(moved)[-1] == H.STOCK_MOVE
    assert H.SPLIT_CHILD_ITEM in codes(it)


def test_full_move_keeps_item(session, base):
    [it] = stsvc.create_stock(session, base["screw"], 10, base["a"].id)
    moved = stsvc.move_stock(session, it, base["b"].id)
    assert moved.id == it.id and it.location_id == base["b"].id


def test_serials_rules(session, base):
    with pytest.raises(ValidationError):  # parte no rastreable
        stsvc.create_stock(session, base["screw"], 2, base["a"].id, serials="1-2")
    with pytest.raises(ValidationError):  # cantidad no coincide
        stsvc.create_stock(session, base["motor"], 3, base["a"].id, serials="1-2")
    items = stsvc.create_stock(session, base["motor"], 2, base["a"].id, serials="1-2")
    assert [i.serial for i in items] == ["1", "2"] and all(i.quantity == 1 for i in items)
    with pytest.raises(ValidationError):  # serial repetido
        stsvc.create_stock(session, base["motor"], 1, base["a"].id, serials="2")
    with pytest.raises(ValidationError):
        stsvc.split_stock(session, items[0], Decimal("0.5"))
    with pytest.raises(ValidationError):
        stsvc.add_stock(session, items[0], 1)
    assert stsvc.next_serial(session, base["motor"]) == 3


def test_serialize_existing_stock(session, base):
    [it] = stsvc.create_stock(session, base["motor"], 5, base["a"].id)
    created = stsvc.serialize_stock(session, it, "10-12")
    assert it.quantity == 2 and [c.serial for c in created] == ["10", "11", "12"]
    assert all(c.parent_id == it.id for c in created)


def test_parse_serials():
    assert parse_serials("1-3, 7 A9") == ["1", "2", "3", "7", "A9"]
    with pytest.raises(ValidationError):
        parse_serials("1-3,2")
    with pytest.raises(ValidationError):
        parse_serials("1-3", expected=2)


def test_status_affects_availability(session, base):
    [it] = stsvc.create_stock(session, base["screw"], 10, base["a"].id)
    assert psvc.stock_totals(session)[base["screw"].id] == 10
    stsvc.change_status(session, it, StockStatus.QUARANTINED)
    assert psvc.stock_totals(session).get(base["screw"].id, 0) == 0
    assert [p.name for p, *_ in psvc.low_stock_parts(session)] == ["Tornillo"]


def test_trace_and_lineage(session, base):
    [it] = stsvc.create_stock(session, base["screw"], 100, base["a"].id, batch="LOTE-9")
    child = stsvc.split_stock(session, it, 10)
    grandchild = stsvc.split_stock(session, child, 4)
    found = stsvc.trace(session, "LOTE-9")
    assert {i.id for i in found} == {it.id, child.id, grandchild.id}
    anc, desc = stsvc.lineage(grandchild)
    assert [a.id for a in anc] == [child.id, it.id]
    assert {d.id for d in stsvc.lineage(it)[1]} == {child.id, grandchild.id}


def test_location_cycle_and_query_sublocations(session, base):
    with pytest.raises(ValidationError):
        stsvc.update_location(session, base["wh"], parent_id=base["a"].id)
    stsvc.create_stock(session, base["screw"], 1, base["a"].id)
    stsvc.create_stock(session, base["screw"], 2, base["b"].id)
    assert len(stsvc.query_stock(session, location_id=base["wh"].id)) == 2
    assert len(stsvc.query_stock(session, location_id=base["wh"].id, include_sublocations=False)) == 0


def test_permissions(session, base, people):
    with pytest.raises(PermissionDenied):
        stsvc.create_stock(session, base["screw"], 1, base["a"].id, user=people["viewer"])
    with pytest.raises(PermissionDenied):
        stsvc.create_stock(session, base["screw"], 1, base["a"].id, user=people["requester"])
    [it] = stsvc.create_stock(session, base["screw"], 1, base["a"].id, user=people["operator"])
    assert it.tracking[0].user == "operador"


def test_zero_quantity_item_kept_for_traceability(session, base):
    [it] = stsvc.create_stock(session, base["screw"], 5, base["a"].id)
    stsvc.remove_stock(session, it, 5)
    session.flush()
    assert session.get(StockItem, it.id) is not None
    assert stsvc.query_stock(session, part_id=base["screw"].id) == []
