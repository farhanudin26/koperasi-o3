
from app import app, bcrypt
from models.models import db, User, Product


# =========================================================
# DATA USER
# Format: (name, password, role)
# =========================================================

SEED_USERS = [
    ("Admin", "admin123", "admin"),
    ("Penjual", "penjual123", "penjual"),
    ("Pembeli", "pembeli123", "pembeli"),
]


# =========================================================
# DATA PRODUK
# Format: (name, price, stock, image)
# Harga dalam Rupiah. Image boleh None.
# Produk awal akan dimiliki akun Penjual default.
# =========================================================

SEED_PRODUCTS = [
    ("Beras Premium 5 Kg", 75000, 30, None),
    ("Minyak Goreng 1 Liter", 18000, 50, None),
    ("Gula Pasir 1 Kg", 17000, 40, None),
    ("Telur Ayam 1 Kg", 29000, 35, None),
    ("Tepung Terigu 1 Kg", 13000, 40, None),
    ("Kopi Sachet", 2000, 100, None),
    ("Teh Celup 25 Kantong", 12000, 25, None),
    ("Mi Instan", 3500, 100, None),
    ("Air Mineral 600 ml", 4000, 80, None),
    ("Susu UHT 1 Liter", 19000, 30, None),
    ("Sabun Mandi", 5000, 50, None),
    ("Detergen 800 Gram", 18000, 25, None),
    ("Shampoo 170 ml", 16000, 20, None),
    ("Pasta Gigi 190 Gram", 14000, 25, None),
    ("Roti Tawar", 15000, 20, None),
]


# =========================================================
# SEED USER
# =========================================================

def seed_users():
    created = 0
    updated = 0

    for name, raw_password, role in SEED_USERS:

        user = User.query.filter_by(name=name).first()

        if user is None:

            password_hash = bcrypt.generate_password_hash(
                raw_password
            ).decode("utf-8")

            user = User(
                name=name,
                password=password_hash,
                role=role,
            )

            db.session.add(user)
            created += 1

        else:

            # Perbarui role jika konfigurasi berubah.
            # Password akun lama tidak ditimpa.
            if user.role != role:
                user.role = role
                updated += 1

    # Pastikan user baru sudah memiliki ID sebelum digunakan.
    db.session.flush()

    return created, updated


# =========================================================
# SEED PRODUK
# =========================================================

def seed_products(default_seller):
    created = 0
    assigned = 0

    for name, price, stock, image in SEED_PRODUCTS:

        product = Product.query.filter_by(name=name).first()

        if product is None:

            product = Product(
                name=name,
                price=price,
                stock=stock,
                image=image,
                seller_id=default_seller.id,
            )

            db.session.add(product)
            created += 1

        else:

            # Jika produk lama belum memiliki penjual,
            # hubungkan dengan akun Penjual default.
            #
            # Jika sudah memiliki penjual lain,
            # jangan mengubah kepemilikannya.

            if product.seller_id is None:
                product.seller_id = default_seller.id
                assigned += 1

    return created, assigned


# =========================================================
# KONVERSI ROLE LAMA
# =========================================================

def seed_legacy_roles():
    """
    Konversi role lama agar kompatibel dengan sistem tiga role.

    employee -> penjual
    customer -> pembeli

    Akun dan password tidak dihapus atau diganti.
    """

    employee_count = User.query.filter_by(
        role="employee"
    ).update(
        {"role": "penjual"},
        synchronize_session=False,
    )

    customer_count = User.query.filter_by(
        role="customer"
    ).update(
        {"role": "pembeli"},
        synchronize_session=False,
    )

    return employee_count, customer_count


# =========================================================
# AMBIL AKUN PENJUAL DEFAULT
# =========================================================

def get_default_seller():

    seller = User.query.filter_by(
        name="Penjual",
        role="penjual"
    ).first()

    if seller is None:
        raise ValueError(
            "Akun Penjual default tidak ditemukan."
        )

    return seller


# =========================================================
# JALANKAN SEEDER
# =========================================================

def run_seeder():

    with app.app_context():

        try:

            # 1. Konversi role lama.
            employees_updated, customers_updated = seed_legacy_roles()

            # 2. Buat atau perbarui akun default.
            users_created, users_updated = seed_users()

            # 3. Ambil akun penjual default.
            default_seller = get_default_seller()

            # 4. Buat produk dan hubungkan dengan penjual.
            products_created, products_assigned = seed_products(
                default_seller
            )

            # 5. Simpan seluruh perubahan.
            db.session.commit()

            print("\n===================================")
            print("          SEEDER BERHASIL")
            print("===================================")

            print(f"User baru                  : {users_created}")
            print(f"Role user diperbarui       : {users_updated}")

            print(f"Role employee -> penjual   : {employees_updated}")
            print(f"Role customer -> pembeli   : {customers_updated}")

            print(f"Produk baru                : {products_created}")
            print(f"Produk diberi penjual      : {products_assigned}")

            print("-----------------------------------")
            print("AKUN DEFAULT")
            print("-----------------------------------")

            print("Admin   : Admin / admin123")
            print("Penjual : Penjual / penjual123")
            print("Pembeli : Pembeli / pembeli123")

            print("-----------------------------------")
            print(f"Penjual default            : {default_seller.name}")
            print(f"Seller ID                  : {default_seller.id}")

            print("===================================\n")

        except Exception as error:

            db.session.rollback()

            print("\n===================================")
            print("             SEEDER GAGAL")
            print("===================================")
            print(f"Error: {error}")
            print("Perubahan database dibatalkan.")
            print("===================================\n")

            raise


if __name__ == "__main__":
    run_seeder()
