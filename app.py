
import os

from datetime import date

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
from babel.numbers import format_currency

from config import Config
from models import db
from extensions import bcrypt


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


# ==========================================
# FLASK-LOGIN
# ==========================================

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"


# ==========================================
# IMPORT MODEL DAN BLUEPRINT
# ==========================================

from models.models import User, Product
from routes.api import api_bp

app.register_blueprint(api_bp, url_prefix="/api")


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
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

        if user and bcrypt.check_password_hash(user.password, password):

            login_user(user)

            session["role"] = user.role

            return redirect(url_for("dashboard"))

        else:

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

    current_date = date.today().strftime("%d %B %Y")

    products = (
        Product.query.all()
        if current_user.role == "employee"
        else []
    )

    return render_template(
        "dashboard.html",
        current_date=current_date,
        products=products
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
