"""add indexes for pagination and reports

Revision ID: a1f4c9d2b7e3
Revises: e686bdbf54d8
"""
from alembic import op
import sqlalchemy as sa


revision = 'a1f4c9d2b7e3'
down_revision = 'e686bdbf54d8'
branch_labels = None
depends_on = None


INDEXES = (
    ('ix_products_name', 'products', ['name']),
    ('ix_customers_no_hp', 'customers', ['no_hp']),
    ('ix_saless_sale_date', 'saless', ['sale_date']),
    ('ix_saless_buyer_date', 'saless', ['buyer_id', 'sale_date']),
    ('ix_saless_user_id', 'saless', ['user_id']),
    ('ix_detail_sales_sale_id', 'detail_sales', ['sale_id']),
    ('ix_detail_sales_product_id', 'detail_sales', ['product_id']),
)


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for name, table, columns in INDEXES:
        # Lewati jika sudah ada index dengan kolom awal yang sama
        # (misalnya index otomatis dari foreign key).
        existing = inspector.get_indexes(table)
        if any(i['column_names'][:len(columns)] == columns for i in existing):
            continue
        op.create_index(name, table, columns)


def downgrade():
    inspector = sa.inspect(op.get_bind())
    for name, table, _ in INDEXES:
        if name in {i['name'] for i in inspector.get_indexes(table)}:
            op.drop_index(name, table_name=table)
