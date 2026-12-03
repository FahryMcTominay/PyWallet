"""Layar Swap (tahap 5): pilih pasangan token -> tinjau kutipan harga + password -> izin (bila perlu) -> swap -> status.

Alur tiga halaman dalam satu layar, mirip Kirim:
  0. Form    : token jual + jumlah, token terima, slippage. "Lihat harga" meminta kutipan dari kontrak DEX (thread).
  1. Tinjau  : kutipan, minimum diterima, biaya, dan master password.
  2. Status  : izin token (bila perlu) -> transaksi swap -> dipantau sampai masuk blok.

Penandatanganan memakai SQLite lewat Vault sehingga selalu di thread utama; jaringan (kutipan, estimasi gas,
kirim, tunggu blok) di thread terpisah. Password hanya disimpan di memori selama proses berjalan.

Hubungan: pola dan pembantunya (plain, konstanta tunggu) dipinjam dari send_dialog.py; hitungan swap di swap.py dan tx.py.
MainWindow (main_window.py) mengisi dan membuka isinya lewat SwapTab, yang dipasang HomePage (pages.py) sebagai tab ketiga.
  SwapScreen = layar form swap tiga halaman (form -> tinjau -> status).
  SwapTab    = tab Swap di menu bawah; menampung SwapScreen atau pesan singkat, dan ikut tergeser bersama tab lain.
"""
from __future__ import annotations

import threading
import time
from decimal import Decimal

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import swap, tx
from ..formatting import format_amount
from ..networks import NETWORKS
from ..portfolio import AssetRow, PortfolioService
from ..vault import InvalidPassword, SentTx, Vault, VaultError, WalletRecord
from . import theme
from .dialogs import ScreenBase, button
from .send_dialog import RECEIPT_POLL_ATTEMPTS, RECEIPT_POLL_SECONDS, plain
from .token_dialogs import open_url
from .widgets import PasswordField, copy_to_clipboard, label


