"""Kasir satu layar, struk, status pesanan, laporan, dan riwayat stok."""
from datetime import datetime, timedelta

from flask import (
    abort, current_app, flash, jsonify, redirect, render_template, request,
    url_for,
)
from flask_login import current_user
from sqlalchemy import case, func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload

from models import db
from models.models import Customer, DetailSale, Product, Sale, StockMovement, User
from routes.api import (
    admin_penjual, all_roles, api_bp, authorized_sale_or_403,
    cancellable_ids, cart_to_items, create_sale_transaction, form_text,
    matches, money, paginate, record_stock, search_text,
)
from timeutil import today_wib, utc_range


# =========================================================
# KASIR SATU LAYAR
# =========================================================

def product_json(product):
    return {
        "id": product.id,
        "name": product.name,
        "price": product.price,
        "stock": product.stock,
        "barcode": product.barcode,
        "image": url_for(
            "static", filename="uploads/products/" + product.image
        ) if product.image else None,
    }


@api_bp.route("/kasir")
@admin_penjual
def pos():
    return render_template("sales/pos.html")


@api_bp.route("/sales/add")
@admin_penjual
def add_sale():
    return redirect(url_for("api_bp.pos"))


@api_bp.route("/kasir/products")
@admin_penjual
def pos_products():
    q = search_text()

    # Barcode yang persis sama (hasil scan).
    exact = Product.query.filter(Product.barcode == q).first() if q else None

    query = Product.query
    if q:
        query = query.filter(matches(Product.name, q) | (Product.barcode == q))
    pagination = paginate(query.order_by(Product.name, Product.id), 12)

    return jsonify({
        "items": [product_json(p) for p in pagination.items],
        "exact": product_json(exact) if exact else None,
        "page": pagination.page,
        "pages": pagination.pages,
        "q": q,
    })


@api_bp.route("/kasir/checkout", methods=["POST"])
@admin_penjual
def pos_checkout():
    data = request.get_json(silent=True) or {}
    try:
        cart = {}
        for row in data.get("items") or []:
            cart[str(row.get("id"))] = row.get("qty")
        items, total = cart_to_items(cart)

        # Harga bisa berubah saat keranjang masih terbuka.
        if money(data.get("expected_total"), "Total") != total:
            return jsonify({
                "success": False,
                "refresh": True,
                "message": "Harga produk berubah. Periksa keranjang lagi.",
                "products": [product_json(i["product"]) for i in items],
            }), 409

        total_pay = money(data.get("total_pay"), "Uang diterima")
        if total_pay < total:
            raise ValueError("Pembayaran kurang dari total belanja.")

        name = str(data.get("customer_name") or "").strip()[:100]
        phone = str(data.get("customer_phone") or "").strip()[:20]
        customer = None
        if name or phone:
            if not (name and phone):
                raise ValueError("Isi nama dan nomor HP pelanggan, atau kosongkan keduanya.")
            customer = Customer.query.filter_by(no_hp=phone).first()
            if customer is None:
                customer = Customer(name=name, no_hp=phone)
                db.session.add(customer)
                db.session.flush()
            else:
                customer.name = name

        sale = create_sale_transaction(
            items=items,
            total_price=total,
            total_pay=total_pay,
            cashier_id=current_user.id,
            customer=customer,
        )
        return jsonify({
            "success": True,
            "sale_id": sale.id,
            "total": sale.total_price,
            "change": sale.total_return,
            "receipt_url": url_for("api_bp.sales_receipt", sale_id=sale.id),
        })

    except (ValueError, TypeError, AttributeError) as error:
        db.session.rollback()
        return jsonify({"success": False, "message": str(error)}), 400
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Transaksi kasir gagal")
        return jsonify({"success": False, "message": "Transaksi gagal disimpan."}), 500


@api_bp.route("/sales/receipt/<int:sale_id>")
@all_roles
def sales_receipt(sale_id):
    sale = authorized_sale_or_403(sale_id)
    width = 80 if request.args.get("lebar") == "80" else 58
    return render_template("sales/receipt.html", sale=sale, width=width)


# =========================================================
# STATUS PESANAN: KONFIRMASI BAYAR DAN PEMBATALAN
# =========================================================

def back_to_list():
    if current_user.role == "pembeli":
        return redirect(url_for("api_bp.my_purchases"))
    return redirect(url_for("api_bp.sales"))


def change_status(sale, allowed, new_values):
    """Ubah status hanya jika belum berubah (mencegah proses ganda)."""
    return (
        Sale.query
        .filter(Sale.id == sale.id, Sale.status.in_(allowed))
        .update(new_values, synchronize_session=False)
    ) == 1


@api_bp.route("/sales/<int:sale_id>/confirm-payment", methods=["POST"])
@admin_penjual
def confirm_payment(sale_id):
    sale = authorized_sale_or_403(sale_id)
    if sale.id not in cancellable_ids([sale]):
        abort(403)

    if change_status(sale, ["menunggu"], {
        "status": "selesai",
        "total_pay": Sale.total_price,
        "total_return": 0,
    }):
        db.session.commit()
        flash(f"Pembayaran pesanan #{sale_id} dikonfirmasi.", "success")
    else:
        db.session.rollback()
        flash("Pesanan ini sudah diproses.", "warning")
    return back_to_list()


