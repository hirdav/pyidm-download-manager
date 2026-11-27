"""Add-download and settings dialogs."""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import QObject, QTime, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QTimeEdit, QVBoxLayout,
)

from ..core.engine import probe
from ..core.utils import human_size


class _ProbeSignals(QObject):
    done = Signal(dict)
    failed = Signal(str)


def _looks_like_url(text: str) -> bool:
    return text.strip().lower().startswith(("http://", "https://")) and " " not in text.strip()


class AddDownloadDialog(QDialog):
    """Ask for a URL, probe it in the background, let the user pick where it goes."""

    def __init__(self, settings: dict, parent=None, url: str = "", filename: str = "",
                 headers: dict | None = None, warning: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Add download")
        self.setMinimumWidth(560)
        self.headers = headers or {}
        self.start_now = True
        self._sig = _ProbeSignals()
        self._sig.done.connect(self._on_probe)
        self._sig.failed.connect(self._on_probe_failed)

        if not url:
            clip = QApplication.clipboard().text()
            url = clip.strip() if _looks_like_url(clip) else ""

        self.url = QLineEdit(url)
        self.url.setPlaceholderText("https://example.com/file.zip")
        self.url.editingFinished.connect(self._probe)
        self.filename = QLineEdit(filename)
        self.filename.setPlaceholderText("auto-detect")
        self.folder = QLineEdit(settings["download_dir"])
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder)
        folder_row.addWidget(browse)
        self.connections = QSpinBox()
        self.connections.setRange(1, 32)
        self.connections.setValue(int(settings["connections"]))
        self.speed = QSpinBox()
        self.speed.setRange(0, 1_000_000)
        self.speed.setSuffix(" KB/s")
        self.speed.setSpecialValueText("Unlimited")
        self.info = QLabel("")
        self.info.setStyleSheet("color: #8A8A8A;")

        form = QFormLayout()
        form.addRow("URL", self.url)
        form.addRow("Save as", self.filename)
        form.addRow("Folder", folder_row)
        form.addRow("Connections", self.connections)
        form.addRow("Speed limit", self.speed)
        form.addRow("", self.info)

        buttons = QDialogButtonBox()
        self.later_btn = buttons.addButton("Download later", QDialogButtonBox.ActionRole)
        self.start_btn = buttons.addButton("Start download", QDialogButtonBox.AcceptRole)
        buttons.addButton(QDialogButtonBox.Cancel)
        self.start_btn.setDefault(True)
        self.start_btn.setProperty("primary", True)
        self.later_btn.clicked.connect(self._later)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        if warning:
            note = QLabel("⚠  " + warning)
            note.setWordWrap(True)
            note.setStyleSheet("background:#FFF4E5; color:#8A4B00; border-radius:8px; padding:8px 10px;")
            layout.addWidget(note)
        layout.addLayout(form)
        layout.addWidget(buttons)
        if url:
            self._probe()

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Save to", self.folder.text())
        if d:
            self.folder.setText(d)

    def _probe(self):
        url = self.url.text().strip()
        if not _looks_like_url(url):
            return
        self.info.setText("Checking…")
        headers = dict(self.headers)

        def work():
            try:
                self._sig.done.emit(probe(url, headers))
            except Exception as e:  # shown to the user, never raised
                self._sig.failed.emit(str(e) or e.__class__.__name__)

        threading.Thread(target=work, daemon=True).start()

    def _on_probe(self, info: dict):
        if not self.filename.text():
            self.filename.setText(info["filename"])
        size = human_size(info["size"]) if info["size"] >= 0 else "unknown size"
        resume = "resumable ✓" if info["resumable"] else "not resumable (single connection)"
        self.info.setText(f"{size} · {resume}")

    def _on_probe_failed(self, msg: str):
        self.info.setText(f"Could not check URL: {msg}")

    def _later(self):
        self.start_now = False
        self._accept()

    def _accept(self):
        if not _looks_like_url(self.url.text()):
            self.info.setText("Please enter an http(s) URL")
            return
        self.accept()

    def values(self) -> dict:
        return {
            "url": self.url.text().strip(),
            "filename": self.filename.text().strip() or None,
            "save_dir": self.folder.text().strip(),
            "connections": self.connections.value(),
            "speed_limit_kb": self.speed.value(),
            "headers": self.headers,
            "start": self.start_now,
        }


