"""Bodegas y consignación.

Una **bodega** es una ubicación marcada con `is_warehouse`: es la unidad de control de existencias, y sus
sububicaciones (estantes, zonas) le pertenecen. Si una ubicación no tiene ninguna bodega por encima, su bodega
es la raíz de su rama (así las bases anteriores, que no marcaban bodegas, siguen funcionando).

Una bodega en **consignación** tiene `consignment_supplier_id`: la mercancía es de ese proveedor, por lo que
(decisión de Área Limpia, 10-dic-2026):
- entra y sale a costo cero y no suma al valor del inventario de la empresa;
- no participa en el costo promedio de la mercancía propia;
- su consumo se reporta por periodo para validar la factura mensual del proveedor.

Una bodega es de una **empresa propia** (`owner_company_id`; decisión de Área Limpia, 21-dic-2026): el costo
promedio se lleva por artículo y empresa, y no hay traslados ni devoluciones entre empresas. Las bodegas sin
empresa (bases anteriores) forman su propio grupo de costo, como antes.

Este módulo solo lee modelos: lo usan el libro (`ledger`), las existencias y los reportes sin dependencias
circulares.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import StockLocation


def _all(session: Session) -> dict[int, StockLocation]:
    return {loc.id: loc for loc in session.scalars(select(StockLocation))}


def _warehouse_in(locs: dict[int, StockLocation], location_id: int | None) -> StockLocation | None:
    """Bodega de la ubicación: la primera marcada como bodega subiendo por el árbol, o la raíz."""
    node, seen, root = locs.get(location_id) if location_id else None, set(), None
    while node is not None and node.id not in seen:
        seen.add(node.id)
        if node.is_warehouse:
            return node
        root = node
        node = locs.get(node.parent_id) if node.parent_id else None
    return root


def warehouse_of(session: Session, location_id: int | None) -> StockLocation | None:
    return _warehouse_in(_all(session), location_id)


def warehouse_map(session: Session) -> dict[int, StockLocation | None]:
    """{id de ubicación: su bodega} para todas las ubicaciones (una sola consulta)."""
    locs = _all(session)
    return {lid: _warehouse_in(locs, lid) for lid in locs}


def is_consignment(session: Session, location_id: int | None) -> bool:
    wh = warehouse_of(session, location_id)
    return bool(wh is not None and wh.consignment_supplier_id)


def consignment_location_ids(session: Session) -> set[int]:
    """Todas las ubicaciones que pertenecen a una bodega en consignación."""
    return {lid for lid, wh in warehouse_map(session).items() if wh is not None and wh.consignment_supplier_id}


def company_id_of(session: Session, location_id: int | None) -> int | None:
    """Empresa propia dueña de la bodega de la ubicación (None si la bodega no tiene empresa)."""
    wh = warehouse_of(session, location_id)
    return wh.owner_company_id if wh is not None else None


def company_label(wh: StockLocation | None) -> str:
    return wh.owner_company.code if wh is not None and wh.owner_company is not None else ""


def own_location_ids(session: Session, company_id: int | None) -> set[int]:
    """Ubicaciones PROPIAS (no consignación) cuya bodega es de la empresa indicada; con None, las sin empresa."""
    out = set()
    for lid, wh in warehouse_map(session).items():
        if wh is not None and wh.consignment_supplier_id:
            continue
        if (wh.owner_company_id if wh is not None else None) == company_id:
            out.add(lid)
    return out


def company_location_ids(session: Session, company_id: int) -> set[int]:
    """Todas las ubicaciones (propias y de consignación) de las bodegas de una empresa: filtro de reportes."""
    return {lid for lid, wh in warehouse_map(session).items() if wh is not None and wh.owner_company_id == company_id}


def ownership_label(wh: StockLocation | None) -> str:
    return "Consignación" if wh is not None and wh.consignment_supplier_id else "Propia"
