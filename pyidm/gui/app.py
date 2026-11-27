"""GUI entry point."""
from __future__ import annotations

import logging
import sys

from PySide6.QtWidgets import QApplication

from ..core.manager import DownloadManager
from .main_window import MainWindow
from .widgets import app_icon

STYLE = """
QToolBar { spacing: 4px; padding: 4px; border: none; }
QToolButton { padding: 4px 8px; border-radius: 6px; }
QToolButton:hover { background: rgba(47,125,225,0.15); }
QTreeWidget { border: none; padding-top: 6px; font-size: 13px; }
QTreeWidget::item { padding: 4px 2px; }
QTreeWidget::item:selected { background: rgba(47,125,225,0.25); color: palette(text); border-radius: 4px; }
QTableView { border: none; selection-background-color: rgba(47,125,225,0.30); selection-color: palette(text); }
QHeaderView::section { padding: 6px; border: none; border-bottom: 1px solid rgba(128,128,128,0.35); font-weight: 600; }
"""


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    app = QApplication(sys.argv)
    app.setApplicationName("PyIDM")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(True)

    win = MainWindow(DownloadManager())
    win.show()
    return app.exec()
