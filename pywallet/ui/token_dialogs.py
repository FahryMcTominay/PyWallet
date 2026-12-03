"""Dialog token: tambah lewat contract address, dan lihat detail (termasuk contract address) sebuah token.

Dibuka dari halaman utama (pages.py). Data token dibaca lewat rpc.py/portfolio.py dan disimpan oleh vault.py.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QButtonGroup, QCheckBox, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from ..formatting import format_amount
from ..networks import NETWORKS, networks_for_mode
from ..portfolio import AssetRow, PortfolioService
from ..rpc import RpcError, TokenInfo
from ..tokens import TOKENS, InvalidContractAddress, Token, find_builtin, normalize_contract_address
from ..vault import Vault
from . import theme
from .dialogs import USER_ERRORS, ScreenBase, button
from .widgets import TokenIcon, copy_to_clipboard, label, styled


def explorer_token_url(network: str, address: str) -> str:
    """Alamat web halaman token di explorer jaringan itu; kosong bila jaringan tidak punya explorer."""
    base = NETWORKS[network].explorer
    return f"{base}/token/{address}" if base else ""


def open_url(url: str) -> None:
    """Membuka URL di browser bawaan sistem (diabaikan bila kosong)."""
    if url:
        QDesktopServices.openUrl(QUrl(url))


# ==========================================================================
# Tambah token
# ==========================================================================
# === FITUR: Tambah token lewat contract address ===
# Alur dua langkah: (1) "Periksa": nama/simbol/desimal dibaca dari blockchain, hasilnya ditampilkan sebagai pratinjau;
# (2) "Tambahkan": setelah pengguna mencentang konfirmasi, token disimpan. Ada peringatan bila simbolnya mirip token
# bawaan (kemungkinan token palsu), dan token bawaan yang pernah disembunyikan bisa dimunculkan lagi.
class AddTokenDialog(ScreenBase):
    """Layar "Tambah Token": pengguna menempel contract address, lalu memeriksa dan menambahkannya."""

    # sinyal untuk membawa hasil dari thread kerja ke tampilan
    _fetched = Signal(int, object)   # (id permintaan, TokenInfo atau Exception)

    def __init__(self, vault: Vault, service: PortfolioService, mode: str, parent: QWidget | None = None):
        super().__init__("Tambah Token", parent)
        self.vault = vault
        self.service = service
        self.added: Token | None = None
        self.run_in_thread = True            # tes mematikannya agar tidak perlu menunggu thread
        self._info: TokenInfo | None = None
        self._restore: Token | None = None     # token bawaan yang tadinya disembunyikan dan sekarang ditampilkan lagi
        self._rid = 0                          # nomor permintaan terakhir; hasil bernomor lain sudah basi
        self._networks = networks_for_mode(mode)
        self._network = self._networks[0].key
        self._fetched.connect(self._on_fetched)

        self.root.addWidget(
            label(
                "Masukkan contract address token. Nama, simbol, dan desimalnya dibaca langsung dari blockchain.",
                "muted",
                wrap=True,
            )
        )

        self.root.addWidget(label("Jaringan", "small"))
        self.net_buttons: dict[str, object] = {}
        # Tombol pilihan jaringan hanya muncul bila mode punya lebih dari satu jaringan (mis. mode Mainnet).
        if len(self._networks) > 1:
            seg = QHBoxLayout()
            seg.setSpacing(8)
            group = QButtonGroup(self)
            group.setExclusive(True)
            for i, net in enumerate(self._networks):
                b = button(net.name, "segment")
                b.setCheckable(True)
                b.setChecked(i == 0)
                group.addButton(b, i)
                seg.addWidget(b)
                self.net_buttons[net.key] = b
            group.idClicked.connect(lambda i: self._set_network(self._networks[i].key))
            self._group = group
            self.root.addLayout(seg)
        else:
            self.root.addWidget(styled(label(self._networks[0].name), theme.TEXT_STRONG, 14, 700))

        self.root.addWidget(label("Contract address", "small"))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.addr_edit = QLineEdit()
        self.addr_edit.setPlaceholderText("0x…")
        self.addr_edit.setMaxLength(66)
        self.check_btn = button("Periksa", "primary")
        row.addWidget(self.addr_edit, 1)
        row.addWidget(self.check_btn)
        self.root.addLayout(row)

        self.err = self.error_label()
        self.root.addWidget(self.err)
        self.preview = label("", "secret", wrap=True)
        self.preview.hide()
        self.root.addWidget(self.preview)
        self.warn = label("", "warnbox", wrap=True)
        self.warn.hide()
        self.root.addWidget(self.warn)
        self.confirm = QCheckBox("Alamat ini sudah saya cocokkan dengan sumber resmi")
        self.confirm.hide()
        self.root.addWidget(self.confirm)
        self.root.addWidget(
            label(
                "Siapa pun bisa membuat token dengan nama dan logo apa saja. Ambil contract address dari situs "
                "resmi proyek atau dari explorer, bukan dari pesan atau iklan.",
                "small",
                wrap=True,
            )
        )

        self.explorer_btn = button("Buka di explorer")
        self.explorer_btn.setEnabled(False)
        cancel = button("Batal")
        self.add_btn = button("Tambahkan", "primary")
        self.add_btn.setEnabled(False)
        self.root.addLayout(self.button_row(self.explorer_btn, cancel, self.add_btn))

        self.check_btn.clicked.connect(self.check)
        self.addr_edit.returnPressed.connect(self.check)
        self.addr_edit.textChanged.connect(self._reset_preview)
        self.confirm.toggled.connect(self._refresh)
        self.explorer_btn.clicked.connect(lambda: open_url(self.explorer_url()))
        cancel.clicked.connect(self.reject)
        self.add_btn.clicked.connect(self._add)

    # --- helper ---------------------------------------------------------------------------------
    def explorer_url(self) -> str:
        """URL explorer untuk alamat yang sedang diketik; kosong bila alamatnya belum valid."""
        try:
            return explorer_token_url(self._network, normalize_contract_address(self.addr_edit.text()))
        except InvalidContractAddress:
            return ""

    def _set_network(self, key: str) -> None:
        """Ganti jaringan target; pratinjau lama dibuang karena token itu milik jaringan sebelumnya."""
        self._network = key
        self._reset_preview()

    def _reset_preview(self, *_args) -> None:
        """Mengembalikan dialog ke keadaan awal setiap alamat/jaringan berubah (tombol Tambahkan kembali mati)."""
        self._rid += 1                      # hasil permintaan lama diabaikan
        self._info = None
        self._restore = None
        self.add_btn.setText("Tambahkan")
        self.preview.hide()
        self.warn.hide()
        self.confirm.hide()
        self.confirm.setChecked(False)
        self.show_error(self.err, "")
        self.explorer_btn.setEnabled(bool(self.explorer_url()))
        self._refresh()

    def _refresh(self, *_args) -> None:
        """Menyalakan/mematikan tombol Tambahkan sesuai kesiapan."""
        # Tombol Tambahkan aktif hanya jika info token sudah ada DAN (pengguna mencentang konfirmasi ATAU ini pemulihan token bawaan).
        self.add_btn.setEnabled(self._info is not None and (self._restore is not None or self.confirm.isChecked()))

    # --- langkah 1: periksa ---------------------------------------------------------------------
    def check(self) -> None:
        """Validasi alamat, cek duplikat, lalu ambil info token dari blockchain di thread kerja."""
        self._reset_preview()
        try:
            address = normalize_contract_address(self.addr_edit.text())
        except InvalidContractAddress as exc:
            self.show_error(self.err, str(exc))
            return
        builtin = find_builtin(self._network, address)
        if builtin is not None:
            if (self._network, address.lower()) in self.vault.list_hidden_tokens():
                # Token bawaan yang pernah disembunyikan: tampilkan lagi (data dari daftar bawaan, bukan dari jaringan).
                self._restore = builtin
                self._on_fetched(self._rid, TokenInfo(address, builtin.name, builtin.symbol, builtin.decimals))
                return
            self.show_error(self.err, f"{builtin.symbol} sudah ada di daftar jaringan ini.")
            return
        if any(t.network == self._network and t.address == address for t in self.vault.list_custom_tokens()):
            self.show_error(self.err, "Token ini sudah ada di daftarmu.")
            return
        self.check_btn.setEnabled(False)
        self.check_btn.setText("Memeriksa…")
        rid, network = self._rid, self._network

        def work() -> None:
            """Thread kerja: pembacaan jaringan bisa lambat, jadi tidak boleh di thread tampilan."""
            try:
                result = self.service.token_info(network, address)
            except Exception as exc:  # noqa: BLE001 - apa pun yang gagal ditampilkan sebagai pesan
                result = exc
            try:
                self._fetched.emit(rid, result)
            except RuntimeError:   # dialog sudah ditutup
                pass

        if self.run_in_thread:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()

    def _on_fetched(self, rid: int, result) -> None:
        """Menampilkan pratinjau token (atau pesan galat) setelah info selesai dibaca."""
        if rid != self._rid:
            return
        self.check_btn.setEnabled(True)
        self.check_btn.setText("Periksa")
        if isinstance(result, Exception):
            msg = str(result) if isinstance(result, RpcError) and str(result) else "Gagal memeriksa token."
            self.show_error(self.err, msg)
            return
        self._info = result
        net = NETWORKS[self._network]
        self.preview.setText(
            f"Nama: {result.name}\nSimbol: {result.symbol}\nDesimal: {result.decimals}\n"
            f"Jaringan: {net.name}\nAlamat: {result.address}"
        )
        self.preview.show()
        # Token palsu sering meniru simbol token terkenal; cari token bawaan bersimbol sama tetapi beralamat beda.
        lookalike = [
            t for t in TOKENS[self._network]
            if t.symbol.lower() == result.symbol.lower() and (t.address or "") != result.address
        ]
        if lookalike and self._restore is None:
            self.warn.setText(
                f"Peringatan: simbol “{result.symbol}” sama dengan {lookalike[0].name} bawaan, tetapi alamatnya "
                f"berbeda. Ini bisa token palsu. Lanjutkan hanya jika kamu yakin."
            )
            self.warn.show()
        if self._restore is not None:
            self.warn.hide()
            self.warn.setText("")
            self.add_btn.setText("Tampilkan lagi")
            self.preview.setText(self.preview.text() + "\n\nToken bawaan aplikasi yang tadinya kamu sembunyikan.")
        else:
            self.confirm.show()
        self._refresh()
        self.adjustSize()

    # --- langkah 2: tambahkan -------------------------------------------------------------------
    def _add(self) -> None:
        """Langkah 2: simpan token (atau tampilkan lagi token bawaan yang disembunyikan) lalu tutup dialog."""
        if not self.add_btn.isEnabled() or self._info is None:
            return
        info = self._info
        if self._restore is not None:
            self.vault.unhide_builtin_token(self._network, info.address)
            self.added = self._restore
            self.accept()
            return
        try:
            self.added = self.vault.add_custom_token(
                self._network, info.address, info.symbol, info.name, info.decimals
            )
        except USER_ERRORS as exc:
            self.show_error(self.err, str(exc))
            return
        self.accept()


# ==========================================================================
# Detail token (termasuk contract address)
# ==========================================================================
# === FITUR: Detail token ===
# Menampilkan logo, saldo, desimal, jaringan, dan contract address token (bisa disalin / dibuka di explorer).
# Koin bawaan jaringan (mis. ETH) tidak punya contract address. Token lain bisa dihapus (kustom) atau disembunyikan (bawaan),
# dengan konfirmasi dulu; saldo di blockchain tidak terpengaruh.
class TokenDetailDialog(ScreenBase):
    """Layar detail satu token; `removed` bernilai True bila pengguna memilih menghapus/menyembunyikannya."""

    def __init__(self, row: AssetRow, parent: QWidget | None = None):
        super().__init__("Detail Token", parent)
        self.token = row.token
        self.removed = False
        t = row.token
        net = NETWORKS[t.network]

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(TokenIcon(t, 48))
        names = QWidget()
        nl = QVBoxLayout(names)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.setSpacing(0)
        nl.addWidget(label(t.name, "heading"))
        nl.addWidget(styled(label(f"{t.symbol} · {net.name}"), theme.MUTED, 13))
        head.addWidget(names, 1)
        self.root.addLayout(head)

        bal = "—" if row.amount is None else f"{format_amount(row.amount)} {t.symbol}"
        for title, value in (("Saldo", bal), ("Desimal", str(t.decimals)), ("Jaringan", f"{net.name} (chain ID {net.chain_id})")):
            r = QHBoxLayout()
            r.addWidget(styled(label(title), theme.MUTED, 13))
            r.addStretch(1)
            r.addWidget(styled(label(value), theme.TEXT_STRONG, 13, 600))
            self.root.addLayout(r)

        self.addr_label = None          # tetap None untuk koin native (tidak ada alamat untuk ditampilkan)
        close = button("Tutup")
        close.clicked.connect(self.accept)

        if t.is_native:       # koin native: tampilkan penjelasan lalu selesai; tidak ada salin/hapus
            self.root.addWidget(
                label(
                    f"{t.symbol} adalah koin bawaan jaringan {net.name}, jadi tidak punya contract address. "
                    f"Saldonya dibaca langsung dari jaringan lewat alamat wallet-mu.",
                    "infobox",
                    wrap=True,
                )
            )
            self.root.addLayout(self.button_row(close))
            return

        self.root.addWidget(label("Contract address", "small"))
        self.addr_label = label(t.address or "", "secret", wrap=True, selectable=True)
        self.root.addWidget(self.addr_label)
        origin = "Ditambahkan oleh kamu." if t.custom else "Token bawaan aplikasi."
        self.root.addWidget(
            label(
                f"{origin} Cocokkan alamat ini dengan sumber resmi proyek atau dengan halaman token di explorer "
                f"sebelum mengandalkannya.",
                "small",
                wrap=True,
            )
        )
        copy_btn = button("Salin alamat")
        copy_btn.clicked.connect(lambda: copy_to_clipboard(t.address or "", anchor=copy_btn))
        self.explorer_btn = button("Buka di explorer")
        self.explorer_btn.clicked.connect(lambda: open_url(explorer_token_url(t.network, t.address or "")))

        self.remove_btn = None
        self.confirm_box = None
        # Semua token non-native bisa dihapus (kustom) atau disembunyikan (bawaan).
        self.remove_btn = button("Hapus dari daftar" if t.custom else "Sembunyikan dari daftar", "danger")
        self.remove_btn.clicked.connect(self._ask_remove)
        self.root.addLayout(self.button_row(copy_btn, self.explorer_btn))
        self.root.addLayout(self.button_row(self.remove_btn))
        # Kotak konfirmasi disiapkan tersembunyi; baru tampil setelah tombol hapus ditekan (lihat _ask_remove).
        self.confirm_box = QWidget()
        cl = QVBoxLayout(self.confirm_box)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(10)
        cl.addWidget(
            label(
                ("Hapus token ini dari daftar? " if t.custom else "Sembunyikan token ini dari daftar? ")
                + "Saldomu di blockchain tidak berubah; kamu bisa menambahkannya lagi kapan saja lewat tombol "
                "＋ Token dengan contract address yang sama.",
                "warnbox",
                wrap=True,
            )
        )
        no = button("Batal")
        self.yes_btn = button("Ya, hapus" if t.custom else "Ya, sembunyikan", "dangerSolid")
        no.clicked.connect(self._cancel_remove)
        self.yes_btn.clicked.connect(self._do_remove)
        cl.addLayout(self.button_row(no, self.yes_btn))
        self.confirm_box.hide()
        self.root.addWidget(self.confirm_box)
        self.root.addLayout(self.button_row(close))

    def _ask_remove(self) -> None:
        """Tombol hapus ditekan: ganti tombol dengan kotak konfirmasi."""
        self.remove_btn.hide()
        self.confirm_box.show()
        self.adjustSize()

    def _cancel_remove(self) -> None:
        """Batal: kembalikan tombol hapus."""
        self.confirm_box.hide()
        self.remove_btn.show()
        self.adjustSize()

    def _do_remove(self) -> None:
        """Konfirmasi diterima: tandai `removed`; penghapusan sebenarnya dilakukan pemanggil setelah dialog ditutup."""
        self.removed = True
        self.accept()
