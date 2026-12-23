import itertools
import os
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from inventree_st.db import init_db, make_engine, make_session_factory, normalize_url
from inventree_st.models import Base
from inventree_st.services import companies as csvc
from inventree_st.services import costcenters as ccsvc
from inventree_st.services import movements as msvc
from inventree_st.services import parts as psvc
from inventree_st.services import purchasing as posvc
from inventree_st.services import stock as stsvc
from inventree_st.services import users as usvc
from inventree_st.status import RequisitionStatus, Role


def drop_everything(engine):
    """Borra las tablas del modelo y la marca de versión de Alembic (sin ella, la base parecería ya migrada)."""
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture
def session():
    """SQLite en memoria por defecto. Con TEST_DATABASE_URL se prueba contra Postgres (se borran las tablas)."""
    url = normalize_url(os.environ.get("TEST_DATABASE_URL", "sqlite://"))
    # Las pruebas borran todas las tablas: nunca contra una base que no sea de pruebas (p. ej. la de Neon).
    if not url.startswith("sqlite"):
        db_name = make_url(url).database or ""
        assert "test" in db_name, f"TEST_DATABASE_URL debe apuntar a una base de pruebas (su nombre con 'test'), no a '{db_name}'"
    engine = make_engine(url)
    drop_everything(engine)
    init_db(engine)
    s = make_session_factory(engine)()
    yield s
    # Invariante del libro: en TODAS las pruebas, el libro de movimientos debe cuadrar con los saldos.
    if s.is_active:
        from inventree_st.services.ledger import reconcile

        assert reconcile(s) == [], "El libro de movimientos no cuadra con las existencias"
    s.close()
    drop_everything(engine)
    engine.dispose()


@pytest.fixture
def base(session):
    """Escenario mínimo: dos ubicaciones, una categoría, dos partes y un proveedor."""
    wh = stsvc.create_location(session, "Bodega", structural=True)
    a = stsvc.create_location(session, "A", wh.id)
    b = stsvc.create_location(session, "B", wh.id)
    cat = psvc.create_category(session, "Tornillería")
    screw = psvc.create_part(session, name="Tornillo", IPN="T-1", category_id=cat.id, minimum_stock=10)
    motor = psvc.create_part(session, name="Motor", IPN="M-1", trackable=True)
    sup = csvc.create_company(session, name="Proveedor 1", is_supplier=True)
    sp = csvc.create_supplier_part(session, screw, sup, "SKU-T", pack_quantity=100, base_cost=5000)
    sp_motor = csvc.create_supplier_part(session, motor, sup, "SKU-M", pack_quantity=1, base_cost=100)
    sp_unit = csvc.create_supplier_part(session, screw, sup, "SKU-T1", pack_quantity=1, base_cost=50)
    cc = ccsvc.create_cost_center(session, "DB010600", "Staf Mantenimiento")
    session.flush()
    return dict(wh=wh, a=a, b=b, cat=cat, screw=screw, motor=motor, sup=sup, sp=sp, sp_motor=sp_motor, sp_unit=sp_unit, cc=cc)


@pytest.fixture
def people(session):
    """Usuarios de todos los roles, todos del área «Área de pruebas», cuyo aprobador (nivel 1) es `manager`.
    `approver` y `approver2` son aprobadores generales (nivel 2)."""
    area = ccsvc.create_cost_center(session, "AREA-PRUEBA", "Área de pruebas", "area")
    mk = lambda name, role: usvc.create_user(session, name, "clave-segura", role, area_id=area.id)  # noqa: E731
    p = dict(admin=mk("admin", Role.ADMIN), approver=mk("aprobador", Role.APPROVER),
             approver2=mk("aprobador2", Role.APPROVER), operator=mk("operador", Role.OPERATOR), buyer=mk("compras", Role.BUYER),
             requester=mk("solicitante", Role.REQUESTER), viewer=mk("lector", Role.VIEWER),
             manager=mk("gerente", Role.AREA_APPROVER))
    usvc.set_area_approver(session, area, p["manager"].id)
    p["area"] = area
    return p


def approve_both(session, req, people, **kw):
    """Aprobación completa: gerente del área y luego aprobador general."""
    from inventree_st.services import requisitions as rsvc

    rsvc.approve_requisition(session, req, user=people["manager"])
    return rsvc.approve_requisition(session, req, user=people["approver"], **kw)


_invoices = itertools.count(1)


def req_line(session, part, units):
    """Línea de una requisición aprobada por `units` unidades del artículo: toda OC sale de una (regla del 13-dic)."""
    from inventree_st.models import CostCenter
    from inventree_st.services import requisitions as rsvc

    cc = session.query(CostCenter).filter_by(code="REQ-PRUEBA").first() or \
        ccsvc.create_cost_center(session, "REQ-PRUEBA", "Centro para requisiciones de prueba")
    req = rsvc.create_requisition_with_lines(session, "Compras", [dict(part_id=part.id, quantity=units)],
                                             kind="servicios" if part.virtual else "elementos", cost_center_id=cc.id)
    req.status = int(RequisitionStatus.APPROVED)  # preparación de la prueba: la aprobación se prueba aparte
    session.flush()
    return req.lines[0].id


def buy(session, base, qty, price, location_id=None, *, discount_pct=0, tax_rate=0, movement_date=None,
        invoice_number=None, **kw):
    """Compra de tornillos por unidad: OC emitida + entrada con factura (regla de la fase 3)."""
    po = posvc.create_purchase_order(session, base["sup"])
    line = posvc.add_line(session, po, base["sp_unit"], qty,
                          requisition_line_id=req_line(session, base["sp_unit"].part, qty))
    posvc.place_order(session, po)
    inv_date = movement_date.date() if movement_date else date.today()
    return msvc.register_entry(
        session, [dict(po_line_id=line.id, quantity=qty, location_id=location_id or base["a"].id, list_price=price,
                       discount_pct=discount_pct, tax_rate=tax_rate)],
        purchase_order_id=po.id, invoice_number=invoice_number or f"FV-{next(_invoices)}", invoice_date=inv_date,
        movement_date=movement_date, **kw)
