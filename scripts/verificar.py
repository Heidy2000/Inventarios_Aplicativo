"""Verificación completa antes de subir cambios: lo mismo en local que en la CI.

    python scripts/verificar.py            ruff + pruebas con SQLite + pruebas con Postgres
    python scripts/verificar.py sqlite     ruff + pruebas con SQLite (no necesita Docker)

Las pruebas con Postgres usan TEST_DATABASE_URL o, si no está definida, la base `inventarios_test`
del contenedor de docker-compose.yml (levántalo antes con `docker compose up -d --wait db`; este
guion no lo levanta). Esa base se BORRA en cada corrida.

Funciona igual en Windows, macOS y Linux: no necesita bash.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
POSTGRES_LOCAL = "postgresql://inventarios:solo-local@127.0.0.1:55460/inventarios_test"


def paso(titulo: str, comando: list[str], env: dict[str, str] | None = None) -> None:
    print(f"\n== {titulo}", flush=True)
    resultado = subprocess.run(comando, cwd=RAIZ, env={**os.environ, **(env or {})})
    if resultado.returncode != 0:
        print(f"\nNO CUMPLE: {titulo}", file=sys.stderr)
        sys.exit(resultado.returncode)


def postgres_disponible(url: str) -> bool:
    from sqlalchemy import create_engine, text

    from inventree_st.db import normalize_url

    try:
        with create_engine(normalize_url(url), connect_args={"connect_timeout": 3}).connect() as c:
            c.execute(text("select 1"))
        return True
    except Exception as exc:  # noqa: BLE001 — se informa y se detiene
        print(f"No hay conexión con {url.split('@')[-1]}: {exc.__class__.__name__}", file=sys.stderr)
        return False


def main() -> None:
    modo = sys.argv[1] if len(sys.argv) > 1 else "todo"
    if modo not in ("todo", "sqlite"):
        sys.exit("uso: python scripts/verificar.py [sqlite]")
    sys.path.insert(0, str(RAIZ))
    py = sys.executable

    paso("ruff check", [py, "-m", "ruff", "check", ".", "--select", "F,E9"])
    paso("pytest con SQLite en memoria", [py, "-m", "pytest", "-q"], env={"TEST_DATABASE_URL": "sqlite://"})
    if modo == "todo":
        url = os.environ.get("TEST_DATABASE_URL") or POSTGRES_LOCAL
        if url.startswith("sqlite"):
            url = POSTGRES_LOCAL
        if not postgres_disponible(url):
            sys.exit("NO CUMPLE: levanta Postgres con `docker compose up -d --wait db` "
                     "o usa `python scripts/verificar.py sqlite`.")
        paso("pytest con PostgreSQL", [py, "-m", "pytest", "-q"], env={"TEST_DATABASE_URL": url})
    print(f"\nverificar.py {modo}: todo cumple")


if __name__ == "__main__":
    main()
