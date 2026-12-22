"""Datos del maestro de artículos y proveedores del ERP anterior.

Para cargar el maestro exportado del ERP (dic-2026) sin perder información:

- part.name pasa de 100 a 200 caracteres (hay nombres de hasta 198).
- La unicidad de part pasa de (nombre, revisión) a (nombre, IPN, revisión), como en InvenTree: el ERP tiene
  nombres repetidos con códigos distintos. Sin código, el servicio sigue exigiendo nombre + revisión únicos.
- part.tax_rate: IVA % habitual del artículo (se sugiere al registrar entradas; la factura manda).
- part.tax_exempt: exento de IVA.
- part.product_line: línea o marca (SCANIA, IVECO, MULTIMARCA…).
- part.bin_code: ubicación física (estante) que traía el ERP; texto, porque no se sabe a qué bodega pertenece.
- part.legacy_id, part.legacy_class_seq y part.legacy_created: Id, consecutivo de clase y fecha de creación en el
  ERP anterior.
- company.legacy_created: fecha de creación del proveedor en el ERP anterior.

Solo agrega columnas (vacías en los registros existentes) y amplía un largo: no borra datos.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-21 09:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('part', schema=None) as batch_op:
        batch_op.alter_column('name', existing_type=sa.String(length=100), type_=sa.String(length=200),
                              existing_nullable=False)
        batch_op.drop_constraint('uq_part_name_revision', type_='unique')
        batch_op.create_unique_constraint('uq_part_name_ipn_revision', ['name', 'IPN', 'revision'])
        batch_op.add_column(sa.Column('tax_rate', sa.Numeric(precision=6, scale=3), nullable=True))
        batch_op.add_column(sa.Column('tax_exempt', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column('product_line', sa.String(length=100), nullable=False, server_default=''))
        batch_op.add_column(sa.Column('bin_code', sa.String(length=50), nullable=False, server_default=''))
        batch_op.add_column(sa.Column('legacy_id', sa.String(length=50), nullable=False, server_default=''))
        batch_op.add_column(sa.Column('legacy_class_seq', sa.String(length=10), nullable=False, server_default=''))
        batch_op.add_column(sa.Column('legacy_created', sa.Date(), nullable=True))
    with op.batch_alter_table('company', schema=None) as batch_op:
        batch_op.add_column(sa.Column('legacy_created', sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('company', schema=None) as batch_op:
        batch_op.drop_column('legacy_created')
    with op.batch_alter_table('part', schema=None) as batch_op:
        batch_op.drop_column('legacy_created')
        batch_op.drop_column('legacy_class_seq')
        batch_op.drop_column('legacy_id')
        batch_op.drop_column('bin_code')
        batch_op.drop_column('product_line')
        batch_op.drop_column('tax_exempt')
        batch_op.drop_column('tax_rate')
        # Falla si ya hay nombres repetidos con códigos distintos: hay que diferenciarlos antes de bajar
        batch_op.drop_constraint('uq_part_name_ipn_revision', type_='unique')
        batch_op.create_unique_constraint('uq_part_name_revision', ['name', 'revision'])
        batch_op.alter_column('name', existing_type=sa.String(length=200), type_=sa.String(length=100),
                              existing_nullable=False)
