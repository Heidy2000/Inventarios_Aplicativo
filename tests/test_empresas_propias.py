"""Empresas propias (AL y ALSM): cada bodega es de una empresa, el costo se lleva por artículo y empresa, no hay
traslados entre empresas y requisiciones y órdenes son de una sola empresa (decisión del 21-dic-2026)."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from conftest import approve_both, buy

from inventree_st.services import ledger
from inventree_st.services import movements as msvc
from inventree_st.services import own_companies as ocsvc
from inventree_st.services import purchasing as posvc
from inventree_st.services import reports as rep
from inventree_st.services import requisitions as rsvc
from inventree_st.services import stock as stsvc
from inventree_st.services import transfers as tsvc
from inventree_st.services.common import PermissionDenied, ValidationError


@pytest.fixture
def two(session, base):
    """AL con la bodega de `base` (estantes A y B) y ALSM con su propia bodega y un estante."""
    al = ocsvc.create_company(session, "al", "AREA LIMPIA D.C S.A.S. E.S.P - AL-BOGOTÁ D.C")
    alsm = ocsvc.create_company(session, "ALSM", "A.L. SERVICIOS MEDIOAMBIENTALES S.A.S E.S.P - ALSM-BOGOTÁ D.C",
                                "901226533-3")
    stsvc.update_location(session, base["wh"], is_warehouse=True, owner_company_id=al.id)
    wh2 = stsvc.create_location(session, "REPUESTOS - ALSM", is_warehouse=True, owner_company_id=alsm.id)
    shelf2 = stsvc.create_location(session, "Estante 1", wh2.id)
    return dict(al=al, alsm=alsm, wh2=wh2, shelf2=shelf2)


def test_maestro_de_empresas(session, people, two):
    assert two["al"].code == "AL"  # el código se guarda en mayúsculas
    assert ocsvc.find(session, "alsm").id == two["alsm"].id
    assert ocsvc.find(session, two["al"].name.lower()).id == two["al"].id
    with pytest.raises(ValidationError, match="código"):
        ocsvc.create_company(session, "Al", "Otra")
    with pytest.raises(PermissionDenied):
        ocsvc.create_company(session, "X", "Otra", user=people["operator"])
    assert ocsvc.usage(session, two["al"])["bodegas"] == 1


def test_bodega_exige_empresa_y_estantes_la_heredan(session, base, two):
    with pytest.raises(ValidationError, match="empresa dueña"):
        stsvc.create_location(session, "LLANTAS", is_warehouse=True)
    with pytest.raises(ValidationError, match="Solo una bodega tiene empresa"):
        stsvc.create_location(session, "Zona", two["wh2"].id, owner_company_id=two["al"].id)
    from inventree_st.services.warehouses import company_id_of

    assert company_id_of(session, two["shelf2"].id) == two["alsm"].id
    assert company_id_of(session, base["a"].id) == two["al"].id


def test_no_se_cambia_la_empresa_con_existencias(session, base, two):
    buy(session, base, 5, 100)
    with pytest.raises(ValidationError, match="existencias"):
        stsvc.update_location(session, base["wh"], owner_company_id=two["alsm"].id)


def test_costo_promedio_por_empresa(session, base, two, people):
    screw = base["screw"]
    buy(session, base, 10, 100, location_id=base["a"].id)
    buy(session, base, 10, 300, location_id=two["shelf2"].id)
    assert ledger.average_cost(session, screw.id, two["al"].id) == Decimal("100.0000")
    assert ledger.average_cost(session, screw.id, two["alsm"].id) == Decimal("300.0000")
    assert ledger.average_cost(session, screw.id) == Decimal("200.0000")  # sin empresa: todo lo propio

    # una salida de AL se valora al promedio de AL, no al global
    cc = base["cc"]
    mv = msvc.register_exit(session, [dict(part_id=screw.id, quantity=4, location_id=base["a"].id)],
                            cost_center_id=cc.id, received_by="Julio", user=people["operator"])
    assert mv.lines[0].value == Decimal("-400.0000")
    assert ledger.part_balance(session, screw.id, two["alsm"].id) == (Decimal(10), Decimal("3000.0000"))

    inv = rep.current_inventory(session, by_location=True)
    by_wh = {r["Empresa"]: r for r in inv.to_dict("records")}
    assert by_wh["AL"]["Costo promedio"] == pytest.approx(100) and by_wh["ALSM"]["Costo promedio"] == pytest.approx(300)
    only_alsm = rep.current_inventory(session, company_id=two["alsm"].id)
    assert only_alsm.iloc[0]["Existencia"] == 10 and only_alsm.iloc[0]["Valor"] == pytest.approx(3000)
    kx = rep.kardex(session, None, None, company_id=two["al"].id)
    assert set(kx["Empresa"]) == {"AL"} and kx.iloc[-1]["Saldo"] == 6


def test_sin_traslados_entre_empresas(session, base, two, people):
    buy(session, base, 5, 100)
    item = stsvc.query_stock(session, location_id=base["a"].id)[0]
    with pytest.raises(ValidationError, match="empresas distintas"):
        stsvc.move_stock(session, item, two["shelf2"].id, 1)
    with pytest.raises(ValidationError, match="empresas distintas"):
        tsvc.create_transfer(session, source_id=base["wh"].id, destination_id=two["shelf2"].id,
                             user=people["operator"])
    stsvc.move_stock(session, item, base["b"].id, 1)  # dentro de la misma empresa sigue funcionando


def _header(base, **kw):
    data = dict(purchase_type="urgente", cost_center_id=base["cc"].id, needed_by=date.today(),
                delivery_deadline=date.today() + timedelta(days=5), justification="Mantenimiento")
    data.update(kw)
    return data


def _approved_req(session, base, people, company, qty=4):
    req = rsvc.save_requisition_header(session, **_header(base, company_id=company.id), user=people["requester"])
    rsvc.add_requisition_line(session, req, base["screw"], qty, user=people["requester"])
    rsvc.submit_requisition(session, req, user=people["requester"])
    approve_both(session, req, people)
    return req


def test_requisicion_lleva_empresa_y_se_atiende_desde_sus_bodegas(session, base, two, people):
    with pytest.raises(ValidationError, match="empresa que requiere"):
        rsvc.save_requisition_header(session, **_header(base), user=people["requester"])
    req = _approved_req(session, base, people, two["alsm"])
    assert req.company_id == two["alsm"].id and req.agency == two["alsm"].name
    buy(session, base, 10, 100, location_id=base["a"].id)
    buy(session, base, 10, 300, location_id=two["shelf2"].id)
    with pytest.raises(ValidationError, match="es de ALSM"):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=2, location_id=base["a"].id)],
                           requisition_id=req.id, received_by="Julio", user=people["operator"])
    mv = msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=2, location_id=two["wh2"].id)],
                            requisition_id=req.id, received_by="Julio", user=people["operator"])
    assert mv.lines[0].value == Decimal("-600.0000")


def test_orden_de_compra_de_una_sola_empresa(session, base, two, people):
    r_al = _approved_req(session, base, people, two["al"])
    r_alsm = _approved_req(session, base, people, two["alsm"])
    items = [dict(requisition_line_id=r.lines[0].id, supplier_part_id=base["sp_unit"].id) for r in (r_al, r_alsm)]
    with pytest.raises(ValidationError, match="empresas distintas"):
        rsvc.create_order_from_requisition_lines(session, base["sup"].id, items, user=people["operator"])
    po = rsvc.create_order_from_requisition_lines(session, base["sup"].id, items[:1], user=people["operator"])
    assert po.company_id == two["al"].id
    with pytest.raises(ValidationError, match="no mezcla empresas"):
        posvc.add_line(session, po, base["sp_unit"], 1, requisition_line_id=r_alsm.lines[0].id)
    with pytest.raises(ValidationError, match="otra empresa"):
        posvc.create_purchase_order(session, base["sup"], company_id=two["al"].id, destination_id=two["shelf2"].id)

    # la entrada de una OC de AL solo va a bodegas de AL
    posvc.place_order(session, po)
    line = po.lines[0]
    with pytest.raises(ValidationError, match="es de AL"):
        msvc.register_entry(session, [dict(po_line_id=line.id, quantity=1, location_id=two["shelf2"].id,
                                           list_price=100)],
                            purchase_order_id=po.id, invoice_number="F-1", invoice_date=date.today())
    msvc.register_entry(session, [dict(po_line_id=line.id, quantity=1, location_id=base["a"].id, list_price=100)],
                        purchase_order_id=po.id, invoice_number="F-1", invoice_date=date.today())


def test_sin_empresas_todo_sigue_como_antes(session, base, people):
    """Una base sin empresas propias registradas no exige empresa en bodegas ni requisiciones."""
    assert not ocsvc.has_companies(session)
    stsvc.create_location(session, "Otra bodega", is_warehouse=True)
    req = rsvc.save_requisition_header(session, **_header(base, agency=rsvc.DEFAULT_AGENCY), user=people["requester"])
    assert req.company_id is None and req.agency == rsvc.DEFAULT_AGENCY


def test_disponible_por_empresa(session, base, two, people):
    from inventree_st.services import parts as psvc

    buy(session, base, 10, 100, location_id=base["a"].id)
    buy(session, base, 3, 300, location_id=two["shelf2"].id)
    screw = base["screw"].id
    assert psvc.stock_totals(session)[screw] == 13
    assert psvc.stock_totals(session, two["al"].id)[screw] == 10
    assert psvc.stock_totals(session, two["alsm"].id)[screw] == 3
    req = rsvc.save_requisition_header(session, **_header(base, company_id=two["alsm"].id), user=people["requester"])
    line = rsvc.add_requisition_line(session, req, base["screw"], 2, user=people["requester"])
    assert line.stock_at_request == 3  # lo que tiene la empresa de la requisición, no el total
