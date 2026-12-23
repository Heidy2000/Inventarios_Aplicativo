"""Carga inicial desde el paquete del repositorio (``datos_iniciales/paquete.json.gz``).

La carga masiva guarda fila por fila (unas 10 consultas por artículo): con la base en otro servidor, los 13.678
artículos tardarían demasiado. Este paquete ya trae los datos validados y se inserta por bloques, en una transacción.

Reglas:
- Solo se puede usar mientras el kardex esté vacío (una vez). Nunca borra ni modifica usuarios.
- Lo que ya exista (artículo por código, proveedor por nombre, centro de costo por código, bodega y categoría por
  ruta, empresa propia por código) se reutiliza sin cambiarlo; solo se agrega lo que falta.
- Al final el kardex debe cuadrar con las existencias; si no, se deshace todo.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Date, DateTime, Numeric, func, insert, select, text, update
from sqlalchemy.orm import Session

from ..models import (
    Company, CostCenter, OwnCompany, Part, PartCategory, StockItem, StockItemTracking, StockLocation, StockMovement,
    StockMovementLine, User,
)
from . import ledger
from .common import ValidationError, require
from .locks import is_postgres

PACKAGE = Path(__file__).resolve().parents[2] / "datos_iniciales" / "paquete.json.gz"


def _tree_key(row: dict) -> tuple:
    return row["parent_id"], row["name"].casefold()


# En orden de dependencias. La función da la clave natural con la que se reconoce una fila que ya existe;
# None = la tabla debe estar vacía.
TABLES: list[tuple[type, Callable[[dict], object] | None]] = [
    (OwnCompany, lambda r: r["code"].casefold()),
    (Company, lambda r: r["name"].casefold()),
    (CostCenter, lambda r: r["code"].casefold()),
    (StockLocation, _tree_key),
    (PartCategory, _tree_key),
    (Part, lambda r: (r["IPN"] or "").casefold() or None),
    (StockMovement, None),
    (StockItem, None),
    (StockItemTracking, None),
    (StockMovementLine, None),
]


def _rows(session: Session, table) -> list[dict]:
    return [dict(r) for r in session.execute(select(table).order_by(table.c.id)).mappings()]


def _self_fk(table) -> str | None:
    return next((c.name for c in table.columns for fk in c.foreign_keys if fk.column.table is table), None)


def _parents_first(rows: list[dict], fk: str | None) -> list[dict]:
    if fk is None:
        return rows
    out, done, pending = [], {None}, rows
    while pending:
        ready = [r for r in pending if r[fk] in done]
        if not ready:
            raise ValidationError("El paquete tiene una jerarquía incompleta.")
        out += ready
        done |= {r["id"] for r in ready}
        pending = [r for r in pending if r["id"] not in done]
    return out


# ---------------------------------------------------------------- crear el paquete
def export_package(session: Session, clean: Callable[[str, dict], dict] = lambda table, row: row) -> bytes:
    """Paquete con el contenido de la base, sin usuarios. ``clean`` permite quitar datos que no deben salir."""
    data = {}
    for model, _ in TABLES:
        table = model.__table__
        rows = [clean(table.name, r) for r in _rows(session, table)]
        if table.name == "cost_center":  # los aprobadores son usuarios y no viajan en el paquete
            rows = [r | {"approver_id": None} for r in rows]
        data[table.name] = {"columnas": [c.name for c in table.columns],
                            "filas": [[r[c.name] for c in table.columns] for r in rows]}
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                     default=lambda v: v.isoformat() if isinstance(v, date) else str(v))
    return gzip.compress(raw.encode("utf-8"), mtime=0)


# ---------------------------------------------------------------- cargar el paquete
def _read(data: bytes) -> dict[str, list[dict]]:
    try:
        raw = json.loads(gzip.decompress(data))
        return {t: [dict(zip(d["columnas"], f, strict=True)) for f in d["filas"]] for t, d in raw.items()}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ValidationError(f"El paquete de datos iniciales no se puede leer: {e}") from None


def _convert(table, row: dict) -> dict:
    out = {}
    for k, v in row.items():
        kind = table.c[k].type
        if v is not None and isinstance(kind, DateTime):
            v = datetime.fromisoformat(v)
        elif v is not None and isinstance(kind, Date):
            v = date.fromisoformat(v)
        elif v is not None and isinstance(kind, Numeric):
            v = Decimal(v)
        out[k] = v
    return out


def is_available(session: Session) -> bool:
    """Hay paquete en el repositorio y el kardex todavía está vacío."""
    return PACKAGE.exists() and not session.scalar(select(func.count(StockMovement.id)))


def load_package(session: Session, data: bytes, user: User | None = None) -> dict[str, tuple[int, int]]:
    """Carga el paquete. Devuelve por tabla (filas agregadas, filas que ya existían). No hace commit."""
    require(user, "admin")
    if is_postgres(session):  # dos cargas a la vez: la segunda espera y encuentra el kardex con datos
        session.execute(text("LOCK TABLE stock_movement IN SHARE ROW EXCLUSIVE MODE"))
    for model, key in TABLES:
        if key is None and session.scalar(select(func.count(model.id))):
            raise ValidationError("El inventario ya tiene movimientos o existencias. La carga inicial solo se puede "
                                  "hacer una vez, con el kardex vacío.")
    package = _read(data)
    ids: dict[str, dict[int, int]] = {}  # tabla → id del paquete → id en esta base
    summary = {}
    for model, key in TABLES:
        table = model.__table__
        existing = {key(r): r["id"] for r in _rows(session, table)} if key else {}
        existing.pop(None, None)
        offset = session.scalar(select(func.max(table.c.id))) or 0
        mine = ids[table.name] = {}
        refs = {c.name: fk.column.table.name for c in table.columns for fk in c.foreign_keys}
        rows = _parents_first(package[table.name], _self_fk(table))
        new = []
        for row in rows:
            row = _convert(table, row)
            for col, target in refs.items():
                if row[col] is not None:
                    row[col] = ids[target][row[col]]
            found = existing.get(key(row)) if key else None
            if found:
                mine[row["id"]] = found
                continue
            mine[row["id"]] = row["id"] = row["id"] + offset
            if table.name == "stock_item_tracking" and (row["deltas"] or {}).get("location"):
                row["deltas"] = row["deltas"] | {"location": ids["stock_location"][row["deltas"]["location"]]}
            new.append(row)
        block = 20000 // len(table.columns)  # por debajo del máximo de parámetros por consulta de cada motor
        for i in range(0, len(new), block):
            session.execute(insert(table).values(new[i:i + block]))
        if new and is_postgres(session):
            session.execute(text(f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                                 f"(SELECT max(id) FROM {table.name}))"))
        summary[table.name] = (len(new), len(rows) - len(new))
    # un artículo que ya existía inactivo y trae existencia se reactiva: si no, no se podría entregar
    session.execute(update(Part).where(Part.active.is_(False), Part.id.in_(select(StockItem.part_id)))
                    .values(active=True), execution_options={"synchronize_session": False})
    session.expire_all()
    if ledger.reconcile(session):
        raise ValidationError("El kardex no cuadra con las existencias del paquete: no se cargó nada.")
    return summary
