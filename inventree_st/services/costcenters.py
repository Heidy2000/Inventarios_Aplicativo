"""Centros de costo: áreas, vehículos (placas) y otros destinos a los que se carga un consumo.

Decisión de Área Limpia (10-dic-2026): toda requisición lleva obligatoriamente un centro de costo o una placa,
elegido de esta lista maestra, y se conserva hasta la salida de inventario.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import CostCenter, User
from .common import ValidationError, require, require_text

KINDS = {"area": "Área", "vehiculo": "Vehículo (placa)", "otro": "Otro"}


def _accounting(code) -> str:
    return (code or "").strip().upper()


def _validate(session: Session, cc: CostCenter | None, code: str, name: str, kind: str, area_id: int | None):
    code = require_text(code, "Código").upper()
    name = require_text(name, "Nombre")
    if kind not in KINDS:
        raise ValidationError(f"Tipo de centro de costo inválido: «{kind}». Opciones: {', '.join(KINDS)}.")
    dup = session.scalars(select(CostCenter).where(func.upper(CostCenter.code) == code)).first()
    if dup is not None and (cc is None or dup.id != cc.id):
        raise ValidationError(f"Ya existe el centro de costo {code}.")
    if area_id:
        area = session.get(CostCenter, area_id)
        if area is None or area.kind != "area":
            raise ValidationError("El área a la que pertenece debe ser un centro de costo de tipo «Área».")
        if cc is not None and area.id == cc.id:
            raise ValidationError("Un centro de costo no puede pertenecer a sí mismo.")
    return code, name


def create_cost_center(session: Session, code: str, name: str, kind: str = "area", area_id: int | None = None,
                       active: bool = True, user: User | None = None, accounting_code: str = "") -> CostCenter:
    require(user, "stock")
    code, name = _validate(session, None, code, name, kind, area_id)
    cc = CostCenter(code=code, name=name, kind=kind, area_id=area_id or None, active=active,
                    accounting_code=_accounting(accounting_code))
    session.add(cc)
    session.flush()
    return cc


def update_cost_center(session: Session, cc: CostCenter, user: User | None = None, **fields) -> CostCenter:
    require(user, "stock")
    kind = fields.get("kind", cc.kind)
    area_id = fields.get("area_id", cc.area_id) or None
    code, name = _validate(session, cc, fields.get("code", cc.code), fields.get("name", cc.name), kind, area_id)
    if kind != "area" and cc.kind == "area" and session.scalar(
            select(func.count(CostCenter.id)).where(CostCenter.area_id == cc.id)):
        raise ValidationError("Otros centros de costo pertenecen a esta área: no puede dejar de ser «Área».")
    cc.code, cc.name, cc.kind, cc.area_id = code, name, kind, area_id
    if "active" in fields:
        cc.active = bool(fields["active"])
    if "accounting_code" in fields:
        cc.accounting_code = _accounting(fields["accounting_code"])
    session.flush()
    return cc


def by_code(session: Session, code: str) -> CostCenter | None:
    c = (code or "").strip().upper()
    return session.scalars(select(CostCenter).where(func.upper(CostCenter.code) == c)).first() if c else None


def active_cost_centers(session: Session) -> list[CostCenter]:
    return list(session.scalars(select(CostCenter).where(CostCenter.active.is_(True)).order_by(CostCenter.code)))


def check_active(session: Session, cost_center_id: int | None, label: str = "El centro de costo") -> CostCenter:
    """Devuelve el centro de costo si existe y está activo; si no, error claro."""
    if not cost_center_id:
        raise ValidationError(f"{label} es obligatorio (área o placa).")
    cc = session.get(CostCenter, cost_center_id)
    if cc is None:
        raise ValidationError(f"{label} no existe.")
    if not cc.active:
        raise ValidationError(f"{label} {cc.code} está inactivo.")
    return cc
