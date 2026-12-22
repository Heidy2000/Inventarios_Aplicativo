"""Requisiciones y órdenes de servicio (separadas de las de elementos, como en el ERP de Área Limpia)."""

from datetime import date
from decimal import Decimal

import pytest

from inventree_st.services import companies as csvc
from inventree_st.services import costcenters as ccsvc
from inventree_st.services import movements as msvc
from inventree_st.services import parts as psvc
from inventree_st.services import purchasing as posvc
from inventree_st.services import requisitions as rsvc
from inventree_st.services.common import ValidationError
from conftest import req_line, approve_both
from inventree_st.status import PurchaseOrderStatus, RequisitionStatus

D = Decimal


@pytest.fixture
def svc(session, base):
    part = psvc.create_part(session, name="Mano de obra mecánico externo", IPN="93054382807", virtual=True)
    sp = csvc.create_supplier_part(session, part, base["sup"], "MO-EXT", base_cost=80000)
    return dict(part=part, sp=sp)


def test_service_requisition_kind_rules(session, base, people, svc):
    with pytest.raises(ValidationError, match="requisición de servicios"):
        rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=svc["part"].id, quantity=1)],
                                           user=people["requester"], cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError, match="requisición de elementos"):
        rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=base["screw"].id, quantity=1)],
                                           kind="servicios", user=people["requester"], cost_center_id=base["cc"].id)


def test_service_flow_to_order_and_receipt(session, base, people, svc):
    veh = ccsvc.create_cost_center(session, "FUZ198", "Carga lateral", kind="vehiculo")
    req = rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=svc["part"].id, quantity=2)],
                                             kind="servicios", submit=True, user=people["requester"],
                                             cost_center_id=veh.id)
    approve_both(session, req, people)
    # no se atiende desde el almacén
    with pytest.raises(ValidationError, match="orden de servicio"):
        msvc.register_exit(session, [dict(part_id=svc["part"].id, quantity=1, location_id=base["wh"].id,
                                          requisition_line_id=req.lines[0].id)],
                           received_by="Ana", requisition_id=req.id)
    os_ = rsvc.create_order_from_requisition_lines(
        session, svc["sp"].supplier_id, [dict(requisition_line_id=req.lines[0].id, supplier_part_id=svc["sp"].id)],
        user=people["operator"])
    assert os_.order_type == "servicio" and os_.reference.startswith("OS-")
    # una orden de servicio no admite elementos, ni una de compra servicios
    with pytest.raises(ValidationError, match="orden de compra"):
        posvc.add_line(session, os_, base["sp_unit"], 1, requisition_line_id=req_line(session, base["screw"], 1))
    oc = posvc.create_purchase_order(session, base["sup"])
    with pytest.raises(ValidationError, match="orden de servicio"):
        posvc.add_line(session, oc, svc["sp"], 1, requisition_line_id=req_line(session, svc["part"], 1))
    # la orden ya pidió todo (requisición Cerrada en OC): no se puede pedir otra vez la misma línea
    assert req.status == RequisitionStatus.CLOSED
    with pytest.raises(ValidationError, match="solo se compra lo de requisiciones aprobadas"):
        posvc.add_line(session, os_, svc["sp"], 1, requisition_line_id=req.lines[0].id)
    posvc.place_order(session, os_)
    line = os_.lines[0]
    rec = posvc.receive_service(session, line, 1, received_by="Jefe de taller", user=people["operator"])
    assert rec.cost_center_id == veh.id and line.received == 1 and os_.status == PurchaseOrderStatus.PLACED
    with pytest.raises(ValidationError, match="pendientes"):
        posvc.receive_service(session, line, 5, received_by="Jefe de taller", user=people["operator"])
    posvc.receive_service(session, line, 1, received_by="Jefe de taller", received_on=date.today(),
                          user=people["operator"])
    assert os_.status == PurchaseOrderStatus.COMPLETE and req.status == RequisitionStatus.FULFILLED
    # toda orden de servicio sale de una requisición aprobada
    os2 = posvc.create_purchase_order(session, base["sup"], order_type="servicio")
    with pytest.raises(ValidationError, match="requisición aprobada"):
        posvc.add_line(session, os2, svc["sp"], 1)


def test_service_receipts_report(session, base, people, svc):
    from inventree_st.services import reports as rep

    os_ = posvc.create_purchase_order(session, base["sup"], order_type="servicio")
    ln = posvc.add_line(session, os_, svc["sp"], 2, purchase_price=80000,
                        requisition_line_id=req_line(session, svc["part"], 2))
    ln.requisition_line.requisition.cost_center_id = base["cc"].id  # el costo va al centro de la requisición
    posvc.place_order(session, os_)
    posvc.receive_service(session, ln, 2, received_by="Ana", user=people["operator"])
    df = rep.service_receipts(session, date.today(), date.today())
    assert len(df) == 1 and df.loc[0, "Valor antes de IVA"] == 160000 and df.loc[0, "Centro de costo"] == "DB010600"
