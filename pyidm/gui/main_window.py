"""The main window: sidebar of categories, download table, details pane."""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QItemSelectionModel, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFormLayout, QHeaderView, QLabel, QMainWindow, QMenu,
    QDialog, QMessageBox, QSplitter, QStyle, QSystemTrayIcon, QTableView, QToolBar, QTreeWidget,
    QTreeWidgetItem, QWidget, QCheckBox,
)

from ..core.manager import DownloadManager
from ..core.models import Download, Status
from ..core import media
from ..core.server import ApiServer, headers_from_payload
from ..core.utils import CATEGORIES, human_size, human_speed
from .dialogs import AddDownloadDialog, BatchDialog, SettingsDialog
from .widgets import DownloadTableModel, ProgressDelegate, SegmentMap, app_icon


class Bridge(QObject):
    """Carries events from worker threads onto the GUI thread (queued signals)."""
    changed = Signal(str, str)          # event, download id
    browser_add = Signal(dict)
    pair_request = Signal(str)


FILTERS = {
    "All downloads": lambda d: True,
    **{cat: (lambda c: lambda d: d.category == c)(cat) for cat in [*CATEGORIES, "Other"]},
    "Unfinished": lambda d: d.status != Status.COMPLETED,
    "Finished": lambda d: d.status == Status.COMPLETED,
    "Queue": lambda d: d.status in (Status.QUEUED, Status.DOWNLOADING),
}


