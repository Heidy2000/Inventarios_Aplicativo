"""Bloqueos para operaciones simultáneas de varios usuarios (PostgreSQL).

Problema que resuelve: cada operación lee un saldo o un estado, decide y luego escribe. Si dos usuarios lo hacen al
mismo tiempo, los dos leen el mismo valor y el segundo pisa al primero (se entregan 16 unidades de un saldo de 10, o
dos documentos reciben el mismo consecutivo).

Solución: antes de leer lo que se va a modificar, la transacción toma un bloqueo que dura hasta que se confirma o se
revierte. Quien llega segundo espera unos milisegundos y luego lee el valor ya actualizado.

- ``parts``: un bloqueo por artículo. Lo toman todas las funciones que cambian existencias o el kardex de ese artículo
  (entradas, salidas, ajustes, traslados, cargas). Protege el saldo y el costo promedio.
- ``rows``: bloqueo de la fila de un documento (requisición, orden de compra) mientras se cambia su estado o se
  atiende, para que dos personas no lo aprueben, conviertan o despachen a la vez.
- ``keys``: bloqueo por nombre, p. ej. el prefijo de un consecutivo («ref:SAL») o un número de factura.

Orden fijo para evitar bloqueos cruzados (deadlocks): primero filas, luego artículos (de menor a mayor), luego
nombres. Si aun así PostgreSQL detecta uno, revierte una de las transacciones y la interfaz pide reintentar.

En SQLite (solo desarrollo y pruebas) no hace nada: SQLite ya permite un único escritor a la vez.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

_NS_PART = 1  # espacio de nombres de pg_advisory_xact_lock para artículos
_NS_KEY = 2  # espacio de nombres para bloqueos por nombre


def _held(session: Session) -> set:
    """Bloqueos ya tomados en la transacción actual (se reinicia con cada transacción nueva)."""
    tx = session.get_transaction()
    if session.info.get("_locks_tx") is not tx:
        session.info["_locks_tx"] = tx
        session.info["_locks"] = set()
    return session.info["_locks"]


def is_postgres(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def lock(session: Session, *, rows: Iterable = (), parts: Iterable[int | None] = (), keys: Iterable[str] = ()) -> None:
    """Toma los bloqueos indicados hasta el final de la transacción y vuelve a leer los datos.

    Después de tomar un bloqueo nuevo, los objetos ya cargados en la sesión se marcan como vencidos: al usarlos se
    leen otra vez de la base, con los cambios que otro usuario acabe de confirmar.
    """
    if not is_postgres(session):
        return
    held = _held(session)
    row_keys = sorted({(type(o).__tablename__, o.id, type(o)) for o in rows if o is not None and o.id is not None},
                      key=lambda k: (k[0], k[1]))
    part_ids = sorted({int(p) for p in parts if p})
    names = sorted({str(k) for k in keys if k})
    wanted = [("row", t, i) for t, i, _ in row_keys] + [("part", p) for p in part_ids] + [("key", k) for k in names]
    if all(w in held for w in wanted):
        return
    session.flush()  # lo pendiente de esta transacción se escribe antes de releer
    for table, oid, model in row_keys:
        if ("row", table, oid) not in held:
            session.execute(select(model.id).where(model.id == oid).with_for_update())
            held.add(("row", table, oid))
    for pid in part_ids:
        if ("part", pid) not in held:
            session.execute(text("SELECT pg_advisory_xact_lock(:ns, :id)"), {"ns": _NS_PART, "id": pid})
            held.add(("part", pid))
    for name in names:
        if ("key", name) not in held:
            session.execute(text("SELECT pg_advisory_xact_lock(:ns, hashtext(:k))"), {"ns": _NS_KEY, "k": name})
            held.add(("key", name))
    session.expire_all()
