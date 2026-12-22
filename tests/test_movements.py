"""Libro de movimientos, entradas, salidas y atención de requisiciones.

Además de lo que comprueba cada prueba, `conftest.session` verifica al final que el libro cuadre con los saldos.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from inventree_st.models import StockItem, StockMovementLine
from inventree_st.services import ledger
from inventree_st.services import movements as msvc
from inventree_st.services import parts as psvc
from inventree_st.services import purchasing as posvc
from inventree_st.services import requisitions as rsvc
from inventree_st.services import stock as stsvc
from inventree_st.services.common import PermissionDenied, ValidationError
from inventree_st.status import MovementType
from inventree_st.status import RequisitionStatus as R

from conftest import buy, req_line, approve_both

D = Decimal


def _entry(session, base, qty, cost, loc="a", **kw):
    return buy(session, base, qty, cost, base[loc].id, **kw)


# ---------------------------------------------------------------- libro y costo promedio
def test_entry_creates_document_stock_and_tax(session, base):
    mv = _entry(session, base, 10, 100, tax_rate=19, invoice_number="FV-1")
    assert mv.reference == "ENT-000001" and mv.type == MovementType.PO_RECEIPT
    assert psvc.stock_totals(session)[base["screw"].id] == 10
    assert mv.subtotal == D(1000) and mv.tax_total == D(190) and mv.total == D(1190)
    ln = mv.lines[0]
    # valor contable con IVA por defecto (Área Limpia), y el renglón deja constancia de la base
    assert ln.quantity == 10 and ln.unit_cost == 100 and ln.value == 1190 and ln.tax_in_value
    assert ln.list_price == 100 and ln.discount_pct == 0
    # la factura no se puede registrar dos veces para el mismo proveedor
    with pytest.raises(ValidationError, match="ya se registró"):
        _entry(session, base, 1, 1, invoice_number="FV-1")


def test_tax_outside_cost_option(session, base, monkeypatch):
    monkeypatch.setenv("IVA_EN_COSTO", "0")
    mv = _entry(session, base, 10, 100, tax_rate=19)
    assert mv.lines[0].value == D(1000) and not mv.lines[0].tax_in_value


def test_entry_discount_is_exact_and_kept(session, base):
    # precio facturado 1.000, descuento 12,345 % → costo neto 876,55 antes de IVA
    mv = _entry(session, base, 3, 1000, discount_pct=D("12.345"), tax_rate=19)
    ln = mv.lines[0]
    assert ln.list_price == 1000 and ln.discount_pct == D("12.345") and ln.unit_cost == D("876.55")
    assert ln.discount_amount == D("370.35") and ln.tax_amount == D("499.6335")
    assert ln.value == D("3129.2835")  # 3 × 876,55 + IVA
    with pytest.raises(ValidationError, match="menor que 100"):
        _entry(session, base, 1, 1000, discount_pct=100)


def test_entry_rules_no_default_cost_po_and_invoice(session, base):
    po = posvc.create_purchase_order(session, base["sup"])
    pol = posvc.add_line(session, po, base["sp_unit"], 5, requisition_line_id=req_line(session, base["screw"], 5))
    posvc.place_order(session, po)
    ok = dict(po_line_id=pol.id, quantity=1, list_price=50, location_id=base["a"].id)
    # el precio no se toma de la OC ni del promedio: hay que escribirlo
    with pytest.raises(ValidationError, match="precio unitario facturado"):
        msvc.register_entry(session, [dict(ok, list_price=None)], purchase_order_id=po.id,
                            invoice_number="F1", invoice_date=date.today())
    with pytest.raises(ValidationError, match="mayor que cero"):
        msvc.register_entry(session, [dict(ok, list_price=0)], purchase_order_id=po.id, invoice_number="F1",
                            invoice_date=date.today())
    with pytest.raises(ValidationError, match="fecha de la factura"):
        msvc.register_entry(session, [ok], purchase_order_id=po.id, invoice_number="F1")
    with pytest.raises(ValidationError, match="orden de compra"):
        msvc.register_entry(session, [dict(part_id=base["screw"].id, quantity=1, location_id=base["a"].id,
                                           list_price=50)], supplier_id=base["sup"].id, invoice_number="F1",
                            invoice_date=date.today())
    assert pol.received == 0


def test_weighted_average_cost_and_exit_valuation(session, base):
    _entry(session, base, 10, 100)
    _entry(session, base, 10, 200)
    assert ledger.average_cost(session, base["screw"].id) == 150
    out = msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=5, location_id=base["wh"].id)],
                             received_by="Juan", cost_center_id=base["cc"].id)
    assert out.reference == "SAL-000001" and out.lines[0].unit_cost == 150 and out.lines[0].value == -750
    assert ledger.part_balance(session, base["screw"].id) == (D(15), D(2250))
    # sacar todo deja el valor en cero exacto
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=15, location_id=base["wh"].id)],
                       received_by="Juan", cost_center_id=base["cc"].id)
    assert ledger.part_balance(session, base["screw"].id) == (D(0), D(0))


def test_exit_cannot_exceed_available_and_is_atomic(session, base):
    _entry(session, base, 5, 10)
    _entry(session, base, 3, 10, loc="b")
    with pytest.raises(ValidationError, match="insuficiente"):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=9, location_id=base["wh"].id)],
                           received_by="Ana", cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError, match="insuficiente"):  # por ubicación
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=4, location_id=base["b"].id)],
                           received_by="Ana", cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError, match="insuficiente"):  # dos líneas que juntas superan
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=5, location_id=base["wh"].id),
                                     dict(part_id=base["screw"].id, quantity=4,
                                     location_id=base["wh"].id)], received_by="Ana", cost_center_id=base["cc"].id)
    assert psvc.stock_totals(session)[base["screw"].id] == 8  # nada se descontó
    with pytest.raises(ValidationError, match="Recibe"):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=1, location_id=base["wh"].id)],
                           received_by=" ", cost_center_id=base["cc"].id)


def test_exit_fifo_across_items_and_detail(session, base, people):
    _entry(session, base, 5, 10)
    _entry(session, base, 5, 10, loc="b")
    mv = msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=7, location_id=base["wh"].id)],
                            received_by="Ana",
                            delivered_by="Bodega", user=people["operator"], cost_center_id=base["cc"].id)
    assert sum(ln.quantity for ln in mv.lines) == -7 and len(mv.lines) == 2
    assert ledger.get_movement(session, "sal-000001") is mv
    assert mv.delivered_by == "Bodega" and mv.received_by == "Ana" and mv.created_by == "operador"
    with pytest.raises(PermissionDenied):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=1, location_id=base["wh"].id)],
                           received_by="Ana",
                           user=people["requester"], cost_center_id=base["cc"].id)


def test_existing_operations_write_ledger(session, base):
    """Las operaciones que ya existían (manual, mover, conteo, OC, venta, producción) alimentan el libro."""
    it = stsvc.create_stock(session, base["screw"], 50, base["a"].id, purchase_price=2)[0]
    stsvc.add_stock(session, it, 10)
    stsvc.remove_stock(session, it, 5)
    stsvc.count_stock(session, it, 50)
    stsvc.move_stock(session, it, base["b"].id, 20)  # divide y mueve
    stsvc.split_stock(session, it, 5)  # no cambia cantidades: no escribe libro
    types = {MovementType(ln.movement.type) for ln in session.scalars(select(StockMovementLine))}
    assert MovementType.ENTRY in types and MovementType.ADJUSTMENT in types and MovementType.TRANSFER in types
    led = ledger.ledger_stock(session)
    assert led[(base["screw"].id, base["a"].id)] == 30 and led[(base["screw"].id, base["b"].id)] == 20
    # traslado: no cambia el valor total
    assert ledger.part_balance(session, base["screw"].id) == (D(50), D(100))


def test_purchase_receipt_writes_ledger(session, base):
    po = posvc.create_purchase_order(session, base["sup"], destination_id=base["a"].id)
    line = posvc.add_line(session, po, base["sp"], 2,  # 200 tornillos a 50
                          requisition_line_id=req_line(session, base["screw"], 200))
    posvc.place_order(session, po)
    posvc.receive_line(session, line, 2)
    assert ledger.part_balance(session, base["screw"].id) == (D(200), D(10000))


def test_reconcile_detects_drift(session, base):
    it = stsvc.create_stock(session, base["screw"], 5, base["a"].id)[0]
    assert ledger.reconcile(session) == []
    it.quantity = D(7)  # cambio "por fuera" de los servicios
    diffs = ledger.reconcile(session)
    assert diffs and diffs[0]["diferencia"] == 2
    it.quantity = D(5)


def test_opening_balance_bootstrap(session, base):
    it = StockItem(part_id=base["screw"].id, location_id=base["a"].id, quantity=D(12), purchase_price=D(3))
    session.add(it)
    session.flush()
    mv = ledger.bootstrap_opening_balances(session)
    assert mv.reference == "INI-000001" and ledger.part_balance(session, base["screw"].id) == (D(12), D(36))
    assert ledger.bootstrap_opening_balances(session) is None  # idempotente


def test_attachments_validation(session, base):
    mv = _entry(session, base, 1, 1, attachments=[("factura", "fv.pdf", b"%PDF-1.4", "application/pdf")])
    assert mv.attachments[0].size == 8
    with pytest.raises(ValidationError, match="Formato"):
        _entry(session, base, 1, 1, attachments=[("factura", "virus.exe", b"x", "")])
    with pytest.raises(ValidationError, match="supera"):
        _entry(session, base, 1, 1, attachments=[("factura", "big.pdf", b"x" * (ledger.MAX_ATTACHMENT_BYTES + 1), "")])


def test_entry_against_purchase_order(session, base):
    po = posvc.create_purchase_order(session, base["sup"], destination_id=base["a"].id)
    pol = posvc.add_line(session, po, base["sp"], 3, requisition_line_id=req_line(session, base["screw"], 300))
    with pytest.raises(ValidationError, match="Emitida"):
        msvc.register_entry(session, [dict(po_line_id=pol.id, quantity=1)], purchase_order_id=po.id)
    posvc.place_order(session, po)
    mv = msvc.register_entry(session, [dict(po_line_id=pol.id, quantity=1, list_price=48, tax_rate=19)],
                             purchase_order_id=po.id, invoice_number="F-9", invoice_date=date.today(),
                             attachments=[("orden_compra", "oc.pdf", b"x", "application/pdf")])
    assert mv.type == MovementType.PO_RECEIPT and mv.supplier_id == base["sup"].id
    assert pol.received == 1 and mv.lines[0].quantity == 100 and mv.lines[0].unit_cost == 48
    assert mv.lines[0].po_line_id == pol.id and mv.tax_total == D("912")
    with pytest.raises(ValidationError, match="pendientes"):
        msvc.register_entry(session, [dict(po_line_id=pol.id, quantity=5, list_price=48)], purchase_order_id=po.id,
                            invoice_number="F-10", invoice_date=date.today())


# ---------------------------------------------------------------- requisiciones
def _approved_req(session, base, people, qty=8):
    req = rsvc.create_requisition_with_lines(
        session, "Mantenimiento", [dict(part_id=base["screw"].id, quantity=qty, notes="urgente")],
        submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    approve_both(session, req, people)
    return req


def test_requisition_multi_lines_atomic_and_snapshot(session, base, people):
    _entry(session, base, 4, 10)
    req = rsvc.create_requisition_with_lines(
        session, "Mantenimiento", [dict(part_id=base["screw"].id, quantity=3), dict(part_id=base["motor"].id,
                                                                                   quantity=1)],
        user=people["requester"], cost_center_id=base["cc"].id)
    assert [ln.stock_at_request for ln in req.lines] == [4, 0]
    assert req.status == R.DRAFT and [e.status for e in req.events] == [R.DRAFT]
    with pytest.raises(ValidationError, match="repetido"):
        rsvc.create_requisition_with_lines(session, "X", [dict(part_id=base["screw"].id, quantity=1)] * 2,
                                           user=people["requester"], cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError, match="ya está"):
        rsvc.add_requisition_line(session, req, base["screw"], 1, user=people["requester"])
    rsvc.update_requisition_line(session, req.lines[0], 6, "editada", user=people["requester"])
    assert req.lines[0].quantity == 6 and req.lines[0].notes == "editada"


def test_requisition_fulfilled_by_exits(session, base, people):
    _entry(session, base, 20, 10)
    req = _approved_req(session, base, people, qty=8)
    rl = req.lines[0]
    with pytest.raises(ValidationError, match="pendientes"):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=9, requisition_line_id=rl.id,
                                          location_id=base["wh"].id)],
                           requisition_id=req.id, received_by="Andrés")
    msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=5, location_id=base["wh"].id)],
                       requisition_id=req.id,
                       received_by="Andrés", user=people["operator"])
    assert req.status == R.PARTIAL and rsvc.pending_by_line(session, req)[rl.id] == 3
    # lo pendiente se puede comprar: la OC se crea solo por las 3 unidades restantes (1 caja de 100)
    po = rsvc.create_order_from_requisition_lines(session, base["sup"].id, [dict(requisition_line_id=rl.id)],
                                                  user=people["operator"])
    # nada queda por comprar: se cierra para Compras, pero bodega sigue pudiendo entregar
    assert po.lines[0].quantity == 3 and req.status == R.CLOSED
    mv = msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=3, location_id=base["wh"].id)],
                            requisition_id=req.id,
                            received_by="Andrés", user=people["operator"])
    assert req.status == R.FULFILLED and mv.requisition_id == req.id
    assert [R(e.status) for e in req.events] == [R.DRAFT, R.SUBMITTED, R.GENERAL, R.APPROVED, R.PARTIAL, R.CLOSED,
                                                 R.FULFILLED]
    assert [e.action for e in req.events] == ["crear", "radicar", "aprobar_area", "aprobar_general", "entrega", "orden",
                                              "entrega"]
    with pytest.raises(ValidationError, match="Atendida"):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=1, location_id=base["wh"].id)],
                           requisition_id=req.id,
                           received_by="Andrés")


def test_exit_rejects_parts_outside_requisition_and_unapproved(session, base, people):
    _entry(session, base, 20, 10)
    req = rsvc.create_requisition_with_lines(session, "M", [dict(part_id=base["screw"].id, quantity=2)],
                                             submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    with pytest.raises(ValidationError, match="aprobadas"):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=1, location_id=base["wh"].id)],
                           requisition_id=req.id,
                           received_by="A")
    approve_both(session, req, people)
    with pytest.raises(ValidationError, match="no corresponde"):
        msvc.register_exit(session, [dict(part_id=base["motor"].id, quantity=1, location_id=base["wh"].id)],
                           requisition_id=req.id,
                           received_by="A")


def test_legacy_sale_movement_still_reported(session, base):
    """Ventas y producción se quitaron de la app, pero una base antigua puede tener esos movimientos en el libro:
    el kardex y el inventario actual deben seguir leyéndolos sin error."""
    from datetime import date

    from inventree_st.services import reports as rep

    [it] = stsvc.create_stock(session, base["screw"], 10, base["a"].id, purchase_price=100)
    mv = ledger.start_movement(session, MovementType.SO_SHIPMENT, None, notes="Despacho antiguo")
    ledger.record(session, mv, base["screw"].id, -4, location_id=base["a"].id, stock_item=it)
    it.quantity = D(6)
    k = rep.kardex(session, None, date.today(), part_ids=[base["screw"].id])
    assert list(k["Saldo"])[-1] == 6
    assert rep.current_inventory(session)["Valor"].sum() == 600
