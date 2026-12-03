"""Widget yang dipakai ulang di banyak layar: label, kartu, avatar, ikon token, QR, tombol navigasi, animasi geser.

Dipakai oleh pages.py, dialogs.py, dan dialog lain; warna dari theme.py, hiasan dari decor.py, ikon dari icons.py.
"""
from __future__ import annotations

import qrcode
from PySide6.QtCore import (
    QEasingCurve,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..avatars import AvatarStore
from ..config import CLIPBOARD_CLEAR_SECONDS, assets_dir
from ..networks import NETWORKS
from ..tokens import Token
from ..vault import WalletRecord
from . import decor, icons, theme


# --------------------------------------------------------------------------
# Helper
# --------------------------------------------------------------------------
def label(text: str = "", name: str | None = None, wrap: bool = False, selectable: bool = False) -> QLabel:
    """Membuat QLabel; `name` = objectName yang memilih gaya QSS di theme.py (mis. "muted", "small", "warnbox")."""
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    if selectable:
        lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lb


def styled(lb: QLabel, color: str, size: int = 14, weight: int = 400) -> QLabel:
    """Memberi gaya khusus (warna/ukuran/ketebalan) pada satu label tanpa membuat nama QSS baru."""
    lb.setStyleSheet(f"color: {color}; font-size: {size}px; font-weight: {weight}; background: transparent;")
    return lb


def divider() -> QFrame:
    """Garis pemisah horizontal (gaya "divider" di theme.py)."""
    line = QFrame()
    line.setObjectName("divider")
    line.setFrameShape(QFrame.Shape.HLine)
    return line


def copy_to_clipboard(text: str, sensitive: bool = False, anchor: QWidget | None = None) -> None:
    """Salin teks. Untuk data sensitif, clipboard dibersihkan otomatis setelah beberapa detik."""
    clipboard = QGuiApplication.clipboard()
    clipboard.setText(text)
    if sensitive:
        def _clear() -> None:
            # hanya dihapus bila isinya masih sama, supaya salinan baru milik pengguna tidak ikut terhapus
            if clipboard.text() == text:
                clipboard.clear()
        QTimer.singleShot(CLIPBOARD_CLEAR_SECONDS * 1000, _clear)     # jalankan _clear sekali setelah jeda (milidetik)
    if anchor is not None:
        msg = "Tersalin" + (f" (dihapus otomatis dalam {CLIPBOARD_CLEAR_SECONDS} dtk)" if sensitive else "")
        QToolTip.showText(anchor.mapToGlobal(anchor.rect().bottomLeft()), msg, anchor, anchor.rect(), 1800)


_eth_pixmap: QPixmap | None = None     # cache: PNG dibaca dari disk sekali saja


def eth_logo() -> QPixmap:
    """Logo Ethereum (PNG transparan di assets/eth.png)."""
    global _eth_pixmap
    if _eth_pixmap is None:
        _eth_pixmap = QPixmap(str(assets_dir() / "eth.png"))
    return _eth_pixmap


# === FITUR: Pemilihan logo token (anti token palsu) ===
# Logo token bawaan (assets/tokens/<SIMBOL>.png). Token kustom hanya memakai logo bila contract address-nya
# memang alamat resmi; kalau tidak, token palsu bernama "USDT" bisa menyamar dengan logo aslinya.
LOGO_SYMBOLS = frozenset({"USDC", "USDT", "WETH", "LINK", "WBTC", "BNB"})
LOGO_WHITE_BACKDROP = frozenset({"WETH", "LINK", "WBTC"})          # logo transparan: butuh latar putih agar terlihat
CUSTOM_LOGO_ADDRESSES = {                                           # (jaringan, alamat huruf kecil) -> simbol
    ("ethereum", "0xb8c77482e45f1f44de1745f52c74426c631bdd52"): "BNB",
    ("ethereum", "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"): "WETH",   # WETH resmi (Ethereum)
    ("base", "0x4200000000000000000000000000000000000006"): "WETH",       # WETH resmi (Base)
}
_logo_cache: dict[str, QPixmap | None] = {}      # cache logo per simbol (None = file tidak ada, jangan dicari lagi)


def token_logo_symbol(token: Token) -> str | None:
    """Simbol logo yang berhak dipakai token ini, atau None bila tidak ada (lalu digambar huruf/ETH)."""
    if token.is_native:
        return None
    if token.custom:
        return CUSTOM_LOGO_ADDRESSES.get((token.network, (token.address or "").lower()))
    return token.symbol if token.symbol in LOGO_SYMBOLS else None


_net_logo_cache: dict[str, QPixmap | None] = {}     # cache logo jaringan, pola sama dengan _logo_cache


# === FITUR: Lencana jaringan ===
# Token di jaringan selain Ethereum diberi bulatan kecil di pojok kanan bawah (logo jaringan, atau huruf bila tak ada file logo).
def network_logo(network: str) -> QPixmap | None:
    """Logo lencana jaringan (assets/<jaringan>.png); None bila tidak ada, lalu dipakai huruf."""
    if network not in _net_logo_cache:        # belum pernah dimuat: baca file sekali, simpan hasilnya (termasuk "tidak ada")
        pm = QPixmap(str(assets_dir() / f"{network}.png"))
        _net_logo_cache[network] = None if pm.isNull() else pm
    return _net_logo_cache[network]


def token_logo(symbol: str) -> QPixmap | None:
    """Memuat logo token dari assets/tokens dengan cache; None bila file tidak ditemukan."""
    if symbol not in _logo_cache:
        pm = QPixmap(str(assets_dir() / "tokens" / f"{symbol}.png"))
        _logo_cache[symbol] = None if pm.isNull() else pm
    return _logo_cache[symbol]


def _draw_pixmap_smooth(p: QPainter, pm: QPixmap, target: QRectF) -> None:
    """Menggambar gambar ke `target` dengan penghalusan (tanpa ini logo yang diperkecil terlihat bergerigi)."""
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawPixmap(target, pm, QRectF(pm.rect()))


# --------------------------------------------------------------------------
# Latar halaman dengan cahaya lembut (dipakai halaman login/onboarding)
# --------------------------------------------------------------------------
class GlowPage(QWidget):
    """Halaman berlatar gelap dengan dua cahaya lembut di sudut + motif dekoratif."""

    def paintEvent(self, _event) -> None:
        """Melukis latar: warna dasar, dua gradasi cahaya, lalu motif latar halaman login."""
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG))
        w, h = self.width(), self.height()
        # Gradasi radial: pusat di sudut kiri-atas, warna pekat di tengah memudar ke transparan (alpha 0) di tepi.
        g1 = QRadialGradient(QPointF(w * 0.12, h * 0.08), max(w, h) * 0.75)
        c1 = QColor(theme.ACCENT_DEEP)
        c1.setAlpha(170)
        g1.setColorAt(0.0, c1)
        g1.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(self.rect(), g1)
        # cahaya kedua dari sudut kanan-bawah
        g2 = QRadialGradient(QPointF(w * 0.95, h * 0.98), max(w, h) * 0.8)
        c2 = QColor(theme.SURFACE)
        c2.setAlpha(210)
        g2.setColorAt(0.0, c2)
        g2.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(self.rect(), g2)
        decor.paint_backdrop(p, w, h, "login")


