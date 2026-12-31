"""Waktu disimpan sebagai UTC di database dan ditampilkan sebagai WIB."""
from datetime import datetime, time, timedelta

# WIB tidak mengenal daylight saving, jadi selisihnya selalu 7 jam.
WIB_OFFSET = timedelta(hours=7)


def to_wib(value):
    return value + WIB_OFFSET if value else None


def format_wib(value, pattern="%d-%m-%Y %H:%M"):
    return to_wib(value).strftime(pattern) if value else "-"


def today_wib():
    return to_wib(datetime.utcnow()).date()


def utc_range(first_day, last_day):
    """Rentang UTC [awal, akhir) untuk tanggal WIB first_day..last_day."""
    start = datetime.combine(first_day, time.min) - WIB_OFFSET
    end = datetime.combine(last_day, time.min) + timedelta(days=1) - WIB_OFFSET
    return start, end
