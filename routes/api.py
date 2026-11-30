from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from io import BytesIO
import os
from extensions import bcrypt
import pandas as pd
from flask import (
    Blueprint, abort, current_app, flash, jsonify, redirect,
    render_template, request, send_file, session, url_for
)
from flask_login import current_user, login_required
from sqlalchemy import func,or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.utils import secure_filename
from xhtml2pdf import pisa

from models import db
from models.models import User, Product, Customer, Sale, DetailSale
from zoneinfo import ZoneInfo

api_bp = Blueprint("api_bp", __name__)


# =========================================================
# AUTHORIZATION
# =========================================================

def role_required(*roles):
    """Login is required and the current user's role must be allowed."""
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


admin_only = role_required("admin")
admin_penjual = role_required("admin", "penjual")
all_roles = role_required("admin", "penjual", "pembeli")
buyer_only = role_required("pembeli")


def bcrypt_extension():
    """Use the Flask-Bcrypt instance initialized by app.py."""
    extension = current_app.extensions.get("bcrypt")
    if extension is None:
        raise RuntimeError(
            "Flask-Bcrypt belum diinisialisasi. "
            "Pastikan app.py menjalankan Bcrypt(app)."
        )
    return extension


# =========================================================
# VALIDATION / COMMON HELPERS
# =========================================================

def form_text(name, required=True, max_length=None):
    value = request.form.get(name, "").strip()
    if required and not value:
        raise ValueError(f"{name.replace('_', ' ').capitalize()} wajib diisi.")
    if max_length and len(value) > max_length:
        raise ValueError(
            f"{name.replace('_', ' ').capitalize()} maksimal {max_length} karakter."
        )
    return value


def positive_int(value, label):
    try:
        # Reject values such as "1.5" and empty strings.
        number = int(value)
        if str(value).strip() != str(number) and not isinstance(value, int):
            # Accept "01", but reject decimal-like strings.
            if str(value).strip().lstrip("+").isdigit() is False:
                raise ValueError
        if number <= 0:
            raise ValueError
        return number
    except (TypeError, ValueError):
        raise ValueError(f"{label} harus berupa bilangan bulat lebih dari 0.")


def nonnegative_int(value, label):
    try:
        number = int(value)
        if number < 0:
            raise ValueError
        return number
    except (TypeError, ValueError):
        raise ValueError(f"{label} harus berupa bilangan bulat minimal 0.")


def money(value, label="Nominal"):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise ValueError
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{label} tidak valid.")


def allowed_file(filename):
    allowed = current_app.config.get(
        "ALLOWED_EXTENSIONS", {"png", "jpg", "jpeg", "gif", "webp"}
    )
    return (
        bool(filename)
        and "." in filename
        and filename.rsplit(".", 1)[1].lower() in allowed
    )


def save_product_image(file_storage):
    if not file_storage or not file_storage.filename:
        return None
    if not allowed_file(file_storage.filename):
        raise ValueError("Format gambar tidak diizinkan.")

    filename = secure_filename(file_storage.filename)
    if not filename:
        raise ValueError("Nama file gambar tidak valid.")

    upload_folder = current_app.config.get("UPLOAD_FOLDER")
    if not upload_folder:
        raise RuntimeError("UPLOAD_FOLDER belum diatur di config.py.")

    os.makedirs(upload_folder, exist_ok=True)

    # Avoid overwriting an existing image with the same filename.
    base, ext = os.path.splitext(filename)
    candidate = filename
    counter = 1
    while os.path.exists(os.path.join(upload_folder, candidate)):
        candidate = f"{base}_{counter}{ext}"
        counter += 1

    file_storage.save(os.path.join(upload_folder, candidate))
    return candidate



def cart_to_items(cart, marketplace=False):
    """
    Membaca ulang harga dan stok dari database.
    Jika marketplace=True, produk wajib dimiliki akun penjual aktif.
    """
    if not isinstance(cart, dict) or not cart:
        raise ValueError("Keranjang masih kosong.")

    items = []
    total = Decimal("0.00")

    for product_id_raw, quantity_raw in cart.items():
        product_id = positive_int(product_id_raw, "ID produk")
        quantity = positive_int(quantity_raw, "Jumlah produk")

        product = db.session.get(Product, product_id)

        if product is None:
            raise ValueError(
                f"Produk dengan ID {product_id} tidak ditemukan."
            )

        if marketplace:
            if product.seller_id is None:
                raise ValueError(
                    f"Produk {product.name} belum memiliki penjual."
                )

            seller = db.session.get(User, product.seller_id)

            if seller is None or seller.role != "penjual":
                raise ValueError(
                    f"Penjual produk {product.name} tidak valid."
                )

        if product.stock < quantity:
            raise ValueError(
                f"Stok {product.name} tidak mencukupi. "
                f"Stok tersedia: {product.stock}."
            )

        price = money(product.price, f"Harga {product.name}")
        if price <= 0:
            raise ValueError(
                f"Harga produk {product.name} harus lebih dari 0."
            )
        subtotal = (price * quantity).quantize(Decimal("0.01"))
        total += subtotal

        items.append({
            "product": product,
            "quantity": quantity,
            "subtotal": float(subtotal),
        })

    return items, total.quantize(Decimal("0.01"))