class MainWindow(QMainWindow):
    def __init__(self, manager: DownloadManager):
        super().__init__()
        self.m = manager
        self.setWindowTitle("PyIDM — Download Manager")
        self.setWindowIcon(app_icon())
        self.resize(1100, 640)

        self.bridge = Bridge()
        self.bridge.changed.connect(self._on_changed)
        self.bridge.browser_add.connect(self._on_browser_add)
        self.m.subscribe(lambda ev, d: self.bridge.changed.emit(ev, d.id))

        self._build_actions()
        self._build_ui()
        self._build_tray()

        self.bridge.pair_request.connect(self._on_pair_request)
        self.api = ApiServer(int(self.m.settings["server_port"]), self.m.settings["server_token"],
                             self._api_add, self._api_formats,
                             trusted=set(self.m.settings.get("trusted_extensions") or []),
                             on_pair_request=self.bridge.pair_request.emit)
        if not self.api.start():
            self.statusBar().showMessage(
                f"Browser integration off: port {self.m.settings['server_port']} is busy", 10000)

        QApplication.instance().aboutToQuit.connect(self._cleanup)
        self.timer = QTimer(self, interval=500, timeout=self._tick)
        self.timer.start()
        self.m.start()
        self.model.reload()

    # ------------------------------------------------------------------- build
    def _build_actions(self):
        st = self.style()

        def act(text, icon, slot, shortcut=None, tip=None):
            a = QAction(st.standardIcon(icon), text, self)
            a.triggered.connect(slot)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.setToolTip(tip or text)
            return a

        self.a_add = act("Add URL", QStyle.SP_FileDialogNewFolder, self.add_dialog, "Ctrl+N")
        self.a_resume = act("Resume", QStyle.SP_MediaPlay, self.resume_selected, "Ctrl+R")
        self.a_pause = act("Pause", QStyle.SP_MediaPause, self.pause_selected, "Ctrl+P")
        self.a_delete = act("Delete", QStyle.SP_TrashIcon, self.delete_selected, "Del")
        self.a_start_q = act("Start queue", QStyle.SP_MediaSeekForward, self.m.start_queue)
        self.a_stop_q = act("Stop queue", QStyle.SP_MediaStop, self.m.stop_queue)
        self.a_up = act("Move up", QStyle.SP_ArrowUp, lambda: self._move(-1), "Ctrl+Up")
        self.a_down = act("Move down", QStyle.SP_ArrowDown, lambda: self._move(1), "Ctrl+Down")
        self.a_open = act("Open file", QStyle.SP_DialogOpenButton, self.open_selected)
        self.a_folder = act("Open folder", QStyle.SP_DirOpenIcon, self.open_folder)
        self.a_settings = act("Settings", QStyle.SP_FileDialogDetailedView, self.settings_dialog, "Ctrl+,")

    def _build_ui(self):
        tb = QToolBar("Main")
        tb.setIconSize(QSize(22, 22))
        tb.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        tb.setMovable(False)
        for a in (self.a_add, self.a_resume, self.a_pause, self.a_delete, None,
                  self.a_start_q, self.a_stop_q, self.a_up, self.a_down, None,
                  self.a_open, self.a_folder, self.a_settings):
            tb.addSeparator() if a is None else tb.addAction(a)
        self.addToolBar(tb)

        # Sidebar
        self.side = QTreeWidget()
        self.side.setHeaderHidden(True)
        root = QTreeWidgetItem(["All downloads"])
        self.side.addTopLevelItem(root)
        for cat in [*CATEGORIES, "Other"]:
            root.addChild(QTreeWidgetItem([cat]))
        for name in ("Unfinished", "Finished", "Queue"):
            self.side.addTopLevelItem(QTreeWidgetItem([name]))
        self.side.expandAll()
        self.side.setCurrentItem(root)
        self.side.currentItemChanged.connect(
            lambda item, _: item and self.model.set_filter(FILTERS[item.text(0)]))

        # Table
        self.model = DownloadTableModel(self.m)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(DownloadTableModel.PROGRESS_COL, ProgressDelegate(self.table))
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(lambda _: self.open_selected())
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, w in ((1, 90), (2, 150), (3, 95), (4, 80), (5, 170), (6, 110)):
            hh.resizeSection(col, w)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_details())

        # Details pane
        self.details = QWidget()
        form = QFormLayout(self.details)
        form.setContentsMargins(10, 6, 10, 6)
        self.lbl_url = QLabel()
        self.lbl_url.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_path = QLabel()
        self.lbl_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_info = QLabel()
        self.segmap = SegmentMap()
        form.addRow("URL:", self.lbl_url)
        form.addRow("Saved to:", self.lbl_path)
        form.addRow("Info:", self.lbl_info)
        form.addRow("Segments:", self.segmap)
        self.details.setMaximumHeight(150)

        right = QSplitter(Qt.Vertical)
        right.addWidget(self.table)
        right.addWidget(self.details)
        right.setStretchFactor(0, 1)
        split = QSplitter()
        split.addWidget(self.side)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        self.side.setMinimumWidth(150)
        split.setSizes([180, 920])
        self.setCentralWidget(split)

        self.speed_lbl = QLabel()
        self.speed_lbl.setContentsMargins(0, 0, 12, 0)
        self.statusBar().addPermanentWidget(self.speed_lbl)
        self._update_details()

    def _build_tray(self):
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(app_icon(), self)
            menu = QMenu()
            menu.addAction("Show PyIDM", self.showNormal)
            menu.addAction(self.a_add)
            menu.addSeparator()
            menu.addAction("Quit", self.quit_app)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(lambda r: r == QSystemTrayIcon.Trigger and self.showNormal())
            self.tray.setToolTip("PyIDM")
            self.tray.show()

    # ----------------------------------------------------------------- helpers
    def selected(self) -> list[Download]:
        rows = {i.row() for i in self.table.selectionModel().selectedRows()}
        return [self.model.rows[r] for r in sorted(rows) if r < len(self.model.rows)]

    def _tick(self):
        self.model.tick()
        self._update_details(light=True)
        active = [d for d in self.m.downloads.values() if d.status == Status.DOWNLOADING]
        total = sum(d.speed for d in active)
        lim = int(self.m.settings["global_speed_limit"])
        self.speed_lbl.setText(
            f"{len(active)} active · {human_speed(total) or '0 B/s'}" + (f" · limit {lim} KB/s" if lim else ""))

    def _update_details(self, light=False):
        sel = self.selected()
        d = sel[0] if len(sel) == 1 else None
        self.segmap.set_download(d)
        for a in (self.a_open,):
            a.setEnabled(bool(d and d.status == Status.COMPLETED))
        if not d:
            if not light:
                self.lbl_url.setText("")
                self.lbl_path.setText("")
                self.lbl_info.setText(f"{len(sel)} selected" if sel else "Select a download to see details")
            return
        self.lbl_url.setText(d.url if len(d.url) < 120 else d.url[:117] + "…")
        self.lbl_path.setText(d.path if d.filename else d.save_dir)
        bits = [d.status.label,
                f"{human_size(d.downloaded)} of {human_size(d.size)}",
                "resumable" if d.resumable else "not resumable",
                f"{len(d.segments)} segments"]
        if d.status == Status.DOWNLOADING:
            bits.append(f"{d.active_connections}/{d.connections} connections")
        if d.error:
            bits.append(f"error: {d.error}")
        self.lbl_info.setText(" · ".join(bits))

    def _on_changed(self, event: str, _id: str):
        # Status/order may have changed, so rebuild rows but keep the selection.
        keep = {d.id for d in self.selected()}
        self.model.reload()
        sm = self.table.selectionModel()
        for r, d in enumerate(self.model.rows):
            if d.id in keep:
                sm.select(self.model.index(r, 0),
                          QItemSelectionModel.Select | QItemSelectionModel.Rows)
        if event == "updated" and self.tray:
            d = self.m.downloads.get(_id)
            if d and d.status == Status.COMPLETED and d.completed_at and not getattr(d, "_notified", False):
                d._notified = True
                self.tray.showMessage("Download complete", d.filename, QSystemTrayIcon.Information, 4000)

    # ----------------------------------------------------------------- actions
    def add_dialog(self, url: str = "", filename: str = "", headers: dict | None = None, warning: str = ""):
        dlg = AddDownloadDialog(self.m.settings, self, url=url, filename=filename, headers=headers,
                                warning=warning)
        if dlg.exec():
            v = dlg.values()
            self.m.add(v["url"], save_dir=v["save_dir"], filename=v["filename"], headers=v["headers"],
                       start=v["start"], connections=v["connections"], speed_limit_kb=v["speed_limit_kb"])

    def resume_selected(self):
        for d in self.selected():
            self.m.resume(d.id)

    def pause_selected(self):
        for d in self.selected():
            self.m.pause(d.id)

    def delete_selected(self, with_file: bool = False):
        sel = self.selected()
        if not sel:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Delete")
        box.setText(f"Remove {len(sel)} download(s) from the list?")
        chk = QCheckBox("Also delete downloaded files from disk")
        chk.setChecked(with_file)
        box.setCheckBox(chk)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        if box.exec() == QMessageBox.Yes:
            for d in sel:
                self.m.remove(d.id, delete_file=chk.isChecked())

    def _move(self, delta: int):
        sel = self.selected()
        if len(sel) == 1:
            self.m.move(sel[0].id, delta)

    def open_selected(self):
        sel = self.selected()
        if sel and sel[0].status == Status.COMPLETED and os.path.exists(sel[0].path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(sel[0].path))

    def open_folder(self):
        sel = self.selected()
        folder = sel[0].save_dir if sel else self.m.settings["download_dir"]
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def settings_dialog(self):
        dlg = SettingsDialog(self.m.settings, self)
        if dlg.exec():
            self.m.update_settings(dlg.values())

    def _context_menu(self, pos):
        if not self.selected():
            return
        menu = QMenu(self)
        for a in (self.a_open, self.a_folder, None, self.a_resume, self.a_pause, None, self.a_up, self.a_down):
            menu.addSeparator() if a is None else menu.addAction(a)
        menu.addSeparator()
        menu.addAction("Copy URL", lambda: QApplication.clipboard().setText(
            "\n".join(d.url for d in self.selected())))
        menu.addAction(self.a_delete)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ----------------------------------------------------------- browser hook
    def _api_add(self, payload: dict) -> dict:
        """Called on the API thread; hand over to the GUI thread."""
        self.bridge.browser_add.emit(payload)
        return {"ok": True}

    def _api_formats(self, payload: dict) -> dict:
        """Runs on the API thread (slow: yt-dlp talks to the site); no GUI access."""
        if not media.available():
            return {"error": "yt-dlp is not installed", "options": []}
        return media.list_formats(payload["url"], headers_from_payload(payload))

    def _on_browser_add(self, p: dict):
        """Requests from the extension, on the GUI thread.

        Only one browser dialog is ever open. Anything interactive that arrives
        while it is open waits in ``_pending``; when the dialog closes, one
        waiting item gets the normal dialog and several get a single "Download
        links" list, so a burst of requests can never chain dozens of modal
        dialogs (which also used to make the app impossible to quit).
        """
        if getattr(self, "_quitting", False):
            return
        headers = headers_from_payload(p)
        if p.get("kind") == "media" or p.get("silent"):
            dup = self.m.find_existing(p["url"], p.get("format") or "")
            if dup:  # never re-download silently what is already on disk
                self.statusBar().showMessage(f"Already downloaded: {dup.path}", 8000)
                if self.tray:
                    self.tray.showMessage("Already downloaded", dup.filename, QSystemTrayIcon.Information, 4000)
                return
        if p.get("kind") == "media":
            self.m.add(p["url"], filename=p.get("filename") or None, headers=headers,
                       kind="media", format=p.get("format") or "")
            self.statusBar().showMessage(f"Video download started: {p.get('filename') or p['url']}", 6000)
            return
        if p.get("silent"):
            self.m.add(p["url"], filename=p.get("filename") or None, headers=headers)
            return
        # the same link clicked twice (or reported twice) within 30 s: ignore
        now = time.monotonic()
        recent = self.__dict__.setdefault("_recent_urls", {})
        for u in [u for u, t in recent.items() if now - t > 30]:
            del recent[u]
        if not p.get("batch"):
            if p["url"] in recent:
                return
            recent[p["url"]] = now
        pending = self.__dict__.setdefault("_pending", [])
        if getattr(self, "_dialog_open", False):
            if len(pending) < 500:
                pending.append(p)
            return
        self._dialog_open = True
        try:
            self._show_browser_request(p)
            while pending and not getattr(self, "_quitting", False):
                items, pending[:] = list(pending), []
                if len(items) == 1:
                    self._show_browser_request(items[0])
                else:
                    links, hdrs = [], {}
                    for it in items:
                        for link in it.get("batch") or [{"url": it["url"], "text": it.get("filename") or ""}]:
                            links.append(link)
                            hdrs[link["url"]] = headers_from_payload(it)
                    self._show_batch(links, hdrs)
        finally:
            self._dialog_open = False

    def _on_pair_request(self, origin: str):
        """An extension PyIDM doesn't know yet wants to talk to it: ask once."""
        if getattr(self, "_quitting", False):
            return
        self._bring_to_front()
        box = QMessageBox(QMessageBox.Question, "Connect browser extension?",
                          "A browser extension wants to send downloads to PyIDM:\n\n"
                          f"{origin}\n\nAllow it only if this is the PyIDM extension you installed. "
                          "Other extensions will be blocked.", QMessageBox.Yes | QMessageBox.No, self)
        box.button(QMessageBox.Yes).setText("Allow")
        box.button(QMessageBox.No).setText("Block")
        box.button(QMessageBox.Yes).setProperty("primary", True)
        allowed = box.exec() == QMessageBox.Yes
        self.api.trust(origin, allowed)
        if allowed:
            self.m.update_settings({"trusted_extensions": sorted(self.api.trusted)})
            self.statusBar().showMessage("Browser extension connected", 5000)

    def _bring_to_front(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _show_browser_request(self, p: dict):
        headers = headers_from_payload(p)
        if p.get("batch"):
            self._show_batch(p["batch"], {x["url"]: headers for x in p["batch"]})
            return
        self._bring_to_front()
        dup = self.m.find_existing(p["url"])
        warn = (f"You already downloaded this on {time.strftime('%d %b %Y', time.localtime(dup.completed_at))}:"
                f"\n{dup.path}") if dup else ""
        self.add_dialog(url=p["url"], filename=p.get("filename") or "", headers=headers, warning=warn)

    def _show_batch(self, links: list[dict], headers_by_url: dict):
        self._bring_to_front()
        dlg = BatchDialog(self.m.settings, links, self)
        if dlg.exec() and not getattr(self, "_quitting", False):
            folder = dlg.folder.text().strip() or None
            for url in dlg.selected_urls():
                self.m.add(url, save_dir=folder, headers=headers_by_url.get(url), start=dlg.start_now)

    # ----------------------------------------------------------------- closing
    def _cleanup(self):
        """Runs once on quit (window close *or* tray 'Quit')."""
        if getattr(self, "_cleaned", False):
            return
        self._cleaned = True
        self.timer.stop()
        self.api.stop()
        self.m.shutdown()          # pauses running downloads; they resume next launch
        if self.tray:
            self.tray.hide()

    def quit_app(self):
        """Quit even while dialogs are open: close them first, drop queued requests."""
        self._quitting = True
        self.__dict__.get("_pending", []).clear()
        for w in QApplication.topLevelWidgets():
            if isinstance(w, QDialog) and w.isVisible():
                w.reject()
        QTimer.singleShot(0, QApplication.quit)

    def closeEvent(self, e):
        e.accept()
        self.quit_app()
