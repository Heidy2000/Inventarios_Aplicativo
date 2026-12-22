"""Conexión a la base de datos.

Orden de búsqueda de la URL:
1. ``st.secrets["database"]["url"]`` (Streamlit Community Cloud o .streamlit/secrets.toml)
2. variable de entorno ``DATABASE_URL``
3. SQLite local ``data/inventree.db`` (solo para desarrollo: en Streamlit Cloud el disco es efímero)
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

DEFAULT_SQLITE = Path(__file__).resolve().parent.parent / "data" / "inventree.db"


def _secret_url() -> str | None:
    try:
        import streamlit as st

        db = st.secrets.get("database")
        if db and db.get("url"):
            return str(db["url"])
    except Exception:  # sin secrets.toml o fuera de Streamlit
        return None
    return None


def resolve_database_url() -> tuple[str, str]:
    """Devuelve (url, origen)."""
    url = _secret_url()
    source = "st.secrets"
    if not url:
        url = os.environ.get("DATABASE_URL")
        source = "variable DATABASE_URL"
    if not url:
        DEFAULT_SQLITE.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{DEFAULT_SQLITE}", "SQLite local (respaldo)"
    return normalize_url(url), source


def normalize_url(url: str) -> str:
    """Fija el driver psycopg (v3) para Postgres.

    Neon y Supabase entregan "postgresql://..." o "postgres://..."; SQLAlchemy no acepta el segundo y,
    según su versión, elige un driver distinto para el primero. Fijarlo evita sorpresas al desplegar.
    """
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # SQLite no valida llaves foráneas por defecto
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        return engine
    # pool_pre_ping evita errores cuando Neon/Supabase cierran conexiones inactivas
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=300)


MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
BASELINE_REVISION = "0001"

# --- Solo para bases creadas ANTES de Alembic (con create_all), p. ej. la de Neon -------------------------
# Esas bases pueden no tener columnas o tablas que se agregaron después. Antes de marcarlas con la revisión
# base se completan con estas dos listas. Están CONGELADAS: un cambio nuevo del esquema va en una migración
# (alembic revision --autogenerate), nunca aquí.
LEGACY_ADDED_COLUMNS = [
    ("requisition_line", "stock_at_request", "NUMERIC(18, 5)"),
    ("stock_location", "is_warehouse", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ("stock_location", "consignment_supplier_id", "INTEGER REFERENCES company(id)"),
    ("requisition", "cost_center_id", "INTEGER REFERENCES cost_center(id)"),
    ("requisition", "work_order", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("stock_movement", "cost_center_id", "INTEGER REFERENCES cost_center(id)"),
    ("stock_movement", "work_order", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("stock_movement_line", "list_price", "NUMERIC(18, 4)"),
    ("stock_movement_line", "discount_pct", "NUMERIC(9, 6) NOT NULL DEFAULT 0"),
    ("stock_movement_line", "tax_in_value", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ("cost_center", "accounting_code", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ("purchase_order", "purchase_type", "VARCHAR(16) NOT NULL DEFAULT 'estrategica'"),
    ("purchase_order", "order_type", "VARCHAR(16) NOT NULL DEFAULT 'compra'"),
    ("requisition", "kind", "VARCHAR(16) NOT NULL DEFAULT 'elementos'"),
    ("requisition", "agency", "VARCHAR(128) NOT NULL DEFAULT ''"),
    ("requisition", "purchase_type", "VARCHAR(16) NOT NULL DEFAULT 'estrategica'"),
    ("requisition", "area_id", "INTEGER REFERENCES cost_center(id)"),
    ("requisition", "budgeted", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ("requisition", "delivery_deadline", "DATE"),
]
LEGACY_BASELINE_TABLES = (
    "bom_item", "build_order", "company", "consignment_settlement", "consignment_settlement_line", "cost_center",
    "movement_attachment", "part", "part_category", "purchase_order", "purchase_order_line", "requisition",
    "requisition_attachment", "requisition_event", "requisition_line", "sales_order", "sales_order_line",
    "service_receipt", "stock_item", "stock_item_tracking", "stock_location", "stock_movement",
    "stock_movement_line", "supplier_part", "users",
)


def _alembic_config(connection):
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.attributes["connection"] = connection
    return cfg


def _complete_legacy_schema(conn) -> None:
    """Deja una base creada con create_all igual a la revisión base, sin tocar sus datos."""
    existing = set(inspect(conn).get_table_names())
    # Las tablas de la base que una migración posterior elimina (ventas y producción, 0005) ya no están en el
    # modelo: si faltan no se crean (la migración que las elimina tolera que no existan).
    current = [t for t in LEGACY_BASELINE_TABLES if t in Base.metadata.tables]
    missing = [Base.metadata.tables[t] for t in current if t not in existing]
    if missing:
        Base.metadata.create_all(conn, tables=missing)
    insp = inspect(conn)
    for table, column, ddl in LEGACY_ADDED_COLUMNS:
        if column not in {c["name"] for c in insp.get_columns(table)}:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
    # Los ALTER anteriores no creaban los índices que el modelo declara para esas columnas.
    insp = inspect(conn)
    for name in current:
        present = {ix["name"] for ix in insp.get_indexes(name)}
        columns = {c["name"] for c in insp.get_columns(name)}
        for index in Base.metadata.tables[name].indexes:
            # solo los de la revisión base: los de columnas agregadas después los crea su migración
            if index.name not in present and {c.name for c in index.columns} <= columns:
                index.create(conn)


def init_db(engine: Engine) -> None:
    """Lleva la base a la última versión del esquema con Alembic (se llama al arrancar la app).

    - Base vacía: aplica todas las migraciones.
    - Base creada antes de Alembic (tiene tablas pero no ``alembic_version``): completa lo que le falte,
      la marca con la revisión base y aplica las migraciones posteriores. Los datos no se tocan.
    - Base ya migrada: aplica solo las migraciones pendientes.
    Todo ocurre en una transacción: si algo falla, la base queda como estaba (en Postgres).
    """
    from alembic import command

    sqlite = engine.dialect.name == "sqlite"
    with engine.connect() as conn:
        if sqlite:
            # En SQLite, quitar o cambiar columnas obliga a recrear la tabla («batch»). Si otras tablas la referencian
            # y las llaves foráneas están activas, borrar la tabla vieja falla. Se apagan mientras se migra (solo
            # surte efecto fuera de una transacción) y al final se verifica que no quede ninguna referencia rota.
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.commit()
        try:
            with conn.begin():
                cfg = _alembic_config(conn)
                tables = set(inspect(conn).get_table_names())
                if "alembic_version" not in tables and tables & set(Base.metadata.tables):
                    _complete_legacy_schema(conn)
                    command.stamp(cfg, BASELINE_REVISION)
                command.upgrade(cfg, "head")
                if sqlite:
                    broken = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                    if broken:
                        raise RuntimeError(f"La migración dejó referencias rotas: {broken[:5]}")
        finally:
            if sqlite:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                conn.commit()


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Una transacción: confirma si todo sale bien y revierte ante cualquier error."""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
