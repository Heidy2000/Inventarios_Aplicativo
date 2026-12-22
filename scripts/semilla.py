"""Carga datos de ejemplo en la base configurada, sin pasar por la pantalla.

    python scripts/semilla.py

Usa la misma conexión que la app (``[database] url`` de .streamlit/secrets.toml, luego DATABASE_URL,
luego SQLite local). Crea las tablas si faltan, un administrador ``admin`` si la base no tiene usuarios
(contraseña: ``[auth] admin_password`` de secrets.toml o, si no hay, ``admin12345``) y los usuarios de
demostración (contraseña ``demo12345``). Solo carga datos en una base sin artículos.

Pensado para la base LOCAL: se niega a correr contra una base que no esté en esta máquina, salvo con
``--permitir-remota``.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from inventree_st.db import init_db, make_engine, make_session_factory, resolve_database_url, session_scope  # noqa: E402
from inventree_st.models import User  # noqa: E402
from inventree_st.seed import has_data, load_demo_data  # noqa: E402
from inventree_st.services import users as usvc  # noqa: E402
from inventree_st.status import Role  # noqa: E402

LOCALES = {None, "", "localhost", "127.0.0.1", "::1"}


def _clave_admin() -> str:
    try:
        import streamlit as st

        auth = st.secrets.get("auth")
        if auth and auth.get("admin_password"):
            return str(auth["admin_password"])
    except Exception:  # noqa: BLE001 — sin secrets.toml
        pass
    return "admin12345"


def main() -> None:
    url, origen = resolve_database_url()
    host = make_url(url).host
    if host not in LOCALES and "--permitir-remota" not in sys.argv:
        sys.exit(f"La base está en {host} (origen: {origen}). Este guion es para la base local; "
                 "si de verdad quieres cargar datos de ejemplo allí, agrega --permitir-remota.")
    engine = make_engine(url)
    init_db(engine)
    with session_scope(make_session_factory(engine)) as s:
        if not s.scalar(select(func.count(User.id))):
            usvc.create_user(s, "admin", _clave_admin(), Role.ADMIN, "Administrador")
            print("Administrador creado: usuario admin")
        if has_data(s):
            print("La base ya tiene artículos: no se cargó nada más.")
            return
        load_demo_data(s, with_demo_users=True)
    print(f"Datos de ejemplo cargados en {origen}. Usuarios de demostración con contraseña demo12345.")


if __name__ == "__main__":
    main()
