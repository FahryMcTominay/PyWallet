"""Vault: logika inti PyWallet (tanpa UI).

CRUD wallet + master password + jeda 5 menit.

Dua tingkat akses:
  * Data publik (nama, alamat) disimpan tanpa enkripsi -> lobi bisa dibuka tanpa
    password selama masih dalam jeda.
  * Rahasia (seed phrase / private key) selalu terenkripsi. Membuat, mengimpor,
    melihat rahasia, dan menghapus wallet SELALU meminta master password.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable

from . import crypto, wallet_core
from .config import (
    DEFAULT_DERIVATION_PATH,
    GRACE_SECONDS,
    MAX_WALLET_NAME_LENGTH,
    MIN_PASSWORD_LENGTH,
)
from .crypto import DecryptionError
from .db import Database
from .networks import NETWORKS
from .tokens import InvalidContractAddress, Token, find_builtin, make_custom_token, normalize_contract_address

SECRET_MNEMONIC = "mnemonic"
SECRET_PRIVATE_KEY = "private_key"

_VERIFIER_PLAINTEXT = b"pywallet-verifier-ok"
_VERIFIER_AAD = b"pywallet:verifier"


class VaultError(Exception):
    """Galat yang pesannya aman ditampilkan ke pengguna."""


class InvalidPassword(VaultError):
    """Master password yang dimasukkan salah."""
    pass


class DuplicateWallet(VaultError):
    """Wallet (alamat/nama) atau token yang sama sudah ada, jadi tidak boleh ditambahkan lagi."""
    pass


class WalletNotFound(VaultError):
    """Wallet dengan id tersebut tidak ada di database."""
    pass


@dataclass(frozen=True)
class WalletRecord:
    """Data publik satu wallet (nama, alamat, dll.). Sengaja TIDAK berisi seed/private key."""
    id: int
    name: str
    address: str
    secret_type: str
    derivation_path: str | None
    created_at: str
    avatar: str | None = None   # nama file foto profil kustom (None = avatar bawaan)

    @property
    def short_address(self) -> str:
        """Alamat versi singkat untuk tampilan, mis. 0x1234…abcd."""
        return f"{self.address[:6]}…{self.address[-4:]}"


@dataclass(frozen=True)
class SentTx:
    """Catatan transaksi keluar yang dikirim dari aplikasi ini."""
    network: str
    tx_hash: str
    wallet_address: str
    to_address: str
    symbol: str
    decimals: int
    token_address: str | None
    amount_raw: int
    status: str            # pending | success | failed
    block: int | None
    created_at: int


@dataclass(frozen=True)
class RevealedSecret:
    """Rahasia wallet yang sudah didekripsi (seed phrase atau private key). Jangan disimpan lama-lama."""
    kind: str   # SECRET_MNEMONIC | SECRET_PRIVATE_KEY
    value: str


def _aad(address: str) -> bytes:
    """Label tambahan yang 'dikunci' bersama data terenkripsi: rahasia wallet A tidak bisa ditukar ke baris wallet B."""
    return f"pywallet:v1:{address}".encode()


def validate_name(name: str) -> str:
    """Rapikan dan periksa nama wallet (tidak kosong, maksimal panjang, tanpa karakter kontrol tak terlihat)."""
    cleaned = " ".join(name.split())
    if not cleaned:
        raise VaultError("Nama wallet tidak boleh kosong.")
    if len(cleaned) > MAX_WALLET_NAME_LENGTH:
        raise VaultError(f"Nama wallet maksimal {MAX_WALLET_NAME_LENGTH} karakter.")
    if any(unicodedata.category(ch).startswith("C") for ch in cleaned):
        raise VaultError("Nama wallet mengandung karakter yang tidak diizinkan.")
    return cleaned


def validate_api_key(key: str, source: str = "dev.blockscout.com") -> str:
    """API key (Blockscout PRO, CoinGecko): huruf/angka/_/- saja, agar tidak bisa menyelipkan karakter ke URL."""
    cleaned = (key or "").strip()
    if not cleaned:
        raise VaultError("API key tidak boleh kosong.")
    if len(cleaned) > 128 or any(not (c.isascii() and (c.isalnum() or c in "_-")) for c in cleaned):
        raise VaultError(f"API key tidak valid. Salin ulang dari {source} (huruf, angka, _ dan - saja).")
    return cleaned


def validate_new_password(password: str) -> None:
    """Pastikan master password baru cukup panjang."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise VaultError(f"Password minimal {MIN_PASSWORD_LENGTH} karakter.")


