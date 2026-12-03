"""Pemformatan angka: USD, Rupiah, jumlah token, harga, dan persen.

Hanya mengubah angka menjadi teks rapi untuk layar (tidak menghitung apa pun). Dipakai portfolio.py dan UI.
"""
from __future__ import annotations

import math
from decimal import Decimal

UNIT_USD = "usd"
UNIT_IDR = "idr"
UNIT_ETH = "eth"
UNITS = (UNIT_USD, UNIT_IDR, UNIT_ETH)


def format_usd(value: float) -> str:
    """Tulis dolar, mis. $1,234.50; nilai sangat kecil jadi '<$0.01' agar tidak tampil $0.00 yang menyesatkan."""
    if 0 < value < 0.01:
        return "<$0.01"
    return f"${value:,.2f}"


def format_idr(value: float) -> str:
    """Tulis Rupiah gaya Indonesia (titik sebagai pemisah ribuan), mis. Rp1.250.000."""
    if 0 < value < 1:
        return "<Rp1"
    # Python memakai koma sebagai pemisah ribuan; diganti titik sesuai kebiasaan Indonesia.
    return "Rp" + f"{round(value):,}".replace(",", ".")


def _trim(text: str) -> str:
    """Buang nol di belakang desimal ('1.2300' -> '1.23')."""
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_amount(amount: Decimal) -> str:
    """Jumlah token: ringkas dan tidak menyesatkan untuk nilai kecil maupun besar."""
    if amount == 0:
        return "0"
    a = abs(amount)
    if a >= 1000:
        return _trim(f"{amount.quantize(Decimal('0.01')):,.2f}")
    if a >= 1:
        return _trim(f"{amount.quantize(Decimal('0.0001')):,.4f}")
    q = amount.quantize(Decimal("0.000001"))
    if q == 0:
        return "<0.000001"
    return _trim(f"{q:.6f}")


def format_eth(amount: Decimal | float) -> str:
    """Tulis jumlah ETH dengan maksimal 6 desimal, mis. '0.0125 ETH'."""
    d = Decimal(str(amount)) if not isinstance(amount, Decimal) else amount
    if d == 0:
        return "0 ETH"
    if abs(d) >= 1000:
        return f"{_trim(f'{d.quantize(Decimal('0.01')):,.2f}')} ETH"
    q = d.quantize(Decimal("0.000001"))
    if q == 0:
        return "<0.000001 ETH"
    return f"{_trim(f'{q:.6f}')} ETH"


def format_price(price: float) -> str:
    """Harga satuan; untuk koin murah (SHIB, PEPE) tampilkan cukup digit signifikan."""
    if price >= 1:
        return f"${price:,.2f}"
    if price >= 0.01:
        return f"${price:.4f}"
    if price <= 0:
        return "$0"
    # log10 menghitung 'berapa nol di depan': 0.00001234 -> 5 nol, lalu +3 digit signifikan (maks 10 desimal).
    decimals = min(10, -math.floor(math.log10(price)) + 3)
    return f"${price:.{decimals}f}"


def format_percent(pct: float) -> str:
    """Tulis persen dengan tanda +/- , mis. '+2.35%'."""
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.2f}%"
