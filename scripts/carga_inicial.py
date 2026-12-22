"""Limpieza única y carga inicial del maestro del ERP anterior (dic-2026), todo o nada.

    python scripts/carga_inicial.py LIBROS_DIR                      # simulación: no guarda nada
    python scripts/carga_inicial.py LIBROS_DIR --ejecutar NOMBRE_BD  # borra y carga de verdad

Usa la misma conexión que la app (``[database] url`` de .streamlit/secrets.toml, luego DATABASE_URL, luego
SQLite local). ``NOMBRE_BD`` debe ser el nombre de la base a la que apunta esa conexión: así no se borra otra
por error.

Qué hace, en UNA transacción (si algo falla no queda nada a medias):
1. Conserva usuarios, áreas y centros de costo, bodegas y ubicaciones.
2. Borra todo lo demás: artículos, categorías, empresas, partes de proveedor, existencias, movimientos (kardex),
   requisiciones, órdenes de compra y de servicio, traslados, devoluciones y legalizaciones de consignación.
3. Carga los libros ``*.xlsx`` de LIBROS_DIR en orden de nombre (01_…, 02_…), con las mismas validaciones de la
   pantalla de carga masiva. Un libro cuyo nombre empiece por «00» se ignora (es el de revisión).
4. Vuelve a ligar cada bodega de consignación con su proveedor, buscándolo por NIT entre los cargados. Si el
   proveedor de una bodega de consignación no viene en los libros, esa empresa se conserva con su enlace.
5. Verifica que no haya filas con error y que el kardex cuadre; si no, deshace todo.

Antes de ejecutarlo saca un respaldo de la base (pg_dump o un branch de Neon): el borrado no tiene deshacer.
Después de esta carga inicial los artículos no se borran: se inactivan.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, func, select, update  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from inventree_st.db import init_db, make_engine, make_session_factory, resolve_database_url  # noqa: E402
from inventree_st.models import Base, Company, Part, StockLocation, User  # noqa: E402
from inventree_st.services import ledger  # noqa: E402
from inventree_st.services import masterdata as md  # noqa: E402
from inventree_st.status import Role  # noqa: E402

KEEP = {"users", "cost_center", "stock_location"}


def _nit(v: str | None) -> str:
    """Solo el número base del NIT (sin dígito de verificación ni puntos)."""
    digits = re.sub(r"[^0-9A-Za-z-]", "", v or "")
    return digits.split("-")[0].upper()


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    books = sorted(p for p in Path(args[0]).glob("*.xlsx") if not p.name.startswith(("00", "~$")))
    if not books:
        sys.exit(f"No hay libros .xlsx en {args[0]}")
    url, origen = resolve_database_url()
    db_name = make_url(url).database or ""
    ejecutar = "--ejecutar" in sys.argv
    if ejecutar and (len(args) < 2 or args[1] != db_name):
        sys.exit(f"Para ejecutar escribe el nombre de la base después de --ejecutar: {db_name!r}")
    print(f"Base: {make_url(url).host or 'archivo local'} / {db_name} (origen: {origen})")
    print("Modo:", "EJECUCIÓN (guarda)" if ejecutar else "simulación (no guarda nada)")

    engine = make_engine(url)
    init_db(engine)  # aplica migraciones pendientes (0006 incluida)
    s = make_session_factory(engine)()
    try:
        admin = s.scalars(select(User).where(User.role == Role.ADMIN, User.active.is_(True))
                          .order_by(User.id)).first()
        if admin is None:
            sys.exit("No hay un administrador activo para registrar la carga.")

        sheets_by_book = [(b, md.read_upload(b.name, b.read_bytes())) for b in books]
        book_nits = {_nit(n) for _, sh in sheets_by_book if "empresas" in sh
                     for n in sh["empresas"].get("nit", []) if isinstance(n, str) and n.strip()}

        # 1. Enlaces de consignación, para recuperarlos después de borrar las empresas
        links, kept_companies = [], set()
        for loc in s.scalars(select(StockLocation).where(StockLocation.consignment_supplier_id.is_not(None))):
            sup = loc.consignment_supplier
            if _nit(sup.tax_id) and _nit(sup.tax_id) in book_nits:
                links.append((loc.id, loc.pathstring, _nit(sup.tax_id), sup.name))
            else:
                kept_companies.add(sup.id)
                print(f"AVISO: «{sup.name}» (consignación de {loc.pathstring}) no viene en los libros: se conserva.")

        # 2. Borrado: tablas hijas primero
        print("\nBorrando:")
        s.execute(update(StockLocation).where(StockLocation.consignment_supplier_id.not_in(kept_companies or {0}))
                  .values(consignment_supplier_id=None))
        for table in reversed(Base.metadata.sorted_tables):
            if table.name in KEEP:
                continue
            stmt = delete(table)
            if table.name == "company" and kept_companies:
                stmt = stmt.where(table.c.id.not_in(kept_companies))
            n = s.execute(stmt).rowcount
            if n:
                print(f"  {table.name}: {n}")
        s.flush()
        s.expunge_all()  # los objetos leídos antes del borrado ya no existen
        admin = s.get(User, admin.id)

        # 3. Carga de los libros
        errors = 0
        for book, sheets in sheets_by_book:
            unknown = md.unknown_columns(sheets)
            if unknown:
                print(f"  ADVERTENCIA {book.name}: columnas que se ignoran {unknown}")
            res = md.run(s, sheets, commit=True, user=admin)
            bad = [r for r in res if r["Resultado"] == md.ERROR]
            errors += len(bad)
            print(f"\n{book.name}:")
            print(md.summarize(res).to_string(index=False))
            for r in bad[:20]:
                print(f"  ERROR fila {r['Fila']} {r['Clave']}: {r['Detalle']}")

        # 4. Consignación: proveedor por NIT
        if links:
            by_nit = {_nit(c.tax_id): c for c in s.scalars(select(Company)) if c.tax_id}
            print("\nBodegas de consignación:")
            for loc_id, path, nit, old_name in links:
                comp = by_nit.get(nit)
                if comp:
                    s.execute(update(StockLocation).where(StockLocation.id == loc_id)
                              .values(consignment_supplier_id=comp.id))
                    print(f"  {path} → {comp.name} (NIT {comp.tax_id})")
                else:
                    errors += 1
                    print(f"  ERROR {path}: no se encontró el proveedor «{old_name}» (NIT {nit or 'vacío'})")

        # 5. Verificación
        diffs = ledger.reconcile(s)
        if diffs:
            errors += 1
            print("ERROR: el kardex no cuadra con las existencias:", diffs[:5])
        print(f"\nArtículos: {s.scalar(select(func.count(Part.id)))} · "
              f"Empresas: {s.scalar(select(func.count(Company.id)))}")
        if errors:
            s.rollback()
            sys.exit(f"\n{errors} errores: no se guardó NADA. Corrige los libros y vuelve a correrlo.")
        if ejecutar:
            s.commit()
            print("\nListo: limpieza y carga inicial GUARDADAS.")
        else:
            s.rollback()
            print("\nSimulación correcta: no se guardó nada. Corre de nuevo con --ejecutar para guardar.")
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


if __name__ == "__main__":
    main()
