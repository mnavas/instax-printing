"""instax-printing — entry point."""
from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

import ui_common
from main_window import MainWindow


def main() -> None:
    app = QApplication(sys.argv)
    app.setDesktopFileName("io.github.mnavas.InstaxPrinting")   # GNOME matches the launcher icon
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "assets" / "io.github.mnavas.InstaxPrinting.svg")))
    app.setStyle("Fusion")
    app.setStyleSheet(ui_common.APP_QSS)   # instax-inspired global styling
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
