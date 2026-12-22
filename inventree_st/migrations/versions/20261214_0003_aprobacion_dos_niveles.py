"""Aprobación de requisiciones en dos niveles (fase 4).

- users.area_id: área del usuario (centro de costo de tipo «área»). Se llena con el texto anterior de
  `users.department` cuando coincide con el nombre o el código de un área; si no coincide queda vacío y la
  pantalla de usuarios lo señala.
- cost_center.approver_id: gerente o responsable que aprueba el primer nivel de las requisiciones del área.
- requisition: quién aprobó cada nivel y quién anuló (con motivo).
- requisition_line.approved_quantity: cantidad aprobada. Las requisiciones ya aprobadas con la regla anterior quedan
  con aprobada = solicitada (no se reinterpretan).
- requisition_event.action: tipo de acción de la bitácora (vacío en los registros anteriores).
No se borra ni se cambia ningún dato existente fuera de estos campos nuevos.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14 20:34:34.931259
"""

from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

# estados de requisición ya aprobados con la regla anterior: Aprobada, Convertida en OC, Atendida parcialmente,
# Atendida (y Cancelada después de aprobar no importa: no se vuelve a usar)
_APPROVED_BEFORE = (30, 50, 55, 70)


def upgrade() -> None:
    with op.batch_alter_table('cost_center', schema=None) as batch_op:
        batch_op.add_column(sa.Column('approver_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_cost_center_approver_id_users', 'users', ['approver_id'], ['id'])

    with op.batch_alter_table('requisition', schema=None) as batch_op:
        batch_op.add_column(sa.Column('area_approved_by', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('area_approved_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('general_approved_by', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('general_approved_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('cancelled_by', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('cancelled_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('cancel_reason', sa.Text(), nullable=False, server_default=''))

    with op.batch_alter_table('requisition_event', schema=None) as batch_op:
        batch_op.add_column(sa.Column('action', sa.String(length=20), nullable=False, server_default=''))

    with op.batch_alter_table('requisition_line', schema=None) as batch_op:
        batch_op.add_column(sa.Column('approved_quantity', sa.Numeric(precision=18, scale=5), nullable=True))

    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('area_id', sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f('ix_users_area_id'), ['area_id'], unique=False)
        batch_op.create_foreign_key('fk_users_area_id_cost_center', 'cost_center', ['area_id'], ['id'])

    # ---- datos: solo se completan los campos nuevos
    op.execute(
        "UPDATE users SET area_id = (SELECT MIN(cc.id) FROM cost_center cc WHERE cc.kind = 'area' AND "
        "(LOWER(TRIM(cc.name)) = LOWER(TRIM(users.department)) OR LOWER(TRIM(cc.code)) = LOWER(TRIM(users.department))))"
        " WHERE TRIM(users.department) <> ''")
    op.execute(
        "UPDATE requisition_line SET approved_quantity = quantity WHERE requisition_id IN "
        f"(SELECT id FROM requisition WHERE status IN {_APPROVED_BEFORE})")


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_constraint('fk_users_area_id_cost_center', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_users_area_id'))
        batch_op.drop_column('area_id')

    with op.batch_alter_table('requisition_line', schema=None) as batch_op:
        batch_op.drop_column('approved_quantity')

    with op.batch_alter_table('requisition_event', schema=None) as batch_op:
        batch_op.drop_column('action')

    with op.batch_alter_table('requisition', schema=None) as batch_op:
        batch_op.drop_column('cancel_reason')
        batch_op.drop_column('cancelled_at')
        batch_op.drop_column('cancelled_by')
        batch_op.drop_column('general_approved_at')
        batch_op.drop_column('general_approved_by')
        batch_op.drop_column('area_approved_at')
        batch_op.drop_column('area_approved_by')

    with op.batch_alter_table('cost_center', schema=None) as batch_op:
        batch_op.drop_constraint('fk_cost_center_approver_id_users', type_='foreignkey')
        batch_op.drop_column('approver_id')
