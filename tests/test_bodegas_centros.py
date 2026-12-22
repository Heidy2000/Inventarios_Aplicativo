"""Bodegas propias y en consignación, centros de costo y reportes de consumo (fase 2, Área Limpia)."""

from datetime import date
from decimal import Decimal

import pytest

from inventree_st.services import companies as csvc
from inventree_st.services import costcenters as ccsvc
from inventree_st.services import ledger
from inventree_st.services import movements as msvc
from inventree_st.services import purchasing as posvc
from inventree_st.services import reports as rep
from inventree_st.services import requisitions as rsvc
from inventree_st.services import stock as stsvc
from inventree_st.services import warehouses as whsvc
from inventree_st.services.common import ValidationError

from conftest import buy, req_line, approve_both

D = Decimal


@pytest.fixture
def consig(session, base):
    """Bodega en consignación del proveedor base, con un estante."""
    wh = stsvc.create_location(session, "Consignación Proveedor 1", is_warehouse=True,
                               consignment_supplier_id=base["sup"].id)
    shelf = stsvc.create_location(session, "Estante 1", wh.id)
    return dict(wh=wh, shelf=shelf)


def _entry(session, base, loc_id, qty, cost):
    if whsvc.is_consignment(session, loc_id):
        return msvc.register_entry(session, [dict(part_id=base["screw"].id, quantity=qty, location_id=loc_id)],
                                   supplier_id=base["sup"].id)
    return buy(session, base, qty, cost, loc_id)


def test_warehouse_of_and_ownership(session, base, consig):
    assert whsvc.warehouse_of(session, base["a"].id).id == base["wh"].id  # sin marca: la raíz de la rama
    assert whsvc.warehouse_of(session, consig["shelf"].id).id == consig["wh"].id
    assert whsvc.is_consignment(session, consig["shelf"].id) and not whsvc.is_consignment(session, base["a"].id)


def test_consignment_rules_on_locations(session, base, consig):
    with pytest.raises(ValidationError, match="bodega"):
        stsvc.create_location(session, "X", consignment_supplier_id=base["sup"].id)
    _entry(session, base, consig["shelf"].id, 5, 100)
    with pytest.raises(ValidationError, match="existencias"):  # cambiar el dueño con mercancía adentro
        stsvc.update_location(session, consig["wh"], consignment_supplier_id=None)


def test_consignment_is_zero_cost_and_outside_own_average(session, base, consig):
    _entry(session, base, base["a"].id, 10, 100)
    mv = _entry(session, base, consig["shelf"].id, 20, 999)
    assert mv.lines[0].unit_cost == 0 and mv.lines[0].value == 0 and mv.lines[0].tax_amount == 0
    assert ledger.average_cost(session, base["screw"].id) == 100  # la consignación no diluye el promedio
    assert ledger.part_balance(session, base["screw"].id) == (D(10), D(1000))
    out = msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=4, location_id=consig["wh"].id)],
                             received_by="Taller", cost_center_id=base["cc"].id)
    assert out.lines[0].value == 0 and ledger.part_balance(session, base["screw"].id) == (D(10), D(1000))
    inv = rep.current_inventory(session)
    row = inv[inv["Código"] == "T-1"].iloc[0]
    assert row["Existencia"] == 26 and row["En consignación"] == 16 and row["Valor"] == 1000
    by_loc = rep.current_inventory(session, by_location=True)
    assert set(by_loc["Propiedad"]) == {"Propia", "Consignación"}
    assert by_loc[by_loc["Propiedad"] == "Consignación"]["Valor"].sum() == 0


def test_no_transfer_between_own_and_consignment(session, base, consig):
    _entry(session, base, base["a"].id, 10, 100)
    [item] = stsvc.query_stock(session, part_id=base["screw"].id)
    with pytest.raises(ValidationError, match="consignación"):
        stsvc.move_stock(session, item, consig["shelf"].id)


def test_exit_requires_origin_and_cost_center(session, base):
    _entry(session, base, base["a"].id, 10, 100)
    with pytest.raises(ValidationError, match="bodega"):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=1)], received_by="A",
                           cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError, match="centro de costo"):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=1, location_id=base["a"].id)],
                           received_by="A")


