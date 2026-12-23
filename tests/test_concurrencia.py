"""Operaciones simultáneas de dos usuarios (solo PostgreSQL: SQLite admite un único escritor a la vez).

Cada prueba abre dos sesiones en hilos distintos. Ambas leen los datos «al pintar la página» y luego, al mismo
tiempo, intentan guardar. Sin bloqueos, la segunda pisaba a la primera: con un saldo de 10 se entregaban 16.
"""

import os
import threading
from decimal import Decimal

import pytest
from sqlalchemy.engine import make_url

from conftest import buy, drop_everything
from inventree_st.db import init_db, make_engine, make_session_factory, normalize_url
from inventree_st.models import Requisition, StockItem, StockMovement
from inventree_st.services import companies as csvc
from inventree_st.services import costcenters as ccsvc
from inventree_st.services import ledger
from inventree_st.services import movements as msvc
from inventree_st.services import parts as psvc
from inventree_st.services import requisitions as rsvc
from inventree_st.services import stock as stsvc
from inventree_st.services import users as usvc
from inventree_st.services.common import ValidationError
from inventree_st.status import RequisitionStatus, Role

URL = normalize_url(os.environ.get("TEST_DATABASE_URL", ""))
pytestmark = pytest.mark.skipif(not URL.startswith("postgresql"), reason="requiere TEST_DATABASE_URL de PostgreSQL")


@pytest.fixture
def factory():
    assert "test" in (make_url(URL).database or "")
    engine = make_engine(URL)
    drop_everything(engine)
    init_db(engine)
    yield make_session_factory(engine)
    drop_everything(engine)
    engine.dispose()


@pytest.fixture
def world(factory):
    """Saldo de 10 tornillos en la bodega A, un centro de costo y dos aprobadores."""
    s = factory()
    wh = stsvc.create_location(s, "Bodega", structural=True)
    a = stsvc.create_location(s, "A", wh.id)
    screw = psvc.create_part(s, name="Tornillo", IPN="T-1")
    sup = csvc.create_company(s, name="Proveedor 1", is_supplier=True)
    sp_unit = csvc.create_supplier_part(s, screw, sup, "SKU-T1", pack_quantity=1, base_cost=50)
    cc = ccsvc.create_cost_center(s, "DB010600", "Mantenimiento")
    users = {n: usvc.create_user(s, n, "clave-segura", r, area_id=cc.id).id for n, r in
             [("solicitante", Role.REQUESTER), ("aprob1", Role.APPROVER), ("aprob2", Role.APPROVER),
              ("gerente", Role.AREA_APPROVER)]}
    usvc.set_area_approver(s, cc, users["gerente"])
    buy(s, dict(sup=sup, sp_unit=sp_unit, a=a), 10, 1000)
    s.commit()
    out = dict(part=screw.id, loc=a.id, cc=cc.id, users=users, item=s.query(StockItem).one().id)
    s.close()
    return out


def run_together(factory, *actions):
    """Ejecuta las acciones a la vez (cada una con su sesión) y devuelve «OK» o el mensaje de error de cada una."""
    gate = threading.Barrier(len(actions))
    results: list[str] = [""] * len(actions)

    def worker(i, action):
        s = factory()
        try:
            prepared = action(s, None)  # lectura previa, como cuando la página se pinta
            gate.wait(timeout=10)
            action(s, prepared)
            s.commit()
            results[i] = "OK"
        except ValidationError as e:
            s.rollback()
            results[i] = str(e)
        finally:
            s.close()

    threads = [threading.Thread(target=worker, args=(i, a)) for i, a in enumerate(actions)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def check_ledger(factory, expected_qty):
    s = factory()
    try:
        assert ledger.reconcile(s) == []
        assert sum(Decimal(i.quantity) for i in s.query(StockItem)) == Decimal(expected_qty)
    finally:
        s.close()


def test_salida_y_ajuste_simultaneos_no_sobregiran(factory, world):
    def salida(s, prepared):
        if prepared is None:
            return s.get(StockItem, world["item"]).quantity
        msvc.register_exit(s, [dict(part_id=world["part"], quantity=8, location_id=world["loc"])],
                           received_by="Operario", cost_center_id=world["cc"])

    def ajuste(s, prepared):
        if prepared is None:
            return s.get(StockItem, world["item"])
        stsvc.remove_stock(s, prepared, 8, "ajuste")

    results = run_together(factory, salida, ajuste)
    assert results.count("OK") == 1, results
    assert any("suficiente" in r for r in results), results
    check_ledger(factory, 2)


def test_dos_salidas_simultaneas_reciben_consecutivos_distintos(factory, world):
    def salida(s, prepared):
        if prepared is None:
            return s.get(StockItem, world["item"]).quantity
        msvc.register_exit(s, [dict(part_id=world["part"], quantity=4, location_id=world["loc"])],
                           received_by="Operario", cost_center_id=world["cc"])

    assert run_together(factory, salida, salida) == ["OK", "OK"]
    s = factory()
    refs = sorted(m.reference for m in s.query(StockMovement).filter(StockMovement.reference.like("SAL-%")))
    s.close()
    assert refs == ["SAL-000001", "SAL-000002"]
    check_ledger(factory, 2)


def test_dos_aprobadores_a_la_vez_solo_uno_decide(factory, world):
    s = factory()
    from inventree_st.models import User

    req = rsvc.create_requisition_with_lines(s, "Mantenimiento", [dict(part_id=world["part"], quantity=1)],
                                             cost_center_id=world["cc"], submit=True,
                                             user=s.get(User, world["users"]["solicitante"]))
    rsvc.approve_requisition(s, req, user=s.get(User, world["users"]["gerente"]))  # nivel del área
    s.commit()
    rid = req.id
    s.close()

    def decide(name, approve):
        def action(s, prepared):
            if prepared is None:
                return s.get(Requisition, rid).status
            u = s.get(User, world["users"][name])
            if approve:
                rsvc.approve_requisition(s, s.get(Requisition, rid), user=u)
            else:
                rsvc.return_requisition(s, s.get(Requisition, rid), "No procede", user=u)
        return action

    results = run_together(factory, decide("aprob1", True), decide("aprob2", False))
    assert results.count("OK") == 1, results
    s = factory()
    req = s.get(Requisition, rid)
    assert req.status in (RequisitionStatus.APPROVED, RequisitionStatus.RETURNED)
    assert len([e for e in req.events if e.action in ("aprobar_general", "devolver")]) == 1
    s.close()
