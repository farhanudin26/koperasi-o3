
import os

from datetime import datetime, timedelta

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    flash,
)

from flask_login import (
    LoginManager,
    login_user,
    login_required,
    logout_user,
    current_user,
)

from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect, CSRFError
from babel.numbers import format_currency

from config import Config
from models import db
from extensions import bcrypt
from timeutil import format_wib, today_wib


# ==========================================
# INISIALISASI FLASK
# ==========================================

app = Flask(__name__)
app.config.from_object(Config)


# ==========================================
# KONFIGURASI SESSION
# ==========================================

is_production = os.getenv("VERCEL") == "1"

app.config.update(
    SESSION_PERMANENT=False,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=is_production,
)


# ==========================================
# INISIALISASI EXTENSIONS
# ==========================================

db.init_app(app)

migrate = Migrate(app, db)

bcrypt.init_app(app)

# Semua form POST wajib membawa token CSRF.
csrf = CSRFProtect(app)
app.add_template_filter(format_wib, "wib")


@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    message = "Sesi formulir kedaluwarsa. Muat ulang halaman lalu coba lagi."
    if request.is_json:
        return {"success": False, "message": message}, 400
    flash(message, "danger")
    # Rute khusus POST tidak bisa dibuka ulang dengan GET.
    return redirect(request.path if request.path == "/" else url_for("dashboard"))


# ==========================================
# FLASK-LOGIN
# ==========================================

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"


# ==========================================
# IMPORT MODEL DAN BLUEPRINT
# ==========================================

from models.models import User
from routes.api import api_bp, low_stock_products
import routes.features  # noqa: F401  (mendaftarkan rute kasir, laporan, dll.)

app.register_blueprint(api_bp, url_prefix="/api")


@login_manager.user_loader
def load_user(user_id):
    try:
        user = db.session.get(User, int(user_id))
        return user if user and user.is_approved else None
    except (ValueError, TypeError):
        return None


# ==========================================
# LOGIN
# ==========================================

@app.route("/", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        name = request.form["name"]
        password = request.form["password"]

        user = User.query.filter_by(name=name).first()
        now = datetime.utcnow()

        if user and user.locked_until and user.locked_until > now:
            minutes = int((user.locked_until - now).total_seconds() // 60) + 1
            flash(f"Terlalu banyak percobaan. Coba lagi dalam {minutes} menit.", "error")
            return redirect(url_for("login"))

        if user and bcrypt.check_password_hash(user.password, password):

            if not user.is_approved:
                flash("Akun penjual Anda masih menunggu persetujuan admin.", "error")
                return redirect(url_for("login"))

            user.failed_logins = 0
            user.locked_until = None
            db.session.commit()

            login_user(user)

            session["role"] = user.role

            return redirect(url_for("dashboard"))

        if user:
            # 5 kali salah: akun dikunci 15 menit.
            user.failed_logins += 1
            if user.failed_logins >= 5:
                user.failed_logins = 0
                user.locked_until = now + timedelta(minutes=15)
            db.session.commit()

        flash("Nama atau Password salah!", "error")

        return redirect(url_for("login"))

    return render_template("login.html")


# ==========================================
# FILTER FORMAT MATA UANG
# ==========================================

@app.template_filter("currency")
def format_currency_filter(value, currency="IDR"):
    return format_currency(value, currency, locale="id_ID")


# ==========================================
# DASHBOARD
# ==========================================

@app.route("/dashboard")
@login_required
def dashboard():

    low_stock, low_stock_total = [], 0
    if current_user.role in ("admin", "penjual"):
        low_stock, low_stock_total = low_stock_products()

    return render_template(
        "dashboard.html",
        current_date=today_wib().strftime("%d %B %Y"),
        low_stock=low_stock,
        low_stock_total=low_stock_total,
    )


# ==========================================
# LOGOUT
# ==========================================

@app.route("/logout")
@login_required
def logout():

    logout_user()

    session.clear()

    return redirect(url_for("login"))


# ==========================================
# LOCAL DEVELOPMENT
# ==========================================

if __name__ == "__main__":
    app.run(debug=True)