def test_cost_center_master_rules(session, base):
    with pytest.raises(ValidationError, match="Ya existe"):
        ccsvc.create_cost_center(session, "db010600", "Duplicado")
    veh = ccsvc.create_cost_center(session, "fuz198", "Carga lateral", "vehiculo", area_id=base["cc"].id)
    assert veh.code == "FUZ198" and veh.area.id == base["cc"].id
    with pytest.raises(ValidationError, match="Área"):
        ccsvc.create_cost_center(session, "X1", "X", "vehiculo", area_id=veh.id)
    with pytest.raises(ValidationError, match="pertenecen"):
        ccsvc.update_cost_center(session, base["cc"], kind="otro")


def test_requisition_needs_active_cost_center_and_exit_inherits_it(session, base, people, consig):
    with pytest.raises(ValidationError, match="obligatorio"):
        rsvc.create_requisition(session, "Mantenimiento", user=people["requester"])
    veh = ccsvc.create_cost_center(session, "FUZ198", "Carga lateral", "vehiculo", area_id=base["cc"].id)
    off = ccsvc.create_cost_center(session, "OLD1", "Inactivo", active=False)
    with pytest.raises(ValidationError, match="inactivo"):
        rsvc.create_requisition(session, "Mantenimiento", cost_center_id=off.id, user=people["requester"])
    _entry(session, base, base["a"].id, 10, 100)
    _entry(session, base, consig["shelf"].id, 10, 0)
    req = rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=base["screw"].id, quantity=6)],
                                             cost_center_id=veh.id, work_order="OT2128", submit=True,
                                             user=people["requester"])
    approve_both(session, req, people)
    mv1 = msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=2, location_id=base["a"].id)],
                             requisition_id=req.id, received_by="Julio", user=people["operator"])
    mv2 = msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=3, location_id=consig["wh"].id)],
                             requisition_id=req.id, received_by="Julio", user=people["operator"])
    assert mv1.cost_center_id == veh.id and mv1.work_order == "OT2128" and mv2.cost_center_id == veh.id

    detail = rep.consumption_detail(session, date.today(), date.today())
    assert list(detail["Documento"]) == [mv1.reference, mv2.reference]
    assert set(detail["Centro de costo"]) == {"FUZ198"} and set(detail["Área"]) == {"Staf Mantenimiento"}
    summary = rep.consumption_by_cost_center(detail)
    assert summary.iloc[0]["Unidades"] == 5 and summary.iloc[0]["Unidades en consignación"] == 3
    assert summary.iloc[0]["Valor"] == 200  # solo lo propio tiene costo

    cons = rep.consumption_detail(session, date.today(), date.today(), consignment_only=True)
    assert list(cons["Documento"]) == [mv2.reference] and cons.iloc[0]["Proveedor consignación"] == "Proveedor 1"
    by_sup = rep.consumption_detail(session, None, None, supplier_id=base["sup"].id)
    assert len(by_sup) == 1
    total = rep.consignment_summary(cons)
    assert total.iloc[0]["Cantidad"] == 3 and total.iloc[0]["Código"] == "T-1"


def test_old_draft_without_cost_center_cannot_be_submitted(session, base, people):
    req = rsvc.create_requisition(session, "Mantenimiento", cost_center_id=base["cc"].id, user=people["requester"])
    rsvc.add_requisition_line(session, req, base["screw"], 1, user=people["requester"])
    req.cost_center_id = None  # como un borrador creado antes de que fuera obligatorio
    with pytest.raises(ValidationError, match="obligatorio"):
        rsvc.submit_requisition(session, req, user=people["requester"])
    rsvc.set_requisition_header(session, req, cost_center_id=base["cc"].id, work_order="OT1",
                                user=people["requester"])
    rsvc.submit_requisition(session, req, user=people["requester"])


def test_consignment_entry_rules(session, base, consig):
    other = csvc.create_company(session, name="Otro proveedor", is_supplier=True)
    line = dict(part_id=base["screw"].id, quantity=2, location_id=consig["shelf"].id)
    with pytest.raises(ValidationError, match="debe ser de ese proveedor"):
        msvc.register_entry(session, [line], supplier_id=other.id)
    # sin OC ni precio: entra a costo cero
    mv = msvc.register_entry(session, [line], supplier_id=base["sup"].id)
    assert mv.lines[0].value == 0 and mv.lines[0].list_price is None
    # un documento no mezcla bodegas propias y de consignación
    po = posvc.create_purchase_order(session, base["sup"])
    pol = posvc.add_line(session, po, base["sp_unit"], 5, requisition_line_id=req_line(session, base["screw"], 5))
    posvc.place_order(session, po)
    with pytest.raises(ValidationError, match="mezclar"):
        msvc.register_entry(session, [dict(po_line_id=pol.id, quantity=1, location_id=base["a"].id, list_price=10),
                                      dict(po_line_id=pol.id, quantity=1, location_id=consig["shelf"].id)],
                            purchase_order_id=po.id, invoice_number="F-1", invoice_date=date.today())


