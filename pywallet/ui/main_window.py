"""Jendela utama: mengatur alur setup -> unlock -> lobi dan menjalankan dialog CRUD."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QTimer
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QWidget,
)

from ..avatars import IMAGE_FILTER, AvatarError, AvatarStore
from ..config import APP_NAME, HEARTBEAT_MS, avatars_dir
from ..networks import MODE_LABELS
from .. import swap
from ..portfolio import PortfolioService
from ..tokens import active_networks
from ..vault import Vault
from . import decor, icons
from .dialogs import (
    CreateWalletDialog,
    DeleteWalletDialog,
    ImportWalletDialog,
    PasswordDialog,
    ReceiveDialog,
    RenameDialog,
    SecretDialog,
)
from .pages import EmptyPage, HomePage, SetupPage, UnlockPage
from .dev_options import DevOptionsScreen
from .history_dialog import HistoryDialog
from .send_dialog import SendDialog
from .token_dialogs import AddTokenDialog, TokenDetailDialog

PAGE_SETUP, PAGE_UNLOCK, PAGE_EMPTY, PAGE_HOME = range(4)


class ScreenHost(QWidget):
    """Lapisan di atas halaman utama untuk layar fitur (Kirim, Riwayat, dst.). Menutupi seluruh area, termasuk menu bawah."""

    DURATION_MS = 260

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAutoFillBackground(False)
        self.screen: QWidget | None = None
        self._anim: QPropertyAnimation | None = None
        parent.installEventFilter(self)
        self.hide()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.parent() and event.type() == QEvent.Type.Resize and self.screen is not None:
            self.setGeometry(self.parent().rect())
        return False

    def push(self, screen: QWidget) -> None:
        self.pop()
        self.screen = screen
        screen.setParent(self)
        self.setGeometry(self.parent().rect())
        screen.setGeometry(self.rect())
        lay = self.layout()
        if lay is None:
            from PySide6.QtWidgets import QVBoxLayout
            lay = QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(screen)
        self.show()
        self.raise_()
        screen.show()
        if self.isVisible() and self.window().isVisible():
            # Geser masuk dari kanan; tata letak ditahan agar posisi animasi tidak ditimpa.
            self.layout().setEnabled(False)
            screen.setGeometry(self.width(), 0, self.width(), self.height())
            anim = QPropertyAnimation(screen, b"pos", self)
            anim.setDuration(self.DURATION_MS)
            anim.setStartValue(QPoint(self.width(), 0))
            anim.setEndValue(QPoint(0, 0))
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(self._settle)
            self._anim = anim
            anim.start()
        screen.setFocus()

    def _settle(self) -> None:
        if self.layout() is not None:
            self.layout().setEnabled(True)
            self.layout().activate()
        self._anim = None

    def pop(self) -> None:
        if self._anim is not None:
            self._anim.stop()
            self._anim = None
            if self.layout() is not None:
                self.layout().setEnabled(True)
        if self.screen is not None:
            scr, self.screen = self.screen, None
            scr.hide()
            scr.setParent(None)
            scr.deleteLater()
        self.hide()


class MainWindow(QMainWindow):
    def __init__(
        self,
        vault: Vault,
        service: PortfolioService | None = None,
        avatar_store: AvatarStore | None = None,
        async_loading: bool = True,
    ):
        super().__init__()
        self.vault = vault
        self.store = avatar_store or AvatarStore(avatars_dir())
        self._unlocked = False
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icons.app_icon())
        self.resize(460, 840)
        self.setMinimumSize(400, 660)

        decor.set_enabled(vault.get_pref("decor", "1") != "0")
        self.setup_page = SetupPage(vault)
        self.unlock_page = UnlockPage(vault)
        self.empty_page = EmptyPage()
        self.home = HomePage(vault, self.store, service)
        self.home.wallet_tab.run_in_thread = async_loading

        self.stack = QStackedWidget()
        self.screens = ScreenHost(self.stack)
        for page in (self.setup_page, self.unlock_page, self.empty_page, self.home):
            self.stack.addWidget(page)

        # Konten dibatasi lebarnya dan diletakkan di tengah agar tetap rapi saat jendela dibesarkan.
        root = QWidget()
        root.setObjectName("root")
        lay = QHBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addStretch(1)
        self.stack.setMaximumWidth(620)
        lay.addWidget(self.stack, 10_000)   # pinggir hanya terisi saat jendela lebih lebar dari 620 px
        lay.addStretch(1)
        self.setCentralWidget(root)

        self.setup_page.completed.connect(self._enter_app)
        self.unlock_page.unlocked.connect(self._enter_app)
        self.empty_page.createRequested.connect(self.create_wallet)
        self.empty_page.importRequested.connect(self.import_wallet)

        wt = self.home.wallet_tab
        wt.switchRequested.connect(self.switch_wallet)
        wt.createRequested.connect(self.create_wallet)
        wt.importRequested.connect(self.import_wallet)
        wt.receiveRequested.connect(self.receive)
        wt.sendRequested.connect(self.send)
        wt.historyRequested.connect(self.show_history)
        wt.swapRequested.connect(lambda: self.home.show_tab(HomePage.NAV_SWAP))
        self.home.swapTabShown.connect(self.sync_swap_tab)
        self.home.swap_tab.finished.connect(self._swap_finished)
        wt.snapshotLoaded.connect(self._snapshot_for_swap)
        wt.comingSoon.connect(self._coming_soon)
        wt.addTokenRequested.connect(self.add_token)
        wt.tokenRequested.connect(self.show_token)

        pt = self.home.profile_tab
        pt.renameRequested.connect(self.rename_wallet)
        pt.viewSecretRequested.connect(self.view_secret)
        pt.deleteRequested.connect(self.delete_wallet)
        pt.lockRequested.connect(self.lock_app)
        pt.avatarRequested.connect(self.change_avatar)
        pt.removeAvatarRequested.connect(self.remove_avatar)
        pt.decorToggled.connect(self.toggle_decor)
        pt.devOptionsRequested.connect(self.open_dev_options)
        pt.set_decor_state(decor.ENABLED)

        self._heartbeat = QTimer(self)
        self._heartbeat.timeout.connect(self._beat)
        self._heartbeat.start(HEARTBEAT_MS)

    # ------------------------------------------------------------------
    # Alur awal
    # ------------------------------------------------------------------
    def start(self) -> None:
        if not self.vault.is_initialized():
            self.stack.setCurrentIndex(PAGE_SETUP)
        elif self.vault.within_grace():
            self._enter_app()   # dalam jeda 5 menit: lobi terbuka tanpa password
        else:
            self._show_unlock()

    def _show_unlock(self) -> None:
        self.close_screen()
        self._unlocked = False
        self.stack.setCurrentIndex(PAGE_UNLOCK)
        self.unlock_page.focus_input()

    def _enter_app(self) -> None:
        self._unlocked = True
        self.vault.touch()
        self.refresh_all()

    def refresh_all(self) -> None:
        if self.vault.list_wallets():
            self.home.refresh()
            self.stack.setCurrentIndex(PAGE_HOME)
        else:
            self.stack.setCurrentIndex(PAGE_EMPTY)

    def _beat(self) -> None:
        if self._unlocked:
            self.vault.touch()

    def closeEvent(self, event) -> None:
        if self._unlocked:
            self.vault.touch()   # menandai awal jeda 5 menit
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Aksi CRUD
    # ------------------------------------------------------------------
    def create_wallet(self) -> None:
        dlg = CreateWalletDialog(self.vault, self)
        if dlg.exec():
            self.refresh_all()
            self.home.show_tab(0)

    def import_wallet(self) -> None:
        dlg = ImportWalletDialog(self.vault, self)
        if dlg.exec():
            self.refresh_all()
            self.home.show_tab(0)

    def switch_wallet(self, wallet_id: int) -> None:
        self.vault.set_active_wallet(wallet_id)
        self.home.refresh()

    def rename_wallet(self) -> None:
        wallet = self.vault.get_active_wallet()
        if wallet and RenameDialog(self.vault, wallet, self).exec():
            self.home.refresh()

    def view_secret(self) -> None:
        wallet = self.vault.get_active_wallet()
        if wallet is None:
            return
        kind = "seed phrase" if wallet.secret_type == "mnemonic" else "private key"
        ask = PasswordDialog(
            f"Lihat {kind}",
            f"Masukkan master password untuk menampilkan {kind} wallet “{wallet.name}”.",
            action=lambda pw: self.vault.reveal_secret(wallet.id, pw),
            ok_text="Tampilkan",
            parent=self,
        )
        if ask.exec() and ask.result_value is not None:
            SecretDialog(wallet, ask.result_value, self).exec()
            ask.result_value = None

    def delete_wallet(self) -> None:
        wallet = self.vault.get_active_wallet()
        if wallet is None:
            return
        dlg = DeleteWalletDialog(self.vault, wallet, self)
        if dlg.exec() and dlg.deleted:
            self.store.remove(wallet.avatar)   # foto profil ikut dihapus bersama wallet-nya
            self.refresh_all()
            self.home.show_tab(0)

    # ------------------------------------------------------------------
    # Foto profil
    # ------------------------------------------------------------------
    def change_avatar(self, source: str | None = None) -> None:
        """Ganti foto profil wallet aktif. `source` hanya dipakai tes (melewati dialog file).

        Alur (penjelasan lengkap: docs/PANDUAN.md, bagian 3):
          1. pilih file gambar dari komputer
          2. AvatarStore memotong persegi, memperkecil, lalu menyimpan salinan di folder avatars
          3. nama file baru dicatat di database (kolom `avatar` milik wallet)
          4. foto lama dihapus, lalu semua halaman digambar ulang
        """
        wallet = self.vault.get_active_wallet()
        if wallet is None:
            return
        if not source:
            source, _ = QFileDialog.getOpenFileName(self, "Pilih foto profil", "", IMAGE_FILTER)
            if not source:
                return
        try:
            filename = self.store.import_image(wallet.id, source)
        except AvatarError as exc:
            QMessageBox.warning(self, "Foto profil", str(exc))
            return
        self.vault.set_avatar(wallet.id, filename)
        self.store.remove(wallet.avatar)       # buang foto lama
        self.home.refresh()

    def remove_avatar(self) -> None:
        wallet = self.vault.get_active_wallet()
        if wallet is None or not wallet.avatar:
            return
        self.vault.set_avatar(wallet.id, None)
        self.store.remove(wallet.avatar)
        self.home.refresh()

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Token
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Layar fitur (di dalam jendela utama, bukan jendela baru)
    # ------------------------------------------------------------------
    def open_screen(self, screen, on_done=None) -> None:
        """Tampilkan `screen` menutupi halaman utama; saat selesai, layar ditutup lalu `on_done(kode)` dipanggil."""
        def finished(code: int) -> None:
            if self.screens.screen is screen:
                self.screens.pop()
            if on_done is not None:
                on_done(code)
        screen.finished.connect(finished)
        self.screens.push(screen)

    def close_screen(self) -> None:
        self.screens.pop()

    def add_token(self) -> None:
        wt = self.home.wallet_tab
        dlg = AddTokenDialog(self.vault, wt.service, wt.mode, self)
        dlg.run_in_thread = wt.run_in_thread
        self.open_screen(dlg, lambda code: wt.reload_tokens() if code and dlg.added is not None else None)

    def show_token(self, row) -> None:
        dlg = TokenDetailDialog(row, self)

        def done(code: int) -> None:
            if code and dlg.removed:
                if row.token.custom:
                    self.vault.remove_custom_token(row.token.network, row.token.address)
                else:
                    self.vault.hide_builtin_token(row.token.network, row.token.address)
                self.home.wallet_tab.reload_tokens()
        self.open_screen(dlg, done)

    def toggle_decor(self) -> None:
        on = not decor.ENABLED
        decor.set_enabled(on)
        self.vault.set_pref("decor", "1" if on else "0")
        self.home.profile_tab.set_decor_state(on)
        for page in (self.setup_page, self.unlock_page, self.empty_page):
            page.update()
        self.home.repaint_decor()

    def send(self) -> None:
        wallet = self.vault.get_active_wallet()
        wt = self.home.wallet_tab
        snap = wt.snapshot
        if wallet is None:
            return
        if snap is None or snap.address != wallet.address or snap.mode != wt.mode:
            QMessageBox.information(self, "Kirim", "Saldo belum selesai dimuat. Tunggu sebentar lalu coba lagi.")
            return
        dlg = SendDialog(self.vault, wt.service, wallet, snap.rows, self)
        dlg.run_in_thread = wt.run_in_thread
        self.open_screen(dlg, lambda code: wt.reload_tokens() if dlg.sent_hash is not None else None)

    def sync_swap_tab(self) -> None:
        """Isi tab Swap dari saldo terbaru. Form yang sedang dipakai (tinjau / transaksi berjalan) tidak diganti."""
        st = self.home.swap_tab
        if not st.can_replace():
            return
        wallet = self.vault.get_active_wallet()
        wt = self.home.wallet_tab
        snap = wt.snapshot
        if wallet is None:
            return
        nets = swap.swap_networks(tuple(n.key for n in active_networks(wt.mode)))
        if not nets:
            st.show_message("Swap belum tersedia di jaringan pada mode ini. Ganti mode di lobi (mis. Testnet) untuk mencobanya.")
        elif snap is None or snap.address != wallet.address or snap.mode != wt.mode:
            st.show_message("Saldo belum selesai dimuat. Tunggu sebentar; halaman ini terisi otomatis.")
        else:
            st.open_form(self.vault, wt.service, wallet, snap.rows, wt.mode, wt.run_in_thread)

    def _snapshot_for_swap(self) -> None:
        st = self.home.swap_tab
        if st.key is None and self.home.tabs.currentIndex() == HomePage.NAV_SWAP:
            self.sync_swap_tab()                    # tab sedang menunggu saldo: isi sekarang

    def _swap_finished(self, sent: bool) -> None:
        if sent:
            self.home.wallet_tab.reload_tokens()
        self.home.swap_tab.reset()
        self.home.show_tab(0)

    def open_dev_options(self) -> None:
        dlg = DevOptionsScreen(self.vault, self)

        def done(_code: int) -> None:
            self.home.profile_tab.refresh()
            if dlg.prices_changed:
                self.home.wallet_tab.reload_tokens()           # key CoinGecko baru: muat ulang harga token kustom
        self.open_screen(dlg, done)

    def show_history(self) -> None:
        wallet = self.vault.get_active_wallet()
        if wallet is None:
            return
        wt = self.home.wallet_tab
        dlg = HistoryDialog(self.vault, wt.service, wallet, wt.mode, self, run_in_thread=wt.run_in_thread)
        self.open_screen(dlg)

    def receive(self) -> None:
        wallet = self.vault.get_active_wallet()
        if wallet:
            mode = self.home.wallet_tab.mode
            names = ", ".join(n.name for n in active_networks(mode))
            self.open_screen(ReceiveDialog(wallet, f"{names} ({MODE_LABELS[mode]})", self))

    def lock_app(self) -> None:
        self.close_screen()
        self.home.swap_tab.reset()
        self.vault.lock_now()
        self._show_unlock()

    def _coming_soon(self, feature: str) -> None:
        stage = {"Trade": "tahap 5"}.get(feature, "tahap berikutnya")
        QMessageBox.information(self, feature, f"Fitur {feature} akan hadir di {stage}.")