# --------------------------------------------------------------------------
# Kartu bergradasi (kartu saldo, kartu profil)
# --------------------------------------------------------------------------
class GradientCard(QFrame):
    """Kartu bersudut bulat dengan gradasi teal-gelap dan kilau lembut (kartu saldo/profil)."""

    def __init__(self, parent: QWidget | None = None, radius: int = 22):
        super().__init__(parent)
        self._radius = radius

    def paintEvent(self, _event) -> None:
        """Melukis kartu: isi gradasi, dua kilau bulat yang dipotong sudut kartu, lalu garis tepi tipis."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # menyusut 0,5 px agar garis tepi 1 px tidak terpotong di batas widget
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, QColor(theme.ACCENT_DEEP))
        grad.setColorAt(1.0, QColor(theme.SURFACE))
        p.fillPath(path, grad)
        p.setClipPath(path)       # setelah ini semua gambar dipotong mengikuti sudut bulat kartu
        glow = QColor(theme.ACCENT)
        glow.setAlpha(34)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QPointF(rect.right() - 20, rect.top() + 10), rect.height() * 0.55, rect.height() * 0.55)
        glow.setAlpha(20)
        p.setBrush(glow)
        p.drawEllipse(QPointF(rect.right() - rect.width() * 0.35, rect.bottom() + 20), rect.height() * 0.5, rect.height() * 0.5)
        p.setClipping(False)      # matikan potongan agar garis tepi tergambar utuh
        pen = QPen(QColor(219, 208, 204, 50), 1)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


# --------------------------------------------------------------------------
# Input password dengan tombol tampil/sembunyi
# --------------------------------------------------------------------------
class PasswordField(QWidget):
    """Kolom password dengan tombol Tampilkan/Sembunyikan; antarmukanya meniru QLineEdit (text, clear, sinyal)."""

    returnPressed = Signal()
    textChanged = Signal(str)

    def __init__(self, placeholder: str = "Password", parent: QWidget | None = None):
        super().__init__(parent)
        self.edit = QLineEdit()
        self.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit.setPlaceholderText(placeholder)
        self.edit.returnPressed.connect(self.returnPressed)
        self.edit.textChanged.connect(self.textChanged)
        self.toggle = QToolButton()
        self.toggle.setText("Tampilkan")
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.setCheckable(True)
        self.toggle.toggled.connect(self._on_toggle)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.toggle)
        self.setFocusProxy(self.edit)     # fokus keyboard langsung diteruskan ke kolom ketik

    def _on_toggle(self, shown: bool) -> None:
        """Tombol ditekan: ganti mode tampil teks biasa / titik-titik."""
        self.edit.setEchoMode(QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password)
        self.toggle.setText("Sembunyikan" if shown else "Tampilkan")

    def text(self) -> str:
        """Isi kolom password."""
        return self.edit.text()

    def clear(self) -> None:
        """Mengosongkan kolom password."""
        self.edit.clear()


# --------------------------------------------------------------------------
# Avatar wallet: foto kustom, atau gradien unik per alamat + huruf pertama nama
# --------------------------------------------------------------------------
# Pasangan warna gradasi (awal, akhir) untuk avatar tanpa foto.
_PRESETS = [
    ("#2C6A78", "#DBD0CC"),
    ("#02596C", "#43B8C9"),
    ("#3A4044", "#9AA6A8"),
    ("#185565", "#86C9D3"),
    ("#4E5A5E", "#DBD0CC"),
    ("#0B7285", "#A5E3EC"),
    ("#8C5A44", "#F0D6C4"),
    ("#5E7F86", "#E6EEF0"),
]


def avatar_colors(address: str) -> tuple[str, str]:
    """Pilih pasangan warna dari alamat wallet: alamat yang sama selalu mendapat warna yang sama."""
    try:
        idx = int(address[2:10], 16)
    except (ValueError, IndexError):
        idx = 0
    return _PRESETS[idx % len(_PRESETS)]


class Avatar(QWidget):
    """Avatar bulat wallet: foto kustom bila ada, kalau tidak gradasi warna + huruf pertama nama."""

    clicked = Signal()

    def __init__(self, size: int = 36, badge: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self._text = "?"
        self._colors = _PRESETS[0]
        self._pix: QPixmap | None = None
        self._badge = badge
        self.setFixedSize(size, size)
        if badge:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("Ganti foto profil")

    def set_wallet(self, wallet: WalletRecord | None, store: AvatarStore | None) -> None:
        """Mengisi avatar dari data wallet (nama, alamat, foto) lalu menggambar ulang."""
        self._pix = None
        if wallet is None:
            self._text, self._colors = "?", _PRESETS[0]
        else:
            self._text = (wallet.name or "?")[:1].upper()
            self._colors = avatar_colors(wallet.address)
            path = store.path(wallet.avatar) if store else None
            if path is not None:
                pm = QPixmap(str(path))
                if not pm.isNull():
                    dpr = 2.0      # skala 2x agar tajam di layar beresolusi tinggi
                    side = int(self._size * dpr)
                    # KeepAspectRatioByExpanding: foto memenuhi kotak (kelebihannya dipotong lingkaran), bukan gepeng
                    self._pix = pm.scaled(
                        side, side, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
        self.update()

    @property
    def has_photo(self) -> bool:
        """True bila avatar sedang menampilkan foto kustom (bukan gradasi + huruf)."""
        return self._pix is not None

    def mousePressEvent(self, event) -> None:
        """Hanya avatar berlencana kamera yang bisa diklik (untuk ganti foto)."""
        if self._badge and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def paintEvent(self, _event) -> None:
        """Melukis avatar: foto/gradasi dipotong bulat, huruf nama bila tanpa foto, cincin tepi, lencana kamera."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self._size
        disc = QRectF(0, 0, s, s)
        if self._badge:
            disc = QRectF(0, 0, s - 2, s - 2)
        clip = QPainterPath()
        clip.addEllipse(disc)
        p.save()
        p.setClipPath(clip)       # semua gambar sampai restore() dipotong menjadi bulat
        if self._pix is not None:
            _draw_pixmap_smooth(p, self._pix, disc)
        else:
            grad = QLinearGradient(disc.topLeft(), disc.bottomRight())
            grad.setColorAt(0.0, QColor(self._colors[0]))
            grad.setColorAt(1.0, QColor(self._colors[1]))
            p.fillRect(disc, grad)
        p.restore()               # potongan bulat dicabut; huruf dan cincin tepi digambar sesudahnya
        if self._pix is None:
            p.setPen(QColor(theme.TEXT_STRONG))
            font = QFont(self.font())
            font.setBold(True)
            font.setPixelSize(int(s * 0.44))
            p.setFont(font)
            p.drawText(disc, Qt.AlignmentFlag.AlignCenter, self._text)
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(disc.adjusted(0.5, 0.5, -0.5, -0.5))
        if self._badge:           # lencana kamera kecil di pojok kanan-bawah ("ganti foto")
            d = max(22, int(s * 0.3))
            r = QRectF(s - d - 1, s - d - 1, d, d)
            p.setPen(QPen(QColor(theme.BG), 2))
            p.setBrush(QColor(theme.ACCENT))
            p.drawEllipse(r)
            ic = icons.pixmap("camera", int(d * 0.62), theme.BG, 2.2)
            p.drawPixmap(int(r.x() + d * 0.19), int(r.y() + d * 0.19), ic)


