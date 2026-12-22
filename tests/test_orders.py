
import pytest

from conftest import req_line
from inventree_st.services import companies as csvc
from inventree_st.services import parts as psvc
from inventree_st.services import purchasing as posvc
from inventree_st.services import requisitions as rsvc
from inventree_st.services.common import PermissionDenied, ValidationError
from inventree_st.status import PurchaseOrderStatus, RequisitionStatus
from inventree_st.status import StockHistoryCode as H


# ---------------------------------------------------------------- compras
def test_purchase_order_flow_with_pack_conversion(session, base):
    po = posvc.create_purchase_order(session, base["sup"], destination_id=base["a"].id)
    assert po.reference == "OC-0001"
    line = posvc.add_line(session, po, base["sp"], 3,  # 3 cajas x100
                          requisition_line_id=req_line(session, base["screw"], 300))
    assert line.purchase_price == 5000  # toma el costo base
    with pytest.raises(ValidationError):  # no se recibe sin emitir
        posvc.receive_line(session, line, 1)
    posvc.place_order(session, po)
    assert psvc.on_order_totals(session)[base["screw"].id] == 300
    items = posvc.receive_line(session, line, 1, batch="F-77")
    assert items[0].quantity == 100 and items[0].purchase_price == 50  # 5000 / 100
    assert items[0].purchase_order_id == po.id and items[0].tracking[0].code == H.RECEIVED_AGAINST_PURCHASE_ORDER
    assert po.status == PurchaseOrderStatus.PLACED
    with pytest.raises(ValidationError):  # sobre-recepción bloqueada
        posvc.receive_line(session, line, 3)
    posvc.receive_line(session, line, 2)
    assert po.status == PurchaseOrderStatus.COMPLETE  # auto-completa
    assert psvc.stock_totals(session)[base["screw"].id] == 300


def test_supplier_part_must_match_order_supplier(session, base):
    other = csvc.create_company(session, name="Otro", is_supplier=True)
    po = posvc.create_purchase_order(session, other)
    with pytest.raises(ValidationError):
        posvc.add_line(session, po, base["sp"], 1, requisition_line_id=req_line(session, base["screw"], 100))


def test_receive_serialized(session, base):
    po = posvc.create_purchase_order(session, base["sup"])
    line = posvc.add_line(session, po, base["sp_motor"], 2, requisition_line_id=req_line(session, base["motor"], 2))
    posvc.place_order(session, po)
    with pytest.raises(ValidationError):
        posvc.receive_line(session, line, 2, base["a"].id, serials="1")
    items = posvc.receive_line(session, line, 2, base["a"].id, serials="A1 A2")
    assert [i.serial for i in items] == ["A1", "A2"]


def test_cannot_edit_placed_order(session, base):
    po = posvc.create_purchase_order(session, base["sup"])
    line = posvc.add_line(session, po, base["sp"], 1, requisition_line_id=req_line(session, base["screw"], 100))
    posvc.place_order(session, po)
    with pytest.raises(ValidationError):
        posvc.add_line(session, po, base["sp"], 1, requisition_line_id=req_line(session, base["screw"], 100))
    with pytest.raises(ValidationError):
        posvc.remove_line(session, line)


def test_complete_with_pending_requires_force(session, base):
    po = posvc.create_purchase_order(session, base["sup"])
    posvc.add_line(session, po, base["sp"], 2, requisition_line_id=req_line(session, base["screw"], 200))
    posvc.place_order(session, po)
    with pytest.raises(ValidationError):
        posvc.complete_order(session, po)
    posvc.complete_order(session, po, force=True)
    assert po.status == PurchaseOrderStatus.COMPLETE


# ---------------------------------------------------------------- requisiciones
def _submitted(session, base, people):
    r = rsvc.create_requisition(session, "Mantenimiento", user=people["requester"], cost_center_id=base["cc"].id)
    rsvc.add_requisition_line(session, r, base["screw"], 250, user=people["requester"])
    rsvc.add_requisition_line(session, r, base["motor"], 2, user=people["requester"])
    rsvc.submit_requisition(session, r, user=people["requester"])
    return r


def test_requisition_full_flow(session, base, people):
    r = _submitted(session, base, people)
    assert r.reference == "REQ-0001" and r.status == RequisitionStatus.SUBMITTED
    assert rsvc.pending_for_approval(session) == [r]
    with pytest.raises(ValidationError):
        rsvc.approve_requisition(session, r, user=people["operator"])
    rsvc.approve_requisition(session, r, user=people["manager"])
    rsvc.approve_requisition(session, r, "OK presupuesto", user=people["approver"])
    assert r.decided_by == "aprobador" and r.decided_at is not None and r.status == RequisitionStatus.APPROVED
    po = rsvc.create_order_from_requisition_lines(
        session, base["sup"].id, [dict(requisition_line_id=ln.id, supplier_part_id=sp)
                                  for ln, sp in zip(r.lines, (base["sp"].id, base["sp_motor"].id))],
        destination_id=base["a"].id, user=people["operator"])
    assert r.status == RequisitionStatus.CLOSED
    lines = {ln.supplier_part_id: ln for ln in po.lines}
    assert lines[base["sp"].id].quantity == 3  # 250 und → 3 cajas x100 (hacia arriba)
    assert lines[base["sp_motor"].id].quantity == 2
    assert all(ln.requisition_line.requisition_id == r.id for ln in po.lines)
    assert rsvc.purchase_orders_of(r) == [po]


def test_requisition_only_owner_edits_and_viewer_cannot_request(session, base, people):
    with pytest.raises(PermissionDenied):
        rsvc.create_requisition(session, "X", user=people["viewer"], cost_center_id=base["cc"].id)
    r = rsvc.create_requisition(session, "X", user=people["requester"], cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError):
        rsvc.add_requisition_line(session, r, base["screw"], 1, user=people["operator"])
    with pytest.raises(ValidationError):
        rsvc.submit_requisition(session, r, user=people["requester"])  # sin líneas


def test_demo_seed_loads(session):
    from inventree_st.seed import load_demo_data

    load_demo_data(session, with_demo_users=True)
    with pytest.raises(ValueError):
        load_demo_data(session)


def test_add_line_by_article_code_creates_supplier_reference(session, base):
    """Hei (10-dic): al hacer la OC no aparecían los códigos sin referencia del proveedor cargada."""
    other = csvc.create_company(session, name="Proveedor 2", is_supplier=True)
    po = posvc.create_purchase_order(session, other)
    line = posvc.add_part_line(session, po, base["screw"], 7, purchase_price=10,
                               requisition_line_id=req_line(session, base["screw"], 7))
    sp = line.supplier_part
    assert sp.supplier_id == other.id and sp.part_id == base["screw"].id and sp.SKU == "T-1" and sp.pack_quantity == 1
    # la segunda vez reutiliza la misma referencia
    again = posvc.add_part_line(session, po, base["screw"], 3, requisition_line_id=req_line(session, base["screw"], 3))
    assert again.supplier_part_id == sp.id and len(po.lines) == 2
    # con referencia ya cargada (empaque de 1 primero), se usa esa
    po2 = posvc.create_purchase_order(session, base["sup"])
    assert posvc.add_part_line(session, po2, base["screw"], 1, requisition_line_id=req_line(session, base["screw"], 1)
                               ).supplier_part_id == base["sp_unit"].id
