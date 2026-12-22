"""Las migraciones de Alembic deben producir exactamente el esquema de models.py, y una base creada antes de
Alembic (con create_all) debe poder adoptarlas sin perder datos."""

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from inventree_st.db import BASELINE_REVISION, LEGACY_ADDED_COLUMNS, LEGACY_BASELINE_TABLES, init_db
from inventree_st.models import Base


def _differences(engine):
    with engine.connect() as conn:
        mc = MigrationContext.configure(conn, opts={"compare_type": True})
        return compare_metadata(mc, Base.metadata)


def _revision(engine):
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def _schema_at(engine, revision):
    from alembic import command

    from inventree_st.db import _alembic_config

    with engine.begin() as conn:
        command.upgrade(_alembic_config(conn), revision)


def test_migraciones_igual_a_modelos(session):
    """Si falla: se cambió models.py sin crear la migración (alembic revision --autogenerate -m "...")."""
    engine = session.get_bind()
    assert _differences(engine) == []
    assert _revision(engine) is not None


def test_tablas_base_congeladas_coinciden_con_modelo():
    # ventas y producción: tablas de la revisión base que la migración 0005 elimina
    removed = {"bom_item", "build_order", "sales_order", "sales_order_line"}
    assert set(LEGACY_BASELINE_TABLES) - removed <= set(Base.metadata.tables)
    assert not removed & set(Base.metadata.tables)


def test_base_anterior_a_alembic_se_adopta_sin_perder_datos(session):
    engine = session.get_bind()
    session.close()
    # Simula la base de Neon: creada con create_all de una versión vieja (sin las columnas agregadas después)
    # y sin alembic_version.
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
    Base.metadata.drop_all(engine)
    # El esquema de la revisión base (sin lo que agregaron migraciones posteriores), sin alembic_version
    _schema_at(engine, BASELINE_REVISION)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
        conn.execute(text("DROP TABLE service_receipt"))
        for table, column, _ in reversed(LEGACY_ADDED_COLUMNS):
            if engine.dialect.name == "postgresql":
                conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column} CASCADE"))
        conn.execute(text("INSERT INTO company (name, description, tax_id, website, phone, email, contact, address, "
                          "currency, is_supplier, is_customer, is_manufacturer, active) VALUES "
                          "('Proveedor viejo', '', '', '', '', '', '', '', 'COP', TRUE, FALSE, FALSE, TRUE)"))

    init_db(engine)

    assert _revision(engine) is not None
    assert _differences(engine) == []
    assert "service_receipt" in inspect(engine).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT name FROM company")).scalar_one() == "Proveedor viejo"
    with engine.begin() as conn:  # deja la base vacía para la limpieza del fixture
        conn.execute(text("DELETE FROM company"))


def test_init_db_es_idempotente(session):
    engine = session.get_bind()
    before = _revision(engine)
    init_db(engine)
    assert _revision(engine) == before
    assert BASELINE_REVISION


def test_migracion_quita_ventas_y_produccion_sin_inflar_existencias(session):
    """0005 elimina ventas/producción; un ítem que figuraba despachado a un cliente queda en 0 y el movimiento
    antiguo sigue en el libro."""
    from alembic import command

    from inventree_st.db import _alembic_config

    engine = session.get_bind()
    session.close()
    with engine.begin() as conn:
        command.downgrade(_alembic_config(conn), "0004")
        conn.execute(text("INSERT INTO company (name, description, tax_id, website, phone, email, contact, address, "
                          "currency, is_supplier, is_customer, is_manufacturer, active) VALUES "
                          "('Cliente', '', '', '', '', '', '', '', 'COP', FALSE, TRUE, FALSE, TRUE)"))
        conn.execute(text("INSERT INTO part (name, revision, description, keywords, units, minimum_stock, link, notes,"
                          " active, assembly, component, trackable, purchaseable, salable, virtual) VALUES "
                          "('P', '', '', '', 'und', 0, '', '', TRUE, FALSE, TRUE, FALSE, TRUE, FALSE, FALSE)"))
        conn.execute(text("INSERT INTO stock_location (name, description, structural, external, is_warehouse) "
                          "VALUES ('B', '', FALSE, FALSE, TRUE)"))
        conn.execute(text("INSERT INTO sales_order (reference, customer_id, customer_reference, description, status, "
                          "created_by) SELECT 'OV-1', id, '', '', 30, '' FROM company"))
        conn.execute(text("INSERT INTO stock_item (part_id, location_id, quantity, batch, status, packaging, notes, "
                          "customer_id, sales_order_id) SELECT (SELECT id FROM part), (SELECT id FROM stock_location),"
                          " 4, '', 10, '', '', (SELECT id FROM company), id FROM sales_order"))
        conn.execute(text("INSERT INTO stock_item (part_id, location_id, quantity, batch, status, packaging, notes) "
                          "SELECT (SELECT id FROM part), (SELECT id FROM stock_location), 6, '', 10, '', ''"))
        conn.execute(text("INSERT INTO stock_movement (reference, type, date, created_by, notes, invoice_number, "
                          "delivered_by, received_by, work_order, sales_order_id) SELECT 'MV-1', 40, "
                          "CURRENT_TIMESTAMP, 's', '', '', '', '', '', id FROM sales_order"))
    init_db(engine)
    tables = set(inspect(engine).get_table_names())
    assert not {"sales_order", "sales_order_line", "build_order", "bom_item"} & tables
    assert "customer_id" not in {c["name"] for c in inspect(engine).get_columns("stock_item")}
    with engine.begin() as conn:
        assert sorted(float(q) for q in conn.execute(text("SELECT quantity FROM stock_item")).scalars()) == [0, 6]
        assert conn.execute(text("SELECT reference FROM stock_movement")).scalar_one() == "MV-1"
        for t in ("stock_movement", "stock_item", "stock_location", "part", "company"):
            conn.execute(text(f"DELETE FROM {t}"))
    assert _differences(engine) == []
