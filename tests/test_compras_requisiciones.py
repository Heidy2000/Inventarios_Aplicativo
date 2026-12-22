"""Regla de Área Limpia (13 y 14-dic-2026): toda orden de compra o de servicio sale de una requisición aprobada.

Única excepción: la OC de conciliación que crea la legalización mensual de la consignación.
"""

from datetime import date
from decimal import Decimal

import pytest

from conftest import buy, approve_both
from inventree_st.services import companies as csvc
from inventree_st.services import consignment as cons
from inventree_st.services import movements as msvc
from inventree_st.services import procurement as prc
from inventree_st.services import purchasing as posvc
from inventree_st.services import requisitions as rsvc
from inventree_st.services import stock as stsvc
from inventree_st.services.common import ValidationError
from inventree_st.status import PurchaseOrderStatus as POS
from inventree_st.status import RequisitionStatus as R

D = Decimal


def approved(session, base, people, part, qty):
    req = rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=part.id, quantity=qty)],
                                             submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    approve_both(session, req, people)
    return req


def test_sin_requisicion_no_hay_orden(session, base, people):
    po = posvc.create_purchase_order(session, base["sup"])
    with pytest.raises(ValidationError, match="requisición aprobada"):
        posvc.add_line(session, po, base["sp_unit"], 1, user=people["operator"])
    # una requisición sin aprobar tampoco sirve
    draft = rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=base["screw"].id, quantity=5)],
                                               user=people["requester"], cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError, match="solo se compra lo de requisiciones aprobadas"):
        posvc.add_line(session, po, base["sp_unit"], 1, requisition_line_id=draft.lines[0].id, user=people["operator"])


def test_solo_lo_pendiente_redondeado_al_empaque_y_mismo_articulo(session, base, people):
    req = approved(session, base, people, base["screw"], 3)
    po = posvc.create_purchase_order(session, base["sup"])
    rl = req.lines[0].id
    with pytest.raises(ValidationError, match="mismo artículo"):
        posvc.add_line(session, po, base["sp_motor"], 1, requisition_line_id=rl, user=people["operator"])
    with pytest.raises(ValidationError, match="hasta 1 empaques de 100"):  # 3 tornillos = 1 caja de 100
        posvc.add_line(session, po, base["sp"], 2, requisition_line_id=rl, user=people["operator"])
    posvc.add_line(session, po, base["sp"], 1, requisition_line_id=rl, user=people["operator"])
    assert prc.to_purchase_by_line(session, req)[rl] == 0


def test_convertir_otra_vez_no_duplica_lo_pedido(session, base, people):
    """H14: antes, 10 requeridas → OC por 10 → entrega de 2 desde bodega → se podía convertir otra vez por 8."""
    buy(session, base, 5, 100)  # existencia para entregar
    req = approved(session, base, people, base["screw"], 10)
    rl = req.lines[0].id
    rsvc.create_order_from_requisition_lines(
        session, base["sup"].id, [dict(requisition_line_id=rl, supplier_part_id=base["sp_unit"].id)],
        user=people["operator"])
    assert req.status == R.CLOSED  # todo lo aprobado quedó en una orden
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=2, location_id=base["a"].id)],
                       requisition_id=req.id, received_by="Ana", user=people["operator"])
    assert req.status == R.CLOSED and prc.purchasable_lines(session) == []
    with pytest.raises(ValidationError, match="solo se compra lo de requisiciones aprobadas"):
        rsvc.create_order_from_requisition_lines(
            session, base["sup"].id, [dict(requisition_line_id=rl, supplier_part_id=base["sp_unit"].id)],
            user=people["operator"])


def test_lo_recibido_y_entregado_no_se_cuenta_dos_veces(session, base, people):
    req = approved(session, base, people, base["screw"], 10)
    rl = req.lines[0].id
    po = rsvc.create_order_from_requisition_lines(
        session, base["sup"].id, [dict(requisition_line_id=rl, supplier_part_id=base["sp_unit"].id, quantity=4)],
        user=people["operator"])
    assert prc.coverage(session, [rl])[rl]["por_comprar"] == 6 and req.status == R.ORDERED
    posvc.place_order(session, po, user=people["operator"])
    msvc.register_entry(session, [dict(po_line_id=po.lines[0].id, quantity=4, location_id=base["a"].id,
                                       list_price=100)], purchase_order_id=po.id, invoice_number="F-1",
                        invoice_date=date.today(), user=people["operator"])
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=4, location_id=base["a"].id)],
                       requisition_id=req.id, received_by="Ana", user=people["operator"])
    cov = prc.coverage(session, [rl])[rl]
    assert (cov["entregado"], cov["pedido"], cov["por_comprar"]) == (4, 4, 6)


