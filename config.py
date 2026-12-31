
import os
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy.engine import URL

BASE_DIR = Path(__file__).resolve().parent

# .env digunakan untuk pengembangan lokal.
# Di Vercel, environment variables berasal dari dashboard.
load_dotenv(BASE_DIR / ".env")


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY")

    DB_HOST = os.getenv("DB_HOST")
    DB_PORT = int(os.getenv("DB_PORT", "4000"))
    DB_USER = os.getenv("DB_USER")
    DB_PASSWORD = os.getenv("DB_PASSWORD")
    DB_NAME = os.getenv("DB_NAME", "test")

    DB_CA_PATH = os.getenv("DB_CA_PATH")

    SQLALCHEMY_DATABASE_URI = URL.create(
        drivername="mysql+pymysql",
        username=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
    )

    connect_args = {}

    if DB_CA_PATH:
        ca_path = Path(DB_CA_PATH)

        if not ca_path.is_absolute():
            ca_path = BASE_DIR / ca_path

        connect_args = {
            "ssl_ca": str(ca_path),
            "ssl_verify_cert": True,
            "ssl_verify_identity": True,
        }

    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "pool_timeout": 30,
        "pool_size": 2,
        "max_overflow": 0,
        "connect_args": connect_args,
    }

    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Token CSRF berlaku selama sesi login, bukan 1 jam, agar layar kasir
    # yang dibuka seharian tetap bisa menyimpan transaksi.
    WTF_CSRF_TIME_LIMIT = None

    # Folder gambar produk (di Vercel filesystem bersifat read-only).
    UPLOAD_FOLDER = str(BASE_DIR / "static" / "uploads" / "products")

    # Cookie session bawaan Flask
    SESSION_PERMANENT = False
    SESSION_USE_SIGNER = True
