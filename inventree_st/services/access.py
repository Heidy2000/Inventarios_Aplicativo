"""Qué páginas (módulos) puede abrir cada usuario. Sin Streamlit, para poder probarlo.

app.py arma el menú solo con las páginas que `page_allowed` acepta, y Streamlit no abre por dirección una página
que no esté en el menú («Page not found»). Además, cada operación de los servicios vuelve a validar su permiso:
ocultar una opción no es la única barrera.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import User
from .common import can

# url_path de la página → permiso de services/common.PERMISSIONS que exige
PAGE_PERMS: dict[str, str] = {
    # abiertas a todos (pedido de Área Limpia, 16-dic-2026): el contenido se filtra según el usuario
    "": "view", "inicio": "view",  # Inicio es la página por defecto: Streamlit le deja url_path vacío
    "reportes": "reports", "cuenta": "view", "cerrar-sesion": "view",
    # requisiciones: todos entran, pero cada uno ve solo las que le corresponden (visible_requisitions_filter)
    "requisiciones": "view", "requisiciones-servicios": "view",
    "aprobaciones": "approve",  # o ser aprobador de un área, o administrador (ver page_allowed)
    # compras y consultas de inventario: solo lectura para quien no tenga "edit"
    "compras": "inventory", "empresas": "inventory",
    "existencias": "inventory", "partes": "inventory", "categorias": "inventory",
    "trazabilidad": "inventory", "movimiento": "inventory",
    "ubicaciones": "inventory", "centros-costo": "inventory",
    # registrar movimientos de bodega
    "entradas": "edit", "salidas": "edit", "traslados": "edit", "devoluciones": "edit", "legalizacion": "edit",
    "carga-masiva": "edit",
    "admin": "admin",
}


def page_allowed(session: Session, user: User | None, url_path: str) -> bool:
    """¿Puede el usuario abrir la página? Una página sin entrada en PAGE_PERMS solo la abre el administrador, para que
    una página nueva no quede abierta a todos por olvido."""
    if url_path == "aprobaciones":
        from .requisitions import is_area_approver

        return (can(user, "approve") or can(user, "admin")  # el admin entra a vigilar las atascadas
                or (user is not None and is_area_approver(session, user)))
    return can(user, PAGE_PERMS.get(url_path, "admin"))