def test_bandeja_reune_varias_requisiciones_en_una_orden(session, base, people):
    r1 = approved(session, base, people, base["screw"], 3)
    r2 = approved(session, base, people, base["screw"], 5)
    tray = prc.purchasable_lines(session)
    assert [(ln.requisition_id, c["por_comprar"]) for ln, c in tray] == [(r1.id, 3), (r2.id, 5)]
    po = rsvc.create_order_from_requisition_lines(
        session, base["sup"].id, [dict(requisition_line_id=r.lines[0].id) for r in (r1, r2)], user=people["operator"])
    # sin referencia elegida usa la del proveedor de menor empaque (por unidad) y pide lo pendiente
    assert [(ln.supplier_part_id, ln.quantity) for ln in po.lines] == [(base["sp_unit"].id, 3), (base["sp_unit"].id, 5)]
    assert r1.status == r2.status == R.CLOSED and prc.purchasable_lines(session) == []
    assert "Desde " + r1.reference in po.description


def test_orden_cancelada_vuelve_a_la_bandeja(session, base, people):
    req = approved(session, base, people, base["screw"], 7)
    po = rsvc.create_order_from_requisition_lines(session, base["sup"].id,
                                                  [dict(requisition_line_id=req.lines[0].id)], user=people["operator"])
    assert req.status == R.CLOSED
    with pytest.raises(ValidationError, match="ya no se puede anular"):  # cerrada en OC
        rsvc.cancel_requisition(session, req, "Ya no se necesita", user=people["requester"])
    posvc.cancel_order(session, po, user=people["operator"])
    assert po.status == POS.CANCELLED and req.status == R.APPROVED
    assert prc.to_purchase_by_line(session, req)[req.lines[0].id] == 7
    rsvc.cancel_requisition(session, req, "Ya no se necesita", user=people["requester"])  # sin órdenes abiertas
    assert req.status == R.CANCELLED and req.cancelled_by == "solicitante" and req.cancel_reason


def test_no_mezcla_elementos_y_servicios(session, base, people):
    from inventree_st.services import parts as psvc

    svc = psvc.create_part(session, name="Mano de obra", IPN="9305-1", virtual=True)
    csvc.create_supplier_part(session, svc, base["sup"], "MO", base_cost=1000)
    rs = rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=svc.id, quantity=1)],
                                            kind="servicios", submit=True, user=people["requester"],
                                            cost_center_id=base["cc"].id)
    approve_both(session, rs, people)
    re_ = approved(session, base, people, base["screw"], 1)
    with pytest.raises(ValidationError, match="no mezcla"):
        rsvc.create_order_from_requisition_lines(
            session, base["sup"].id, [dict(requisition_line_id=rs.lines[0].id),
                                      dict(requisition_line_id=re_.lines[0].id)], user=people["operator"])
    os_ = rsvc.create_order_from_requisition_lines(session, base["sup"].id,
                                                   [dict(requisition_line_id=rs.lines[0].id)], user=people["operator"])
    assert os_.order_type == "servicio" and os_.reference.startswith("OS-")


def test_legalizacion_crea_la_oc_de_conciliacion(session, base, people):
    wh = stsvc.create_location(session, "Consignación", is_warehouse=True, consignment_supplier_id=base["sup"].id)
    msvc.register_entry(session, [dict(part_id=base["screw"].id, quantity=10, location_id=wh.id)],
                        supplier_id=base["sup"].id)
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=4, location_id=wh.id)],
                       received_by="Ana", cost_center_id=base["cc"].id)
    today = date.today()
    st = cons.register_settlement(session, base["sup"].id, cons.period_of(today.year, today.month),
                                  invoice_number="SC-1", invoice_date=today,
                                  prices={base["screw"].id: dict(list_price=100, discount_pct=10)},
                                  user=people["operator"])
    po = st.purchase_order
    assert po.order_type == posvc.CONCILIATION and po.status == POS.COMPLETE and po.supplier_reference == "SC-1"
    assert [(ln.quantity, ln.received, ln.purchase_price, ln.requisition_line_id) for ln in po.lines] == \
        [(4, 4, D("90.0000"), None)]
    # no se recibe como mercancía ni se crea a mano para un proveedor sin consignación
    with pytest.raises(ValidationError):
        posvc.receive_line(session, po.lines[0], 1)
    other = csvc.create_company(session, name="Ferretería", is_supplier=True)
    with pytest.raises(ValidationError, match="no tiene bodegas de consignación"):
        posvc.create_purchase_order(session, other, order_type=posvc.CONCILIATION)
