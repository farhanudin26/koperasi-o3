from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from io import BytesIO
import os
from extensions import bcrypt
import xlsxwriter
from flask import (
    Blueprint, abort, current_app, flash, jsonify, redirect,
    render_template, request, send_file, session, url_for
)
from flask_login import current_user, login_required
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import aliased, selectinload
from werkzeug.utils import secure_filename
from PIL import Image, ImageOps, UnidentifiedImageError

from models import db
from models.models import User, Product, Customer, Sale, DetailSale, StockMovement
from timeutil import WIB_OFFSET, format_wib, today_wib, utc_range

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

    save_resized_image(file_storage, os.path.join(upload_folder, candidate))
    return candidate


def save_resized_image(file_storage, path, max_side=800):
    """Perkecil gambar besar sebelum disimpan (GIF disimpan apa adanya)."""
    try:
        image = Image.open(file_storage.stream)
        if image.format == "GIF":
            file_storage.stream.seek(0)
            file_storage.save(path)
            return
        image = ImageOps.exif_transpose(image)
        image.thumbnail((max_side, max_side))
        if path.lower().endswith((".jpg", ".jpeg")):
            image = image.convert("RGB")
        image.save(path, quality=82, optimize=True)
    except (UnidentifiedImageError, Image.DecompressionBombError):
        raise ValueError("File gambar rusak atau tidak valid.")



# =========================================================
# PAGINATION / SEARCH / EXPORT HELPERS
# =========================================================

PER_PAGE_CHOICES = (10, 25, 50, 100)
PRODUCT_GRID_PER_PAGE = 12


def paginate(query, per_page=None):
    """Ambil satu halaman data berdasarkan ?page= dan ?per_page=."""
    if per_page is None:
        per_page = request.args.get("per_page", 10, type=int)
        if per_page not in PER_PAGE_CHOICES:
            per_page = 10

    page = min(max(request.args.get("page", 1, type=int), 1), 1_000_000)
    pagination = query.paginate(page=page, per_page=per_page, error_out=False)

    # Halaman di luar jangkauan (mis. setelah data dihapus): ke halaman akhir.
    if pagination.pages and page > pagination.pages:
        pagination = query.paginate(
            page=pagination.pages, per_page=per_page, error_out=False
        )
    return pagination


def search_text():
    return request.args.get("q", "").strip()[:100]


def matches(column, keyword):
    """LIKE tanpa membedakan huruf besar/kecil (collation TiDB membedakan)."""
    return func.lower(column).contains(keyword.lower(), autoescape=True)


def parse_search_date(keyword):
    for pattern in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(keyword, pattern)
        except ValueError:
            pass
    return None


def excel_response(filename, sheet_name, headers, rows):
    """Tulis Excel baris demi baris agar hemat memori."""
    output = BytesIO()
    workbook = xlsxwriter.Workbook(output, {
        "constant_memory": True,
        "strings_to_formulas": False,
    })
    sheet = workbook.add_worksheet(sheet_name)
    sheet.write_row(0, 0, headers, workbook.add_format({"bold": True}))
    for index, row in enumerate(rows, start=1):
        sheet.write_row(index, 0, row)
    workbook.close()
    output.seek(0)
    return send_file(output, download_name=filename, as_attachment=True)


LOW_STOCK_LIMIT = 10


def low_stock_products(limit=8):
    """Produk yang stoknya menipis (dan jumlah seluruhnya)."""
    query = Product.query.filter(Product.stock <= LOW_STOCK_LIMIT)
    if current_user.role == "penjual":
        query = query.filter(Product.seller_id == current_user.id)
    return (
        query.order_by(Product.stock, Product.name).limit(limit).all(),
        query.count(),
    )


def record_stock(product, change, reason, sale_id=None):
    """Catat perubahan stok. Panggil setelah product.stock diubah."""
    if change:
        db.session.add(StockMovement(
            product_id=product.id,
            change=change,
            stock_after=product.stock,
            reason=reason,
            sale_id=sale_id,
            user_id=current_user.id,
        ))


