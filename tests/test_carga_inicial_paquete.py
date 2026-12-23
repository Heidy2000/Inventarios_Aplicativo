"""Carga inicial desde el paquete del repositorio: base vacía, base con datos previos y bloqueos."""

import gzip
import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from inventree_st.models import (
    Company, CostCenter, OwnCompany, Part, PartCategory, StockItem, StockItemTracking, StockLocation, StockMovement,
    StockMovementLine,
)
from inventree_st.services import companies as csvc
from inventree_st.services import costcenters as ccsvc
from inventree_st.services import initial_load as il
from inventree_st.services import ledger
from inventree_st.services import parts as psvc
from inventree_st.services import stock as stsvc
from inventree_st.services import users as usvc
from inventree_st.services.common import PermissionDenied, ValidationError
from inventree_st.status import Role


def _empty(s):
    for model in (StockMovementLine, StockItemTracking, StockItem, StockMovement, Part, PartCategory, StockLocation,
                  CostCenter, OwnCompany, Company):
        for row in s.scalars(select(model).order_by(model.id.desc())).all():
            s.delete(row)
            s.flush()


@pytest.fixture
def package(session):
    """Paquete con una categoría de dos niveles, una bodega propia y una de consignación, y dos existencias."""
    s = session
    sup = csvc.create_company(s, name="Scania", is_supplier=True)
    comp = OwnCompany(code="AL", name="Área Limpia")
    s.add(comp)
    s.flush()
    own = stsvc.create_location(s, "REPUESTOS", is_warehouse=True, owner_company_id=comp.id)
    cons = stsvc.create_location(s, "CONSIGNACION", is_warehouse=True, owner_company_id=comp.id,
                                 consignment_supplier_id=sup.id)
    area = ccsvc.create_cost_center(s, "DB01", "Mantenimiento", "area")
    ccsvc.create_cost_center(s, "FUZ198", "Camión", "vehiculo", area.id)
    top = psvc.create_category(s, "Repuestos")
    sub = psvc.create_category(s, "Operación", top.id)
    a = psvc.create_part(s, name="Filtro", IPN="F-1", category_id=sub.id, tax_rate=Decimal(19))
    b = psvc.create_part(s, name="Correa", IPN="C-1", category_id=top.id)
    stsvc.create_stock(s, a, 3, own.id, unit_cost=Decimal("89250.5"), batch="ERP 1")
    stsvc.create_stock(s, b, 2, cons.id, unit_cost=0)
    data = il.export_package(s)
    _empty(s)
    return data


def _check(s):
    a = s.scalars(select(Part).where(Part.IPN == "F-1")).one()
    item = s.scalars(select(StockItem).where(StockItem.part_id == a.id)).one()
    assert (item.quantity, item.batch, item.location.name) == (3, "ERP 1", "REPUESTOS")
    assert item.location.owner_company.code == "AL"
    line = s.scalars(select(StockMovementLine).where(StockMovementLine.part_id == a.id)).one()
    assert line.value == Decimal("267751.5")
    track = s.scalars(select(StockItemTracking).where(StockItemTracking.item_id == item.id)).one()
    assert track.deltas["location"] == item.location_id
    cons = s.scalars(select(StockLocation).where(StockLocation.name == "CONSIGNACION")).one()
    assert cons.consignment_supplier.name == "Scania"
    van = s.scalars(select(CostCenter).where(CostCenter.code == "FUZ198")).one()
    assert van.area.code == "DB01"
    assert ledger.reconcile(s) == []


def test_base_vacia(session, package):
    r = il.load_package(session, package)
    assert r["part"] == (2, 0) and r["stock_item"] == (2, 0)
    _check(session)
    # los consecutivos quedan al día: se puede seguir creando
    assert psvc.create_part(session, name="Nuevo", IPN="N-1").id
    loc = session.scalars(select(StockLocation).where(StockLocation.name == "REPUESTOS")).one()
    part = session.scalars(select(Part).where(Part.IPN == "N-1")).one()
    stsvc.create_stock(session, part, 1, loc.id, unit_cost=10)


def test_respeta_lo_que_ya_existe(session, package):
    """Carga parcial previa: se reutiliza lo existente (sin cambiarlo) aunque sus Id sean otros."""
    s = session
    psvc.create_category(s, "Otra")
    psvc.create_category(s, "OPERACIÓN", psvc.create_category(s, "repuestos").id)
    csvc.create_company(s, name="Otro proveedor", is_supplier=True)
    csvc.create_company(s, name="SCANIA", is_supplier=True, phone="123")
    area = ccsvc.create_cost_center(s, "ZZ", "Mi área", "area")
    user = usvc.create_user(s, "jefe", "clave-segura", Role.ADMIN, area_id=area.id)
    old = psvc.create_part(s, name="Filtro viejo", IPN="f-1", active=False)
    ccsvc.create_cost_center(s, "DB01", "Nombre propio", "area")
    r = il.load_package(s, package, user=user)
    assert r["part"] == (1, 1) and r["company"] == (0, 1) and r["part_category"] == (0, 2)
    assert r["cost_center"] == (1, 1)
    assert s.scalar(select(func.count(Part.id))) == 2
    s.refresh(old)
    assert old.name == "Filtro viejo" and old.active  # se reactiva porque trae existencia
    assert s.scalars(select(CostCenter).where(CostCenter.code == "DB01")).one().name == "Nombre propio"
    assert user.area_id == area.id
    item = s.scalars(select(StockItem).where(StockItem.part_id == old.id)).one()
    assert item.quantity == 3
    correa = s.scalars(select(Part).where(Part.IPN == "C-1")).one()
    assert correa.category.name == "repuestos"
    assert ledger.reconcile(s) == []


def test_solo_una_vez_y_solo_admin(session, package):
    area = ccsvc.create_cost_center(session, "ZZ", "Mi área", "area")
    op = usvc.create_user(session, "op", "clave-segura", Role.OPERATOR, area_id=area.id)
    with pytest.raises(PermissionDenied):
        il.load_package(session, package, user=op)
    il.load_package(session, package)
    with pytest.raises(ValidationError, match="solo se puede"):
        il.load_package(session, package)


def test_paquete_danado(session):
    with pytest.raises(ValidationError, match="no se puede leer"):
        il.load_package(session, b"nada")


def test_paquete_del_repositorio_sin_datos_personales():
    """El repositorio es público: ni usuarios ni contactos reales de proveedores."""
    data = json.loads(gzip.decompress(il.PACKAGE.read_bytes()))
    assert "users" not in data
    cols, rows = data["company"]["columnas"], data["company"]["filas"]
    for row in (dict(zip(cols, r, strict=True)) for r in rows):
        assert row["email"].endswith("@example.com")
        assert row["phone"].startswith("000-")
        assert "fictici" in row["contact"] and "fictici" in row["address"]
        assert row["tax_id"] == "" or row["tax_id"][0] in "89"
