
from datetime import datetime
from sqlalchemy.orm import validates
from flask_login import UserMixin

from . import db


# ==========================================
# USER
# ==========================================

class User(db.Model, UserMixin):
    __tablename__ = 'users'

    ROLE_ADMIN = 'admin'
    ROLE_PENJUAL = 'penjual'
    ROLE_PEMBELI = 'pembeli'

    VALID_ROLES = (
        ROLE_ADMIN,
        ROLE_PENJUAL,
        ROLE_PEMBELI
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    password = db.Column(db.String(255), nullable=False)

    role = db.Column(
        db.String(20),
        nullable=False,
        default=ROLE_PEMBELI
    )

    # Transaksi yang dilayani sebagai kasir
    sales = db.relationship(
        'Sale',
        back_populates='user',
        foreign_keys='Sale.user_id',
        lazy=True
    )

    # Transaksi yang dilakukan sebagai pembeli
    purchases = db.relationship(
        'Sale',
        back_populates='buyer',
        foreign_keys='Sale.buyer_id',
        lazy=True
    )

    # Produk yang dimiliki oleh penjual
    products = db.relationship(
        'Product',
        back_populates='seller',
        foreign_keys='Product.seller_id',
        lazy=True
    )

    @validates('role')
    def validate_role(self, key, value):
        if not isinstance(value, str):
            raise ValueError('Role pengguna tidak valid')

        value = value.lower().strip()

        if value not in self.VALID_ROLES:
            raise ValueError('Role pengguna tidak valid')

        return value


# ==========================================
# PRODUCT
# ==========================================

class Product(db.Model):
    __tablename__ = 'products'

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(
        db.String(100),
        nullable=False
    )

    price = db.Column(
        db.Float,
        nullable=False
    )

    stock = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    image = db.Column(db.String(255))

    # Pemilik produk
    # Nullable sementara untuk mendukung produk lama
    seller_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id'),
        nullable=True,
        index=True
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    # Relasi ke penjual
    seller = db.relationship(
        'User',
        back_populates='products',
        foreign_keys=[seller_id]
    )

    detail_sales = db.relationship(
        'DetailSale',
        back_populates='product',
        lazy=True
    )


# ==========================================
# CUSTOMER
# ==========================================

class Customer(db.Model):
    __tablename__ = 'customers'

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(
        db.String(100),
        nullable=False
    )

    no_hp = db.Column(
        db.String(20),
        nullable=False
    )

    point = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    sales = db.relationship(
        'Sale',
        back_populates='customer',
        lazy=True
    )


# ==========================================
# SALE
# ==========================================

class Sale(db.Model):
    __tablename__ = 'saless'

    id = db.Column(db.Integer, primary_key=True)

    sale_date = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow
    )

    total_price = db.Column(
        db.Float,
        nullable=False,
        default=0
    )

    total_pay = db.Column(
        db.Float,
        nullable=False,
        default=0
    )

    total_return = db.Column(
        db.Float,
        nullable=False,
        default=0
    )

    customer_id = db.Column(
        db.Integer,
        db.ForeignKey('customers.id'),
        nullable=True
    )

    # Kasir yang melayani transaksi POS.
    # NULL jika checkout mandiri.
    user_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id'),
        nullable=True
    )

    # Akun pembeli marketplace.
    # NULL jika transaksi POS non-member.
    buyer_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id'),
        nullable=True
    )

    point = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    total_point = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    user = db.relationship(
        'User',
        back_populates='sales',
        foreign_keys=[user_id]
    )

    buyer = db.relationship(
        'User',
        back_populates='purchases',
        foreign_keys=[buyer_id]
    )

    customer = db.relationship(
        'Customer',
        back_populates='sales'
    )

    detail_sales = db.relationship(
        'DetailSale',
        back_populates='sale',
        lazy=True,
        cascade='all, delete-orphan'
    )


# ==========================================
# DETAIL SALE
# ==========================================

class DetailSale(db.Model):
    __tablename__ = 'detail_sales'

    id = db.Column(db.Integer, primary_key=True)

    sale_id = db.Column(
        db.Integer,
        db.ForeignKey('saless.id'),
        nullable=False
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey('products.id'),
        nullable=False
    )

    amount = db.Column(
        db.Integer,
        nullable=False
    )

    subtotal = db.Column(
        db.Float,
        nullable=False
    )

    sale = db.relationship(
        'Sale',
        back_populates='detail_sales'
    )

    product = db.relationship(
        'Product',
        back_populates='detail_sales'
    )
