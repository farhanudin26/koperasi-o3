"""order status, approval, barcode, cost price, stock history

Revision ID: b7e2a4c8d913
Revises: a1f4c9d2b7e3
"""
from alembic import op
import sqlalchemy as sa


revision = 'b7e2a4c8d913'
down_revision = 'a1f4c9d2b7e3'
branch_labels = None
depends_on = None


def upgrade():
    # Data lama otomatis: akun disetujui, transaksi "selesai".
    op.add_column('users', sa.Column('is_approved', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column('users', sa.Column('failed_logins', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('users', sa.Column('locked_until', sa.DateTime(), nullable=True))

    op.add_column('products', sa.Column('barcode', sa.String(length=64), nullable=True))
    op.add_column('products', sa.Column('cost_price', sa.Float(), nullable=False, server_default='0'))
    op.create_index('ux_products_barcode', 'products', ['barcode'], unique=True)

    op.add_column('saless', sa.Column('status', sa.String(length=20), nullable=False, server_default='selesai'))
    op.add_column('saless', sa.Column('cancelled_at', sa.DateTime(), nullable=True))
    op.add_column('saless', sa.Column('cancelled_by', sa.Integer(), nullable=True))
    op.add_column('saless', sa.Column('cancel_reason', sa.String(length=255), nullable=True))
    op.create_foreign_key('fk_saless_cancelled_by', 'saless', 'users', ['cancelled_by'], ['id'])

    op.add_column('detail_sales', sa.Column('cost_price', sa.Float(), nullable=True))

    op.create_table(
        'stock_movements',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('product_id', sa.Integer(), sa.ForeignKey('products.id'), nullable=False),
        sa.Column('change', sa.Integer(), nullable=False),
        sa.Column('stock_after', sa.Integer(), nullable=False),
        sa.Column('reason', sa.String(length=30), nullable=False),
        sa.Column('sale_id', sa.Integer(), sa.ForeignKey('saless.id'), nullable=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_stock_movements_created', 'stock_movements', ['created_at'])
    op.create_index('ix_stock_movements_product', 'stock_movements', ['product_id', 'created_at'])


def downgrade():
    op.drop_table('stock_movements')
    op.drop_column('detail_sales', 'cost_price')
    op.drop_constraint('fk_saless_cancelled_by', 'saless', type_='foreignkey')
    for column in ('cancel_reason', 'cancelled_by', 'cancelled_at', 'status'):
        op.drop_column('saless', column)
    op.drop_index('ux_products_barcode', table_name='products')
    op.drop_column('products', 'cost_price')
    op.drop_column('products', 'barcode')
    for column in ('locked_until', 'failed_logins', 'is_approved'):
        op.drop_column('users', column)
