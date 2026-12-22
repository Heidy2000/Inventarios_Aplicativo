"""Eliminar ventas y producción.

Área Limpia no vende ni fabrica. Desde el 10-dic-2026 el aplicativo no tenía pantallas de ventas, fabricación ni
listas de materiales, pero las tablas seguían en la base. Esta migración las elimina (pedido del 15-dic-2026):

- Tablas: sales_order_line, sales_order, build_order, bom_item.
- Columnas que apuntaban a ellas: stock_item.sales_order_id, customer_id, build_id, consumed_by_id y
  stock_movement.sales_order_id, build_id.

Se conserva el libro de movimientos: los movimientos antiguos de venta o producción siguen en el kardex con su tipo
y su número (pierden solo el enlace a la orden de venta o de producción, que ya no existe).

Los ítems de existencia que figuraban despachados a un cliente o consumidos por una orden de producción ya no
estaban en bodega (su salida está en el libro); antes de borrar esas marcas se dejan en cantidad 0, para que no
vuelvan a contarse como existencia. Así la conciliación libro = existencias no cambia.

IMPORTANTE: borra datos. Antes de aplicarla en Neon, saca un respaldo (Branches → Create branch). El downgrade
vuelve a crear las tablas y columnas, vacías: no recupera lo borrado.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-15 09:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None

_STOCK_ITEM_COLUMNS = ('sales_order_id', 'customer_id', 'build_id', 'consumed_by_id')
_MOVEMENT_COLUMNS = ('sales_order_id', 'build_id')
_TABLES = ('sales_order_line', 'sales_order', 'bom_item', 'build_order')  # en orden por llaves foráneas


def _columns(table: str) -> set[str]:
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    item_cols = _columns('stock_item')
    marks = [f"{c} IS NOT NULL" for c in ('customer_id', 'consumed_by_id') if c in item_cols]
    if marks:
        op.execute(f"UPDATE stock_item SET quantity = 0 WHERE {' OR '.join(marks)}")
    for table, cols in (('stock_item', _STOCK_ITEM_COLUMNS), ('stock_movement', _MOVEMENT_COLUMNS)):
        present = [c for c in cols if c in _columns(table)]
        if present:
            with op.batch_alter_table(table, schema=None) as batch_op:
                for c in present:
                    batch_op.drop_column(c)
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table in _TABLES:
        if table in existing:
            op.drop_table(table)


def downgrade() -> None:
    op.create_table(
        'sales_order',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reference', sa.String(length=64), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('customer_reference', sa.String(length=64), nullable=False),
        sa.Column('description', sa.String(length=250), nullable=False),
        sa.Column('status', sa.Integer(), nullable=False),
        sa.Column('target_date', sa.Date(), nullable=True),
        sa.Column('shipment_date', sa.Date(), nullable=True),
        sa.Column('created_by', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['customer_id'], ['company.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('reference'))
    op.create_table(
        'build_order',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reference', sa.String(length=64), nullable=False),
        sa.Column('part_id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=250), nullable=False),
        sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
        sa.Column('completed', sa.Numeric(precision=18, scale=5), nullable=False),
        sa.Column('status', sa.Integer(), nullable=False),
        sa.Column('source_location_id', sa.Integer(), nullable=True),
        sa.Column('destination_id', sa.Integer(), nullable=True),
        sa.Column('batch', sa.String(length=100), nullable=False),
        sa.Column('target_date', sa.Date(), nullable=True),
        sa.Column('completion_date', sa.Date(), nullable=True),
        sa.Column('created_by', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['destination_id'], ['stock_location.id']),
        sa.ForeignKeyConstraint(['part_id'], ['part.id']),
        sa.ForeignKeyConstraint(['source_location_id'], ['stock_location.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('reference'))
    op.create_table(
        'bom_item',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('assembly_id', sa.Integer(), nullable=False),
        sa.Column('sub_part_id', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
        sa.Column('reference', sa.String(length=250), nullable=False),
        sa.Column('optional', sa.Boolean(), nullable=False),
        sa.Column('note', sa.String(length=250), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['assembly_id'], ['part.id']),
        sa.ForeignKeyConstraint(['sub_part_id'], ['part.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('assembly_id', 'sub_part_id', name='uq_bom_line'))
    op.create_table(
        'sales_order_line',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('order_id', sa.Integer(), nullable=False),
        sa.Column('part_id', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
        sa.Column('shipped', sa.Numeric(precision=18, scale=5), nullable=False),
        sa.Column('sale_price', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['order_id'], ['sales_order.id']),
        sa.ForeignKeyConstraint(['part_id'], ['part.id']),
        sa.PrimaryKeyConstraint('id'))
    with op.batch_alter_table('stock_item', schema=None) as batch_op:
        batch_op.add_column(sa.Column('sales_order_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('customer_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('build_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('consumed_by_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_stock_item_sales_order_id', 'sales_order', ['sales_order_id'], ['id'])
        batch_op.create_foreign_key('fk_stock_item_customer_id', 'company', ['customer_id'], ['id'])
        batch_op.create_foreign_key('fk_stock_item_build_id', 'build_order', ['build_id'], ['id'])
        batch_op.create_foreign_key('fk_stock_item_consumed_by_id', 'build_order', ['consumed_by_id'], ['id'])
    with op.batch_alter_table('stock_movement', schema=None) as batch_op:
        batch_op.add_column(sa.Column('sales_order_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('build_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_stock_movement_sales_order_id', 'sales_order', ['sales_order_id'], ['id'])
        batch_op.create_foreign_key('fk_stock_movement_build_id', 'build_order', ['build_id'], ['id'])