def create_sale_transaction(
    items,
    total_price,
    total_pay,
    cashier_id=None,
    buyer_id=None,
    customer=None,
    points_used=0,
):
    """
    Create Sale + DetailSale and reduce stock in one DB transaction.
    Sale.user_id is the cashier (nullable for buyer self-checkout).
    Sale.buyer_id identifies a registered buyer self-checkout.
    """
    total_price = money(total_price, "Total harga")
    total_pay = money(total_pay, "Total pembayaran")
    points_used = nonnegative_int(points_used, "Poin digunakan")

    if total_pay < total_price:
        raise ValueError("Pembayaran kurang dari total belanja.")

    if customer and points_used > customer.point:
        raise ValueError("Poin pelanggan tidak mencukupi.")
    if not customer and points_used:
        raise ValueError("Poin hanya dapat digunakan oleh pelanggan terdaftar.")

    try:
        # Lock each product row while checking and reducing stock.
        locked_items = []
        for item in items:
            product = (
                Product.query.filter_by(id=item["product"].id)
                .with_for_update()
                .first()
            )
            if product is None:
                raise ValueError("Salah satu produk sudah tidak tersedia.")
            if product.stock < item["quantity"]:
                raise ValueError(
                    f"Stok {product.name} tidak mencukupi. "
                    f"Stok tersedia: {product.stock}."
                )
            locked_items.append((product, item["quantity"], item["subtotal"]))

        if customer is not None and customer.id is None:
            db.session.flush()

        if customer and points_used:
            customer.point -= points_used

        sale = Sale(
            sale_date=datetime.utcnow(),
            total_price=float(total_price),
            total_pay=float(total_pay),
            total_return=float(total_pay - total_price),
            user_id=cashier_id,
            buyer_id=buyer_id,
            customer_id=customer.id if customer else None,
            point=points_used,
            total_point=0,
        )
        db.session.add(sale)
        db.session.flush()

        for product, quantity, subtotal in locked_items:
            product.stock -= quantity
            db.session.add(DetailSale(
                sale_id=sale.id,
                product_id=product.id,
                amount=quantity,
                subtotal=float(subtotal),
            ))

        db.session.commit()
        return sale

    except Exception:
        db.session.rollback()
        raise




def authorized_sale_or_403(sale_id):
    sale = db.session.get(Sale, sale_id)

    if sale is None:
        abort(404)

    if current_user.role == "admin":
        return sale

    if current_user.role == "pembeli":
        if sale.buyer_id == current_user.id:
            return sale

    if current_user.role == "penjual":
        # Transaksi POS yang dilayani sendiri.
        if sale.user_id == current_user.id:
            return sale

        # Transaksi marketplace yang berisi produk miliknya.
        seller_has_product = (
            db.session.query(DetailSale.id)
            .join(
                Product,
                Product.id == DetailSale.product_id
            )
            .filter(
                DetailSale.sale_id == sale.id,
                Product.seller_id == current_user.id
            )
            .first()
        )

        if seller_has_product:
            return sale

    abort(403)




# =========================================================
# DASHBOARD / REPORT DATA
# =========================================================

@api_bp.route("/pie_chart_data")
@admin_penjual
def pie_chart_data():
    query = (
        db.session.query(
            Product.name,
            func.coalesce(func.sum(DetailSale.amount), 0).label("total_sold"),
        )
        .join(DetailSale, DetailSale.product_id == Product.id)
        .join(Sale, Sale.id == DetailSale.sale_id)
    )

    if current_user.role == "penjual":
        query = query.filter(
            Product.seller_id == current_user.id
        )

    rows = query.group_by(Product.id, Product.name).all()
    return jsonify([
        {"name": name, "sales": int(total_sold or 0)}
        for name, total_sold in rows
    ])



@api_bp.route("/bar_chart_data")
@admin_penjual
def bar_chart_data():
    sale_day = func.date(Sale.sale_date)

    query = (
        db.session.query(
            sale_day.label("sale_date"),
            func.coalesce(
                func.sum(DetailSale.amount), 0
            ).label("total_sold"),
        )
        .join(DetailSale, DetailSale.sale_id == Sale.id)
        .join(Product, Product.id == DetailSale.product_id)
    )

    if current_user.role == "penjual":
        query = query.filter(
            Product.seller_id == current_user.id
        )

    rows = (
        query
        .group_by(sale_day)
        .order_by(sale_day)
        .all()
    )

    return jsonify([
        {
            "date": sale_day_value.strftime("%Y-%m-%d"),
            "total_stock_sold": int(total_sold or 0),
        }
        for sale_day_value, total_sold in rows
    ])





