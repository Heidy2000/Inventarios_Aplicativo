"""Crea datos_iniciales/paquete.json.gz con el contenido de la base a la que apunta la app.

    python scripts/exportar_paquete.py

El repositorio es público, así que el paquete sale SIN usuarios. En los proveedores, contacto, teléfono, correo y
dirección van con datos FICTICIOS (reconocibles: @example.com, teléfonos 000-…), y se quita el número de identificación
de los que no son empresas (NIT que no empieza por 8 o 9).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inventree_st.db import make_engine, make_session_factory, resolve_database_url  # noqa: E402
from inventree_st.services import initial_load  # noqa: E402

COMPANY_NIT = re.compile(r"[89]\d{8}(-.*)?")


def clean(table: str, row: dict) -> dict:
    if table != "company":
        return row
    n = f"{row['id']:04d}"
    row = row | {"contact": f"Contacto ficticio {n}", "phone": f"000-{n}", "email": f"proveedor{n}@example.com",
                 "address": f"Dirección ficticia {n}"}
    if not COMPANY_NIT.fullmatch(row["tax_id"] or ""):
        row["tax_id"] = ""
    return row


if __name__ == "__main__":
    session = make_session_factory(make_engine(resolve_database_url()[0]))()
    data = initial_load.export_package(session, clean)
    session.close()
    initial_load.PACKAGE.parent.mkdir(exist_ok=True)
    initial_load.PACKAGE.write_bytes(data)
    print(f"{initial_load.PACKAGE}: {len(data):,} bytes")