def visible_sales(query):
    """Batasi transaksi sesuai peran pengguna."""
    if current_user.role == "penjual":
        own_product_sales = (
            select(DetailSale.sale_id)
            .join(Product, Product.id == DetailSale.product_id)
            .where(Product.seller_id == current_user.id)
        )
        query = query.filter(or_(
            Sale.user_id == current_user.id,
            Sale.id.in_(own_product_sales),
        ))
    return query


def product_extra_fields(product_id=None):
    """Barcode, harga modal, dan penjual dari form produk."""
    barcode = form_text("barcode", required=False, max_length=64) or None
    if barcode:
        duplicate = Product.query.filter(Product.barcode == barcode)
        if product_id:
            duplicate = duplicate.filter(Product.id != product_id)
        if duplicate.first():
            raise ValueError("Barcode sudah dipakai produk lain.")

    fields = {
        "barcode": barcode,
        "cost_price": float(money(
            request.form.get("cost_price") or "0", "Harga modal"
        )),
    }

    if current_user.role == "admin":
        seller_id = request.form.get("seller_id", type=int)
        if seller_id:
            seller = db.session.get(User, seller_id)
            if seller is None or seller.role != "penjual":
                raise ValueError("Penjual tidak valid.")
        fields["seller_id"] = seller_id or None

    return fields


def seller_choices():
    if current_user.role != "admin":
        return []
    return User.query.filter_by(role="penjual").order_by(User.name).all()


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
    customer=None,
):
    """Transaksi kasir: Sale + DetailSale + stok dalam satu transaksi DB."""
    total_price = money(total_price, "Total harga")
    total_pay = money(total_pay, "Total pembayaran")

    if total_pay < total_price:
        raise ValueError("Pembayaran kurang dari total belanja.")

    try:
        # Kunci baris produk (urut id agar tidak deadlock).
        locked_items = []
        for item in sorted(items, key=lambda i: i["product"].id):
            product = (
                Product.query.filter_by(id=item["product"].id)
                .populate_existing()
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

        sale = Sale(
            sale_date=datetime.utcnow(),
            total_price=float(total_price),
            total_pay=float(total_pay),
            total_return=float(total_pay - total_price),
            user_id=cashier_id,
            customer_id=customer.id if customer else None,
            status="selesai",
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
                cost_price=product.cost_price or None,
            ))
            record_stock(product, -quantity, "penjualan", sale.id)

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
        .filter(Sale.status == "selesai")
    )

    if current_user.role == "penjual":
        query = query.filter(
            Product.seller_id == current_user.id
        )

    rows = (
        query
        .group_by(Product.id, Product.name)
        .order_by(func.sum(DetailSale.amount).desc())
        .all()
    )

    # Grafik hanya punya 10 warna: 9 teratas + gabungan sisanya.
    data = [
        {"name": name, "sales": int(total_sold or 0)}
        for name, total_sold in rows
    ]
    if len(data) > 10:
        others = sum(item["sales"] for item in data[9:])
        data = data[:9] + [{"name": "Lainnya", "sales": others}]
    return jsonify(data)