# === FITUR: Swap (tukar token) ===
# Alur: (1) Form: pilih token jual + jumlah, token terima, slippage -> "Lihat harga".
# (2) Thread kerja meminta kutipan harga ke kontrak DEX (prepare_swap) -> signal _prepared -> halaman Tinjau.
# (3) Tinjau: kutipan, minimal diterima, biaya, peringatan harga; pengguna memasukkan master password -> _on_swap.
# (4) Bila token belum diizinkan, kirim transaksi "approve" dulu (satu per satu, ditunggu masuk blok), lalu transaksi
#     swap-nya. Tiap penandatanganan di thread utama, siaran jaringan di thread kerja. (5) Status: _poll sampai masuk blok.
class SwapScreen(ScreenBase):
    """Layar Swap tiga halaman (form, tinjau, status). `sent_hash` terisi setelah transaksi swap terkirim."""

    # Signal = jembatan thread kerja -> thread utama (thread jaringan tidak boleh menyentuh widget). Tiap signal
    # membawa nomor permintaan (`_rid`) agar hasil basi dibuang.
    _prepared = Signal(int, object)          # (id, SwapPlan | Exception)
    _step = Signal(int, str, object)         # (id, nama langkah, hasil | Exception)
    _receipt = Signal(int, object)           # (id, Receipt | None)

    def __init__(
        self,
        vault: Vault,
        service: PortfolioService,
        wallet: WalletRecord,
        rows: list[AssetRow],
        parent: QWidget | None = None,
        embedded: bool = False,
    ):
        super().__init__("Swap", parent, embedded=embedded)
        self.vault, self.service, self.wallet = vault, service, wallet
        self.run_in_thread = True                    # tes mematikannya
        self.sent_hash: str | None = None            # terisi setelah transaksi swap terkirim
        nets = swap.swap_networks(tuple(dict.fromkeys(r.token.network for r in rows)))
        self._rows = [r for r in rows if r.token.network in nets]
        # Semua aset bisa dipilih (yang bersaldo di atas) supaya layar tetap bisa dilihat meski dompet masih kosong.
        self._sell_rows = sorted(self._rows, key=lambda r: not r.has_balance)
        self._has_funds = any(r.has_balance for r in self._rows)
        self._prices = {r.token.key: r.price_usd for r in rows}
        self._approvals: list[int] = []         # antrean jumlah approve yang masih harus dikirim
        self._approval_total = 0
        self._need_confirm = False
        self._rid = 0
        self._plan: swap.SwapPlan | None = None
        self._busy = False
        self._closing = False
        self._max = False
        self._pw = ""
        self._tx_network = ""
        self._to_record: SentTx | None = None
        self._prepared.connect(self._on_prepared)
        self._step.connect(self._on_step)
        self._receipt.connect(self._on_receipt)

        self.pages = QStackedWidget()
        self.root.addWidget(self.pages)
        self.pages.addWidget(self._build_form())
        self.pages.addWidget(self._build_review())
        self.pages.addWidget(self._build_status())
        self._show_page(0)

    # ------------------------------------------------------------------
    def _show_page(self, index: int) -> None:
        """Pindah halaman; hanya halaman aktif yang ikut menentukan tinggi layar."""
        for i in range(self.pages.count()):
            page = self.pages.widget(i)
            policy = page.sizePolicy()
            policy.setVerticalPolicy(QSizePolicy.Policy.Preferred if i == index else QSizePolicy.Policy.Ignored)
            page.setSizePolicy(policy)
        self.pages.setCurrentIndex(index)
        self.pages.updateGeometry()

    def in_progress(self) -> bool:
        """True bila pengguna sudah melewati form (tinjau/status) atau transaksi sedang berjalan."""
        return self._busy or self.pages.currentIndex() != 0

    def is_pristine(self) -> bool:
        """Form belum disentuh: aman diganti dengan data saldo terbaru."""
        amount = getattr(self, "amount_edit", None)
        return not self.in_progress() and (amount is None or not amount.text().strip())

    def go_back(self) -> None:
        """Dari halaman Tinjau kembali ke form (bila tidak sedang sibuk); selain itu tutup layar."""
        if self.pages.currentIndex() == 1 and not self._busy:
            self._rid += 1
            self._show_page(0)
            return
        self.reject()

    def done(self, result: int) -> None:
        """Saat layar ditutup: hentikan thread yang masih jalan (via _closing/_rid) dan hapus password dari memori."""
        self._closing = True
        self._rid += 1
        self._pw = ""
        super().done(result)

    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        """Buat satu halaman kosong (wadah + tata letak vertikal) untuk dimasukkan ke QStackedWidget."""
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        return host, lay

    def _emit(self, signal, *args) -> None:
        """Pancarkan signal dengan aman; bila layar sudah ditutup, galat dari objek Qt yang hilang diabaikan."""
        try:
            signal.emit(*args)
        except RuntimeError:   # layar sudah ditutup
            pass

    def _run(self, fn) -> None:
        """Jalankan `fn` di thread terpisah; saat tes (run_in_thread=False) dijalankan langsung."""
        if self.run_in_thread:
            threading.Thread(target=fn, daemon=True).start()
        else:
            fn()

    # ------------------------------------------------------------------
    # Halaman 0: form
    # ------------------------------------------------------------------
    def _build_form(self) -> QWidget:
        """Susun halaman 0 (form): token jual, jumlah, token terima, slippage, dan tombol "Lihat harga"."""
        host, lay = self._page()
        lay.addWidget(label(f"Dari “{self.wallet.name}”  ·  {self.wallet.short_address}", "muted"))

        self.sell_combo = QComboBox()
        self.buy_combo = QComboBox()
        self.amount_edit = QLineEdit()
        self.max_btn = button("Maks")
        self.slip_edit = QLineEdit(str(swap.DEFAULT_SLIPPAGE_BPS / 100).rstrip("0").rstrip("."))
        self.form_err = self.error_label()
        self.next_btn = button("Lihat harga", "primary")
        cancel = button("Batal")

        if not self._sell_rows:
            lay.addWidget(label("Tidak ada token yang bisa ditukar di jaringan ini.", "warnbox", wrap=True))
            cancel.setText("Tutup")
            cancel.clicked.connect(self.reject)
            lay.addLayout(self.button_row(cancel))
            return host
        if not self._has_funds:
            lay.addWidget(
                label(
                    "Kamu belum punya saldo di jaringan yang sedang dipilih, jadi belum bisa menukar. Silakan lihat-lihat "
                    "dulu; isi saldo lewat tombol Terima (di Sepolia, lewat faucet).",
                    "infobox",
                    wrap=True,
                )
            )

        names = ", ".join(sorted({f"{p.name} · {NETWORKS[n].name}" for n in
                                  {r.token.network for r in self._rows} for p in swap.providers_for(n)}))
        lay.addWidget(label(f"Lewat kontrak {names}", "small"))

        lay.addWidget(label("Tukar", "small"))
        for r in self._sell_rows:
            net = NETWORKS[r.token.network]
            self.sell_combo.addItem(f"{r.token.symbol} · {net.name}   —   saldo {format_amount(self._amt(r))}")
        lay.addWidget(self.sell_combo)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.amount_edit.setPlaceholderText("0.0")
        row.addWidget(self.amount_edit, 1)
        row.addWidget(self.max_btn)
        lay.addLayout(row)
        self.balance_lbl = label("", "small", wrap=True)
        lay.addWidget(self.balance_lbl)

        lay.addWidget(label("Menjadi", "small"))
        lay.addWidget(self.buy_combo)

        lay.addWidget(label("Toleransi slippage (%)", "small"))
        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.slip_edit.setMaxLength(6)
        self.slip_edit.setFixedWidth(84)
        srow.addWidget(self.slip_edit)
        for bps in swap.SLIPPAGE_PRESETS_BPS:
            b = button(f"{bps / 100:g}%")
            b.clicked.connect(lambda _=False, v=bps: self.slip_edit.setText(f"{v / 100:g}"))
            srow.addWidget(b)
        srow.addStretch(1)
        lay.addLayout(srow)
        lay.addWidget(
            label(
                "Slippage adalah batas pergeseran harga yang kamu terima. Jika harga memburuk melebihi batas ini, "
                "transaksi dibatalkan oleh kontrak.",
                "small",
                wrap=True,
            )
        )

        lay.addWidget(self.form_err)
        lay.addLayout(self.button_row(cancel, self.next_btn))

        self.sell_combo.currentIndexChanged.connect(self._sell_changed)
        self.amount_edit.textEdited.connect(lambda *_: setattr(self, "_max", False))
        self.amount_edit.returnPressed.connect(self.next_btn.click)
        self.max_btn.clicked.connect(self._fill_max)
        cancel.clicked.connect(self.reject)
        self.next_btn.clicked.connect(self._on_next)
        self._sell_changed()
        return host

    @staticmethod
    def _amt(row: AssetRow) -> Decimal:
        """Jumlah saldo baris aset; 0 bila belum diketahui."""
        return row.amount if row.amount is not None else Decimal(0)

    def _current_sell(self) -> AssetRow:
        """Baris token yang akan dijual (pilihan di kotak "Tukar")."""
        return self._sell_rows[self.sell_combo.currentIndex()]

    def _current_buy(self) -> AssetRow | None:
        """Baris token yang akan diterima, atau None bila belum ada pilihan."""
        i = self.buy_combo.currentIndex()
        opts = self._buy_options
        return opts[i] if 0 <= i < len(opts) else None

    def _sell_changed(self, *_args) -> None:
        """Saat token jual berganti: perbarui saldo dan isi ulang pilihan token tujuan (tanpa token yang sama atau pasangan native<->WETH)."""
        sell = self._current_sell()
        net = NETWORKS[sell.token.network]
        self._max = False
        self.show_error(self.form_err, "")
        extra = " Sisakan sebagian untuk biaya gas." if sell.token.is_native else ""
        self.balance_lbl.setText(f"Saldo: {plain(self._amt(sell))} {sell.token.symbol} di {net.name}.{extra}")
        prov = swap.providers_for(sell.token.network)[0]
        weth = prov.weth.lower()
        keep = self._current_buy()
        opts = []
        for r in self._rows:
            t = r.token
            if t.network != sell.token.network or t.key == sell.token.key:
                continue
            # koin native <-> WETH bukan swap (tidak ada kolamnya): jangan ditawarkan
            if (sell.token.is_native and (t.address or "").lower() == weth) or (
                (sell.token.address or "").lower() == weth and t.is_native
            ):
                continue
            opts.append(r)
        self._buy_options = opts
        self.buy_combo.clear()
        for r in opts:
            self.buy_combo.addItem(f"{r.token.symbol}  —  {r.token.name}" + ("  (ditambah manual)" if r.token.custom else ""))
        if keep is not None:
            for i, r in enumerate(opts):
                if r.token.key == keep.token.key:
                    self.buy_combo.setCurrentIndex(i)

    _buy_options: list[AssetRow] = []

    def _fill_max(self) -> None:
        """Isi jumlah dengan seluruh saldo token jual dan tandai sebagai "maks"."""
        sell = self._current_sell()
        self.amount_edit.setText(plain(self._amt(sell)))
        self._max = True

    def _on_next(self) -> None:
        """Tombol "Lihat harga": periksa jumlah, saldo, dan slippage; bila valid mulai minta kutipan (_start_prepare)."""
        if self._busy:
            return
        sell, buy = self._current_sell(), self._current_buy()
        try:
            if buy is None:
                raise swap.SwapError("Pilih token tujuan.")
            amount = tx.parse_amount(self.amount_edit.text(), sell.token.decimals)
            bps = swap.parse_slippage(self.slip_edit.text())
            balance = int(self._amt(sell).scaleb(sell.token.decimals))
            if amount > balance:
                raise swap.SwapError(f"Saldo {sell.token.symbol} tidak cukup.")
        except (swap.SwapError, tx.TransferError) as exc:
            self.show_error(self.form_err, str(exc))
            return
        self.show_error(self.form_err, "")
        if sell.token.is_native and (self._max or amount == balance):
            self.show_error(self.form_err, "Sisakan sebagian koin native untuk biaya gas (jangan swap seluruh saldo).")
            return
        self._start_prepare(sell.token, buy.token, amount, balance, bps)

    def _start_prepare(self, sell, buy, amount: int, balance: int, bps: int) -> None:
        """Minta kutipan harga dan estimasi gas ke kontrak DEX di thread kerja; hasil kembali lewat signal _prepared."""
        self._busy = True
        self.next_btn.setEnabled(False)
        self.next_btn.setText("Mencari harga…")
        self._rid += 1
        rid = self._rid
        net = NETWORKS[sell.network]
        provider = swap.providers_for(net.key)[0]
        rpc = self.service.rpc_for(net.key)
        sender = self.wallet.address

        def work() -> None:
            # Berjalan di thread kerja: hanya jaringan; jangan menyentuh widget atau database di sini.
            try:
                result = swap.prepare_swap(rpc, net, provider, sell, buy, amount, sender, balance, bps)
            except Exception as exc:  # noqa: BLE001 - apa pun yang gagal ditampilkan sebagai pesan
                result = exc
            self._emit(self._prepared, rid, result)

        self._run(work)

    def _on_prepared(self, rid: int, result) -> None:
        """Penerima hasil di thread utama: tampilkan galat, atau isi dan buka halaman Tinjau."""
        if rid != self._rid:
            return
        self._busy = False
        self.next_btn.setEnabled(True)
        self.next_btn.setText("Lihat harga")
        if isinstance(result, Exception):
            msg = str(result) if isinstance(result, swap.SwapError) and str(result) else "Gagal menghubungi jaringan."
            if self.pages.currentIndex() == 1:
                self.review_err.setText(msg)
                self.review_err.show()
                self.swap_btn.setEnabled(False)
            else:
                self.show_error(self.form_err, msg)
            return
        refreshed = self.pages.currentIndex() == 1
        self._plan = result
        self.pw_field.clear()
        self._render_review()
        self._show_page(1)
        if refreshed:
            self.review_note.setText("Harga sudah diperbarui. Periksa lagi lalu tekan Tukar.")
            self.review_note.show()
        self.pw_field.setFocus()

    # ------------------------------------------------------------------
    # Halaman 1: tinjau
    # ------------------------------------------------------------------
    def _build_review(self) -> QWidget:
        """Susun halaman 1 (tinjau): kartu ringkasan, peringatan, kolom password, tombol "Tukar sekarang"."""
        host, lay = self._page()
        lay.addWidget(label("Tinjau swap", "heading"))
        self.summary_card = QWidget()
        self.summary_card.setObjectName("swapSummary")
        self.summary_card.setStyleSheet(
            f"QWidget#swapSummary {{ background: {theme.SURFACE}; border: 1px solid {theme.LINE}; border-radius: 12px; }}"
            "QWidget#swapSummary QLabel { background: transparent; }"
        )
        card = QVBoxLayout(self.summary_card)
        card.setContentsMargins(16, 12, 16, 12)
        card.setSpacing(2)
        self.summary_values: dict[str, QLabel] = {}
        keys = (("network", "Jaringan · DEX"), ("from", "Dari"), ("sell", "Kamu tukar"), ("buy", "Kamu terima (perkiraan)"),
                ("min", "Minimal diterima"), ("rate", "Harga"), ("market", "Dibanding harga pasar"),
                ("route", "Kolam"), ("gas", "Biaya gas (perkiraan)"), ("approve", "Izin token"))
        for i, (key, title) in enumerate(keys):
            if i:
                card.addSpacing(8)
            head = label(title, "small")
            value = label("", wrap=True, selectable=True)
            value.setStyleSheet(f"color: {theme.TEXT_STRONG}; font-size: 14px; font-weight: 600;")
            card.addWidget(head)
            card.addWidget(value)
            self.summary_values[key] = value
            self.summary_values[key + "_head"] = head
        lay.addWidget(self.summary_card)

        self.warn_box = label("", "warnbox", wrap=True)
        self.warn_box.hide()
        lay.addWidget(self.warn_box)
        self.confirm_box = QCheckBox("Saya paham selisih harganya dan tetap ingin menukar")
        self.confirm_box.hide()
        self.confirm_box.toggled.connect(lambda _=False: self._update_swap_enabled())
        lay.addWidget(self.confirm_box)
        self.review_note = label("", "small", wrap=True)
        self.review_note.hide()
        lay.addWidget(self.review_note)

        lay.addWidget(label("Masukkan master password untuk menandatangani.", "small"))
        self.pw_field = PasswordField("Master password")
        lay.addWidget(self.pw_field)
        self.review_err = self.error_label()
        lay.addWidget(self.review_err)

        back = button("Kembali")
        self.swap_btn = button("Tukar sekarang", "primary")
        lay.addLayout(self.button_row(back, self.swap_btn))
        back.clicked.connect(self.go_back)
        self.swap_btn.clicked.connect(self._on_swap)
        self.pw_field.returnPressed.connect(self._on_swap)
        return host

    def summary_text(self) -> str:
        """Seluruh isi ringkasan sebagai satu teks (dipakai tes)."""
        return "\n".join(
            f"{self.summary_values[k + '_head'].text()}: {self.summary_values[k].text()}"
            for k in ("network", "from", "sell", "buy", "min", "rate", "market", "route", "gas", "approve")
            if not self.summary_values[k].isHidden()
        )

    def _render_review(self) -> None:
        """Isi ringkasan dari rencana swap, hitung selisih terhadap harga pasar, susun peringatan, dan cek kecukupan saldo."""
        plan = self._plan
        if plan is None:
            return
        net = NETWORKS[plan.network]
        sell, buy = plan.sell, plan.buy
        sv = self.summary_values
        got = tx.to_units(plan.quote.amount_out, buy.decimals)
        least = tx.to_units(plan.min_out, buy.decimals)
        fee_native = tx.to_units(plan.est_fee_wei(), 18)
        sv["network"].setText(f"{net.name}{'  (testnet)' if net.is_testnet else ''}  ·  {plan.provider.name}")
        sv["from"].setText(f"{self.wallet.name}  ·  {self.wallet.short_address}")
        sv["sell"].setText(f"{plain(tx.to_units(plan.amount_in, sell.decimals))} {sell.symbol}")
        sv["buy"].setText(f"≈ {plain(got)} {buy.symbol}")
        sv["min"].setText(f"{plain(least)} {buy.symbol}   (slippage {plan.slippage_bps / 100:g}%)")
        sv["rate"].setText(f"1 {sell.symbol} ≈ {format_amount(plan.rate)} {buy.symbol}")
        sv["route"].setText(f"{sell.symbol} → {buy.symbol}, fee {plan.quote.fee / 10_000:g}%")
        gas_text = f"{plain(fee_native.quantize(Decimal('0.00000001')))} {net.native_symbol}"
        native_price = next((p for k, p in self._prices.items() if k == f"{net.key}:{net.native_symbol}"), None)
        if native_price and not net.is_testnet:
            gas_text += f"  (≈ ${float(fee_native) * native_price:,.2f})"
        sv["gas"].setText(gas_text)
        dev = None
        if not net.is_testnet:             # harga referensi testnet tidak bermakna untuk dibandingkan
            dev = swap.market_deviation_pct(
                tx.to_units(plan.amount_in, sell.decimals), self._prices.get(sell.key),
                got, self._prices.get(buy.key),
            )
        self._need_confirm = dev is not None and dev > swap.DEVIATION_WARN_PCT
        for w in (sv["market"], sv["market_head"]):
            w.setVisible(not net.is_testnet)
        if net.is_testnet:
            pass
        elif dev is None:
            sv["market"].setText("Tidak bisa dibandingkan (harga pasar salah satu token belum tersedia)")
        elif dev <= 0:
            sv["market"].setText(f"Setara atau lebih baik ({-dev:.2f}%)")
        else:
            sv["market"].setText(f"{dev:.2f}% lebih sedikit dari harga pasar")
        self.confirm_box.setChecked(False)
        self.confirm_box.setVisible(self._need_confirm)
        needs = plan.needs_approval
        sv["approve"].setText(
            f"Perlu: 1 transaksi tambahan, hanya untuk {plain(tx.to_units(plan.amount_in, sell.decimals))} "
            f"{sell.symbol}" if needs else "Sudah ada"
        )
        for w in (sv["approve"], sv["approve_head"]):
            w.setVisible(not sell.is_native)
        warns = []
        if not net.is_testnet:
            warns.append("Ini jaringan utama: aset yang ditukar adalah aset sungguhan dan transaksinya tidak bisa dibatalkan.")
        else:
            warns.append("Likuiditas di jaringan uji sangat tipis dan harganya tidak mencerminkan pasar sungguhan.")
        if self._need_confirm:
            warns.append(
                f"PERINGATAN: kamu menerima {dev:.1f}% lebih sedikit daripada harga pasar. Kolamnya mungkin tipis atau "
                "tokennya tidak wajar. Jangan lanjut kecuali kamu yakin; centang konfirmasi di bawah untuk melanjutkan."
            )
        elif dev is not None and dev > swap.DEVIATION_NOTE_PCT:
            warns.append(f"Kamu menerima {dev:.1f}% lebih sedikit daripada harga pasar (termasuk fee kolam).")
        elif dev is None and not net.is_testnet:
            warns.append("Harga pasar token ini tidak tersedia, jadi kutipan tidak bisa dibandingkan. Pastikan jumlahnya wajar.")
        if plan.slippage_bps > swap.WARN_SLIPPAGE_BPS:
            warns.append("Slippage di atas 5% membuka peluang kamu menerima jauh lebih sedikit dari kutipan.")
        if buy.custom:
            warns.append(f"{buy.symbol} adalah token yang kamu tambahkan sendiri. Pastikan contract address-nya benar; "
                         "token palsu bisa saja punya nama yang sama.")
        self.warn_box.setText("\n\n".join(warns))
        self.warn_box.setVisible(bool(warns))
        self.review_note.hide()
        self._funds_ok = True
        try:
            plan.check_funds()
            self.review_err.hide()
        except swap.SwapError as exc:
            self.review_err.setText(str(exc))
            self.review_err.show()
            self._funds_ok = False
        self._update_swap_enabled()

    _funds_ok = False

    def _update_swap_enabled(self) -> None:
        """Tombol Tukar menyala hanya bila saldo cukup, tidak sibuk, dan (bila perlu) konfirmasi selisih harga dicentang."""
        ok = self._funds_ok and not self._busy and (not self._need_confirm or self.confirm_box.isChecked())
        self.swap_btn.setEnabled(ok)

    # ------------------------------------------------------------------
    # Eksekusi: [izin] -> swap
    # ------------------------------------------------------------------
    def _fail_review(self, msg: str) -> None:
        """Tampilkan pesan galat merah di halaman Tinjau."""
        self.review_err.setText(msg)
        self.review_err.show()

    def _on_swap(self) -> None:
        """Tombol Tukar: cek password, ambil ulang kutipan bila sudah basi, lalu mulai urutan [izin] -> swap."""
        plan = self._plan
        if plan is None or self._busy or not self.swap_btn.isEnabled():
            return
        pw = self.pw_field.text()
        if not pw:
            self._fail_review("Masukkan master password.")
            return
        try:
            valid = self.vault.verify_password(pw)
        except VaultError as exc:
            self._fail_review(str(exc) or "Gagal memeriksa password.")
            return
        if not valid:
            self.pw_field.clear()
            self._fail_review("Password salah.")
            self.pw_field.setFocus()
            return
        if time.time() - plan.created_at > swap.QUOTE_MAX_AGE:
            # Harga dan biaya sudah basi: ambil ulang, lalu minta pengguna menekan Tukar lagi.
            self._busy = True
            self.swap_btn.setEnabled(False)
            self._start_prepare(plan.sell, plan.buy, plan.amount_in, plan.balance, plan.slippage_bps)
            return
        self._pw = pw
        self.pw_field.clear()
        self._busy = True
        self._tx_network = plan.network
        self.status_title.setStyleSheet("")
        self.hash_lbl.hide()
        self._set_status_buttons(has_hash=False)
        self._show_page(2)
        self._rid += 1
        self._approvals, self._approval_total = [], 0
        if plan.needs_approval:
            # Token seperti USDT menolak izin baru bila izin lama belum nol: reset ke 0 dulu.
            self._approvals = [0, plan.amount_in] if swap.needs_allowance_reset(plan.sell, plan.allowance) else [plan.amount_in]
            self._approval_total = len(self._approvals)
            self._next_approval()
        else:
            self._start_swap_step()

    def _next_approval(self) -> None:
        """Kirim transaksi izin (approve) berikutnya dari antrean, agar router DEX boleh memakai token jual."""
        plan = self._plan
        amount = self._approvals.pop(0)
        step = self._approval_total - len(self._approvals)
        what = (
            f"memakai {plain(tx.to_units(amount, plan.sell.decimals))} {plan.sell.symbol}"
            if amount else f"memakai {plan.sell.symbol} (reset izin lama ke nol, syarat token ini)"
        )
        self._set_status(
            f"Langkah {step} dari {self._approval_total + 1}: memberi izin token…",
            f"Mengizinkan router {plan.provider.name} {what}, lalu menunggu konfirmasi blok. "
            "Jangan tutup layar ini sampai swap terkirim.",
        )
        self._prepare_call_step(
            "approve_plan", plan.sell.address, swap.encode_approve(plan.provider.router, amount), 0
        )

    def _set_status(self, title: str, detail: str) -> None:
        """Tulis judul dan keterangan di halaman Status."""
        self.status_title.setText(title)
        self.status_detail.setText(detail)

    def _start_swap_step(self) -> None:
        """Langkah terakhir: siapkan dan tanda tangani transaksi swap-nya."""
        plan = self._plan
        self._set_status(
            "Mengirim swap…" if not self._approval_total else f"Langkah {self._approval_total + 1} dari {self._approval_total + 1}: mengirim swap…",
            "Menyiapkan dan menandatangani transaksi swap.",
        )
        self._prepare_call_step("swap_plan", plan.provider.router, plan.swap_calldata(), plan.swap_value())

    def _prepare_call_step(self, name: str, to: str, data: str, value: int) -> None:
        """Di thread kerja, siapkan satu transaksi (nonce, gas) untuk `to`/`data`/`value`; hasil lewat signal _step."""
        rid = self._rid
        plan = self._plan
        net = NETWORKS[plan.network]
        rpc = self.service.rpc_for(net.key)
        sender = self.wallet.address

        def work() -> None:
            # Thread kerja: siapkan transaksi (nonce, gas). Tanda tangannya nanti dibuat di thread utama (_on_step).
            try:
                result = swap.prepare_call(rpc, net, sender, to, data, value)
            except Exception as exc:  # noqa: BLE001
                result = exc
            self._emit(self._step, rid, name, result)

        self._run(work)

    def _abort(self, msg: str, detail_tail: str = "") -> None:
        """Hentikan proses karena galat: hapus password dari memori dan tampilkan pesan gagal di halaman Status."""
        self._busy = False
        self._pw = ""
        self.status_title.setStyleSheet(f"color: {theme.DANGER};")
        self.status_title.setText("Swap tidak jadi dikirim")
        self.status_detail.setText(f"{msg}\n\n{detail_tail or 'Tidak ada dana yang keluar dari wallet selain biaya gas yang mungkin sudah terpakai.'}")
        self._set_status_buttons(has_hash=False)

    def _msg(self, exc) -> str:
        """Ubah galat menjadi kalimat untuk pengguna (galat tak dikenal diseragamkan)."""
        return str(exc) if isinstance(exc, (swap.SwapError, tx.TransferError)) and str(exc) else "Gagal menghubungi jaringan."

    def _sign(self, call: swap.CallPlan) -> tuple[str, str] | None:
        """Tanda tangani transaksi dengan password tersimpan; gagal -> batalkan proses (_abort) dan kembalikan None."""
        try:
            return self.vault.sign_transfer(self.wallet.id, self._pw, call.tx_fields(tx.SPEED_NORMAL))
        except InvalidPassword:
            self._abort("Password salah.")
        except (VaultError, ValueError, TypeError) as exc:
            self._abort(str(exc) or "Gagal menandatangani transaksi.")
        return None

    def _on_step(self, rid: int, name: str, result) -> None:
        """Penerima semua hasil langkah (di thread utama): tanda tangan, siar, tunggu izin masuk blok, lalu lanjut ke langkah berikutnya."""
        if rid != self._rid:
            return
        # Satu fungsi untuk semua langkah: `name` menunjukkan hasil siapa yang datang.
        #   approve_plan / swap_plan -> transaksi sudah disiapkan: TANDA TANGAN di sini (thread utama, karena memakai
        #                               SQLite lewat vault), lalu siarkan di thread kerja.
        #   approve_done  -> izin sudah masuk blok: lanjut izin berikutnya atau langkah swap.
        #   broadcasted   -> swap terkirim: catat ke riwayat lokal dan mulai pantau.
        plan = self._plan
        if name in ("approve_plan", "swap_plan"):
            if isinstance(result, Exception):
                self._abort(self._msg(result))
                return
            signed = self._sign(result)
            if signed is None:
                return
            raw, tx_hash = signed
            net = NETWORKS[plan.network]
            rpc = self.service.rpc_for(net.key)
            if name == "approve_plan":
                # Thread kerja: siarkan izin, lalu tunggu sampai masuk blok (swap baru boleh jalan setelah izin sah).
                def work_a() -> None:
                    try:
                        h = tx.broadcast(rpc, raw)
                        receipt = swap.wait_receipt(
                            rpc, h, attempts=swap.RECEIPT_WAIT_ATTEMPTS if self.run_in_thread else 1,
                            cancelled=lambda: self._closing,
                        )
                        out = (h, receipt)
                    except Exception as exc:  # noqa: BLE001
                        out = exc
                    self._emit(self._step, rid, "approve_done", out)

                self._run(work_a)
            else:
                # Siapkan catatan riwayat lokal; baru disimpan (di thread utama) setelah siaran berhasil.
                self._to_record = SentTx(
                    network=plan.network, tx_hash=tx_hash, wallet_address=self.wallet.address,
                    to_address=plan.provider.router, symbol=plan.sell.symbol, decimals=plan.sell.decimals,
                    token_address=plan.sell.address, amount_raw=plan.amount_in, status="pending", block=None,
                    created_at=int(time.time()),
                )
                self._pw = ""                                   # penandatanganan terakhir selesai

                def work_s() -> None:
                    try:
                        out = tx.broadcast(rpc, raw)
                    except Exception as exc:  # noqa: BLE001
                        out = exc
                    self._emit(self._step, rid, "broadcasted", out)

                self._run(work_s)
            return
        if name == "approve_done":
            if isinstance(result, Exception):
                self._abort(self._msg(result))
                return
            _hash, receipt = result
            if receipt is None:
                self._abort(
                    "Izin token belum terkonfirmasi di jaringan dalam waktu wajar.",
                    "Swap belum dikirim. Izin yang terkirim hanya sebesar jumlah swap ini dan aman dibiarkan; "
                    "coba lagi nanti (izin yang sudah ada akan dipakai).",
                )
                return
            if not receipt.success:
                self._abort("Transaksi izin token gagal di blockchain.")
                return
            if self._approvals:
                self._next_approval()
            else:
                self._start_swap_step()
            return
        if name == "broadcasted":
            self._busy = False
            if isinstance(result, Exception):
                self._abort(self._msg(result))
                return
            self.sent_hash = result
            if self._to_record is not None:
                self.vault.record_sent_tx(self._to_record)
            self.status_title.setStyleSheet("")
            self._set_status(
                "Swap terkirim",
                "Menunggu masuk ke blok. Kamu boleh menutup layar ini; transaksi tetap berjalan.",
            )
            self.hash_lbl.setText(f"Hash transaksi\n{result[:34]}\n{result[34:]}")
            self.hash_lbl.show()
            self._set_status_buttons(has_hash=True)
            self._poll(rid, result)

    # ------------------------------------------------------------------
    # Halaman 2: status
    # ------------------------------------------------------------------
    def _build_status(self) -> QWidget:
        """Susun halaman 2 (status): judul, keterangan, hash transaksi, tombol salin/explorer/tutup."""
        host, lay = self._page()
        self.status_title = label("", "heading")
        self.status_detail = label("", "muted", wrap=True)
        self.hash_lbl = label("", "secret", wrap=True, selectable=True)
        self.hash_lbl.hide()
        lay.addWidget(self.status_title)
        lay.addWidget(self.status_detail)
        lay.addWidget(self.hash_lbl)
        lay.addStretch(1)
        self.copy_hash_btn = button("Salin hash")
        self.explorer_btn = button("Lihat di explorer")
        self.close_btn = button("Tutup", "primary")
        self.copy_hash_btn.clicked.connect(lambda: copy_to_clipboard(self.sent_hash or "", anchor=self.copy_hash_btn))
        self.explorer_btn.clicked.connect(lambda: open_url(tx.explorer_tx_url(self._tx_network, self.sent_hash or "")))
        self.close_btn.clicked.connect(self.accept)
        lay.addLayout(self.button_row(self.copy_hash_btn, self.explorer_btn, self.close_btn))
        self._set_status_buttons(has_hash=False)
        return host

    def _set_status_buttons(self, has_hash: bool = False) -> None:
        """Tampilkan tombol Salin hash/Explorer hanya bila hash transaksi sudah ada."""
        self.copy_hash_btn.setVisible(has_hash)
        self.explorer_btn.setVisible(has_hash)
        self.close_btn.setEnabled(True)

    def _poll(self, rid: int, tx_hash: str) -> None:
        """Di thread kerja, cek berkala sampai swap masuk blok atau waktu habis."""
        rpc = self.service.rpc_for(self._tx_network)
        attempts = RECEIPT_POLL_ATTEMPTS if self.run_in_thread else 1

        def work() -> None:
            receipt = None
            for i in range(attempts):
                if self._closing:
                    return
                receipt = tx.fetch_receipt(rpc, tx_hash)
                if receipt is not None:
                    break
                if i < attempts - 1:
                    time.sleep(RECEIPT_POLL_SECONDS)
            self._emit(self._receipt, rid, receipt)

        self._run(work)

    def _on_receipt(self, rid: int, receipt) -> None:
        """Penerima hasil pemantauan: perbarui status di database dan tulis hasil akhir (berhasil/gagal/menunggu)."""
        if rid != self._rid:
            return
        if receipt is not None and self.sent_hash:
            self.vault.set_tx_status(self._tx_network, self.sent_hash, "success" if receipt.success else "failed", receipt.block)
        if receipt is None:
            self._set_status(
                "Masih menunggu konfirmasi",
                "Swap sudah dikirim tetapi belum masuk blok. Jaringan mungkin sedang padat. Cek statusnya di explorer; "
                "saldo di lobi akan menyesuaikan setelah selesai.",
            )
        elif receipt.success:
            self._set_status("Berhasil ✓", f"Swap masuk ke blok {receipt.block}. Saldo di lobi akan diperbarui.")
        else:
            self.status_title.setStyleSheet(f"color: {theme.DANGER};")
            self._set_status(
                "Swap gagal di blockchain",
                "Transaksi masuk blok tetapi dibatalkan kontrak (biasanya karena harga bergeser melebihi slippage). "
                "Biaya gas tetap terpotong; token yang kamu tukar tidak berkurang. Coba lagi dengan slippage lebih besar.",
            )


