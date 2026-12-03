"""Enkripsi rahasia wallet: scrypt (KDF) + AES-256-GCM.

Kunci tidak pernah disimpan. Setiap kali dibutuhkan, kunci diturunkan ulang
dari master password lalu dibuang.

File ini dipakai oleh vault.py: seed phrase / private key dienkripsi di sini sebelum masuk database,
dan didekripsi lagi hanya saat pengguna memasukkan master password yang benar.
"""
from __future__ import annotations

import os
import unicodedata

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

# === FITUR: Enkripsi & dekripsi rahasia wallet ===
# Langkah: (1) master password + salt acak -> scrypt -> kunci 32 byte (sengaja lambat agar sulit ditebak
# massal); (2) kunci dipakai AES-GCM untuk mengacak rahasia. Hasilnya blob acak yang aman disimpan; tanpa
# password yang benar blob tidak bisa dibuka, dan jika diubah sedikit saja GCM menolaknya.
# Parameter scrypt bawaan (~32 MiB memori, sekitar 0.1 detik).
DEFAULT_KDF = {"n": 2**15, "r": 8, "p": 1}

# Ukuran dalam byte: kunci AES-256 = 32, salt = 16, nonce GCM = 12.
KEY_LEN = 32
SALT_LEN = 16
NONCE_LEN = 12
# Penanda versi format blob; memudahkan bila format enkripsi diganti kelak.
_VERSION = b"\x01"


class DecryptionError(Exception):
    """Data rusak, dimodifikasi, atau kunci salah."""


def new_salt() -> bytes:
    """Buat salt acak. Salt membuat dua orang dengan password sama tetap menghasilkan kunci berbeda."""
    return os.urandom(SALT_LEN)


def derive_key(password: str, salt: bytes, kdf: dict | None = None) -> bytes:
    """Ubah master password + salt menjadi kunci enkripsi 32 byte (sengaja lambat, sekitar 0,1 detik)."""
    params = kdf or DEFAULT_KDF
    # NFKC menyeragamkan karakter unicode (mis. huruf lebar penuh) agar password yang sama selalu menghasilkan kunci yang sama.
    normalized = unicodedata.normalize("NFKC", password).encode("utf-8")
    return Scrypt(
        salt=salt, length=KEY_LEN, n=params["n"], r=params["r"], p=params["p"]
    ).derive(normalized)


def encrypt(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    """Format: versi(1) | nonce(12) | ciphertext+tag. `aad` mengikat data ke record-nya."""
    # Nonce acak baru untuk SETIAP enkripsi; tidak boleh dipakai ulang dengan kunci yang sama.
    nonce = os.urandom(NONCE_LEN)
    return _VERSION + nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def decrypt(key: bytes, blob: bytes, aad: bytes) -> bytes:
    """Buka blob hasil encrypt(). Lempar DecryptionError bila kunci salah atau data rusak/diubah."""
    # Panjang minimal: 1 byte versi + 12 byte nonce + 16 byte tag keaslian GCM.
    if len(blob) < 1 + NONCE_LEN + 16 or blob[:1] != _VERSION:
        raise DecryptionError("Format data tidak dikenali.")
    nonce = blob[1 : 1 + NONCE_LEN]
    # GCM sekaligus memeriksa keaslian: kunci salah atau data diubah -> InvalidTag (bukan data sampah).
    try:
        return AESGCM(key).decrypt(nonce, blob[1 + NONCE_LEN :], aad)
    except InvalidTag as exc:
        raise DecryptionError("Kunci salah atau data rusak.") from exc