@api_bp.route("/dashboard_employee")
@admin_penjual
def dashboard_employee():
    local_tz = ZoneInfo("Asia/Jakarta")
    today = datetime.now(local_tz).date()

    start_local = datetime.combine(
        today,
        time.min,
        tzinfo=local_tz
    )

    end_local = start_local + timedelta(days=1)

    start_utc = start_local.astimezone(
        timezone.utc
    ).replace(tzinfo=None)

    end_utc = end_local.astimezone(
        timezone.utc
    ).replace(tzinfo=None)

    query = Sale.query.filter(
        Sale.sale_date >= start_utc,
        Sale.sale_date < end_utc
    )

    if current_user.role == "penjual":
        query = (
            query
            .join(DetailSale, DetailSale.sale_id == Sale.id)
            .join(Product, Product.id == DetailSale.product_id)
            .filter(Product.seller_id == current_user.id)
            .distinct()
        )

    today_sales = query.all()
    sale_ids = [sale.id for sale in today_sales]

    total_sold = 0

    if sale_ids:
        detail_query = (
            db.session.query(
                func.coalesce(
                    func.sum(DetailSale.amount), 0
                )
            )
            .filter(DetailSale.sale_id.in_(sale_ids))
        )

        if current_user.role == "penjual":
            detail_query = (
                detail_query
                .join(
                    Product,
                    Product.id == DetailSale.product_id
                )
                .filter(
                    Product.seller_id == current_user.id
                )
            )

        total_sold = detail_query.scalar() or 0

    member_transactions = sum(
        1 for sale in today_sales
        if sale.customer_id is not None
    )

    non_member_transactions = sum(
        1 for sale in today_sales
        if sale.customer_id is None
    )

    return jsonify({
        "total_sold": int(total_sold),
        "total_member_transaction": member_transactions,
        "total_non_member_transaction": non_member_transactions,
        "total_transactions": len(today_sales),
    })



# =========================================================
# USERS - ADMIN ONLY
# =========================================================
@api_bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        role = request.form.get("role", "").strip().lower()

        # Validasi username
        if not name:
            flash("Username wajib diisi.", "danger")
            return redirect(url_for("api_bp.register"))

        if len(name) < 3 or len(name) > 50:
            flash("Username harus terdiri dari 3 sampai 50 karakter.", "danger")
            return redirect(url_for("api_bp.register"))

        if User.query.filter_by(name=name).first():
            flash("Username sudah digunakan. Silakan gunakan username lain.", "danger")
            return redirect(url_for("api_bp.register"))

        # Validasi role: hanya penjual dan pembeli
        if role not in ("penjual", "pembeli"):
            flash("Jenis akun tidak valid.", "danger")
            return redirect(url_for("api_bp.register"))

        # Validasi password
        if len(password) < 8:
            flash("Password minimal 8 karakter.", "danger")
            return redirect(url_for("api_bp.register"))

        if password != confirm_password:
            flash("Konfirmasi password tidak sama.", "danger")
            return redirect(url_for("api_bp.register"))

        try:
            hashed_password = bcrypt.generate_password_hash(password).decode("utf-8")

            new_user = User(
                name=name,
                password=hashed_password,
                role=role
            )

            db.session.add(new_user)
            db.session.commit()

            flash("Registrasi berhasil! Silakan login menggunakan akun Anda.", "success")
            return redirect(url_for("login"))

        except Exception:
            db.session.rollback()
            current_app.logger.exception("Register user gagal")
            flash("Terjadi kesalahan saat membuat akun. Silakan coba kembali.", "danger")
            return redirect(url_for("api_bp.register"))

    return render_template("register.html")

@api_bp.route("/users")
@admin_only
def users():
    users_data = User.query.order_by(User.id.desc()).all()
    return render_template("user/users.html", users=users_data)


@api_bp.route("/users/add", methods=["GET", "POST"])
@admin_only
def add_user():
    if request.method == "POST":
        try:
            name = form_text("name", max_length=100)
            password = request.form.get("password", "")
            role = request.form.get("role", "").strip().lower()

            if len(password) < 8:
                raise ValueError("Password minimal 8 karakter.")
            if role not in ("admin", "penjual", "pembeli"):
                raise ValueError("Role harus admin, penjual, atau pembeli.")
            if User.query.filter_by(name=name).first():
                raise ValueError("Nama user sudah digunakan.")

            hashed_password = bcrypt_extension().generate_password_hash(
                password
            ).decode("utf-8")

            db.session.add(User(
                name=name,
                password=hashed_password,
                role=role,
            ))
            db.session.commit()
            flash("User berhasil ditambahkan!", "success")
            return redirect(url_for("api_bp.users"))

        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except SQLAlchemyError:
            db.session.rollback()
            flash("Gagal menyimpan user ke database.", "danger")

    return render_template("user/add_user.html")