# === FITUR: Swap sebagai tab yang ikut geser (SwapTab) ===
# Berbeda dengan Kirim/Terima (layar yang menutupi halaman lewat ScreenHost), Swap adalah tab ketiga di menu bawah.
# SwapTab hanyalah wadah: isinya diganti-ganti oleh MainWindow.sync_swap_tab antara pesan singkat dan SwapScreen
# (embedded=True, tanpa tombol ←). Karena ia widget biasa di SlideStack, ia ikut tergeser bersama tab Wallet dan Profil.
class SwapTab(QWidget):
    """Tab Swap di menu bawah: satu tempat yang isinya berganti antara form Swap dan pesan singkat.

    Berbeda dari layar Kirim/Riwayat, tab ini tidak menutupi halaman: ia ikut digeser bersama Wallet dan Profil.
    `finished(terkirim)` dipancarkan saat form selesai/dibatalkan, supaya jendela utama bisa kembali ke tab Wallet.
    """

    finished = Signal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("swapTab")
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(0)
        self.screen: ScreenBase | None = None
        self.key: tuple | None = None          # (alamat, mode) form yang sedang tampil; None = sedang pesan
        self.show_message("Memuat saldo…")

    def _set_screen(self, screen: ScreenBase) -> None:
        """Ganti isi tab dengan `screen`; layar lama dibersihkan diam-diam (password dihapus, sinyalnya diblokir)."""
        old, self.screen = self.screen, None   # lepaskan dulu: sinyal dari layar lama tidak boleh dianggap "selesai"
        if old is not None:
            old.blockSignals(True)             # done() memancarkan finished; di sini hanya pembersihan diam-diam
            self._lay.removeWidget(old)
            old.done(0)                        # hapus password dari memori
            old.hide()
            old.setParent(None)
            old.deleteLater()
        self.screen = screen
        self._lay.addWidget(screen, 1)

    def show_message(self, text: str) -> None:
        """Tampilkan pesan singkat (mis. "Memuat saldo...") sebagai ganti form."""
        screen = ScreenBase("Swap", self, embedded=True)
        screen.root.addWidget(label(text, "infobox", wrap=True))
        self.key = None
        self._set_screen(screen)

    def open_form(
        self, vault: Vault, service: PortfolioService, wallet: WalletRecord, rows: list[AssetRow],
        mode: str, run_in_thread: bool,
    ) -> None:
        """Tampilkan form Swap untuk dompet & mode ini; `key` dicatat agar tahu form ini milik dompet/mode yang mana."""
        screen = SwapScreen(vault, service, wallet, rows, self, embedded=True)
        screen.run_in_thread = run_in_thread
        screen.finished.connect(lambda _code, s=screen: self._on_finished(s))
        self.key = (wallet.address, mode)
        self._set_screen(screen)

    def _on_finished(self, screen: SwapScreen) -> None:
        """Form selesai/dibatalkan: teruskan sinyal `finished(terkirim)` ke jendela utama (abaikan layar lama)."""
        if screen is not self.screen:
            return
        self.finished.emit(screen.sent_hash is not None)

    @property
    def sent_hash(self) -> str | None:
        """Hash transaksi swap bila sudah terkirim, selain itu None."""
        return self.screen.sent_hash if isinstance(self.screen, SwapScreen) else None

    def can_replace(self) -> bool:
        """Boleh diganti dengan data baru? (tidak sedang di tengah tinjau / transaksi)"""
        s = self.screen
        return not isinstance(s, SwapScreen) or s.is_pristine()

    def reset(self) -> None:
        """Dipanggil saat aplikasi dikunci / wallet berubah: buang form beserta isinya."""
        self.show_message("Memuat saldo…")
