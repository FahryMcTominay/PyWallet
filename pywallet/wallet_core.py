"""Pembuatan dan pemulihan akun EVM dari seed phrase (BIP39/BIP44) atau private key.

File ini hanya mengurus kunci dan alamat (tanpa database/UI). vault.py memanggilnya saat membuat,
mengimpor, dan menandatangani transaksi.
"""
from __future__ import annotations

import re

from eth_account import Account
from eth_account.signers.local import LocalAccount

from .config import DEFAULT_DERIVATION_PATH

# Library eth_account mematikan fitur seed phrase secara bawaan; baris ini mengaktifkannya.
Account.enable_unaudited_hdwallet_features()

# Private key = tepat 64 karakter heksadesimal (32 byte).
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


class InvalidSecret(ValueError):
    """Seed phrase atau private key tidak valid (pesan aman, tanpa membocorkan isi)."""


# === FITUR: Membuat dompet baru ===
# Langkah: (1) buat seed phrase 12 kata acak (standar BIP39); (2) dari seed itu diturunkan kunci dan alamat
# dompet. Seed phrase adalah 'kunci utama': siapa pun yang punya 12 kata ini bisa memulihkan dompetnya.
def generate_mnemonic(num_words: int = 12) -> str:
    """Hasilkan seed phrase acak (12 kata) untuk dompet baru."""
    _, mnemonic = Account.create_with_mnemonic(num_words=num_words)
    return mnemonic


def normalize_mnemonic(text: str) -> str:
    """Rapikan seed phrase: huruf kecil dan spasi tunggal, supaya salinan yang berantakan tetap valid."""
    return " ".join(text.lower().split())


# === FITUR: Impor dompet dari seed phrase ===
# Seed phrase 12/24 kata diubah kembali menjadi akun yang sama persis (alamat identik) lewat jalur BIP44.
# Pesan galat sengaja umum agar kata-kata rahasia tidak ikut bocor ke layar/log.
def account_from_mnemonic(text: str, path: str = DEFAULT_DERIVATION_PATH) -> LocalAccount:
    """Pulihkan akun dari seed phrase. Lempar InvalidSecret bila jumlah kata salah atau frasa tidak valid."""
    phrase = normalize_mnemonic(text)
    count = len(phrase.split())
    if count not in (12, 24):
        raise InvalidSecret(f"Seed phrase harus 12 atau 24 kata (terdeteksi {count} kata).")
    try:
        return Account.from_mnemonic(phrase, account_path=path)
    except Exception as exc:  # kata tidak ada di daftar BIP39 / checksum salah
        raise InvalidSecret(
            "Seed phrase tidak valid. Periksa ejaan kata dan urutannya."
        ) from exc


# === FITUR: Impor dompet dari private key ===
# Private key (64 karakter hex) dirapikan ke bentuk baku '0x...' huruf kecil, lalu diubah menjadi akun.
# Berbeda dengan seed phrase, satu private key hanya mewakili satu alamat.
def normalize_private_key(text: str) -> str:
    """Validasi dan bakukan private key menjadi '0x' + 64 hex huruf kecil."""
    raw = text.strip()
    if raw[:2].lower() == "0x":
        raw = raw[2:]
    if not _HEX64.match(raw):
        raise InvalidSecret("Private key harus 64 karakter heksadesimal (boleh diawali 0x).")
    return "0x" + raw.lower()


def account_from_private_key(text: str) -> LocalAccount:
    """Pulihkan akun dari private key. Lempar InvalidSecret bila tidak valid."""
    key = normalize_private_key(text)
    try:
        return Account.from_key(key)
    except Exception as exc:
        raise InvalidSecret("Private key tidak valid.") from exc
