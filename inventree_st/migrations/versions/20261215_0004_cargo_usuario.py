"""Cargo del usuario.

- users.job_title: cargo (texto libre, opcional). Los usuarios existentes quedan con cargo vacío.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-15 08:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('job_title', sa.String(length=100), nullable=False, server_default=''))


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('job_title')
