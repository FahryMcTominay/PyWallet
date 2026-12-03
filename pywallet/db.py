"""Database SQLite lokal.

Hanya menyimpan data milik aplikasi: pengaturan, wallet (nama, alamat, rahasia
terenkripsi), token kustom, dan catatan transaksi yang dikirim dari aplikasi ini (`tx_log`).
Saldo dan riwayat lengkap tetap berada di blockchain.

File ini dipakai oleh vault.py, yang menjadi satu-satunya pintu membaca/menulis tabel-tabelnya.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

SCHEMA_VERSION = 5


class Database:
    """Pembungkus koneksi SQLite: membuka file, menyiapkan tabel, dan menyimpan pengaturan sederhana (key -> value)."""
    def __init__(self, path: str | Path):
        self.path = str(path)
        # Ditandai dulu apakah file baru: hanya file baru yang diberi izin akses 600 (khusus pemilik) di Linux/macOS.
        is_new = self.path == ":memory:" or not os.path.exists(self.path)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        # Saat baris dihapus, isinya ditimpa (bukan hanya ditandai kosong).
        self.conn.execute("PRAGMA secure_delete = ON")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()
        if is_new and self.path != ":memory:" and sys.platform != "win32":
            os.chmod(self.path, 0o600)

    def _migrate(self) -> None:
        """Buat/ubah struktur tabel secara bertahap sampai versi terbaru.

        Nomor versi disimpan di dalam file database (PRAGMA user_version), jadi database lama otomatis
        dinaikkan tanpa menghapus datanya.
        """
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        # Tiap blok `if version < N` hanya dijalankan sekali. v1: tabel pengaturan dan wallet (rahasia disimpan terenkripsi di secret_enc).
        if version < 1:
            self.conn.executescript(
                """
                CREATE TABLE settings (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE wallets (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    name            TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    address         TEXT NOT NULL UNIQUE,
                    secret_type     TEXT NOT NULL CHECK (secret_type IN ('mnemonic', 'private_key')),
                    secret_enc      BLOB NOT NULL,
                    derivation_path TEXT,
                    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                );
                """
            )
            self.conn.execute("PRAGMA user_version = 1")
            self.conn.commit()
        if version < 2:
            # v2: foto profil kustom (nama file di folder avatars, bukan path penuh)
            self.conn.execute("ALTER TABLE wallets ADD COLUMN avatar TEXT")
            self.conn.execute("PRAGMA user_version = 2")
            self.conn.commit()

        if version < 3:
            # v3: token yang ditambahkan pengguna lewat contract address
            self.conn.executescript(
                """
                CREATE TABLE custom_tokens (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    network    TEXT NOT NULL,
                    address    TEXT NOT NULL,
                    symbol     TEXT NOT NULL,
                    name       TEXT NOT NULL,
                    decimals   INTEGER NOT NULL CHECK (decimals BETWEEN 0 AND 36),
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    UNIQUE (network, address)
                );
                """
            )
            self.conn.execute("PRAGMA user_version = 3")
            self.conn.commit()

        if version < 4:
            # v4: catatan transaksi keluar dari aplikasi (agar langsung tampil sebagai "menunggu")
            self.conn.executescript(
                """
                CREATE TABLE tx_log (
                    id             INTEGER PRIMARY KEY AUTOINCREMENT,
                    network        TEXT NOT NULL,
                    tx_hash        TEXT NOT NULL,
                    wallet_address TEXT NOT NULL,
                    to_address     TEXT NOT NULL,
                    symbol         TEXT NOT NULL,
                    decimals       INTEGER NOT NULL,
                    token_address  TEXT,
                    amount_raw     TEXT NOT NULL,
                    status         TEXT NOT NULL DEFAULT 'pending'
                                   CHECK (status IN ('pending', 'success', 'failed')),
                    block          INTEGER,
                    created_at     INTEGER NOT NULL,
                    UNIQUE (network, tx_hash)
                );
                CREATE INDEX idx_tx_log_wallet ON tx_log (wallet_address);
                """
            )
            self.conn.execute("PRAGMA user_version = 4")
            self.conn.commit()

        if version < 5:
            # v5: ID koin CoinGecko untuk token kustom (harga gabungan) + token bawaan yang disembunyikan pengguna
            self.conn.executescript(
                """
                ALTER TABLE custom_tokens ADD COLUMN coingecko_id TEXT;
                CREATE TABLE hidden_tokens (
                    network TEXT NOT NULL,
                    address TEXT NOT NULL,
                    UNIQUE (network, address)
                );
                """
            )
            self.conn.execute("PRAGMA user_version = 5")
            self.conn.commit()

    # --- pengaturan -------------------------------------------------------
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        """Baca satu pengaturan; kembalikan `default` bila belum pernah disimpan."""
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        """Simpan satu pengaturan."""
        # UPSERT: tambah baris baru, atau perbarui nilainya bila key sudah ada.
        with self.conn:
            self.conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def close(self) -> None:
        """Tutup koneksi database."""
        self.conn.close()
