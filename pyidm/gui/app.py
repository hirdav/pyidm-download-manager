"""GUI entry point."""
from __future__ import annotations

import logging
import sys

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

from ..core.manager import DownloadManager
from .main_window import MainWindow
from .widgets import app_icon
from .theme import STYLE, T


def _palette() -> QPalette:
    """Light palette in the Firecrawl style, used regardless of the OS theme so
    the colours below always have the contrast they were designed for."""
    p = QPalette()
    roles = {
        QPalette.Window: T.bg, QPalette.WindowText: T.text,
        QPalette.Base: T.surface, QPalette.AlternateBase: T.surface_alt,
        QPalette.Text: T.text, QPalette.PlaceholderText: T.muted,
        QPalette.Button: T.button, QPalette.ButtonText: T.text,
        # selection = soft orange with normal text (rows, sidebar, list items)
        QPalette.Highlight: T.primary_soft, QPalette.HighlightedText: T.text,
        QPalette.ToolTipBase: T.text, QPalette.ToolTipText: "#FFFFFF",
        QPalette.Link: T.primary, QPalette.BrightText: "#FFFFFF",
        QPalette.Mid: T.border, QPalette.Midlight: T.surface_alt, QPalette.Dark: T.border,
    }
    for role, color in roles.items():
        p.setColor(role, QColor(color))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(T.muted))
    return p


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    app = QApplication(sys.argv)
    app.setApplicationName("PyIDM")
    app.setStyle("Fusion")
    app.setPalette(_palette())
    font = QFont("Segoe UI Variable Text" if sys.platform == "win32" else "Inter")
    font.setPointSizeF(9.5)
    app.setFont(font)
    app.setStyleSheet(STYLE)
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(True)

    win = MainWindow(DownloadManager())
    win.show()
    return app.exec()