@api_bp.route("/users/edit/<int:id>", methods=["GET", "POST"])
@admin_only
def edit_user(id):
    user = User.query.get_or_404(id)
    admin_count = User.query.filter_by(role="admin").count()
    disable_role_edit = user.role == "admin" and admin_count <= 1

    if request.method == "POST":
        try:
            name = form_text("name", max_length=100)
            password = request.form.get("password", "")
            role = request.form.get("role", "").strip().lower()

            duplicate = User.query.filter(
                User.name == name,
                User.id != user.id,
            ).first()
            if duplicate:
                raise ValueError("Nama user sudah digunakan oleh user lain.")

            if password and len(password) < 8:
                raise ValueError("Password minimal 8 karakter.")
            if not disable_role_edit and role not in (
                "admin", "penjual", "pembeli"
            ):
                raise ValueError("Role tidak valid.")

            user.name = name
            if password:
                user.password = bcrypt_extension().generate_password_hash(
                    password
                ).decode("utf-8")
            if not disable_role_edit:
                user.role = role

            db.session.commit()
            flash("User berhasil diperbarui!", "success")
            return redirect(url_for("api_bp.users"))

        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except SQLAlchemyError:
            db.session.rollback()
            flash("Gagal memperbarui user.", "danger")

    return render_template(
        "user/edit_user.html",
        user=user,
        disable_role_edit=disable_role_edit,
    )


@api_bp.route("/users/delete/<int:id>", methods=["POST"])
@admin_only
def delete_user(id):
    user = User.query.get_or_404(id)

    if user.id == current_user.id:
        flash("Anda tidak dapat menghapus akun sendiri.", "danger")
        return redirect(url_for("api_bp.users"))

    if user.role == "admin" and User.query.filter_by(role="admin").count() <= 1:
        flash("Tidak dapat menghapus admin terakhir.", "danger")
        return redirect(url_for("api_bp.users"))
    if Product.query.filter_by(seller_id=user.id).first():
        flash(
            "User masih memiliki produk. "
            "Pindahkan produk ke penjual lain sebelum menghapus akun.",
            "warning",
        )
        return redirect(url_for("api_bp.users"))

    if Sale.query.filter_by(buyer_id=user.id).first():
        flash(
            "User memiliki riwayat pembelian dan tidak dapat dihapus.",
            "warning",
        )
        return redirect(url_for("api_bp.users"))

    # Do not delete a user who is referenced by sales.
    if Sale.query.filter_by(user_id=user.id).first():
        flash(
            "User memiliki riwayat transaksi dan tidak dapat dihapus. "
            "Nonaktifkan atau ubah role akun tersebut.",
            "warning",
        )
        return redirect(url_for("api_bp.users"))
    
    

    try:
        db.session.delete(user)
        db.session.commit()
        flash("User berhasil dihapus.", "success")
    except SQLAlchemyError:
        db.session.rollback()
        flash("Gagal menghapus user.", "danger")

    return redirect(url_for("api_bp.users"))


@api_bp.route("/users/export_excel")
@admin_only
def export_users_excel():
    users_data = User.query.order_by(User.id).all()
    df = pd.DataFrame([
        {"Name": user.name, "Role": user.role}
        for user in users_data
    ])

    output = BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        df.to_excel(writer, index=False, sheet_name="Data User")
    output.seek(0)

    return send_file(
        output,
        download_name="data_user.xlsx",
        as_attachment=True,
    )


# =========================================================
# PRODUCTS
# =========================================================

@api_bp.route("/products")
@login_required
@admin_penjual
def products():
    query = Product.query

    if current_user.role == "penjual":
        query = query.filter(
            Product.seller_id == current_user.id
        )

    products_data = query.order_by(Product.id.desc()).all()

    return render_template(
        "product/products.html",
        products=products_data
    )


@api_bp.route("/products/add", methods=["GET", "POST"])
@admin_penjual
def add_product():
    if request.method == "POST":
        try:
            name = form_text("name", max_length=100)
            price = money(request.form.get("price"), "Harga")
            stock = nonnegative_int(request.form.get("stock"), "Stok")

            if price <= 0:
                raise ValueError("Harga harus lebih dari 0.")

            image_filename = save_product_image(request.files.get("image"))

            seller_id = (
                current_user.id
                if current_user.role == "penjual"
                else None
            )

            db.session.add(Product(
                name=name,
                price=float(price),
                stock=stock,
                image=image_filename,
                seller_id=seller_id,
            ))
            db.session.commit()
            flash("Produk berhasil ditambahkan!", "success")
            return redirect(url_for("api_bp.products"))

        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except (SQLAlchemyError, OSError, RuntimeError):
            db.session.rollback()
            flash("Gagal menambahkan produk.", "danger")

    return render_template("product/add_product.html")


