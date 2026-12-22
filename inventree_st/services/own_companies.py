"""Empresas propias: las personas jurídicas dueñas de las bodegas (AL y ALSM).

No son proveedores (eso es `Company`). Decisión de Área Limpia (21-dic-2026): cada bodega es de una empresa; el
costo promedio se lleva por artículo y empresa; no hay traslados ni devoluciones entre empresas; requisiciones y
órdenes de compra llevan la empresa y una orden no mezcla empresas. Usuarios, áreas, centros de costo, artículos y
proveedores siguen siendo comunes a las dos.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import OwnCompany, PurchaseOrder, Requisition, StockLocation, User
from .common import ValidationError, require, require_text


def list_companies(session: Session, active_only: bool = False) -> list[OwnCompany]:
    q = select(OwnCompany).order_by(OwnCompany.code)
    if active_only:
        q = q.where(OwnCompany.active.is_(True))
    return list(session.scalars(q))


def has_companies(session: Session) -> bool:
    """¿Hay empresas propias activas? Mientras no haya, el aplicativo funciona como antes (sin empresa)."""
    return bool(session.scalar(select(func.count(OwnCompany.id)).where(OwnCompany.active.is_(True))))


def find(session: Session, text: str | None) -> OwnCompany | None:
    """Empresa por código o por nombre (sin distinguir mayúsculas)."""
    t = (text or "").strip().upper()
    if not t:
        return None
    return session.scalars(select(OwnCompany).where(
        (func.upper(OwnCompany.code) == t) | (func.upper(OwnCompany.name) == t))).first()


def _validate(session: Session, comp: OwnCompany | None, code: str, name: str) -> tuple[str, str]:
    code = require_text(code, "Código").upper()
    name = require_text(name, "Nombre")
    for col, val, label in ((OwnCompany.code, code, "código"), (OwnCompany.name, name, "nombre")):
        dup = session.scalars(select(OwnCompany).where(func.upper(col) == val.upper())).first()
        if dup is not None and (comp is None or dup.id != comp.id):
            raise ValidationError(f"Ya existe una empresa propia con ese {label}: {dup.code}.")
    return code, name


def create_company(session: Session, code: str, name: str, tax_id: str = "", active: bool = True,
                   user: User | None = None) -> OwnCompany:
    require(user, "admin")
    code, name = _validate(session, None, code, name)
    comp = OwnCompany(code=code, name=name, tax_id=(tax_id or "").strip(), active=bool(active))
    session.add(comp)
    session.flush()
    return comp


def update_company(session: Session, comp: OwnCompany, user: User | None = None, **fields) -> OwnCompany:
    require(user, "admin")
    code, name = _validate(session, comp, fields.get("code", comp.code), fields.get("name", comp.name))
    comp.code, comp.name = code, name
    if "tax_id" in fields:
        comp.tax_id = (fields["tax_id"] or "").strip()
    if "active" in fields:
        comp.active = bool(fields["active"])
    session.flush()
    return comp


def usage(session: Session, comp: OwnCompany) -> dict[str, int]:
    """Cuántas bodegas, requisiciones y órdenes usan la empresa (para mostrar antes de desactivarla)."""
    def n(model, col):
        return session.scalar(select(func.count(model.id)).where(col == comp.id)) or 0

    return {"bodegas": n(StockLocation, StockLocation.owner_company_id),
            "requisiciones": n(Requisition, Requisition.company_id),
            "ordenes": n(PurchaseOrder, PurchaseOrder.company_id)}


def check_company(session: Session, company_id: int | None, label: str = "la empresa") -> OwnCompany | None:
    """Valida la empresa elegida. Obligatoria cuando hay empresas propias registradas; opcional si no hay."""
    if not company_id:
        if has_companies(session):
            raise ValidationError(f"Elija {label}.")
        return None
    comp = session.get(OwnCompany, company_id)
    if comp is None or not comp.active:
        raise ValidationError(f"{label[0].upper()}{label[1:]} no existe o está inactiva.")
    return comp