class Vault:
    """Pintu tunggal ke semua data wallet: master password, wallet, token kustom, dan catatan transaksi.

    Parameter `clock` hanya agar waktu bisa dipalsukan saat pengujian jeda 5 menit.
    """
    def __init__(self, db: Database, clock: Callable[[], float] = time.time):
        self.db = db
        self._clock = clock

    # ------------------------------------------------------------------
    # Master password
    # ------------------------------------------------------------------
    # === FITUR: Master password (pembuatan & pengecekan) ===
    # Password TIDAK disimpan. Yang disimpan hanya salt + sebuah kalimat uji ('verifier') yang dienkripsi
    # dengan kunci turunan password. Untuk mengecek password: turunkan kunci lagi, coba buka verifier;
    # berhasil = password benar. Kunci yang sama dipakai membuka/mengunci rahasia setiap wallet.
    def is_initialized(self) -> bool:
        """True bila master password sudah pernah dibuat."""
        return self.db.get_setting("verifier") is not None

    def setup_master_password(self, password: str, kdf: dict | None = None) -> None:
        """Buat master password untuk pertama kali (hanya sekali) dan simpan salt + verifier-nya."""
        if self.is_initialized():
            raise VaultError("Master password sudah dibuat.")
        validate_new_password(password)
        params = kdf or crypto.DEFAULT_KDF
        salt = crypto.new_salt()
        key = crypto.derive_key(password, salt, params)
        verifier = crypto.encrypt(key, _VERIFIER_PLAINTEXT, _VERIFIER_AAD)
        self.db.set_setting("kdf_params", json.dumps(params))
        self.db.set_setting("kdf_salt", salt.hex())
        self.db.set_setting("verifier", verifier.hex())

    def _key_for(self, password: str) -> bytes:
        """Turunkan kunci dari password dan pastikan benar. Kunci tidak disimpan."""
        if not self.is_initialized():
            raise VaultError("Master password belum dibuat.")
        params = json.loads(self.db.get_setting("kdf_params"))
        salt = bytes.fromhex(self.db.get_setting("kdf_salt"))
        key = crypto.derive_key(password, salt, params)
        try:
            crypto.decrypt(key, bytes.fromhex(self.db.get_setting("verifier")), _VERIFIER_AAD)
        except DecryptionError as exc:
            raise InvalidPassword("Password salah.") from exc
        return key

    def verify_password(self, password: str) -> bool:
        """Cek password benar/salah tanpa melempar galat (dipakai layar kunci dan konfirmasi aksi)."""
        try:
            self._key_for(password)
            return True
        except InvalidPassword:
            return False

    # ------------------------------------------------------------------
    # Jeda 5 menit
    # ------------------------------------------------------------------
    # === FITUR: Jeda 5 menit tanpa master password ===
    # Aplikasi mencatat waktu 'terakhir aktif' (touch) secara berkala. Saat dibuka lagi, jika selisihnya
    # kurang dari GRACE_SECONDS (5 menit) lobi langsung terbuka; jika lebih, password diminta.
    # Jeda ini HANYA untuk membuka lobi: kirim, swap, lihat seed, dan hapus wallet tetap selalu minta password.
    def touch(self) -> None:
        """Catat bahwa aplikasi sedang aktif (dipanggil berkala dan saat ditutup)."""
        self.db.set_setting("last_active", str(int(self._clock())))

    def lock_now(self) -> None:
        """Hapus jeda: pembukaan berikutnya wajib memakai password."""
        self.db.set_setting("last_active", "0")

    def within_grace(self) -> bool:
        """True bila aplikasi terakhir aktif kurang dari 5 menit lalu (boleh buka lobi tanpa password)."""
        raw = self.db.get_setting("last_active")
        if not raw:
            return False
        elapsed = self._clock() - int(raw)
        # elapsed >= 0 menolak jam yang dimundurkan (waktu 'terakhir aktif' di masa depan dianggap tidak sah).
        return 0 <= elapsed < GRACE_SECONDS

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    @staticmethod
    def _record(row) -> WalletRecord:
        return WalletRecord(
            id=row["id"],
            name=row["name"],
            address=row["address"],
            secret_type=row["secret_type"],
            derivation_path=row["derivation_path"],
            created_at=row["created_at"],
            avatar=row["avatar"],
        )

    _COLUMNS = "id, name, address, secret_type, derivation_path, created_at, avatar"

    def list_wallets(self) -> list[WalletRecord]:
        """Semua wallet, berurutan sesuai waktu dibuat."""
        rows = self.db.conn.execute(f"SELECT {self._COLUMNS} FROM wallets ORDER BY id").fetchall()
        return [self._record(r) for r in rows]

    def get_wallet(self, wallet_id: int) -> WalletRecord:
        """Ambil satu wallet; lempar WalletNotFound bila tidak ada."""
        row = self.db.conn.execute(
            f"SELECT {self._COLUMNS} FROM wallets WHERE id = ?", (wallet_id,)
        ).fetchone()
        if row is None:
            raise WalletNotFound("Wallet tidak ditemukan.")
        return self._record(row)

    def suggest_name(self) -> str:
        """Usulkan nama bawaan 'Wallet N' yang belum dipakai."""
        existing = {w.name.lower() for w in self.list_wallets()}
        n = len(existing) + 1
        while f"wallet {n}" in existing:
            n += 1
        return f"Wallet {n}"

    def get_active_wallet(self) -> WalletRecord | None:
        """Wallet yang sedang dipilih; bila belum ada pilihan tersimpan, pakai wallet pertama."""
        wallets = self.list_wallets()
        if not wallets:
            return None
        raw = self.db.get_setting("active_wallet_id")
        if raw:
            for w in wallets:
                if w.id == int(raw):
                    return w
        return wallets[0]

    def set_active_wallet(self, wallet_id: int) -> None:
        """Pindah ke wallet lain (Switch wallet) dan ingat pilihannya."""
        self.get_wallet(wallet_id)  # pastikan ada
        self.db.set_setting("active_wallet_id", str(wallet_id))

    # ------------------------------------------------------------------
    # Create / Import
    # ------------------------------------------------------------------
    # === FITUR: Menyimpan dompet (dipakai buat baru & impor) ===
    # Langkah: (1) cek password -> dapat kunci; (2) tolak jika alamat atau nama sudah ada; (3) enkripsi
    # rahasia (seed/private key) dengan kunci itu; (4) simpan blob terenkripsi ke tabel wallets; (5) jadikan aktif.
    # Yang tersimpan di database hanya blob acak, bukan seed/private key asli.
    def _add_wallet(
        self,
        name: str,
        address: str,
        secret_type: str,
        secret: str,
        path: str | None,
        password: str,
    ) -> WalletRecord:
        """Langkah bersama untuk create_wallet / import_*: validasi, enkripsi, lalu simpan."""
        name = validate_name(name)
        key = self._key_for(password)  # InvalidPassword jika salah

        if self.db.conn.execute("SELECT 1 FROM wallets WHERE address = ?", (address,)).fetchone():
            existing = self.db.conn.execute(
                "SELECT name FROM wallets WHERE address = ?", (address,)
            ).fetchone()["name"]
            raise DuplicateWallet(f"Wallet ini sudah ada di aplikasi dengan nama “{existing}”.")
        if self.db.conn.execute("SELECT 1 FROM wallets WHERE name = ?", (name,)).fetchone():
            raise DuplicateWallet(f"Nama “{name}” sudah dipakai wallet lain.")

        # aad = alamat wallet: blob ini hanya sah dibuka untuk baris wallet pemiliknya.
        blob = crypto.encrypt(key, secret.encode(), _aad(address))
        with self.db.conn:
            cur = self.db.conn.execute(
                "INSERT INTO wallets (name, address, secret_type, secret_enc, derivation_path) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, address, secret_type, blob, path),
            )
        self.set_active_wallet(cur.lastrowid)
        return self.get_wallet(cur.lastrowid)

    def create_wallet(self, name: str, mnemonic: str, password: str) -> WalletRecord:
        """Simpan wallet baru dari mnemonic yang sudah dibuat (dan diverifikasi) oleh UI."""
        account = wallet_core.account_from_mnemonic(mnemonic)
        return self._add_wallet(
            name,
            account.address,
            SECRET_MNEMONIC,
            wallet_core.normalize_mnemonic(mnemonic),
            DEFAULT_DERIVATION_PATH,
            password,
        )

    def import_mnemonic(self, name: str, phrase: str, password: str) -> WalletRecord:
        """Impor wallet dari seed phrase 12/24 kata (alamat sama dengan di aplikasi lain)."""
        account = wallet_core.account_from_mnemonic(phrase)
        return self._add_wallet(
            name,
            account.address,
            SECRET_MNEMONIC,
            wallet_core.normalize_mnemonic(phrase),
            DEFAULT_DERIVATION_PATH,
            password,
        )

    def import_private_key(self, name: str, private_key: str, password: str) -> WalletRecord:
        """Impor wallet dari private key (tidak punya seed phrase, jadi derivation_path kosong)."""
        account = wallet_core.account_from_private_key(private_key)
        return self._add_wallet(
            name,
            account.address,
            SECRET_PRIVATE_KEY,
            wallet_core.normalize_private_key(private_key),
            None,
            password,
        )

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------
    # === FITUR: Ganti nama dompet ===
    # Hanya mengubah label di database (tidak menyentuh rahasia, jadi tidak butuh password).
    # Nama dicek dulu agar tidak kembar dengan wallet lain; `id != ?` supaya nama sendiri tetap boleh dipakai.
    def rename_wallet(self, wallet_id: int, new_name: str) -> WalletRecord:
        """Ganti nama wallet; lempar DuplicateWallet bila nama sudah dipakai wallet lain."""
        new_name = validate_name(new_name)
        self.get_wallet(wallet_id)
        clash = self.db.conn.execute(
            "SELECT 1 FROM wallets WHERE name = ? AND id != ?", (new_name, wallet_id)
        ).fetchone()
        if clash:
            raise DuplicateWallet(f"Nama “{new_name}” sudah dipakai wallet lain.")
        with self.db.conn:
            self.db.conn.execute("UPDATE wallets SET name = ? WHERE id = ?", (new_name, wallet_id))
        return self.get_wallet(wallet_id)

    def set_avatar(self, wallet_id: int, filename: str | None) -> WalletRecord:
        """Simpan nama file foto profil (None = kembali ke avatar bawaan)."""
        self.get_wallet(wallet_id)
        with self.db.conn:
            self.db.conn.execute("UPDATE wallets SET avatar = ? WHERE id = ?", (filename, wallet_id))
        return self.get_wallet(wallet_id)

    # ------------------------------------------------------------------
    # Token kustom (ditambahkan lewat contract address; berlaku untuk semua wallet)
    # ------------------------------------------------------------------
    # === FITUR: Token kustom ===
    # Pengguna memasukkan contract address + simbol + desimal; setelah divalidasi (alamat benar, bukan
    # duplikat token bawaan) disimpan ke tabel custom_tokens. Setelahnya token ikut dibaca saldonya.
    def list_custom_tokens(self) -> list[Token]:
        """Semua token tambahan pengguna sebagai objek Token (hanya untuk jaringan yang dikenal)."""
        rows = self.db.conn.execute(
            "SELECT network, address, symbol, name, decimals, coingecko_id FROM custom_tokens ORDER BY id"
        ).fetchall()
        return [
            make_custom_token(r["network"], r["address"], r["symbol"], r["name"], r["decimals"], r["coingecko_id"])
            for r in rows
            if r["network"] in NETWORKS
        ]

    def add_custom_token(self, network: str, address: str, symbol: str, name: str, decimals: int) -> Token:
        """Validasi dan simpan token kustom baru; lempar VaultError/DuplicateWallet bila tidak layak."""
        if network not in NETWORKS:
            raise VaultError("Jaringan tidak dikenal.")
        try:
            address = normalize_contract_address(address)
        except InvalidContractAddress as exc:
            raise VaultError(str(exc)) from exc
        symbol, name = symbol.strip(), name.strip()
        if not symbol or len(symbol) > 20 or not 0 <= int(decimals) <= 36:
            raise VaultError("Data token tidak valid.")
        builtin = find_builtin(network, address)
        if builtin is not None:
            raise DuplicateWallet(f"{builtin.symbol} sudah ada di daftar bawaan jaringan {NETWORKS[network].name}.")
        if self.db.conn.execute(
            "SELECT 1 FROM custom_tokens WHERE network = ? AND address = ?", (network, address)
        ).fetchone():
            raise DuplicateWallet("Token ini sudah ada di daftarmu.")
        with self.db.conn:
            self.db.conn.execute(
                "INSERT INTO custom_tokens (network, address, symbol, name, decimals) VALUES (?, ?, ?, ?, ?)",
                (network, address, symbol, name or symbol, int(decimals)),
            )
        return make_custom_token(network, address, symbol, name or symbol, int(decimals))

    def remove_custom_token(self, network: str, address: str) -> None:
        """Hapus token kustom dari daftar (tidak memengaruhi saldo asli di blockchain)."""
        with self.db.conn:
            self.db.conn.execute(
                "DELETE FROM custom_tokens WHERE network = ? AND address = ?", (network, address)
            )

    def set_custom_coingecko_id(self, network: str, address: str, coin_id: str) -> None:
        """Simpan ID koin CoinGecko token kustom (sudah diverifikasi lewat contract address saat dicari)."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", coin_id or ""):
            raise VaultError("ID koin tidak valid.")
        with self.db.conn:
            self.db.conn.execute(
                "UPDATE custom_tokens SET coingecko_id = ? WHERE network = ? AND LOWER(address) = ?",
                (coin_id, network, address.lower()),
            )

    # --- harga terakhir token kustom (cadangan bila CoinGecko sedang membatasi permintaan) ----------
    def get_price_cache(self) -> dict[str, tuple[float, float | None, float]]:
        try:
            raw = json.loads(self.db.get_setting("price_cache", "{}") or "{}")
            return {k: (float(v[0]), None if v[1] is None else float(v[1]), float(v[2])) for k, v in raw.items()}
        except (ValueError, TypeError, IndexError, AttributeError):
            return {}

    def update_price_cache(self, updates: dict[str, tuple[float, float | None, float]]) -> None:
        """Gabungkan harga baru ke cache; ID koin yang sudah bukan milik token kustom mana pun dibuang."""
        if not updates:
            return
        current = self.get_price_cache()
        current.update(updates)
        keep = {t.coingecko_id for t in self.list_custom_tokens() if t.coingecko_id}
        keep.update(updates)
        current = {k: v for k, v in current.items() if k in keep}
        self.db.set_setting("price_cache", json.dumps({k: list(v) for k, v in current.items()}))

    # --- token bawaan yang disembunyikan (bukan dihapus dari kode: bisa ditampilkan lagi) ---------
    def list_hidden_tokens(self) -> frozenset[tuple[str, str]]:
        rows = self.db.conn.execute("SELECT network, address FROM hidden_tokens").fetchall()
        return frozenset((r["network"], r["address"].lower()) for r in rows)

    def hide_builtin_token(self, network: str, address: str) -> None:
        builtin = find_builtin(network, address)
        if builtin is None:
            raise VaultError("Hanya token bawaan yang bisa disembunyikan. Token kustom dihapus saja.")
        with self.db.conn:
            self.db.conn.execute(
                "INSERT OR IGNORE INTO hidden_tokens (network, address) VALUES (?, ?)", (network, address.lower())
            )

    def unhide_builtin_token(self, network: str, address: str) -> Token:
        builtin = find_builtin(network, address)
        if builtin is None:
            raise VaultError("Bukan token bawaan.")
        with self.db.conn:
            self.db.conn.execute(
                "DELETE FROM hidden_tokens WHERE network = ? AND address = ?", (network, address.lower())
            )
        return builtin

    # ------------------------------------------------------------------
    # Catatan transaksi keluar (riwayat lokal; riwayat lengkap diambil dari explorer)
    # ------------------------------------------------------------------
    def record_sent_tx(self, tx: SentTx) -> None:
        """Catat transaksi yang baru dikirim agar langsung tampil 'menunggu' di riwayat (OR IGNORE: hash sama tidak dobel)."""
        with self.db.conn:
            self.db.conn.execute(
                "INSERT OR IGNORE INTO tx_log (network, tx_hash, wallet_address, to_address, symbol, decimals, "
                "token_address, amount_raw, status, block, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (tx.network, tx.tx_hash.lower(), tx.wallet_address, tx.to_address, tx.symbol, tx.decimals,
                 tx.token_address, str(tx.amount_raw), tx.status, tx.block, tx.created_at),
            )

    def list_sent_txs(self, wallet_address: str, networks: tuple[str, ...] | None = None) -> list[SentTx]:
        rows = self.db.conn.execute(
            "SELECT * FROM tx_log WHERE wallet_address = ? ORDER BY created_at DESC, id DESC", (wallet_address,)
        ).fetchall()
        return [
            SentTx(r["network"], r["tx_hash"], r["wallet_address"], r["to_address"], r["symbol"], r["decimals"],
                   r["token_address"], int(r["amount_raw"]), r["status"], r["block"], r["created_at"])
            for r in rows
            if networks is None or r["network"] in networks
        ]

    def set_tx_status(self, network: str, tx_hash: str, status: str, block: int | None = None) -> None:
        """Perbarui status catatan (pending -> success/failed). COALESCE: nomor blok lama dipertahankan bila block kosong."""
        if status not in ("pending", "success", "failed"):
            raise VaultError("Status transaksi tidak valid.")
        with self.db.conn:
            self.db.conn.execute(
                "UPDATE tx_log SET status = ?, block = COALESCE(?, block) WHERE network = ? AND tx_hash = ?",
                (status, block, network, tx_hash.lower()),
            )

    # ------------------------------------------------------------------
    # Preferensi tampilan (bukan data sensitif)
    # ------------------------------------------------------------------
    def get_pref(self, key: str, default: str | None = None) -> str | None:
        """Baca preferensi tampilan (mis. mata uang). Diberi awalan 'pref:' agar tidak bentrok dengan pengaturan inti."""
        return self.db.get_setting(f"pref:{key}", default)

    def set_pref(self, key: str, value: str) -> None:
        self.db.set_setting(f"pref:{key}", value)

    def get_history_api_key(self) -> str:
        return self.get_pref("history_api_key", "") or ""

    def set_history_api_key(self, key: str | None) -> None:
        """Simpan (atau hapus bila None/kosong) API key untuk riwayat. Bukan rahasia wallet, tapi jangan dibagikan."""
        self.set_pref("history_api_key", validate_api_key(key) if key and key.strip() else "")

    def get_coingecko_api_key(self) -> str:
        return self.get_pref("coingecko_api_key", "") or ""

    def set_coingecko_api_key(self, key: str | None) -> None:
        """Simpan (atau hapus) key CoinGecko Demo. Bukan rahasia wallet, tapi jangan dibagikan."""
        self.set_pref("coingecko_api_key", validate_api_key(key, "coingecko.com/en/api") if key and key.strip() else "")

    # ------------------------------------------------------------------
    # Sensitif: lihat rahasia & hapus (selalu butuh password)
    # ------------------------------------------------------------------
    # === FITUR: Lihat seed phrase / private key ===
    # Langkah: (1) wajib master password benar; (2) baca blob terenkripsi dari database; (3) dekripsi dengan
    # kunci turunan password. Layar UI menutup sendiri setelah SECRET_VIEW_TIMEOUT dan clipboard dibersihkan.
    # Alasan: seed phrase adalah kunci utama dana, jadi tidak boleh tampil tanpa konfirmasi password.
    def reveal_secret(self, wallet_id: int, password: str) -> RevealedSecret:
        """Dekripsi dan kembalikan seed phrase / private key wallet. Selalu minta password."""
        record = self.get_wallet(wallet_id)
        key = self._key_for(password)
        row = self.db.conn.execute(
            "SELECT secret_enc FROM wallets WHERE id = ?", (wallet_id,)
        ).fetchone()
        try:
            plain = crypto.decrypt(key, bytes(row["secret_enc"]), _aad(record.address))
        except DecryptionError as exc:
            raise VaultError("Data wallet rusak dan tidak bisa dibuka.") from exc
        return RevealedSecret(kind=record.secret_type, value=plain.decode())

    # === FITUR: Tanda tangan transaksi (dipakai kirim & swap) ===
    # Dompet tidak 'mengirim' uang; ia membuat tanda tangan digital atas data transaksi dengan private key.
    # Langkah: cek password -> buka rahasia -> bentuk akun -> pastikan alamatnya cocok -> tanda tangani.
    # Hasilnya teks hex siap disiarkan ke jaringan; kunci tidak keluar dari fungsi ini.
    def sign_transfer(self, wallet_id: int, password: str, tx_fields: dict) -> tuple[str, str]:
        """Tanda tangani transaksi dengan kunci wallet. Selalu meminta master password.

        Kunci hanya hidup sebentar di memori di dalam fungsi ini dan tidak pernah dikembalikan.
        Mengembalikan (raw_tx_hex, tx_hash).
        """
        record = self.get_wallet(wallet_id)
        secret = self.reveal_secret(wallet_id, password)       # memeriksa password
        try:
            if secret.kind == SECRET_MNEMONIC:
                account = wallet_core.account_from_mnemonic(secret.value)
            else:
                account = wallet_core.account_from_private_key(secret.value)
            # Pengaman: kunci hasil dekripsi harus menghasilkan alamat yang sama; kalau tidak, data tertukar/rusak.
            if account.address != record.address:
                raise VaultError("Kunci wallet tidak cocok dengan alamatnya. Transaksi dibatalkan.")
            signed = account.sign_transaction(tx_fields)
        finally:
            secret = None   # noqa: F841 - lepaskan referensi rahasia secepat mungkin
        # Nama atribut berbeda antar versi library eth_account (raw_transaction vs rawTransaction).
        raw = getattr(signed, "raw_transaction", None) or signed.rawTransaction
        return "0x" + bytes(raw).hex(), "0x" + bytes(signed.hash).hex()

    # === FITUR: Hapus dompet ===
    # Wajib master password. Yang dihapus hanya salinan di aplikasi ini; dana ada di blockchain dan wallet
    # bisa diimpor lagi dengan seed/private key. Bila yang dihapus sedang aktif, pindah ke wallet yang tersisa.
    def delete_wallet(self, wallet_id: int, password: str) -> None:
        """Hapus wallet dari aplikasi. Dana tetap aman di blockchain dan bisa
        dipulihkan lagi lewat seed phrase / private key."""
        self.get_wallet(wallet_id)
        self._key_for(password)
        with self.db.conn:
            self.db.conn.execute("DELETE FROM wallets WHERE id = ?", (wallet_id,))
        active = self.db.get_setting("active_wallet_id")
        if active and int(active) == wallet_id:
            remaining = self.list_wallets()
            if remaining:
                self.db.set_setting("active_wallet_id", str(remaining[0].id))
            else:
                self.db.set_setting("active_wallet_id", "")