# --------------------------------------------------------------------------
# Ikon token: logo Ethereum / huruf pada lencana warna + lencana jaringan
# --------------------------------------------------------------------------
# === FITUR: TokenIcon (ikon token bulat) ===
# Urutan gambar: logo resmi (bila berhak) -> kalau tidak, lingkaran warna token berisi logo ETH (koin native)
# atau huruf/simbol -> lalu lencana jaringan kecil di pojok untuk jaringan selain Ethereum.
class TokenIcon(QWidget):
    """Ikon bulat satu token (lihat penjelasan fitur di atas)."""

    def __init__(self, token: Token, size: int = 40, parent: QWidget | None = None):
        super().__init__(parent)
        self.token = token
        self._size = size
        self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:
        """Melukis ikon token sesuai urutan di penjelasan fitur di atas kelas."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self._size
        disc = QRectF(0, 0, s, s)
        t = self.token
        p.setPen(Qt.PenStyle.NoPen)
        logo_sym = token_logo_symbol(t)
        logo = token_logo(logo_sym) if logo_sym else None
        if logo is not None:
            if logo_sym in LOGO_WHITE_BACKDROP:     # logo transparan: beri bulatan putih dan sisakan tepi (padding)
                p.setBrush(QColor("#FFFFFF"))
                p.drawEllipse(disc)
                pad = s * 0.14
                _draw_pixmap_smooth(p, logo, QRectF(pad, pad, s - 2 * pad, s - 2 * pad))
            else:
                _draw_pixmap_smooth(p, logo, disc)
        else:
            p.setBrush(QColor(t.color))
            p.drawEllipse(disc)
        if logo is not None:
            pass      # logo sudah tergambar di atas; tidak perlu logo ETH atau huruf
        elif t.is_native:
            pad = s * 0.22
            _draw_pixmap_smooth(p, eth_logo(), QRectF(pad, pad, s - 2 * pad, s - 2 * pad))
        else:
            p.setPen(QColor("#FFFFFF"))
            font = QFont(self.font())
            font.setBold(True)
            font.setPixelSize(int(s * 0.46))
            p.setFont(font)
            p.drawText(disc, Qt.AlignmentFlag.AlignCenter, t.glyph or t.symbol[:1])
        net = NETWORKS[t.network]
        if t.network != "ethereum":       # Ethereum dianggap jaringan bawaan sehingga tidak diberi lencana
            d = s * 0.42
            r = QRectF(s - d + 2, s - d + 2, d, d)       # pojok kanan-bawah, sedikit keluar dari lingkaran utama
            p.setPen(QPen(QColor(theme.SURFACE), 2))
            p.setBrush(QColor(net.badge_color))
            p.drawEllipse(r)
            badge_logo = network_logo(t.network)
            if badge_logo is not None:                 # logo jaringan (mis. Base) menggantikan huruf
                _draw_pixmap_smooth(p, badge_logo, r)
                return
            p.setPen(QColor("#FFFFFF"))
            font = QFont(self.font())
            font.setBold(True)
            font.setPixelSize(int(d * 0.6))
            p.setFont(font)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, net.badge_text)


# --------------------------------------------------------------------------
# Grafik mini (sparkline)
# --------------------------------------------------------------------------
class Sparkline(QWidget):
    """Grafik garis mini tanpa sumbu; hijau bila harga akhir >= awal, merah bila turun."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._values: list[float] = []
        self.setFixedSize(92, 38)

    def set_values(self, values: list[float]) -> None:
        """Mengganti data grafik (daftar harga berurutan) lalu menggambar ulang."""
        self._values = list(values)
        self.update()

    def paintEvent(self, _event) -> None:
        """Melukis grafik: garis putus-putus bila data kurang dari 2 titik, selain itu area gradasi + garis harga."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        v = self._values
        if len(v) < 2:
            pen = QPen(QColor(210, 193, 182, 70), 1.5, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(2, h / 2), QPointF(w - 2, h / 2))
            return
        # Petakan tiap nilai ke koordinat: x menyebar rata, y dinormalisasi antara nilai terendah (bawah) dan tertinggi (atas).
        lo, hi = min(v), max(v)
        span = (hi - lo) or 1.0       # "or 1.0" mencegah pembagian nol bila semua nilai sama
        pts = [
            QPointF(2 + i * (w - 4) / (len(v) - 1), h - 4 - (x - lo) / span * (h - 8)) for i, x in enumerate(v)
        ]
        color = QColor(theme.SUCCESS if v[-1] >= v[0] else theme.DANGER)
        # area berwarna di bawah garis: ikuti titik-titik, turun ke dasar, kembali ke awal, tutup bentuknya
        fill = QPainterPath(pts[0])
        for pt in pts[1:]:
            fill.lineTo(pt)
        fill.lineTo(QPointF(pts[-1].x(), h))
        fill.lineTo(QPointF(pts[0].x(), h))
        fill.closeSubpath()
        grad = QLinearGradient(0, 0, 0, h)      # gradasi vertikal: agak pekat di atas, transparan di dasar
        top = QColor(color)
        top.setAlpha(70)
        grad.setColorAt(0.0, top)
        grad.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
        p.fillPath(fill, grad)
        line = QPainterPath(pts[0])
        for pt in pts[1:]:
            line.lineTo(pt)
        p.setPen(QPen(color, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(line)


# --------------------------------------------------------------------------
# Tombol aksi bulat (Kirim / Terima / Trade)
# --------------------------------------------------------------------------
class CircleAction(QWidget):
    """Tombol bulat berikon dengan keterangan di bawahnya, plus telinga kucing coretan di atasnya."""

    clicked = Signal()

    def __init__(self, icon_name: str, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.btn = QToolButton()
        self.btn.setIcon(icons.icon(icon_name, 24, theme.BG, 2.1))
        self.btn.setIconSize(QSize(24, 24))
        self.btn.setFixedSize(52, 52)
        self.btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn.setStyleSheet(
            f"QToolButton {{ background: {theme.ACCENT}; border-radius: 26px; }}"
            f"QToolButton:hover {{ background: {theme.ACCENT_HOVER}; }}"
            f"QToolButton:pressed {{ background: {theme.ACCENT_PRESSED}; }}"
        )
        self.btn.clicked.connect(self.clicked)
        self.caption = label(text)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)   # ruang untuk telinga coretan di atas tombol
        lay.setSpacing(6)
        lay.addWidget(self.btn, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.caption)

    def paintEvent(self, _event) -> None:
        """Aksen kecil: sepasang telinga kucing gaya coretan pensil yang mengintip dari balik tombol."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        g = self.btn.geometry()       # posisi tombol di dalam widget ini; telinga ditempel di tepi atasnya
        decor.draw_doodle_ears_on_circle(p, QRectF(g), 12, theme.TEXT, 0.55, spread=38)