def test_entry_shows_requisition_through_purchase_order(session, base, people):
    req = rsvc.create_requisition_with_lines(session, "Mantenimiento", [dict(part_id=base["screw"].id, quantity=4)],
                                             submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    approve_both(session, req, people)
    pol = posvc.add_line(session, posvc.create_purchase_order(session, base["sup"]), base["sp_unit"], 4,
                         requisition_line_id=req.lines[0].id)
    posvc.place_order(session, pol.order)
    mv = msvc.register_entry(session, [dict(po_line_id=pol.id, quantity=4, location_id=base["a"].id, list_price=10,
                                            discount_pct=5)], purchase_order_id=pol.order.id, invoice_number="F-7",
                             invoice_date=date.today())
    detail = rep.movement_detail(session, mv)
    assert detail.loc[0, "Requisición"] == req.reference and detail.loc[0, "Descuento %"] == 5
    assert detail.loc[0, "Costo unitario neto"] == 9.5


def test_accounting_center_and_purchase_type(session, base):
    area = ccsvc.create_cost_center(session, "db010501", "Recolección domiciliaria", accounting_code="db010501")
    veh = ccsvc.create_cost_center(session, "FUZ196", "Carga lateral", kind="vehiculo", area_id=area.id)
    assert area.accounting_code == "DB010501" and veh.accounting_center == "DB010501"  # hereda del área
    ccsvc.update_cost_center(session, veh, accounting_code="DB010518")
    assert veh.accounting_center == "DB010518"
    po = posvc.create_purchase_order(session, base["sup"], purchase_type="urgente")
    assert po.purchase_type == "urgente"
    assert posvc.create_purchase_order(session, base["sup"]).purchase_type == "estrategica"
    with pytest.raises(ValidationError, match="Tipo de compra"):
        posvc.create_purchase_order(session, base["sup"], purchase_type="express")


def test_consignment_settlement_monthly(session, base, consig):
    from inventree_st.services import consignment as cons

    other_cc = ccsvc.create_cost_center(session, "FUZ198", "Carga lateral", kind="vehiculo", area_id=base["cc"].id)
    msvc.register_entry(session, [dict(part_id=base["screw"].id, quantity=10, location_id=consig["shelf"].id)],
                        supplier_id=base["sup"].id)
    for cc, qty in ((base["cc"], 3), (other_cc, 2)):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=qty, location_id=consig["shelf"].id)],
                           received_by="Ana", cost_center_id=cc.id)
    today = date.today()
    period = cons.period_of(today.year, today.month)
    todo = cons.pending(session, base["sup"].id, period)
    assert sorted(todo["Pendiente"]) == [2, 3]
    prices = {base["screw"].id: dict(list_price=100, discount_pct=10, tax_rate=19)}
    with pytest.raises(ValidationError, match="precio facturado"):
        cons.register_settlement(session, base["sup"].id, period, invoice_number="INN1", invoice_date=today, prices={})
    st = cons.register_settlement(session, base["sup"].id, period, invoice_number="INN1", invoice_date=today,
                                  prices=prices)
    assert st.reference == "LEG-0001" and len(st.lines) == 2
    by_cc = {ln.cost_center_id: ln for ln in st.lines}
    assert by_cc[base["cc"].id].unit_cost == 90 and by_cc[base["cc"].id].value == D("321.3")  # 3 × 90 + 19 %
    # no mueve existencias ni el valor propio
    assert ledger.part_balance(session, base["screw"].id) == (D(0), D(0))
    # ya no queda pendiente y la factura no se repite
    assert cons.pending(session, base["sup"].id, period)["Pendiente"].sum() == 0
    with pytest.raises(ValidationError, match="ya se registró"):
        cons.register_settlement(session, base["sup"].id, period, invoice_number="INN1", invoice_date=today,
                                 prices=prices)
    with pytest.raises(ValidationError, match="pendiente"):
        cons.register_settlement(session, base["sup"].id, period, invoice_number="INN2", invoice_date=today,
                                 prices=prices)
    leg = cons.legalized_by_cost_center(session, today, today)
    assert round(leg[other_cc.id], 2) == 214.2
