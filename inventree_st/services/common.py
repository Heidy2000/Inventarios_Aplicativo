"""Utilidades compartidas por los servicios: errores, cantidades, referencias, permisos."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import User
from ..status import Role


class ValidationError(Exception):
    """Error de negocio que la interfaz muestra al usuario tal cual."""


class PermissionDenied(ValidationError):
    pass


# ---------------------------------------------------------------- permisos
# Control de acceso por rol (revisado con Área Limpia el 22-dic-2026: cada perfil abre solo su módulo). Cada permiso es
# una capacidad; los menús (services/access.PAGE_PERMS) y los servicios usan los mismos nombres, así que ocultar una
# opción y rechazar la operación salen de esta misma tabla.
_REQUESTERS = {Role.ADMIN, Role.AREA_APPROVER, Role.REQUESTER}
_REQUISITIONS = _REQUESTERS | {Role.APPROVER}
PERMISSIONS: dict[str, set[str]] = {
    "view": set(Role.ALL),  # Mi cuenta y cerrar sesión
    "home": _REQUISITIONS,  # Inicio; Compras, Operador y Lectura entran directo a su módulo
    "request_view": _REQUISITIONS,  # abrir Requisiciones y seguir las que le corresponden
    # crear y enviar. El Aprobador general no crea: nadie podría aprobar las suyas (Área Limpia, 22-dic-2026)
    "request": _REQUESTERS,
    "reports": _REQUISITIONS | {Role.VIEWER},  # qué reportes ve cada uno depende de "inventory"
    # ver datos de inventario y costos dentro de los módulos que el rol abre
    "inventory": {Role.ADMIN, Role.APPROVER, Role.BUYER, Role.OPERATOR, Role.VIEWER},
    "purchase_view": {Role.ADMIN, Role.APPROVER, Role.BUYER},  # abrir Compras
    "stock_view": {Role.ADMIN, Role.APPROVER, Role.OPERATOR},  # abrir Almacén
    # registrar. El Aprobador general no registra (separación aprobar ≠ ejecutar, 16-dic-2026): aprueba y consulta.
    "purchase": {Role.ADMIN, Role.BUYER},  # órdenes de compra y de servicio, proveedores
    "stock": {Role.ADMIN, Role.OPERATOR},  # entradas, salidas, traslados, devoluciones, cargas, artículos, bodegas
    # quién puede ser asignado como aprobador de un área (primer nivel)
    "approve_area": {Role.APPROVER, Role.AREA_APPROVER},
    # aprobación general: SOLO el rol Aprobador general; todo pasa por ese perfil, ni el administrador la decide
    # (16-dic-2026). El administrador conserva devolver o anular una requisición atascada.
    "approve": {Role.APPROVER},
    "admin": {Role.ADMIN},
}


def can(user: User | None, perm: str) -> bool:
    if user is None:  # contexto de sistema (datos de ejemplo, pruebas)
        return True
    return bool(user.active) and user.role in PERMISSIONS.get(perm, set())


def require(user: User | None, perm: str) -> None:
    if not can(user, perm):
        raise PermissionDenied("No tienes permiso para realizar esta acción.")


def actor_name(user: User | None) -> str:
    return user.username if user is not None else "sistema"


# ---------------------------------------------------------------- cantidades
def to_decimal(value, field: str = "cantidad") -> Decimal:
    if value is None or value == "":
        raise ValidationError(f"La {field} es obligatoria.")
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"La {field} no es un número válido.") from None
    if not d.is_finite():
        raise ValidationError(f"La {field} no es un número válido.")
    return d


def positive(value, field: str = "cantidad") -> Decimal:
    d = to_decimal(value, field)
    if d <= 0:
        raise ValidationError(f"La {field} debe ser mayor que cero.")
    return d


def non_negative(value, field: str = "cantidad") -> Decimal:
    d = to_decimal(value, field)
    if d < 0:
        raise ValidationError(f"La {field} no puede ser negativa.")
    return d


def require_text(value: str | None, field: str) -> str:
    v = (value or "").strip()
    if not v:
        raise ValidationError(f"El campo «{field}» es obligatorio.")
    return v


# ---------------------------------------------------------------- referencias
def next_reference(session: Session, model, prefix: str) -> str:
    """Genera PREFIJO-0001, PREFIJO-0002... (InvenTree usa patrones configurables).

    El bloqueo por prefijo hace que dos usuarios simultáneos obtengan números distintos: el segundo espera a que el
    primero confirme y entonces ve su número.
    """
    from .locks import lock

    lock(session, keys=[f"ref:{prefix}"])
    refs = session.scalars(select(model.reference).where(model.reference.like(f"{prefix}-%"))).all()
    nums = [int(m.group(1)) for r in refs if (m := re.fullmatch(rf"{re.escape(prefix)}-(\d+)", r))]
    return f"{prefix}-{(max(nums) + 1 if nums else 1):04d}"


# ---------------------------------------------------------------- números de serie
def parse_serials(text: str, expected: int | None = None) -> list[str]:
    """Interpreta una lista de seriales: «1-5, 8, A100». Similar a extract_serial_numbers de InvenTree.

    Los rangos solo aplican a números enteros. Se rechazan duplicados y, si se indica,
    que la cantidad no coincida con la esperada.
    """
    serials: list[str] = []
    for chunk in re.split(r"[,\s;]+", (text or "").strip()):
        if not chunk:
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", chunk)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if b < a:
                raise ValidationError(f"Rango de seriales inválido: {chunk}")
            if b - a > 10000:
                raise ValidationError(f"Rango de seriales demasiado grande: {chunk}")
            serials.extend(str(n) for n in range(a, b + 1))
        else:
            serials.append(chunk)
    dupes = sorted({s for s in serials if serials.count(s) > 1})
    if dupes:
        raise ValidationError(f"Seriales repetidos: {', '.join(dupes)}")
    if expected is not None and len(serials) != expected:
        raise ValidationError(f"Se esperaban {expected} seriales y se indicaron {len(serials)}.")
    return serials