@api_bp.route("/sales/<int:sale_id>/cancel", methods=["POST"])
@all_roles
def cancel_sale(sale_id):
    sale = authorized_sale_or_403(sale_id)

    if current_user.role == "pembeli":
        allowed = ["menunggu"]  # pembeli hanya sebelum dibayar
    else:
        allowed = ["menunggu", "selesai"]
        if sale.status != "dibatalkan" and sale.id not in cancellable_ids([sale]):
            abort(403)

    reason = request.form.get("reason", "").strip()[:255]
    if current_user.role != "pembeli" and not reason:
        flash("Alasan pembatalan wajib diisi.", "danger")
        return back_to_list()

    try:
        if not change_status(sale, allowed, {
            "status": "dibatalkan",
            "cancelled_at": datetime.utcnow(),
            "cancelled_by": current_user.id,
            "cancel_reason": reason or "Dibatalkan pembeli",
        }):
            db.session.rollback()
            flash("Transaksi ini tidak dapat dibatalkan.", "warning")
            return back_to_list()

        # Kembalikan stok.
        for detail in sorted(sale.detail_sales, key=lambda d: d.product_id):
            product = (
                Product.query.filter_by(id=detail.product_id)
                .populate_existing().with_for_update().first()
            )
            if product:
                product.stock += detail.amount
                record_stock(product, detail.amount, "pembatalan", sale.id)

        db.session.commit()
        flash(f"Transaksi #{sale_id} dibatalkan dan stok dikembalikan.", "success")
    except SQLAlchemyError:
        db.session.rollback()
        flash("Gagal membatalkan transaksi.", "danger")
    return back_to_list()


# =========================================================
# LAPORAN
# =========================================================

def parse_date(value, default):
    try:
        return datetime.strptime(value or "", "%Y-%m-%d").date()
    except ValueError:
        return default


@api_bp.route("/laporan")
@admin_penjual
def reports():
    today = today_wib()
    first = parse_date(request.args.get("dari"), today.replace(day=1))
    last = parse_date(request.args.get("sampai"), today)
    first = max(first, datetime(2000, 1, 1).date())
    last = min(last, today + timedelta(days=1))
    if first > last:
        first, last = last, first
    start, end = utc_range(first, last)

    def scoped(*columns):
        query = (
            db.session.query(*columns)
            .select_from(DetailSale)
            .join(Sale, Sale.id == DetailSale.sale_id)
            .join(Product, Product.id == DetailSale.product_id)
            .filter(
                Sale.status == "selesai",
                Sale.sale_date >= start,
                Sale.sale_date < end,
            )
        )
        if current_user.role == "penjual":
            query = query.filter(Product.seller_id == current_user.id)
        return query

    revenue = func.coalesce(func.sum(DetailSale.subtotal), 0)
    has_cost = DetailSale.cost_price.isnot(None)
    summary = scoped(
        revenue.label("revenue"),
        func.count(func.distinct(Sale.id)).label("transactions"),
        func.coalesce(func.sum(DetailSale.amount), 0).label("items"),
        func.coalesce(func.sum(case(
            (has_cost, DetailSale.subtotal - DetailSale.cost_price * DetailSale.amount),
            else_=0,
        )), 0).label("profit"),
        func.coalesce(func.sum(case(
            (has_cost, 0), else_=DetailSale.subtotal,
        )), 0).label("revenue_without_cost"),
    ).one()

    top_products = (
        scoped(Product.name, func.sum(DetailSale.amount), revenue)
        .group_by(Product.id, Product.name)
        .order_by(func.sum(DetailSale.amount).desc())
        .limit(10).all()
    )
    cashiers = (
        scoped(User.name, func.count(func.distinct(Sale.id)), revenue)
        .outerjoin(User, User.id == Sale.user_id)
        .group_by(User.id, User.name)
        .order_by(revenue.desc())
        .all()
    )

    return render_template(
        "reports.html", summary=summary, top_products=top_products,
        cashiers=cashiers, first=first, last=last,
        today=today, week_start=today - timedelta(days=6),
        month_start=today.replace(day=1),
    )


@api_bp.route("/stok/riwayat")
@admin_penjual
def stock_history():
    query = (
        StockMovement.query
        .join(Product, Product.id == StockMovement.product_id)
        .options(
            selectinload(StockMovement.product),
            selectinload(StockMovement.user),
        )
    )
    if current_user.role == "penjual":
        query = query.filter(Product.seller_id == current_user.id)
    q = search_text()
    if q:
        query = query.filter(matches(Product.name, q))

    pagination = paginate(query.order_by(
        StockMovement.created_at.desc(), StockMovement.id.desc()
    ))
    return render_template(
        "stock_history.html", movements=pagination.items,
        pagination=pagination, q=q,
    )
