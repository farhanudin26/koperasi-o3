# Koperasi O³ – Web-Based Cooperative & Marketplace System

Aplikasi koperasi berbasis web yang dibangun menggunakan Python Flask dan MySQL. Aplikasi ini menyediakan sistem kasir (POS), manajemen produk, pengelolaan stok, serta marketplace multi-penjual.

## 1. Teknologi yang Digunakan

| Teknologi | Versi / Keterangan |
|---|---|
| Python | 3.13.7 |
| Flask | Python Web Framework |
| MySQL | Database Management System |
| Flask-SQLAlchemy | ORM Database |
| Flask-Migrate | Database Migration |
| Flask-Login | Authentication & Session |
| Flask-Bcrypt | Password Hashing |
| Bootstrap 5 | Frontend Framework |
| JavaScript | Frontend Interaction |
| HTML5 & CSS3 | Web Interface |

## 2. Persyaratan Sistem

Pastikan perangkat sudah memiliki:

- Python 3.13.7
- MySQL Server
- MySQL Workbench (opsional)
- Visual Studio Code (opsional)
- Git (opsional)

Periksa versi Python:

```bash
python --version
```

Output yang diharapkan:

```text
Python 3.13.7
```

## 3. Clone atau Buka Project

Jika project sudah tersedia di komputer:

```bash
cd C:\ujikom\koperasi-03
```

Jika menggunakan Git:

```bash
git clone <repository-url>
cd koperasi-03
```

## 4. Membuat Virtual Environment

Buat virtual environment:

```bash
python -m venv venv
```

Aktifkan virtual environment melalui Windows PowerShell:

```powershell
.\venv\Scripts\Activate.ps1
```

Jika menggunakan Command Prompt:

```cmd
venv\Scripts\activate.bat
```

Setelah aktif, terminal akan menampilkan prefix:

```text
(venv)
```

## 5. Install Dependencies

Pastikan virtual environment sudah aktif.

Jika project menyediakan `requirements.txt`, jalankan:

```bash
pip install -r requirements.txt
```

Jika belum tersedia, install paket yang digunakan oleh project:

```bash
pip install Flask Flask-SQLAlchemy Flask-Migrate Flask-Login Flask-Bcrypt PyMySQL pandas openpyxl
```

Simpan daftar dependencies:

```bash
pip freeze > requirements.txt
```

## 6. Konfigurasi Database MySQL

Jalankan MySQL Server, kemudian buat database baru.

Contoh:

```sql
CREATE DATABASE koperasi_o3
CHARACTER SET utf8mb4
COLLATE utf8mb4_unicode_ci;
```

Selanjutnya, buka file konfigurasi aplikasi (`app.py` atau file konfigurasi database) dan sesuaikan koneksi MySQL.

Contoh konfigurasi:

```python
app.config["SQLALCHEMY_DATABASE_URI"] = (
    "mysql+pymysql://root:password@localhost/koperasi_o3"
)

app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
```

Ganti `root` dan `password` sesuai konfigurasi MySQL lokal.

**Catatan:** Jangan mengunggah password database atau secret key ke repository publik. Gunakan environment variables untuk konfigurasi sensitif.

## 7. Database Migration

Project menggunakan Flask-Migrate untuk mengelola perubahan struktur database.

Pastikan konfigurasi `Migrate` sudah tersedia di `app.py`:

```python
from flask_migrate import Migrate

migrate = Migrate(app, db)
```

Jika folder `migrations` sudah tersedia, jalankan:

```bash
flask --app app db upgrade
```

Perintah tersebut akan menerapkan migration yang tersedia ke database MySQL.

Jika project belum memiliki folder migrations, inisialisasi terlebih dahulu:

```bash
flask --app app db init
```

Kemudian:

```bash
flask --app app db migrate -m "Initial migration"
flask --app app db upgrade
```

**Penting:** Jika folder `migrations` sudah ada dan migration sebelumnya sudah diterapkan, jangan menjalankan `db init` lagi.

## 8. Menjalankan Seeder

Seeder digunakan untuk membuat akun default dan data produk awal.

Jalankan:

```bash
python seeder.py
```

Seeder akan membuat tiga akun default:

| Nama | Password | Role |
|---|---|---|
| Admin | admin123 | admin |
| Penjual | penjual123 | penjual |
| Pembeli | pembeli123 | pembeli |

Seeder juga menyediakan 15 produk awal.

Produk awal akan otomatis terhubung dengan akun Penjual default melalui kolom `seller_id`.

Seeder dirancang agar dapat dijalankan kembali tanpa membuat duplikasi akun dan produk berdasarkan nama.

