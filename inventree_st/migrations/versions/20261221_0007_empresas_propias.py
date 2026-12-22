"""Empresas propias y empresa dueña de cada bodega.

Decisión de Área Limpia (21-dic-2026): dos personas jurídicas (AL y ALSM) comparten el aplicativo; cada bodega es
de una empresa, el costo promedio se lleva por artículo y empresa y no hay traslados entre empresas.

- own_company: maestro de empresas propias (no confundir con `company`, que son los proveedores).
- stock_location.owner_company_id: empresa dueña de la bodega (la heredan sus estantes).
- requisition.company_id: empresa que requiere (antes solo el texto `agency`, que se conserva).
- purchase_order.company_id: empresa que compra (la de sus requisiciones).

Solo agrega una tabla y columnas vacías: no borra ni cambia datos. Las bodegas existentes quedan sin empresa
hasta que se les asigne.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-21 15:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'own_company',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('code', sa.String(length=20), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('tax_id', sa.String(length=50), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('code'),
        sa.UniqueConstraint('name'),
    )
    for table, fk in (('stock_location', 'owner_company_id'), ('requisition', 'company_id'),
                      ('purchase_order', 'company_id')):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column(fk, sa.Integer(), nullable=True))
            batch_op.create_index(batch_op.f(f'ix_{table}_{fk}'), [fk], unique=False)
            batch_op.create_foreign_key(f'fk_{table}_{fk}_own_company', 'own_company', [fk], ['id'])


def downgrade() -> None:
    for table, fk in (('purchase_order', 'company_id'), ('requisition', 'company_id'),
                      ('stock_location', 'owner_company_id')):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_constraint(f'fk_{table}_{fk}_own_company', type_='foreignkey')
            batch_op.drop_index(batch_op.f(f'ix_{table}_{fk}'))
            batch_op.drop_column(fk)
    op.drop_table('own_company')