@api_bp.route("/bar_chart_data")
@admin_penjual
def bar_chart_data():
    # Kelompokkan menurut tanggal WIB.
    sale_day = func.date(func.date_add(Sale.sale_date, text("INTERVAL 7 HOUR")))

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

    # Grafik hanya menampilkan 5 hari terakhir; ambil 7 hari sebagai cadangan
    # untuk selisih zona waktu, bukan seluruh riwayat.
    since = datetime.utcnow() - timedelta(days=7)

    rows = (
        query
        .filter(Sale.sale_date >= since, Sale.status == "selesai")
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
    start_utc, end_utc = utc_range(today_wib(), today_wib())

    # Dihitung langsung di database, tanpa memuat tiap transaksi.
    query = (
        db.session.query(
            func.count(func.distinct(Sale.id)),
            func.count(func.distinct(
                db.case((Sale.customer_id.isnot(None), Sale.id))
            )),
            func.coalesce(func.sum(DetailSale.amount), 0),
        )
        .select_from(Sale)
        .outerjoin(DetailSale, DetailSale.sale_id == Sale.id)
        .filter(
            Sale.sale_date >= start_utc,
            Sale.sale_date < end_utc,
            Sale.status == "selesai",
        )
    )

    if current_user.role == "penjual":
        query = (
            query
            .join(Product, Product.id == DetailSale.product_id)
            .filter(Product.seller_id == current_user.id)
        )

    total_transactions, member_transactions, total_sold = query.one()

    return jsonify({
        "total_sold": int(total_sold),
        "total_member_transaction": member_transactions,
        "total_non_member_transaction": total_transactions - member_transactions,
        "total_transactions": total_transactions,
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
                role=role,
                is_approved=role != "penjual",
            )

            db.session.add(new_user)
            db.session.commit()

            if role == "penjual":
                flash("Registrasi berhasil! Akun penjual aktif setelah disetujui admin.", "success")
            else:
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
    query = User.query
    q = search_text()
    if q:
        query = query.filter(or_(matches(User.name, q), matches(User.role, q)))

    # Akun yang menunggu persetujuan tampil paling atas.
    pagination = paginate(query.order_by(User.is_approved, User.id.desc()))
    return render_template(
        "user/users.html",
        users=pagination.items,
        pagination=pagination,
        q=q,
    )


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
        StockMovement.query.filter_by(user_id=user.id).update({"user_id": None})
        Sale.query.filter_by(cancelled_by=user.id).update({"cancelled_by": None})
        db.session.delete(user)
        db.session.commit()
        flash("User berhasil dihapus.", "success")
    except SQLAlchemyError:
        db.session.rollback()
        flash("Gagal menghapus user.", "danger")

    return redirect(url_for("api_bp.users"))


@api_bp.route("/users/approve/<int:id>", methods=["POST"])
@admin_only
def approve_user(id):
    user = User.query.get_or_404(id)
    user.is_approved = True
    db.session.commit()
    flash(f"Akun {user.name} disetujui.", "success")
    return redirect(url_for("api_bp.users"))


@api_bp.route("/users/export_excel")
@admin_only
def export_users_excel():
    rows = db.session.query(User.name, User.role).order_by(User.id)
    return excel_response(
        "data_user.xlsx", "Data User", ["Name", "Role"],
        rows.yield_per(1000),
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

    if request.args.get("stok") == "menipis":
        query = query.filter(Product.stock <= LOW_STOCK_LIMIT)

    q = search_text()
    if q:
        condition = or_(matches(Product.name, q), Product.barcode == q)
        if current_user.role == "admin":
            condition = or_(
                condition,
                Product.seller.has(matches(User.name, q)),
            )
        query = query.filter(condition)

    pagination = paginate(
        query
        .options(selectinload(Product.seller))
        .order_by(Product.id.desc())
    )

    return render_template(
        "product/products.html",
        products=pagination.items,
        pagination=pagination,
        q=q,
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

            extra = product_extra_fields()
            if current_user.role == "penjual":
                extra["seller_id"] = current_user.id

            image_filename = save_product_image(request.files.get("image"))

            product = Product(
                name=name,
                price=float(price),
                stock=stock,
                image=image_filename,
                **extra,
            )
            db.session.add(product)
            db.session.flush()
            record_stock(product, stock, "stok awal")
            db.session.commit()
            flash("Produk berhasil ditambahkan!", "success")
            return redirect(url_for("api_bp.products"))

        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
        except (SQLAlchemyError, OSError, RuntimeError):
            db.session.rollback()
            flash("Gagal menambahkan produk.", "danger")

    return render_template("product/add_product.html", sellers=seller_choices())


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

            extra = product_extra_fields(product.id)
            new_image = save_product_image(request.files.get("image"))

            old_stock = product.stock
            product.name = name
            product.price = float(price)
            product.stock = stock
            for field, value in extra.items():
                setattr(product, field, value)
            record_stock(product, stock - old_stock, "koreksi stok")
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

    return render_template(
        "product/edit_product.html", product=product, sellers=seller_choices()
    )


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
            old_stock = product.stock
            product.stock = nonnegative_int(
                request.form.get("stock"), "Stok"
            )
            record_stock(product, product.stock - old_stock, "update stok")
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
        StockMovement.query.filter_by(product_id=product.id).delete()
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
    query = db.session.query(Product.name, Product.price, Product.stock)

    # Penjual hanya boleh mengekspor produknya sendiri.
    if current_user.role == "penjual":
        query = query.filter(Product.seller_id == current_user.id)

    return excel_response(
        "data_product.xlsx", "Data Product", ["Name", "Price", "Stock"],
        query.order_by(Product.name).yield_per(1000),
    )


# =========================================================
# CASHIER SALES - ADMIN / PENJUAL
# =========================================================


@api_bp.route("/sales", endpoint="sales")
@admin_penjual
def sales():
    query = visible_sales(Sale.query)

    # Statistik hanya menghitung transaksi yang selesai.
    total_count, total_revenue = (
        query.filter(Sale.status == "selesai")
        .with_entities(
            func.count(Sale.id),
            func.coalesce(func.sum(Sale.total_price), 0),
        )
        .one()
    )
    pending_count = query.filter(Sale.status == "menunggu").count()

    status = request.args.get("status", "")
    if status in ("menunggu", "selesai", "dibatalkan"):
        query = query.filter(Sale.status == status)

    q = search_text()
    if q:
        date_value = parse_search_date(q)
        if date_value:
            start, end = utc_range(date_value.date(), date_value.date())
            query = query.filter(Sale.sale_date >= start, Sale.sale_date < end)
        else:
            query = query.filter(or_(
                Sale.customer.has(matches(Customer.name, q)),
                Sale.user.has(matches(User.name, q)),
            ))

    pagination = paginate(
        query
        .options(selectinload(Sale.customer), selectinload(Sale.user))
        .order_by(Sale.sale_date.desc(), Sale.id.desc())
    )

    return render_template(
        "sales/sales.html",
        sales=pagination.items,
        pagination=pagination,
        total_count=total_count,
        total_revenue=total_revenue,
        pending_count=pending_count,
        status=status,
        cancellable=cancellable_ids(pagination.items),
        q=q,
    )

def cancellable_ids(sales_list):
    """ID transaksi di halaman ini yang boleh dibatalkan/dikonfirmasi."""
    active = [s for s in sales_list if s.status != "dibatalkan"]
    if current_user.role == "admin":
        return {s.id for s in active}

    # Penjual: transaksi yang ia layani sendiri, atau yang seluruh
    # produknya milik dia.
    ids = [s.id for s in active]
    foreign = set()
    if ids:
        foreign = {
            sale_id for (sale_id,) in
            db.session.query(DetailSale.sale_id)
            .join(Product, Product.id == DetailSale.product_id)
            .filter(
                DetailSale.sale_id.in_(ids),
                or_(
                    Product.seller_id != current_user.id,
                    Product.seller_id.is_(None),
                ),
            )
        }
    return {
        s.id for s in active
        if s.user_id == current_user.id or s.id not in foreign
    }


# =========================================================
# BUYER SELF-CHECKOUT
# =========================================================

@api_bp.route("/catalog")
@buyer_only
def catalog():
    query = Product.query.filter(
        Product.stock > 0,
        Product.seller_id.isnot(None)
    )
    q = search_text()
    if q:
        query = query.filter(matches(Product.name, q))

    pagination = paginate(
        query.order_by(Product.name, Product.id), PRODUCT_GRID_PER_PAGE
    )

    return render_template(
        "buyer/catalog.html",
        products=pagination.items,
        pagination=pagination,
        q=q,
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

    # Kembali ke halaman dan pencarian katalog yang sama.
    return redirect(url_for(
        "api_bp.catalog",
        page=request.form.get("page", type=int),
        q=request.form.get("q") or None,
    ))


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

            sales_created = create_marketplace_transactions(
                items=items,
                buyer_id=current_user.id,
            )

            session.pop("buyer_cart", None)

            flash(
                f"{len(sales_created)} pesanan dibuat. Lakukan pembayaran ke "
                f"penjual, lalu tunggu konfirmasi.",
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
    pagination = paginate(
        Sale.query
        .filter_by(buyer_id=current_user.id)
        .order_by(Sale.sale_date.desc(), Sale.id.desc())
    )

    return render_template(
        "buyer/my_purchases.html",
        purchases=pagination.items,
        pagination=pagination,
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

    # Diimpor di sini karena berat dan hanya dipakai untuk PDF.
    from xhtml2pdf import pisa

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
    buyer = aliased(User)
    cashier = aliased(User)

    # Satu query dengan JOIN, bukan query tambahan untuk setiap transaksi.
    query = (
        db.session.query(
            buyer.name, Customer.name, Customer.no_hp,
            Sale.sale_date, Product.name, DetailSale.amount,
            DetailSale.subtotal, Sale.total_price, Sale.total_pay,
            Sale.total_return, cashier.name, Sale.status,
        )
        .select_from(DetailSale)
        .join(Sale, Sale.id == DetailSale.sale_id)
        .outerjoin(Product, Product.id == DetailSale.product_id)
        .outerjoin(Customer, Customer.id == Sale.customer_id)
        .outerjoin(buyer, buyer.id == Sale.buyer_id)
        .outerjoin(cashier, cashier.id == Sale.user_id)
        .order_by(Sale.sale_date.desc(), Sale.id.desc(), DetailSale.id)
    )

    headers = [
        "Nama Pembeli", "No HP Customer",
        "Tanggal Penjualan", "Produk", "Jumlah", "Subtotal",
        "Total Harga", "Total Bayar", "Kembalian", "Kasir", "Status",
    ]
    rows = (
        [
            buyer_name or customer_name or "Non-member",
            phone or "-",
            format_wib(sale_date, "%Y-%m-%d %H:%M"),
            product_name or "-",
            amount, subtotal, total_price, total_pay, total_return,
            cashier_name or "Checkout mandiri",
            status,
        ]
        for (
            buyer_name, customer_name, phone, sale_date,
            product_name, amount, subtotal, total_price, total_pay,
            total_return, cashier_name, status,
        ) in query.yield_per(1000)
    )
    return excel_response("data_penjualan.xlsx", "Data Penjualan", headers, rows)


def create_marketplace_transactions(items, buyer_id):
    """
    Membuat satu pesanan (status "menunggu") untuk setiap penjual.
    Stok langsung dipesan; dikembalikan jika pesanan dibatalkan.
    """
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
        seller_totals = {
            seller_id: sum(
                (money(item["subtotal"], "Subtotal") for item in seller_items),
                Decimal("0.00")
            )
            for seller_id, seller_items in grouped_items.items()
        }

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
                    .populate_existing()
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
            sale = Sale(
                sale_date=datetime.utcnow(),
                total_price=float(seller_total),
                total_pay=0,
                total_return=0,
                user_id=None,
                buyer_id=buyer_id,
                customer_id=None,
                status="menunggu",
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
                    cost_price=product.cost_price or None,
                ))
                record_stock(product, -quantity, "pesanan online", sale.id)

            created_sales.append(sale)

        # Semua transaksi disimpan sekaligus.
        db.session.commit()

        return created_sales

    except Exception:
        db.session.rollback()
        raise
