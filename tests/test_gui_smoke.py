"""The GUI must at least import and build its main window (catches syntax
errors and broken wiring that the engine tests never touch)."""
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

QtWidgets = pytest.importorskip("PySide6.QtWidgets")


def test_main_window_builds(tmp_path, monkeypatch):
    monkeypatch.setenv("PYIDM_HOME", str(tmp_path))
    from pyidm.core.manager import DownloadManager
    from pyidm.gui import app as gui_app
    from pyidm.gui.main_window import MainWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setPalette(gui_app._palette())
    m = DownloadManager()
    m.update_settings({"server_port": 0})
    w = MainWindow(m)
    w.show()
    app.processEvents()
    assert w.model.rowCount() == 0
    w.quit_app()
    app.processEvents()
    m.shutdown()
