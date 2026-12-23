"""Usuarios y autenticación básica (contraseñas con PBKDF2-SHA256 de la librería estándar)."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import CostCenter, User
from ..status import Role
from .common import PERMISSIONS, ValidationError, can, require, require_text

_ITER = 390_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _ITER)
    return f"pbkdf2_sha256${_ITER}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, it, salt, digest = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(it))
    return hmac.compare_digest(dk.hex(), digest)


def _check_password(password: str) -> None:
    if len(password or "") < 8:
        raise ValidationError("La contraseña debe tener al menos 8 caracteres.")


def _area(session: Session, area_id: int | None) -> CostCenter | None:
    """Área del maestro (centro de costo de tipo «área», activo) o None."""
    if not area_id:
        return None
    area = session.get(CostCenter, area_id)
    if area is None or area.kind != "area" or not area.active:
        raise ValidationError("El área elegida no existe, está inactiva o no es un área del maestro.")
    return area


AREA_REQUIRED = ("El área es obligatoria: todo usuario activo debe pertenecer a un área. Si no existe, créala en "
                 "Config → Administración → «Áreas y aprobadores».")


def _clean_title(job_title: str | None) -> str:
    title = (job_title or "").strip()
    if len(title) > 100:
        raise ValidationError("El cargo admite máximo 100 caracteres.")
    return title


def create_user(session: Session, username: str, password: str, role: str = Role.VIEWER, full_name: str = "",
                department: str = "", user: User | None = None, *, area_id: int | None = None,
                job_title: str = "") -> User:
    """Crea un usuario. Cuando lo crea un administrador (`user`), el área es obligatoria. Sin `user` (primer
    administrador, semilla, scripts) puede quedar sin área, porque al instalar todavía no existen áreas."""
    require(user, "admin")
    username = require_text(username, "Usuario").lower()
    if session.scalars(select(User).where(func.lower(User.username) == username)).first():
        raise ValidationError(f"El usuario «{username}» ya existe.")
    if role not in Role.ALL:
        raise ValidationError("Rol inválido.")
    _check_password(password)
    area = _area(session, area_id)
    if area is None and user is not None:
        raise ValidationError(AREA_REQUIRED)
    u = User(username=username, password_hash=hash_password(password), role=role, full_name=full_name,
             department=area.name if area else department, area_id=area.id if area else None,
             job_title=_clean_title(job_title))
    session.add(u)
    session.flush()
    return u


def update_user(session: Session, target: User, *, role: str | None = None, active: bool | None = None,
                full_name: str | None = None, department: str | None = None, password: str | None = None,
                user: User | None = None, area_id: int | None | object = ...,
                job_title: str | None = None) -> User:
    """`area_id`: id del área, None para quitarla, u omitido para no cambiarla. Cuando edita un administrador
    (`user`), un usuario activo no puede quedar sin área; uno inactivo sí (para poder darlo de baja)."""
    require(user, "admin")
    if role is not None:
        if role not in Role.ALL:
            raise ValidationError("Rol inválido.")
        if target.role == Role.ADMIN and role != Role.ADMIN and _admin_count(session) <= 1:
            raise ValidationError("Debe quedar al menos un administrador activo.")
        if role != target.role and role not in PERMISSIONS["approve_area"]:
            areas = session.scalars(select(CostCenter.name).where(CostCenter.approver_id == target.id,
                                                                  CostCenter.active)).all()
            if areas:
                raise ValidationError(f"«{target.username}» es el aprobador de {', '.join(areas)}: asigna otro aprobador "
                                      "a esas áreas antes de darle un rol que no aprueba.")
        target.role = role
    if active is not None:
        if not active and target.role == Role.ADMIN and _admin_count(session) <= 1:
            raise ValidationError("Debe quedar al menos un administrador activo.")
        target.active = active
    if full_name is not None:
        target.full_name = full_name
    if department is not None:
        target.department = department
    if area_id is not ...:
        area = _area(session, area_id)
        target.area_id = area.id if area else None
        if area is not None:
            target.department = area.name  # texto anterior: se mantiene igual al área para reportes viejos
    if job_title is not None:
        target.job_title = _clean_title(job_title)
    if user is not None and target.active and target.area_id is None:
        raise ValidationError(AREA_REQUIRED)
    if password:
        _check_password(password)
        target.password_hash = hash_password(password)
    session.flush()
    return target


def set_area_approver(session: Session, area: CostCenter, approver_id: int | None,
                      user: User | None = None) -> CostCenter:
    """Asigna (o quita) el aprobador del primer nivel de un área. Las requisiciones pendientes en ese nivel pasan al
    nuevo aprobador; las ya aprobadas conservan quién las aprobó."""
    require(user, "admin")
    if area.kind != "area":
        raise ValidationError(f"«{area.label}» no es un área: el aprobador se asigna solo a áreas.")
    if approver_id:
        approver = session.get(User, approver_id)
        if approver is None or not approver.active:
            raise ValidationError("El aprobador debe ser un usuario activo.")
        if not can(approver, "approve_area"):
            raise ValidationError(f"«{approver.username}» tiene rol {Role.LABELS.get(approver.role, approver.role)}: "
                                  "dale primero el rol Aprobador de área (o Aprobador general).")
        area.approver = approver
    else:
        area.approver = None
    session.flush()
    return area


def approvers_without_role(session: Session) -> list[CostCenter]:
    """Áreas cuyo aprobador se asignó antes de que existiera el rol Aprobador de área y conserva otro rol. Siguen
    aprobando, para no detener requisiciones, hasta que el administrador les cambie el rol."""
    areas = session.scalars(select(CostCenter).where(CostCenter.kind == "area", CostCenter.active,
                                                     CostCenter.approver_id.is_not(None)).order_by(CostCenter.code))
    return [a for a in areas if a.approver.role not in PERMISSIONS["approve_area"]]


def change_own_password(session: Session, user: User, current: str, new: str) -> None:
    if not verify_password(current, user.password_hash):
        raise ValidationError("La contraseña actual no es correcta.")
    _check_password(new)
    user.password_hash = hash_password(new)
    session.flush()


def _admin_count(session: Session) -> int:
    return session.scalar(select(func.count(User.id)).where(User.role == Role.ADMIN, User.active.is_(True))) or 0


def authenticate(session: Session, username: str, password: str) -> User | None:
    u = session.scalars(select(User).where(func.lower(User.username) == (username or "").strip().lower())).first()
    if u is None or not u.active or not verify_password(password or "", u.password_hash):
        return None
    return u


def user_count(session: Session) -> int:
    return session.scalar(select(func.count(User.id))) or 0