# --------------------------------------------------------------------------
# Tombol navigasi bawah
# --------------------------------------------------------------------------
class NavButton(QAbstractButton):
    """Tombol bilah navigasi bawah: ikon di atas, teks di bawah, garis penanda saat terpilih."""

    def __init__(self, icon_name: str, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._icon_name = icon_name
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(62)

    def sizeHint(self) -> QSize:
        """Ukuran yang diminta tombol navigasi (dipakai tata letak)."""
        return QSize(90, 62)

    def paintEvent(self, _event) -> None:
        """Melukis ikon, teks, dan garis penanda atas; tombol terpilih berwarna teal dan teks tebal."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(theme.ACCENT_HOVER) if self.isChecked() else QColor(theme.TEXT)
        if not self.isChecked():
            color.setAlpha(150)      # tombol tidak terpilih dibuat agak pudar
        pm = icons.pixmap(self._icon_name, 24, color, 1.9)
        x = (self.width() - 24) // 2
        p.drawPixmap(x, 9, pm)
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setBold(self.isChecked())
        p.setFont(font)
        p.setPen(color)
        p.drawText(QRectF(0, 36, self.width(), 20), Qt.AlignmentFlag.AlignCenter, self.text())
        if self.isChecked():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT))
            p.drawRoundedRect(QRectF((self.width() - 28) / 2, 0, 28, 3), 1.5, 1.5)


# --------------------------------------------------------------------------
# QR code (digambar langsung dari matriks, tanpa Pillow)
# --------------------------------------------------------------------------
class QRWidget(QWidget):
    """Menampilkan QR code (mis. alamat wallet untuk menerima) di atas kotak terang agar mudah dipindai."""

    def __init__(self, data: str, size: int = 220, parent: QWidget | None = None):
        super().__init__(parent)
        # ERROR_CORRECT_M: tetap terbaca walau ~15% rusak; border=0 karena tepi kosong digambar sendiri (`quiet`)
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
        qr.add_data(data)
        qr.make(fit=True)
        self._matrix = qr.get_matrix()     # daftar baris berisi True/False: True = kotak gelap
        self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:
        """Melukis kotak terang, lalu satu kotak gelap untuk tiap sel QR yang bernilai True."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)   # tanpa antialias: tepi kotak QR harus tegas
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.TEXT_STRONG))
        p.drawRoundedRect(self.rect(), 14, 14)
        n = len(self._matrix)
        quiet = 16      # margin kosong di sekeliling QR (syarat agar pemindai bisa membaca)
        cell = (self.width() - 2 * quiet) / n
        p.setBrush(QColor(theme.BG))
        for r, row in enumerate(self._matrix):
            for c, on in enumerate(row):
                if on:
                    # +0.6 membuat kotak sedikit tumpang tindih agar tidak ada celah tipis antar-kotak akibat pembulatan
                    p.drawRect(QRectF(quiet + c * cell, quiet + r * cell, cell + 0.6, cell + 0.6))


