"""Empresas (proveedores) y partes de proveedor."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Company, Part, SupplierPart, User
from .common import ValidationError, non_negative, positive, require, require_text

COMPANY_FIELDS = ("name", "description", "tax_id", "website", "phone", "email", "contact", "address", "currency",
                  "is_supplier", "is_customer", "is_manufacturer", "active", "legacy_created")


def _validate_company(session: Session, data: dict, company_id: int | None) -> dict:
    data["name"] = require_text(data.get("name"), "Nombre")
    other = session.scalars(select(Company).where(func.lower(Company.name) == data["name"].lower())).first()
    if other is not None and other.id != company_id:
        raise ValidationError(f"Ya existe una empresa llamada «{data['name']}».")
    if not (data.get("is_supplier") or data.get("is_customer") or data.get("is_manufacturer")):
        raise ValidationError("Marque la empresa como proveedor.")
    cur = (data.get("currency") or "COP").strip().upper()
    if len(cur) != 3:
        raise ValidationError("La moneda debe ser un código ISO de 3 letras (COP, USD...).")
    data["currency"] = cur
    return data


def create_company(session: Session, user: User | None = None, **data) -> Company:
    require(user, "purchase")
    data = _validate_company(session, {k: v for k, v in data.items() if k in COMPANY_FIELDS}, None)
    c = Company(**data)
    session.add(c)
    session.flush()
    return c


def update_company(session: Session, company: Company, user: User | None = None, **changes) -> Company:
    require(user, "purchase")
    data = {k: getattr(company, k) for k in COMPANY_FIELDS}
    data.update({k: v for k, v in changes.items() if k in COMPANY_FIELDS})
    data = _validate_company(session, data, company.id)
    for k, v in data.items():
        setattr(company, k, v)
    session.flush()
    return company


def create_supplier_part(session: Session, part: Part, supplier: Company, SKU: str, *, pack_quantity=1,
                         base_cost=None, manufacturer: str = "", MPN: str = "", description: str = "",
                         packaging: str = "", lead_time_days: int | None = None, primary: bool = False,
                         link: str = "", user: User | None = None, _skip_perm: bool = False) -> SupplierPart:
    if not _skip_perm:
        require(user, "purchase")
    if not supplier.is_supplier:
        raise ValidationError(f"«{supplier.name}» no está marcada como proveedor.")
    if not part.purchaseable:
        raise ValidationError(f"«{part.name}» no está marcada como comprable.")
    SKU = require_text(SKU, "SKU")
    if session.scalars(select(SupplierPart).where(SupplierPart.supplier_id == supplier.id,
                                                  SupplierPart.SKU == SKU)).first():
        raise ValidationError(f"El proveedor ya tiene una parte con SKU «{SKU}».")
    if primary:
        for sp in part.supplier_parts:
            sp.primary = False
    sp = SupplierPart(part_id=part.id, supplier_id=supplier.id, SKU=SKU, pack_quantity=positive(pack_quantity,
                      "cantidad por empaque"), base_cost=None if base_cost in (None, "") else non_negative(
                      base_cost, "costo"), manufacturer=manufacturer, MPN=MPN, description=description,
                      packaging=packaging, lead_time_days=lead_time_days, primary=primary, link=link)
    session.add(sp)
    session.flush()
    return sp


def default_supplier_part(part: Part) -> SupplierPart | None:
    """Parte de proveedor preferida: la marcada como principal, si no la de menor costo unitario."""
    active = [sp for sp in part.supplier_parts if sp.active]
    if not active:
        return None
    for sp in active:
        if sp.primary:
            return sp
    priced = [sp for sp in active if sp.base_cost is not None]
    if priced:
        return min(priced, key=lambda sp: sp.base_cost / sp.pack_quantity)
    return active[0]