**Catatan keamanan:** Password di atas hanya untuk penggunaan awal atau pengembangan. Ganti password akun setelah login dan sebelum aplikasi digunakan secara nyata.

## 9. Menjalankan Aplikasi

Pastikan:

1. MySQL Server sudah berjalan.
2. Virtual environment sudah aktif.
3. Dependencies sudah terinstal.
4. Database sudah dibuat.
5. Migration sudah diterapkan.
6. Seeder sudah dijalankan jika membutuhkan data awal.

Jalankan aplikasi:

```bash
python app.py
```

Jika menggunakan Flask CLI:

```bash
flask --app app run --debug
```

Buka browser dan akses:

```text
http://127.0.0.1:5000
```

## 10. Role dan Hak Akses Pengguna

Aplikasi memiliki tiga jenis pengguna.

### Admin

Admin memiliki hak akses untuk:

- Mengelola seluruh akun pengguna.
- Mengelola seluruh produk.
- Menambahkan produk dan menentukan penjual.
- Mengubah data produk.
- Mengelola stok produk.
- Menghapus produk.
- Melihat transaksi.
- Melihat dashboard dan laporan.
- Melakukan export data produk.

### Penjual

Penjual memiliki hak akses untuk:

- Menambahkan produk miliknya sendiri.
- Mengubah produk miliknya sendiri.
- Memperbarui stok produk.
- Menghapus produk miliknya sendiri.
- Melihat transaksi yang berkaitan dengan produknya.
- Melihat dashboard penjualan.
- Melakukan transaksi POS sesuai hak akses yang tersedia.

### Pembeli

Pembeli memiliki hak akses untuk:

- Melihat katalog marketplace.
- Melihat detail produk.
- Menambahkan produk ke keranjang.
- Melakukan checkout.
- Melihat riwayat pembelian.

Marketplace mendukung transaksi multi-penjual. Jika keranjang berisi produk dari beberapa penjual, transaksi checkout akan dipisahkan berdasarkan penjual.

## 11. Struktur Folder Project

Gambaran struktur folder utama:

```text
koperasi-03/
│
├── app.py
├── seeder.py
├── requirements.txt
├── README.md
│
├── models/
│   └── models.py
│
├── migrations/
│
├── templates/
│   ├── base.html
│   ├── dashboard.html
│   ├── product/
│   │   ├── products.html
│   │   ├── add_product.html
│   │   ├── edit_product.html
│   │   └── update_stock_product.html
│   └── ...
│
├── static/
│   └── uploads/
│       └── products/
│
└── venv/
```

Struktur di atas merupakan gambaran folder utama. Beberapa folder dan file lain dapat tersedia sesuai pengembangan aplikasi.

## 12. Perintah Penting

| Perintah | Fungsi |
|---|---|
| `python --version` | Memeriksa versi Python |
| `python -m venv venv` | Membuat virtual environment |
| `.\venv\Scripts\Activate.ps1` | Mengaktifkan virtual environment |
| `pip install -r requirements.txt` | Install dependencies |
| `pip freeze > requirements.txt` | Memperbarui daftar dependencies |
| `flask --app app db upgrade` | Menjalankan database migration |
| `python seeder.py` | Membuat data awal |
| `python app.py` | Menjalankan aplikasi |
| `flask --app app run --debug` | Menjalankan Flask development server |

## 13. Troubleshooting

### A. ModuleNotFoundError

Jika muncul pesan:

```text
ModuleNotFoundError: No module named 'flask'
```

Pastikan virtual environment aktif, kemudian jalankan:

```bash
pip install -r requirements.txt
```

### B. Database Connection Error

Pastikan:

- MySQL Server sedang berjalan.
- Nama database benar.
- Username dan password MySQL benar.
- Database sudah dibuat.

### C. Table Doesn't Exist

Jalankan:

```bash
flask --app app db upgrade
```

### D. Port Already in Use

Jika port 5000 sedang digunakan, jalankan aplikasi pada port lain:

```bash
flask --app app run --debug --port 5001
```

Kemudian akses:

```text
http://127.0.0.1:5001
```

### E. PowerShell Tidak Mengizinkan Aktivasi Virtual Environment

Jika muncul pesan bahwa script execution disabled, jalankan:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Kemudian aktifkan kembali:

```powershell
.\venv\Scripts\Activate.ps1
```

---

## 14. Developer Information

**Project:** Koperasi O³  
**Framework:** Python Flask  
**Python Version:** 3.13.7  
**Database:** MySQL  
**Application Type:** Web-Based Cooperative Management & Multi-Vendor Marketplace

---

**© Koperasi O³ – Cooperative & Marketplace Management System**