@api_bp.route("/products/edit/<int:id>", methods=["GET", "POST"])
@admin_penjual
def edit_product(id):
    product = Product.query.get_or_404(id)

    if (
        current_user.role == "penjual"
        and product.seller_id != current_user.id
    ):
        abort(403)

    if request.method == "POST":
        try:
            name = form_text("name", max_length=100)
            price = money(request.form.get("price"), "Harga")
            stock = nonnegative_int(request.form.get("stock"), "Stok")

            if price <= 0:
                raise ValueError("Harga harus lebih dari 0.")

            new_image = save_product_image(request.files.get("image"))

            product.name = name
            product.price = float(price)
            product.stock = stock
            if new_image:
                product.image = new_image

            db.session.commit()
            flash("Produk berhasil diperbarui!", "success")
            return redirect(url_for("api_bp.products"))

        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except (SQLAlchemyError, OSError, RuntimeError):
            db.session.rollback()
            flash("Gagal memperbarui produk.", "danger")

    return render_template("product/edit_product.html", product=product)


@api_bp.route("/product/<int:id>/update-stock", methods=["GET", "POST"])
@admin_penjual
def update_product_stock(id):
    product = Product.query.get_or_404(id)
    if (
    current_user.role == "penjual"
    and product.seller_id != current_user.id
        ):
        abort(403)

    if request.method == "POST":
        try:
            product.stock = nonnegative_int(
                request.form.get("stock"), "Stok"
            )
            db.session.commit()
            flash("Stok berhasil diperbarui!", "success")
            return redirect(url_for("api_bp.products"))
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except SQLAlchemyError:
            db.session.rollback()
            flash("Gagal memperbarui stok.", "danger")

    return render_template(
        "product/update_stock_product.html",
        product=product,
    )


@api_bp.route("/products/delete/<int:id>", methods=["POST"])
@admin_penjual
def delete_product(id):
    product = Product.query.get_or_404(id)
    if (
    current_user.role == "penjual"
    and product.seller_id != current_user.id
):
        abort(403)

    if DetailSale.query.filter_by(product_id=product.id).first():
        flash(
            "Produk sudah tercatat dalam transaksi dan tidak dapat dihapus. "
            "Ubah stok menjadi 0 agar tidak dijual.",
            "warning",
        )
        return redirect(url_for("api_bp.products"))

    try:
        db.session.delete(product)
        db.session.commit()
        flash("Produk berhasil dihapus!", "success")
    except SQLAlchemyError:
        db.session.rollback()
        flash("Terjadi kesalahan saat menghapus produk.", "danger")

    return redirect(url_for("api_bp.products"))


@api_bp.route("/products/export_excel")
@admin_penjual
def export_products_excel():
    products_data = Product.query.order_by(Product.name).all()
    df = pd.DataFrame([
        {
            "Name": product.name,
            "Price": product.price,
            "Stock": product.stock,
        }
        for product in products_data
    ])

    output = BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        df.to_excel(writer, index=False, sheet_name="Data Product")
    output.seek(0)

    return send_file(
        output,
        download_name="data_product.xlsx",
        as_attachment=True,
    )


# =========================================================
# CASHIER SALES - ADMIN / PENJUAL
# =========================================================


@api_bp.route("/sales", endpoint="sales")
@admin_penjual
def sales():
    query = Sale.query

    if current_user.role == "penjual":
        query = (
            query
            .outerjoin(
                DetailSale,
                DetailSale.sale_id == Sale.id
            )
            .outerjoin(
                Product,
                Product.id == DetailSale.product_id
            )
            .filter(
                or_(
                    Sale.user_id == current_user.id,
                    Product.seller_id == current_user.id
                )
            )
            .distinct()
        )

    sales_data = (
        query
        .order_by(Sale.sale_date.desc())
        .all()
    )

    return render_template(
        "sales/sales.html",
        sales=sales_data
    )

