"""Qué páginas (módulos) puede abrir cada usuario. Sin Streamlit, para poder probarlo.

app.py arma el menú solo con las páginas que `page_allowed` acepta, y Streamlit no abre por dirección una página
que no esté en el menú («Page not found»). Además, cada operación de los servicios vuelve a validar su permiso:
ocultar una opción no es la única barrera.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import User
from ..status import Role
from .common import PERMISSIONS, can

# url_path de la página → permiso de services/common.PERMISSIONS que exige
PAGE_PERMS: dict[str, str] = {
    "inicio": "home", "reportes": "reports", "cuenta": "view", "cerrar-sesion": "view",
    # requisiciones: cada uno ve solo las que le corresponden (visible_requisitions_filter)
    "requisiciones": "request_view", "requisiciones-servicios": "request_view",
    "aprobaciones": "approve_area",  # o ser aprobador de un área, o administrador (ver page_allowed)
    # módulos: abrirlos exige "…_view"; registrar en ellos, "purchase" o "stock" (lo valida cada servicio)
    "compras": "purchase_view", "empresas": "purchase_view",
    "existencias": "stock_view", "partes": "stock_view", "categorias": "stock_view",
    "trazabilidad": "stock_view", "movimiento": "stock_view",
    "ubicaciones": "stock_view", "centros-costo": "stock_view",
    # registrar movimientos de bodega
    "entradas": "stock", "salidas": "stock", "traslados": "stock", "devoluciones": "stock", "legalizacion": "stock",
    "carga-masiva": "stock",
    "admin": "admin",
}

# Página que se abre al ingresar: la primera que el rol tenga permitida
LANDING_ORDER = ("inicio", "compras", "existencias", "reportes", "cuenta")


def page_allowed(session: Session, user: User | None, url_path: str) -> bool:
    """¿Puede el usuario abrir la página? Una página sin entrada en PAGE_PERMS solo la abre el administrador, para que
    una página nueva no quede abierta a todos por olvido."""
    if url_path == "aprobaciones":
        from .requisitions import is_area_approver

        return (can(user, "approve_area") or can(user, "admin")  # el admin entra a vigilar las atascadas
                # aprobadores asignados antes de que existiera el rol Aprobador de área: siguen decidiendo
                or (user is not None and is_area_approver(session, user)))
    return can(user, PAGE_PERMS.get(url_path, "admin"))


def landing_page(session: Session, user: User | None) -> str:
    return next(p for p in LANDING_ORDER if page_allowed(session, user, p))


def role_matrix() -> list[dict[str, str]]:
    """Qué hace cada rol en cada módulo, calculado de PERMISSIONS para que la pantalla no diga algo distinto de lo que
    el sistema aplica."""
    def has(role: str, perm: str) -> bool:
        return role in PERMISSIONS[perm]

    def module(role: str, view: str, write: str) -> str:
        return "Registra" if has(role, write) else "Consulta" if has(role, view) else ""

    return [{
        "Rol": Role.LABELS[r],
        "Inicio": "✔" if has(r, "home") else "",
        "Requisiciones": "Crea y consulta" if has(r, "request") else "Consulta" if has(r, "request_view") else "",
        "Aprobaciones": ("General" if has(r, "approve") else "Su área" if has(r, "approve_area")
                         else "Devuelve o anula" if has(r, "admin") else ""),
        "Compras": module(r, "purchase_view", "purchase"),
        "Almacén": module(r, "stock_view", "stock"),
        "Reportes": ("" if not has(r, "reports") else "Todos" if has(r, "inventory") else "Solo requisiciones"),
        "Administración": "✔" if has(r, "admin") else "",
    } for r in Role.ALL]
