"""Titik masuk PyWallet. Jalankan:  python main.py

File ini hanya merakit bagian-bagian: font dan tema (ui/), database + vault (penyimpanan lokal), lalu jendela utama.
"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from pywallet.config import APP_NAME, db_path
from pywallet.db import Database
from pywallet.ui import fonts, icons, theme
from pywallet.ui.main_window import MainWindow
from pywallet.vault import Vault


def main() -> int:
    """Menyiapkan aplikasi Qt, membuka jendela utama, lalu menjalankan event loop sampai jendela ditutup."""
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    fonts.load_fonts()                      # harus sebelum jendela dibuat agar font Poppins sudah terdaftar
    app.setStyleSheet(theme.build_qss())    # satu stylesheet untuk seluruh aplikasi (warna tema Lynette)
    app.setWindowIcon(icons.app_icon())

    vault = Vault(Database(db_path()))      # Vault = pintu ke data wallet terenkripsi di database lokal
    window = MainWindow(vault)
    window.show()
    window.start()                          # tampilkan layar pertama (setup master password atau login)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