class SettingsDialog(QDialog):
    def __init__(self, settings: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(520)
        s = settings

        self.folder = QLineEdit(s["download_dir"])
        browse = QPushButton("Browse…")
        browse.clicked.connect(lambda: self.folder.setText(
            QFileDialog.getExistingDirectory(self, "Default folder", self.folder.text()) or self.folder.text()))
        row = QHBoxLayout()
        row.addWidget(self.folder)
        row.addWidget(browse)

        self.max_conc = QSpinBox()
        self.max_conc.setRange(1, 20)
        self.max_conc.setValue(int(s["max_concurrent"]))
        self.conns = QSpinBox()
        self.conns.setRange(1, 32)
        self.conns.setValue(int(s["connections"]))
        self.limit = QSpinBox()
        self.limit.setRange(0, 1_000_000)
        self.limit.setSuffix(" KB/s")
        self.limit.setSpecialValueText("Unlimited")
        self.limit.setValue(int(s["global_speed_limit"]))

        general = QGroupBox("Downloads")
        f = QFormLayout(general)
        f.addRow("Default folder", row)
        f.addRow("Max simultaneous downloads", self.max_conc)
        f.addRow("Connections per download", self.conns)
        f.addRow("Global speed limit", self.limit)

        self.sched = QCheckBox("Enable scheduler")
        self.sched.setChecked(bool(s["schedule_enabled"]))
        self.start_at = QTimeEdit(QTime.fromString(s["schedule_start"] or "02:00", "HH:mm"))
        self.start_at.setDisplayFormat("HH:mm")
        self.stop_on = QCheckBox("Stop queue at")
        self.stop_on.setChecked(bool(s["schedule_stop"]))
        self.stop_at = QTimeEdit(QTime.fromString(s["schedule_stop"] or "07:00", "HH:mm"))
        self.stop_at.setDisplayFormat("HH:mm")
        stop_row = QHBoxLayout()
        stop_row.addWidget(self.stop_on)
        stop_row.addWidget(self.stop_at)
        stop_row.addStretch()
        sched = QGroupBox("Scheduler")
        g = QFormLayout(sched)
        g.addRow(self.sched)
        g.addRow("Start queue at", self.start_at)
        g.addRow(stop_row)

        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(int(s["server_port"]))
        token = QLineEdit(s["server_token"])
        token.setReadOnly(True)
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(token.text()))
        trow = QHBoxLayout()
        trow.addWidget(token)
        trow.addWidget(copy)
        browser = QGroupBox("Browser integration")
        h = QFormLayout(browser)
        h.addRow("Local API port", self.port)
        h.addRow("API token (for scripts)", trow)
        note = QLabel("Port changes apply after restart. The extension doesn't need the token.")
        note.setStyleSheet("color: #8A8A8A;")
        h.addRow(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setProperty("primary", True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        for w in (general, sched, browser):
            lay.addWidget(w)
        lay.addWidget(buttons)

    def values(self) -> dict:
        return {
            "download_dir": self.folder.text().strip() or os.path.expanduser("~/Downloads"),
            "max_concurrent": self.max_conc.value(),
            "connections": self.conns.value(),
            "global_speed_limit": self.limit.value(),
            "schedule_enabled": self.sched.isChecked(),
            "schedule_start": self.start_at.time().toString("HH:mm"),
            "schedule_stop": self.stop_at.time().toString("HH:mm") if self.stop_on.isChecked() else "",
            "server_port": self.port.value(),
        }


class BatchDialog(QDialog):
    """IDM-style "Download all links": pick which of a page's links to download."""

    def __init__(self, settings: dict, links: list[dict], parent=None):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QListWidget, QListWidgetItem

        from ..core.utils import CATEGORIES, filename_from_url

        super().__init__(parent)
        self.setWindowTitle(f"Download links ({len(links)} found)")
        self.resize(760, 520)
        self._Qt = Qt
        file_exts = {e for exts in CATEGORIES.values() for e in exts}

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter, e.g.  .zip  or  part of a name")
        self.filter.textChanged.connect(self._apply_filter)
        self.list = QListWidget()
        for link in links:
            url = link["url"]
            name = filename_from_url(url)
            ext = os.path.splitext(name)[1].lower()
            text = f"{name}    —    {url}" if name != "download" else url
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, url)
            item.setToolTip(link.get("text") or url)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            # pre-tick things that look like files, like IDM does
            item.setCheckState(Qt.Checked if ext in file_exts else Qt.Unchecked)
            self.list.addItem(item)

        all_btn, none_btn = QPushButton("Check all"), QPushButton("Uncheck all")
        all_btn.clicked.connect(lambda: self._check_visible(True))
        none_btn.clicked.connect(lambda: self._check_visible(False))
        top = QHBoxLayout()
        top.addWidget(self.filter, 1)
        top.addWidget(all_btn)
        top.addWidget(none_btn)

        self.folder = QLineEdit(settings["download_dir"])
        browse = QPushButton("Browse…")
        browse.clicked.connect(lambda: self.folder.setText(
            QFileDialog.getExistingDirectory(self, "Save to", self.folder.text()) or self.folder.text()))
        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("Save to"))
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(browse)

        self.start_now = True
        buttons = QDialogButtonBox()
        later = buttons.addButton("Download later", QDialogButtonBox.ActionRole)
        start = buttons.addButton("Download checked", QDialogButtonBox.AcceptRole)
        buttons.addButton(QDialogButtonBox.Cancel)
        start.setDefault(True)
        start.setProperty("primary", True)
        later.clicked.connect(self._later)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.list, 1)
        layout.addLayout(folder_row)
        layout.addWidget(buttons)

    def _items(self):
        return [self.list.item(i) for i in range(self.list.count())]

    def _apply_filter(self, text: str):
        t = text.strip().lower()
        for it in self._items():
            it.setHidden(bool(t) and t not in it.text().lower())

    def _check_visible(self, on: bool):
        for it in self._items():
            if not it.isHidden():
                it.setCheckState(self._Qt.Checked if on else self._Qt.Unchecked)

    def _later(self):
        self.start_now = False
        self.accept()

    def selected_urls(self) -> list[str]:
        return [it.data(self._Qt.UserRole) for it in self._items() if it.checkState() == self._Qt.Checked]