@api_bp.route("/sales/add", methods=["GET", "POST"], endpoint="add_sale")
@admin_penjual
def add_sale():
    if request.method == "POST":
        try:
            selected_ids = request.form.getlist("products[]")
            if not selected_ids:
                raise ValueError("Pilih minimal satu produk.")

            cart = {}
            for product_id_raw in selected_ids:
                product_id = positive_int(product_id_raw, "ID produk")
                key = str(product_id)
                quantity = positive_int(
                    request.form.get(f"quantities_{key}"),
                    "Jumlah produk",
                )
                cart[key] = cart.get(key, 0) + quantity

            # Validate availability now; it will be checked again at checkout.
            _, total = cart_to_items(cart)
            session["sale_data"] = {"cart": cart, "total_price": float(total)}
            return redirect(url_for("api_bp.confirm_sale"))

        except ValueError as error:
            flash(str(error), "danger")
            return redirect(url_for("api_bp.add_sale"))

    products_data = Product.query.order_by(Product.name).all()
    return render_template(
        "sales/add_sale.html",
        products=products_data,
        today=date.today().isoformat(),
    )


@api_bp.route(
    "/sales/confirm",
    methods=["GET", "POST"],
    endpoint="confirm_sale",
)
@admin_penjual
def confirm_sale():
    sale_data = session.get("sale_data")
    if not sale_data or not sale_data.get("cart"):
        flash("Data transaksi tidak ditemukan. Silakan pilih produk kembali.", "warning")
        return redirect(url_for("api_bp.add_sale"))

    try:
        items, total_price = cart_to_items(sale_data["cart"])
    except (ValueError, TypeError) as error:
        session.pop("sale_data", None)
        flash(str(error), "danger")
        return redirect(url_for("api_bp.add_sale"))

    if request.method == "POST":
        customer = None
        try:
            total_pay = money(request.form.get("total_pay"), "Total pembayaran")
            customer_status = request.form.get("customer_status", "non_member")
            if customer_status not in ("member", "non_member"):
                raise ValueError("Status pelanggan tidak valid.")

            points_used = nonnegative_int(
                request.form.get("point_used", "0"),
                "Poin digunakan",
            )

            if customer_status == "member":
                customer_name = form_text("customer_name", max_length=100)
                no_hp = form_text("no_hp", max_length=20)

                customer = Customer.query.filter_by(no_hp=no_hp).first()
                if customer is None:
                    if points_used:
                        raise ValueError("Pelanggan baru belum memiliki poin.")
                    customer = Customer(
                        name=customer_name,
                        no_hp=no_hp,
                        point=0,
                    )
                    db.session.add(customer)
                    db.session.flush()
                else:
                    customer.name = customer_name
            else:
                points_used = 0

            sale = create_sale_transaction(
                items=items,
                total_price=total_price,
                total_pay=total_pay,
                cashier_id=current_user.id,
                buyer_id=None,
                customer=customer,
                points_used=points_used,
            )

            session.pop("sale_data", None)
            flash("Penjualan berhasil disimpan.", "success")
            return redirect(url_for("api_bp.sales_invoice", sale_id=sale.id))

        except (ValueError, TypeError, InvalidOperation) as error:
            db.session.rollback()
            flash(str(error), "danger")
        except SQLAlchemyError:
            db.session.rollback()
            flash("Transaksi gagal disimpan ke database.", "danger")

    return render_template(
        "sales/confirm_sale.html",
        products=items,
        total_price=float(total_price),
    )


@api_bp.route("/customer/points/<string:phone>", methods=["GET"])
@admin_penjual
def get_customer_points(phone):
    customer = Customer.query.filter_by(no_hp=phone).first()
    if customer is None:
        return jsonify({
            "success": False,
            "message": "Pelanggan tidak ditemukan.",
        }), 404

    return jsonify({
        "success": True,
        "points": customer.point,
        "customer_name": customer.name,
    })


# =========================================================
# BUYER SELF-CHECKOUT
# =========================================================

@api_bp.route("/catalog")
@buyer_only
def catalog():
    products_data = Product.query.filter(
        Product.stock > 0,
        Product.seller_id.isnot(None)
    ).order_by(Product.name).all()

    return render_template(
        "buyer/catalog.html",
        products=products_data
    )


@api_bp.route("/cart/add", methods=["POST"])
@buyer_only
def cart_add():
    try:
        product_id = positive_int(request.form.get("product_id"), "ID produk")
        quantity = positive_int(request.form.get("quantity", "1"), "Jumlah")
        product = db.session.get(Product, product_id)

        if product is None:
            raise ValueError("Produk tidak ditemukan.")
        
        if product.seller_id is None:
            raise ValueError("Produk belum tersedia di marketplace.")

        seller = db.session.get(User, product.seller_id)    

        if seller is None or seller.role != "penjual":
            raise ValueError("Penjual produk ini tidak valid.")

        cart = session.get("buyer_cart", {})
        if not isinstance(cart, dict):
            cart = {}

        key = str(product_id)
        new_quantity = int(cart.get(key, 0)) + quantity

        if new_quantity > product.stock:
            raise ValueError(
                f"Jumlah melebihi stok tersedia ({product.stock})."
            )

        cart[key] = new_quantity
        session["buyer_cart"] = cart
        session.modified = True
        flash("Produk ditambahkan ke keranjang.", "success")

    except (ValueError, TypeError) as error:
        flash(str(error), "danger")

    return redirect(url_for("api_bp.catalog"))


