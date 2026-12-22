"""Entorno de Alembic.

La URL sale, en este orden, de: la conexión que pasa ``inventree_st.db.migrate`` (arranque de la app y
pruebas), ``-x url=...`` en la línea de comandos, o la misma búsqueda que usa la app
(secrets.toml → DATABASE_URL → SQLite local).
"""

from alembic import context

from inventree_st.models import Base

target_metadata = Base.metadata


def _configure(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        # SQLite no sabe alterar columnas: Alembic recrea la tabla ("batch"). En Postgres no cambia nada.
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        _configure(connection)
        return
    from inventree_st.db import make_engine, normalize_url, resolve_database_url

    url = context.get_x_argument(as_dictionary=True).get("url")
    url = normalize_url(url) if url else resolve_database_url()[0]
    engine = make_engine(url)
    with engine.begin() as conn:
        _configure(conn)
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Las migraciones sin conexión (offline) no se usan en este proyecto.")
run()
