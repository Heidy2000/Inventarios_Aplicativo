"""Esquema base: todas las tablas tal como estaban al adoptar Alembic (13-dic-2026).

Las bases creadas antes con create_all se marcan con esta revisión sin ejecutarla (ver db.migrate).

Revision ID: 0001
Revises: 
Create Date: 2026-12-13 18:10:33.671520
"""

from alembic import op
import sqlalchemy as sa


revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('company',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('description', sa.String(length=500), nullable=False),
    sa.Column('tax_id', sa.String(length=50), nullable=False),
    sa.Column('website', sa.String(length=250), nullable=False),
    sa.Column('phone', sa.String(length=50), nullable=False),
    sa.Column('email', sa.String(length=250), nullable=False),
    sa.Column('contact', sa.String(length=100), nullable=False),
    sa.Column('address', sa.String(length=250), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('is_supplier', sa.Boolean(), nullable=False),
    sa.Column('is_customer', sa.Boolean(), nullable=False),
    sa.Column('is_manufacturer', sa.Boolean(), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('cost_center',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=150), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('area_id', sa.Integer(), nullable=True),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('accounting_code', sa.String(length=32), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['area_id'], ['cost_center.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('code')
    )
    op.create_table('users',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('username', sa.String(length=64), nullable=False),
    sa.Column('full_name', sa.String(length=128), nullable=False),
    sa.Column('department', sa.String(length=128), nullable=False),
    sa.Column('role', sa.String(length=20), nullable=False),
    sa.Column('password_hash', sa.String(length=256), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('username')
    )
    op.create_table('requisition',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('reference', sa.String(length=64), nullable=False),
    sa.Column('department', sa.String(length=128), nullable=False),
    sa.Column('requested_by', sa.String(length=64), nullable=False),
    sa.Column('justification', sa.Text(), nullable=False),
    sa.Column('needed_by', sa.Date(), nullable=True),
    sa.Column('status', sa.Integer(), nullable=False),
    sa.Column('submitted_at', sa.DateTime(), nullable=True),
    sa.Column('decided_by', sa.String(length=64), nullable=True),
    sa.Column('decided_at', sa.DateTime(), nullable=True),
    sa.Column('decision_notes', sa.Text(), nullable=False),
    sa.Column('cost_center_id', sa.Integer(), nullable=True),
    sa.Column('work_order', sa.String(length=64), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('agency', sa.String(length=128), nullable=False),
    sa.Column('purchase_type', sa.String(length=16), nullable=False),
    sa.Column('area_id', sa.Integer(), nullable=True),
    sa.Column('budgeted', sa.Boolean(), nullable=False),
    sa.Column('delivery_deadline', sa.Date(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['area_id'], ['cost_center.id'], ),
    sa.ForeignKeyConstraint(['cost_center_id'], ['cost_center.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reference')
    )
    with op.batch_alter_table('requisition', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_requisition_cost_center_id'), ['cost_center_id'], unique=False)

    op.create_table('sales_order',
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
    sa.ForeignKeyConstraint(['customer_id'], ['company.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reference')
    )
    op.create_table('stock_location',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('description', sa.String(length=250), nullable=False),
    sa.Column('parent_id', sa.Integer(), nullable=True),
    sa.Column('structural', sa.Boolean(), nullable=False),
    sa.Column('external', sa.Boolean(), nullable=False),
    sa.Column('is_warehouse', sa.Boolean(), nullable=False),
    sa.Column('consignment_supplier_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['consignment_supplier_id'], ['company.id'], ),
    sa.ForeignKeyConstraint(['parent_id'], ['stock_location.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('parent_id', 'name', name='uq_location_name_per_parent')
    )
    op.create_table('part_category',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('description', sa.String(length=250), nullable=False),
    sa.Column('parent_id', sa.Integer(), nullable=True),
    sa.Column('structural', sa.Boolean(), nullable=False),
    sa.Column('default_location_id', sa.Integer(), nullable=True),
    sa.Column('default_keywords', sa.String(length=250), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['default_location_id'], ['stock_location.id'], ),
    sa.ForeignKeyConstraint(['parent_id'], ['part_category.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('parent_id', 'name', name='uq_category_name_per_parent')
    )
    op.create_table('purchase_order',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('reference', sa.String(length=64), nullable=False),
    sa.Column('supplier_id', sa.Integer(), nullable=False),
    sa.Column('supplier_reference', sa.String(length=64), nullable=False),
    sa.Column('description', sa.String(length=250), nullable=False),
    sa.Column('status', sa.Integer(), nullable=False),
    sa.Column('destination_id', sa.Integer(), nullable=True),
    sa.Column('issue_date', sa.Date(), nullable=True),
    sa.Column('target_date', sa.Date(), nullable=True),
    sa.Column('complete_date', sa.Date(), nullable=True),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('purchase_type', sa.String(length=16), nullable=False),
    sa.Column('order_type', sa.String(length=16), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['destination_id'], ['stock_location.id'], ),
    sa.ForeignKeyConstraint(['supplier_id'], ['company.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reference')
    )
    op.create_table('requisition_attachment',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('requisition_id', sa.Integer(), nullable=False),
    sa.Column('filename', sa.String(length=255), nullable=False),
    sa.Column('content_type', sa.String(length=100), nullable=False),
    sa.Column('size', sa.Integer(), nullable=False),
    sa.Column('data', sa.LargeBinary(), nullable=False),
    sa.Column('description', sa.String(length=250), nullable=False),
    sa.Column('uploaded_by', sa.String(length=64), nullable=False),
    sa.Column('uploaded_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['requisition_id'], ['requisition.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('requisition_attachment', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_requisition_attachment_requisition_id'), ['requisition_id'], unique=False)

    op.create_table('requisition_event',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('requisition_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.Integer(), nullable=False),
    sa.Column('at', sa.DateTime(), nullable=False),
    sa.Column('user', sa.String(length=64), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['requisition_id'], ['requisition.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('requisition_event', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_requisition_event_requisition_id'), ['requisition_id'], unique=False)

    op.create_table('consignment_settlement',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('reference', sa.String(length=32), nullable=False),
    sa.Column('supplier_id', sa.Integer(), nullable=False),
    sa.Column('period', sa.String(length=7), nullable=False),
    sa.Column('invoice_number', sa.String(length=64), nullable=False),
    sa.Column('invoice_date', sa.Date(), nullable=False),
    sa.Column('purchase_order_id', sa.Integer(), nullable=True),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['purchase_order_id'], ['purchase_order.id'], ),
    sa.ForeignKeyConstraint(['supplier_id'], ['company.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reference')
    )
    with op.batch_alter_table('consignment_settlement', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_consignment_settlement_period'), ['period'], unique=False)
        batch_op.create_index(batch_op.f('ix_consignment_settlement_supplier_id'), ['supplier_id'], unique=False)

    op.create_table('part',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('IPN', sa.String(length=100), nullable=True),
    sa.Column('revision', sa.String(length=100), nullable=False),
    sa.Column('description', sa.String(length=250), nullable=False),
    sa.Column('keywords', sa.String(length=250), nullable=False),
    sa.Column('category_id', sa.Integer(), nullable=True),
    sa.Column('units', sa.String(length=20), nullable=False),
    sa.Column('minimum_stock', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('default_location_id', sa.Integer(), nullable=True),
    sa.Column('link', sa.String(length=250), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('assembly', sa.Boolean(), nullable=False),
    sa.Column('component', sa.Boolean(), nullable=False),
    sa.Column('trackable', sa.Boolean(), nullable=False),
    sa.Column('purchaseable', sa.Boolean(), nullable=False),
    sa.Column('salable', sa.Boolean(), nullable=False),
    sa.Column('virtual', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['category_id'], ['part_category.id'], ),
    sa.ForeignKeyConstraint(['default_location_id'], ['stock_location.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('IPN'),
    sa.UniqueConstraint('name', 'revision', name='uq_part_name_revision')
    )
    op.create_table('bom_item',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('assembly_id', sa.Integer(), nullable=False),
    sa.Column('sub_part_id', sa.Integer(), nullable=False),
    sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('reference', sa.String(length=250), nullable=False),
    sa.Column('optional', sa.Boolean(), nullable=False),
    sa.Column('note', sa.String(length=250), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['assembly_id'], ['part.id'], ),
    sa.ForeignKeyConstraint(['sub_part_id'], ['part.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('assembly_id', 'sub_part_id', name='uq_bom_line')
    )
    op.create_table('build_order',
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
    sa.ForeignKeyConstraint(['destination_id'], ['stock_location.id'], ),
    sa.ForeignKeyConstraint(['part_id'], ['part.id'], ),
    sa.ForeignKeyConstraint(['source_location_id'], ['stock_location.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reference')
    )
    op.create_table('consignment_settlement_line',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('settlement_id', sa.Integer(), nullable=False),
    sa.Column('part_id', sa.Integer(), nullable=False),
    sa.Column('cost_center_id', sa.Integer(), nullable=True),
    sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('list_price', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('discount_pct', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('unit_cost', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('tax_rate', sa.Numeric(precision=6, scale=3), nullable=False),
    sa.Column('tax_amount', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('value', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('tax_in_value', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['cost_center_id'], ['cost_center.id'], ),
    sa.ForeignKeyConstraint(['part_id'], ['part.id'], ),
    sa.ForeignKeyConstraint(['settlement_id'], ['consignment_settlement.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('consignment_settlement_line', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_consignment_settlement_line_cost_center_id'), ['cost_center_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_consignment_settlement_line_part_id'), ['part_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_consignment_settlement_line_settlement_id'), ['settlement_id'], unique=False)

    op.create_table('sales_order_line',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('part_id', sa.Integer(), nullable=False),
    sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('shipped', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('sale_price', sa.Numeric(precision=18, scale=4), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['order_id'], ['sales_order.id'], ),
    sa.ForeignKeyConstraint(['part_id'], ['part.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('supplier_part',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('part_id', sa.Integer(), nullable=False),
    sa.Column('supplier_id', sa.Integer(), nullable=False),
    sa.Column('SKU', sa.String(length=100), nullable=False),
    sa.Column('manufacturer', sa.String(length=100), nullable=False),
    sa.Column('MPN', sa.String(length=100), nullable=False),
    sa.Column('description', sa.String(length=250), nullable=False),
    sa.Column('packaging', sa.String(length=50), nullable=False),
    sa.Column('pack_quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('base_cost', sa.Numeric(precision=18, scale=4), nullable=True),
    sa.Column('lead_time_days', sa.Integer(), nullable=True),
    sa.Column('primary', sa.Boolean(), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('link', sa.String(length=250), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['part_id'], ['part.id'], ),
    sa.ForeignKeyConstraint(['supplier_id'], ['company.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('supplier_id', 'SKU', name='uq_supplier_sku')
    )
    op.create_table('requisition_line',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('requisition_id', sa.Integer(), nullable=False),
    sa.Column('part_id', sa.Integer(), nullable=False),
    sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('supplier_part_id', sa.Integer(), nullable=True),
    sa.Column('notes', sa.String(length=250), nullable=False),
    sa.Column('stock_at_request', sa.Numeric(precision=18, scale=5), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['part_id'], ['part.id'], ),
    sa.ForeignKeyConstraint(['requisition_id'], ['requisition.id'], ),
    sa.ForeignKeyConstraint(['supplier_part_id'], ['supplier_part.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('stock_item',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('part_id', sa.Integer(), nullable=False),
    sa.Column('location_id', sa.Integer(), nullable=True),
    sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('serial', sa.String(length=100), nullable=True),
    sa.Column('batch', sa.String(length=100), nullable=False),
    sa.Column('status', sa.Integer(), nullable=False),
    sa.Column('expiry_date', sa.Date(), nullable=True),
    sa.Column('purchase_price', sa.Numeric(precision=18, scale=4), nullable=True),
    sa.Column('packaging', sa.String(length=50), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('parent_id', sa.Integer(), nullable=True),
    sa.Column('supplier_part_id', sa.Integer(), nullable=True),
    sa.Column('purchase_order_id', sa.Integer(), nullable=True),
    sa.Column('sales_order_id', sa.Integer(), nullable=True),
    sa.Column('customer_id', sa.Integer(), nullable=True),
    sa.Column('build_id', sa.Integer(), nullable=True),
    sa.Column('consumed_by_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['build_id'], ['build_order.id'], ),
    sa.ForeignKeyConstraint(['consumed_by_id'], ['build_order.id'], ),
    sa.ForeignKeyConstraint(['customer_id'], ['company.id'], ),
    sa.ForeignKeyConstraint(['location_id'], ['stock_location.id'], ),
    sa.ForeignKeyConstraint(['parent_id'], ['stock_item.id'], ),
    sa.ForeignKeyConstraint(['part_id'], ['part.id'], ),
    sa.ForeignKeyConstraint(['purchase_order_id'], ['purchase_order.id'], ),
    sa.ForeignKeyConstraint(['sales_order_id'], ['sales_order.id'], ),
    sa.ForeignKeyConstraint(['supplier_part_id'], ['supplier_part.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('part_id', 'serial', name='uq_serial_per_part')
    )
    with op.batch_alter_table('stock_item', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_stock_item_batch'), ['batch'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_item_location_id'), ['location_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_item_part_id'), ['part_id'], unique=False)

    op.create_table('stock_movement',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('reference', sa.String(length=32), nullable=False),
    sa.Column('type', sa.Integer(), nullable=False),
    sa.Column('date', sa.DateTime(), nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('supplier_id', sa.Integer(), nullable=True),
    sa.Column('purchase_order_id', sa.Integer(), nullable=True),
    sa.Column('invoice_number', sa.String(length=64), nullable=False),
    sa.Column('invoice_date', sa.Date(), nullable=True),
    sa.Column('requisition_id', sa.Integer(), nullable=True),
    sa.Column('sales_order_id', sa.Integer(), nullable=True),
    sa.Column('build_id', sa.Integer(), nullable=True),
    sa.Column('delivered_by', sa.String(length=128), nullable=False),
    sa.Column('received_by', sa.String(length=128), nullable=False),
    sa.Column('cost_center_id', sa.Integer(), nullable=True),
    sa.Column('work_order', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['build_id'], ['build_order.id'], ),
    sa.ForeignKeyConstraint(['cost_center_id'], ['cost_center.id'], ),
    sa.ForeignKeyConstraint(['purchase_order_id'], ['purchase_order.id'], ),
    sa.ForeignKeyConstraint(['requisition_id'], ['requisition.id'], ),
    sa.ForeignKeyConstraint(['sales_order_id'], ['sales_order.id'], ),
    sa.ForeignKeyConstraint(['supplier_id'], ['company.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reference')
    )
    with op.batch_alter_table('stock_movement', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_stock_movement_cost_center_id'), ['cost_center_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_movement_date'), ['date'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_movement_purchase_order_id'), ['purchase_order_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_movement_requisition_id'), ['requisition_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_movement_type'), ['type'], unique=False)

    op.create_table('movement_attachment',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('movement_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('filename', sa.String(length=255), nullable=False),
    sa.Column('content_type', sa.String(length=100), nullable=False),
    sa.Column('size', sa.Integer(), nullable=False),
    sa.Column('data', sa.LargeBinary(), nullable=False),
    sa.Column('uploaded_by', sa.String(length=64), nullable=False),
    sa.Column('uploaded_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['movement_id'], ['stock_movement.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('movement_attachment', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_movement_attachment_movement_id'), ['movement_id'], unique=False)

    op.create_table('purchase_order_line',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('supplier_part_id', sa.Integer(), nullable=False),
    sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('received', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('purchase_price', sa.Numeric(precision=18, scale=4), nullable=True),
    sa.Column('destination_id', sa.Integer(), nullable=True),
    sa.Column('requisition_line_id', sa.Integer(), nullable=True),
    sa.Column('notes', sa.String(length=250), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['destination_id'], ['stock_location.id'], ),
    sa.ForeignKeyConstraint(['order_id'], ['purchase_order.id'], ),
    sa.ForeignKeyConstraint(['requisition_line_id'], ['requisition_line.id'], ),
    sa.ForeignKeyConstraint(['supplier_part_id'], ['supplier_part.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('stock_item_tracking',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('item_id', sa.Integer(), nullable=False),
    sa.Column('part_id', sa.Integer(), nullable=False),
    sa.Column('code', sa.Integer(), nullable=False),
    sa.Column('date', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.Column('user', sa.String(length=64), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('deltas', sa.JSON(), nullable=False),
    sa.ForeignKeyConstraint(['item_id'], ['stock_item.id'], ),
    sa.ForeignKeyConstraint(['part_id'], ['part.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('stock_item_tracking', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_stock_item_tracking_item_id'), ['item_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_item_tracking_part_id'), ['part_id'], unique=False)

    op.create_table('service_receipt',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('po_line_id', sa.Integer(), nullable=False),
    sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('received_on', sa.Date(), nullable=False),
    sa.Column('received_by', sa.String(length=128), nullable=False),
    sa.Column('cost_center_id', sa.Integer(), nullable=True),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['cost_center_id'], ['cost_center.id'], ),
    sa.ForeignKeyConstraint(['po_line_id'], ['purchase_order_line.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('service_receipt', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_service_receipt_cost_center_id'), ['cost_center_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_service_receipt_po_line_id'), ['po_line_id'], unique=False)

    op.create_table('stock_movement_line',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('movement_id', sa.Integer(), nullable=False),
    sa.Column('part_id', sa.Integer(), nullable=False),
    sa.Column('location_id', sa.Integer(), nullable=True),
    sa.Column('stock_item_id', sa.Integer(), nullable=True),
    sa.Column('quantity', sa.Numeric(precision=18, scale=5), nullable=False),
    sa.Column('unit_cost', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('list_price', sa.Numeric(precision=18, scale=4), nullable=True),
    sa.Column('discount_pct', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('tax_in_value', sa.Boolean(), nullable=False),
    sa.Column('value', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('tax_rate', sa.Numeric(precision=6, scale=3), nullable=False),
    sa.Column('tax_amount', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('requisition_line_id', sa.Integer(), nullable=True),
    sa.Column('po_line_id', sa.Integer(), nullable=True),
    sa.Column('notes', sa.String(length=250), nullable=False),
    sa.ForeignKeyConstraint(['location_id'], ['stock_location.id'], ),
    sa.ForeignKeyConstraint(['movement_id'], ['stock_movement.id'], ),
    sa.ForeignKeyConstraint(['part_id'], ['part.id'], ),
    sa.ForeignKeyConstraint(['po_line_id'], ['purchase_order_line.id'], ),
    sa.ForeignKeyConstraint(['requisition_line_id'], ['requisition_line.id'], ),
    sa.ForeignKeyConstraint(['stock_item_id'], ['stock_item.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('stock_movement_line', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_stock_movement_line_location_id'), ['location_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_movement_line_movement_id'), ['movement_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_movement_line_part_id'), ['part_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_movement_line_requisition_line_id'), ['requisition_line_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_stock_movement_line_stock_item_id'), ['stock_item_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('stock_movement_line', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_stock_movement_line_stock_item_id'))
        batch_op.drop_index(batch_op.f('ix_stock_movement_line_requisition_line_id'))
        batch_op.drop_index(batch_op.f('ix_stock_movement_line_part_id'))
        batch_op.drop_index(batch_op.f('ix_stock_movement_line_movement_id'))
        batch_op.drop_index(batch_op.f('ix_stock_movement_line_location_id'))

    op.drop_table('stock_movement_line')
    with op.batch_alter_table('service_receipt', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_service_receipt_po_line_id'))
        batch_op.drop_index(batch_op.f('ix_service_receipt_cost_center_id'))

    op.drop_table('service_receipt')
    with op.batch_alter_table('stock_item_tracking', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_stock_item_tracking_part_id'))
        batch_op.drop_index(batch_op.f('ix_stock_item_tracking_item_id'))

    op.drop_table('stock_item_tracking')
    op.drop_table('purchase_order_line')
    with op.batch_alter_table('movement_attachment', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_movement_attachment_movement_id'))

    op.drop_table('movement_attachment')
    with op.batch_alter_table('stock_movement', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_stock_movement_type'))
        batch_op.drop_index(batch_op.f('ix_stock_movement_requisition_id'))
        batch_op.drop_index(batch_op.f('ix_stock_movement_purchase_order_id'))
        batch_op.drop_index(batch_op.f('ix_stock_movement_date'))
        batch_op.drop_index(batch_op.f('ix_stock_movement_cost_center_id'))

    op.drop_table('stock_movement')
    with op.batch_alter_table('stock_item', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_stock_item_part_id'))
        batch_op.drop_index(batch_op.f('ix_stock_item_location_id'))
        batch_op.drop_index(batch_op.f('ix_stock_item_batch'))

    op.drop_table('stock_item')
    op.drop_table('requisition_line')
    op.drop_table('supplier_part')
    op.drop_table('sales_order_line')
    with op.batch_alter_table('consignment_settlement_line', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_consignment_settlement_line_settlement_id'))
        batch_op.drop_index(batch_op.f('ix_consignment_settlement_line_part_id'))
        batch_op.drop_index(batch_op.f('ix_consignment_settlement_line_cost_center_id'))

    op.drop_table('consignment_settlement_line')
    op.drop_table('build_order')
    op.drop_table('bom_item')
    op.drop_table('part')
    with op.batch_alter_table('consignment_settlement', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_consignment_settlement_supplier_id'))
        batch_op.drop_index(batch_op.f('ix_consignment_settlement_period'))

    op.drop_table('consignment_settlement')
    with op.batch_alter_table('requisition_event', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_requisition_event_requisition_id'))

    op.drop_table('requisition_event')
    with op.batch_alter_table('requisition_attachment', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_requisition_attachment_requisition_id'))

    op.drop_table('requisition_attachment')
    op.drop_table('purchase_order')
    op.drop_table('part_category')
    op.drop_table('stock_location')
    op.drop_table('sales_order')
    with op.batch_alter_table('requisition', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_requisition_cost_center_id'))

    op.drop_table('requisition')
    op.drop_table('users')
    op.drop_table('cost_center')
    op.drop_table('company')