@api_bp.route("/cart")
@buyer_only
def buyer_cart():
    cart = session.get("buyer_cart", {})
    try:
        items, total_price = cart_to_items(cart,marketplace=True)
    except (ValueError, TypeError):
        items, total_price = [], Decimal("0.00")

    return render_template(
        "buyer/cart.html",
        items=items,
        total_price=float(total_price),
    )


@api_bp.route("/cart/remove", methods=["POST"])
@buyer_only
def cart_remove():
    product_id = request.form.get("product_id", "")
    cart = session.get("buyer_cart", {})

    if isinstance(cart, dict):
        cart.pop(str(product_id), None)

    session["buyer_cart"] = cart
    session.modified = True
    flash("Produk dihapus dari keranjang.", "success")
    return redirect(url_for("api_bp.buyer_cart"))



@api_bp.route("/checkout", methods=["GET", "POST"])
@buyer_only
def buyer_checkout():
    cart = session.get("buyer_cart", {})

    try:
        items, total_price = cart_to_items(cart,marketplace=True)
    except (ValueError, TypeError) as error:
        flash(str(error), "warning")
        return redirect(url_for("api_bp.buyer_cart"))

    if request.method == "POST":
        try:
            # Hitung ulang harga dan stok dari database.
            items, total_price = cart_to_items(
                session.get("buyer_cart", {}),
                marketplace=True
            )

            total_pay = money(
                request.form.get("total_pay"),
                "Total pembayaran",
            )

            sales_created = create_marketplace_transactions(
                items=items,
                total_price=total_price,
                total_pay=total_pay,
                buyer_id=current_user.id,
            )

            session.pop("buyer_cart", None)

            flash(
                f"Checkout berhasil. "
                f"{len(sales_created)} pesanan berhasil dibuat.",
                "success",
            )

            return redirect(
                url_for("api_bp.my_purchases")
            )

        except (ValueError, TypeError, InvalidOperation) as error:
            db.session.rollback()
            flash(str(error), "danger")

        except SQLAlchemyError:
            db.session.rollback()
            flash(
                "Checkout gagal karena kesalahan database.",
                "danger",
            )

    return render_template(
        "buyer/checkout.html",
        items=items,
        total_price=float(total_price),
    )


@api_bp.route("/my-purchases")
@buyer_only
def my_purchases():
    purchases = Sale.query.filter_by(
        buyer_id=current_user.id
    ).order_by(Sale.sale_date.desc()).all()

    return render_template(
        "buyer/my_purchases.html",
        purchases=purchases,
    )


# =========================================================
# INVOICE / TRANSACTION HISTORY ACCESS
# =========================================================


@api_bp.route(
    "/sales/invoice/<int:sale_id>",
    methods=["GET"],
    endpoint="sales_invoice",
)
@all_roles
def sales_invoice(sale_id):
    current_app.logger.warning(
        "INVOICE REQUEST: user_id=%s role=%s sale_id=%s",
        current_user.id,
        current_user.role,
        sale_id,
    )

    sale = Sale.query.get_or_404(sale_id)

    current_app.logger.warning(
        "INVOICE DATA: sale_id=%s user_id=%s buyer_id=%s",
        sale.id,
        sale.user_id,
        sale.buyer_id,
    )

    sale = authorized_sale_or_403(sale_id)

    return render_template(
        "sales/sales_invoice.html",
        sale=sale,
        customer=sale.customer,
        cashier=sale.user,
        buyer=sale.buyer,
        details=sale.detail_sales,
    )



@api_bp.route("/sales/invoice/pdf/<int:sale_id>")
@all_roles
def sales_invoice_pdf(sale_id):
    sale = authorized_sale_or_403(sale_id)

    rendered = render_template(
        "sales/sales_invoice_pdf.html",
        sale=sale,
        customer=sale.customer,
        cashier=sale.user,
        buyer=sale.buyer,
        details=sale.detail_sales,
    )

    pdf_buffer = BytesIO()
    pdf_status = pisa.CreatePDF(rendered, dest=pdf_buffer)

    if pdf_status.err:
        return "Terjadi kesalahan saat membuat PDF.", 500

    pdf_buffer.seek(0)
    return send_file(
        pdf_buffer,
        mimetype="application/pdf",
        download_name=f"invoice_{sale.id}.pdf",
        as_attachment=True,
    )