# --------------------------------------------------------------------------
# Kartu bergaya (container dengan latar SURFACE)
# --------------------------------------------------------------------------
class Card(QFrame):
    """Wadah polos berlatar SURFACE; tampilannya diatur QSS "QFrame#card" di theme.py."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")


# --------------------------------------------------------------------------
# Tumpukan halaman dengan animasi geser
# --------------------------------------------------------------------------
# === FITUR: SlideStack (animasi geser antar-halaman) ===
# Saat pindah halaman, halaman baru masuk dari samping sementara halaman lama keluar ke sisi berlawanan, bersamaan
# (280 ms, melambat di akhir). Selama animasi, setCurrentIndex baru dipanggil di `_finish` agar tampilan akhir rapi.
class SlideStack(QStackedWidget):
    """QStackedWidget yang menggeser halaman saat berpindah: ke kanan jika indeks naik, ke kiri jika turun.

    Animasi dilewati bila widget belum tampil (mis. saat tes) agar perpindahan tetap instan dan aman."""

    DURATION_MS = 280

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.animated = True               # tes mematikannya agar perpindahan instan
        self._anim: QParallelAnimationGroup | None = None
        self._pending: int | None = None

    def is_animating(self) -> bool:
        """True selama animasi geser masih berjalan."""
        return self._anim is not None

    def slide_to(self, index: int) -> None:
        """Pindah ke halaman `index` dengan animasi geser (instan bila belum tampil atau animasi dimatikan)."""
        if self._anim is not None:           # klik beruntun: selesaikan geseran sebelumnya dulu
            self._finish()
        cur = self.currentIndex()
        if index == cur or not (0 <= index < self.count()):
            return
        if not self.animated or not self.isVisible() or self.width() < 2:
            self.setCurrentIndex(index)
            return
        old, new = self.currentWidget(), self.widget(index)
        w, h = self.width(), self.height()
        direction = 1 if index > cur else -1
        # Halaman baru diparkir di luar layar (kanan atau kiri), ditampilkan, lalu dibawa ke atas halaman lama.
        new.setGeometry(direction * w, 0, w, h)
        new.show()
        new.raise_()
        group = QParallelAnimationGroup(self)       # menjalankan beberapa animasi sekaligus
        for widget, start, end in ((new, direction * w, 0), (old, 0, -direction * w)):
            # (widget, posisi awal x, posisi akhir x): baru masuk ke 0, lama keluar ke sisi berlawanan
            a = QPropertyAnimation(widget, b"pos", group)
            a.setDuration(self.DURATION_MS)
            a.setStartValue(QPoint(start, 0))
            a.setEndValue(QPoint(end, 0))
            a.setEasingCurve(QEasingCurve.Type.OutCubic)     # cepat di awal, melambat halus di akhir
            group.addAnimation(a)
        self._anim, self._pending, self._old = group, index, old
        group.finished.connect(self._finish)
        group.start()

    def _finish(self) -> None:
        """Mengakhiri animasi: menetapkan halaman akhir secara resmi dan merapikan posisi kedua halaman."""
        group, index, old = self._anim, self._pending, self._old
        if group is None:
            return
        self._anim = self._pending = None
        group.stop()
        group.deleteLater()
        self.setCurrentIndex(index)           # menyembunyikan halaman lama dan menata halaman baru
        old.setGeometry(self.rect())          # kembalikan posisi halaman lama untuk perpindahan berikutnya
        self.currentWidget().setGeometry(self.rect())
