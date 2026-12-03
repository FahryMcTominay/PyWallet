"""Opsi Pengembang: tempat menambah API key layanan data pihak ketiga (semuanya opsional).

Setiap key disimpan di database lokal (bukan rahasia wallet; tidak bisa menggerakkan dana) dan hanya dikirim ke
layanan yang bersangkutan. Menambah layanan baru cukup menambah satu `ApiKeySection` di `DevOptionsScreen`.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ..vault import Vault, VaultError
from . import theme
from .dialogs import ScreenBase, button
from .widgets import PasswordField, label


class ApiKeySection(QWidget):
    """Satu kartu: judul, penjelasan, kolom key, status, tombol Hapus/Simpan."""

    def __init__(
        self,
        title: str,
        description: str,
        placeholder: str,
        getter: Callable[[], str],
        setter: Callable[[str | None], None],
        on_changed: Callable[[], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("apiSection")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QWidget#apiSection {{ background: {theme.SURFACE}; border: 1px solid {theme.LINE}; border-radius: 12px; }}"
            "QWidget#apiSection QLabel { background: transparent; }"
        )
        self._get, self._set, self._on_changed = getter, setter, on_changed
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        head = label(title)
        head.setStyleSheet(f"color: {theme.TEXT_STRONG}; font-size: 15px; font-weight: 700; background: transparent;")
        lay.addWidget(head)
        lay.addWidget(label(description, "muted", wrap=True))
        self.field = PasswordField(placeholder)
        self.field.returnPressed.connect(self.save)
        lay.addWidget(self.field)
        self.state = label("", "small")
        lay.addWidget(self.state)
        self.err = ScreenBase.error_label()
        lay.addWidget(self.err)
        self.remove_btn = button("Hapus key", "danger")
        self.save_btn = button("Simpan", "primary")
        self.remove_btn.clicked.connect(self.remove)
        self.save_btn.clicked.connect(self.save)
        lay.addLayout(ScreenBase.button_row(self.remove_btn, self.save_btn))
        self._refresh()

    def _refresh(self, note: str = "") -> None:
        has = bool(self._get())
        self.state.setText(note or ("Key terpasang." if has else "Belum ada key."))
        self.remove_btn.setVisible(has)

    def save(self) -> None:
        try:
            self._set(self.field.text())
        except VaultError as exc:
            ScreenBase.show_error(self.err, str(exc))
            return
        ScreenBase.show_error(self.err, "")
        self.field.clear()
        self._refresh("Key tersimpan ✓")
        self._on_changed()

    def remove(self) -> None:
        self._set(None)
        ScreenBase.show_error(self.err, "")
        self.field.clear()
        self._refresh("Key dihapus.")
        self._on_changed()


class DevOptionsScreen(ScreenBase):
    def __init__(self, vault: Vault, parent: QWidget | None = None):
        super().__init__("Opsi Pengembang", parent)
        self.vault = vault
        self.prices_changed = False        # True bila key CoinGecko berubah (harga perlu dimuat ulang)
        self.root.addWidget(
            label(
                "Semua key di sini opsional. Tanpa key, aplikasi memakai API publik yang batas permintaannya lebih ketat. "
                "Key disimpan di database lokal di komputermu tanpa enkripsi dan hanya dikirim ke layanan yang bersangkutan. "
                "Ini bukan kunci wallet dan tidak bisa menggerakkan dana, tetapi jangan dibagikan.",
                "small",
                wrap=True,
            )
        )
        self.blockscout = ApiKeySection(
            "Blockscout PRO",
            "Untuk riwayat transaksi. Tanpa key, riwayat memakai API publik yang mudah kena galat 429. Key gratis dari "
            "dev.blockscout.com (tanpa kartu kredit) berlaku untuk Ethereum dan Sepolia; Base tidak masuk paket gratis, "
            "jadi riwayat Base tetap lewat API publik.",
            "proapi_…",
            vault.get_history_api_key,
            vault.set_history_api_key,
            lambda: None,
        )
        self.coingecko = ApiKeySection(
            "CoinGecko (Demo)",
            "Untuk harga token kustom yang kamu tambahkan lewat contract address. Tanpa key, batas permintaan API publik "
            "CoinGecko cepat tercapai sehingga harga sebagian token bisa kosong. Key Demo gratis dari "
            "coingecko.com/en/api (butuh akun).",
            "CG-…",
            vault.get_coingecko_api_key,
            vault.set_coingecko_api_key,
            self._coingecko_changed,
        )
        self.root.addWidget(self.blockscout)
        self.root.addWidget(self.coingecko)

    def _coingecko_changed(self) -> None:
        self.prices_changed = True