@api_bp.route("/sales/export_excel")
@admin_only
def export_sales_excel():
    sales_data = Sale.query.order_by(Sale.sale_date.desc()).all()
    rows = []

    for sale in sales_data:
        for detail in sale.detail_sales:
            rows.append({
                "Nama Pembeli": (
                    sale.buyer.name if sale.buyer
                    else sale.customer.name if sale.customer
                    else "Non-member"
                ),
                "No HP Customer": sale.customer.no_hp if sale.customer else "-",
                "Point Customer": sale.customer.point if sale.customer else 0,
                "Tanggal Penjualan": sale.sale_date.strftime("%Y-%m-%d"),
                "Produk": detail.product.name if detail.product else "-",
                "Jumlah": detail.amount,
                "Subtotal": detail.subtotal,
                "Total Harga": sale.total_price,
                "Total Bayar": sale.total_pay,
                "Kembalian": sale.total_return,
                "Kasir": sale.user.name if sale.user else "Checkout mandiri",
            })

    df = pd.DataFrame(rows)
    output = BytesIO()

    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        df.to_excel(writer, index=False, sheet_name="Data Penjualan")

    output.seek(0)
    return send_file(
        output,
        download_name="data_penjualan.xlsx",
        as_attachment=True,
    )


def create_marketplace_transactions(items, total_price, total_pay, buyer_id):
    """
    Membuat satu Sale untuk setiap penjual.
    Semua Sale dibuat dalam satu database transaction.
    """
    total_price = money(total_price, "Total harga")
    total_pay = money(total_pay, "Total pembayaran")

    if total_pay < total_price:
        raise ValueError("Pembayaran kurang dari total belanja.")

    try:
        grouped_items = {}

        # Kelompokkan produk berdasarkan pemiliknya.
        for item in items:
            product = item["product"]

            if product.seller_id is None:
                raise ValueError(
                    f"Produk {product.name} belum memiliki penjual."
                )

            seller = db.session.get(User, product.seller_id)

            if seller is None or seller.role != "penjual":
                raise ValueError(
                    f"Penjual produk {product.name} tidak valid."
                )

            grouped_items.setdefault(seller.id, []).append(item)

        if not grouped_items:
            raise ValueError("Tidak ada produk yang dapat diproses.")

        # Hitung total belanja per penjual.
        seller_totals = {}

        for seller_id, seller_items in grouped_items.items():
            seller_totals[seller_id] = sum(
                (
                    money(item["subtotal"], "Subtotal")
                    for item in seller_items
                ),
                Decimal("0.00")
            )

        # Alokasikan kelebihan pembayaran secara proporsional.
        extra_payment = total_pay - total_price
        seller_ids = list(grouped_items.keys())

        allocations = {}
        remaining_extra = extra_payment

        for index, seller_id in enumerate(seller_ids):
            if index == len(seller_ids) - 1:
                extra = remaining_extra
            else:
                extra = (
                    extra_payment
                    * seller_totals[seller_id]
                    / total_price
                ).quantize(Decimal("0.01"))

                remaining_extra -= extra

            allocations[seller_id] = (
                seller_totals[seller_id] + extra
            )

        # Kunci stok produk dan validasi ulang.
        locked_products = {}

        for seller_items in grouped_items.values():
            for item in seller_items:
                product_id = item["product"].id

                if product_id in locked_products:
                    continue

                product = (
                    Product.query
                    .filter_by(id=product_id)
                    .with_for_update()
                    .first()
                )

                if product is None:
                    raise ValueError(
                        "Salah satu produk sudah tidak tersedia."
                    )

                if product.seller_id != item["product"].seller_id:
                    raise ValueError(
                        "Pemilik produk berubah. Silakan ulangi checkout."
                    )

                locked_products[product_id] = product

        for seller_items in grouped_items.values():
            for item in seller_items:
                product = locked_products[item["product"].id]

                if product.stock < item["quantity"]:
                    raise ValueError(
                        f"Stok {product.name} tidak mencukupi. "
                        f"Stok tersedia: {product.stock}."
                    )

        # Buat satu Sale untuk setiap penjual.
        created_sales = []

        for seller_id, seller_items in grouped_items.items():
            seller_total = seller_totals[seller_id]
            seller_pay = allocations[seller_id]

            sale = Sale(
                sale_date=datetime.utcnow(),
                total_price=float(seller_total),
                total_pay=float(seller_pay),
                total_return=float(seller_pay - seller_total),
                user_id=None,
                buyer_id=buyer_id,
                customer_id=None,
                point=0,
                total_point=0,
            )

            db.session.add(sale)
            db.session.flush()

            for item in seller_items:
                product = locked_products[item["product"].id]
                quantity = item["quantity"]

                product.stock -= quantity

                db.session.add(DetailSale(
                    sale_id=sale.id,
                    product_id=product.id,
                    amount=quantity,
                    subtotal=float(item["subtotal"]),
                ))

            created_sales.append(sale)

        # Semua transaksi disimpan sekaligus.
        db.session.commit()

        return created_sales

    except Exception:
        db.session.rollback()
        raise
