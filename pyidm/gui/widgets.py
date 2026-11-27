"""Custom widgets: the table model, progress delegate, segment map and app icon."""
from __future__ import annotations

import time

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QApplication, QWidget

from ..core.models import Download, Status
from ..core.utils import human_eta, human_size, human_speed

from .theme import T

ACCENT = QColor(T.primary)
DONE = QColor(T.done)
ERROR = QColor(T.error)
PAUSED = QColor(T.paused)

STATUS_COLOR = {
    Status.DOWNLOADING: ACCENT,
    Status.COMPLETED: DONE,
    Status.ERROR: ERROR,
    Status.PAUSED: PAUSED,
    Status.QUEUED: QColor(T.queued),
}


def app_icon() -> QIcon:
    """Draw the app icon at runtime so the project ships without image files."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0, 0, size, size).adjusted(size * .04, size * .04, -size * .04, -size * .04)
        path = QPainterPath()
        path.addRoundedRect(r, size * .22, size * .22)
        p.fillPath(path, ACCENT)
        s = size
        arrow = QPolygonF([
            QPointF(s * .40, s * .20), QPointF(s * .60, s * .20), QPointF(s * .60, s * .46),
            QPointF(s * .74, s * .46), QPointF(s * .50, s * .70), QPointF(s * .26, s * .46),
            QPointF(s * .40, s * .46),
        ])
        p.setBrush(QColor("white"))
        p.setPen(Qt.NoPen)
        p.drawPolygon(arrow)
        p.drawRoundedRect(QRectF(s * .24, s * .75, s * .52, s * .07), s * .03, s * .03)
        p.end()
        icon.addPixmap(pm)
    return icon


class DownloadTableModel(QAbstractTableModel):
    COLUMNS = ["File name", "Size", "Progress", "Speed", "Time left", "Status", "Added"]
    PROGRESS_COL = 2

    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        self.filter = lambda d: True
        self.rows: list[Download] = []

    def set_filter(self, fn) -> None:
        self.filter = fn
        self.reload()

    def reload(self) -> None:
        self.beginResetModel()
        self.rows = [d for d in self.manager.snapshot() if self.filter(d)]
        self.endResetModel()

    LIVE_COLS = (1, 2, 3, 4, 5)       # size, progress, speed, ETA, status

    def tick(self) -> None:
        """Repaint only rows whose live values changed since the last tick.

        Idle rows cost nothing, so a long download list stays cheap to show.
        """
        last = self.__dict__.setdefault("_last_seen", {})
        first = last_col = None
        for r, d in enumerate(self.rows):
            sig = (d.status, d.downloaded, int(d.speed), d.active_connections, d.size, d.error)
            if last.get(d.id) != sig:
                last[d.id] = sig
                first = r if first is None else first
                last_col = r
        if first is not None:
            self.dataChanged.emit(self.index(first, self.LIVE_COLS[0]),
                                  self.index(last_col, self.LIVE_COLS[-1]))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLUMNS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        d = self.rows[index.row()]
        col = index.column()
        if role == Qt.UserRole:
            return d
        if role == Qt.DisplayRole:
            if col == 0:
                return d.filename or d.url
            if col == 1:
                return human_size(d.size) if d.size >= 0 else ""
            if col == 2:
                return f"{d.progress * 100:.1f}%"
            if col == 3:
                return human_speed(d.speed) if d.status == Status.DOWNLOADING else ""
            if col == 4:
                return human_eta(d.eta) if d.status == Status.DOWNLOADING else ""
            if col == 5:
                if d.status == Status.DOWNLOADING:
                    if d.active_connections:
                        return f"Downloading ({d.active_connections} conn)"
                    return "Connecting…"
                return d.error and f"Error: {d.error}" or d.status.label
            if col == 6:
                return time.strftime("%d %b %H:%M", time.localtime(d.added_at))
        if role == Qt.ForegroundRole and col == 5:
            return STATUS_COLOR.get(d.status)
        if role == Qt.ToolTipRole:
            return d.error or d.url
        if role == Qt.TextAlignmentRole and col in (1, 3, 4):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.DecorationRole and col == 0:
            icon = self.__dict__.get("_file_icon")
            if icon is None:
                icon = self._file_icon = QApplication.style().standardIcon(QStyle.SP_FileIcon)
            return icon
        return None


class ProgressDelegate(QStyledItemDelegate):
    def paint(self, painter: QPainter, option, index):
        d: Download = index.data(Qt.UserRole)
        if d is None:
            return super().paint(painter, option, index)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect).adjusted(4, 6, -4, -6)
        path = QPainterPath()
        path.addRoundedRect(r, 4, 4)
        painter.fillPath(path, QColor(128, 128, 128, 45))
        if d.progress > 0:
            fill = QRectF(r)
            fill.setWidth(max(6.0, r.width() * d.progress))
            fp = QPainterPath()
            fp.addRoundedRect(fill, 4, 4)
            painter.fillPath(fp, STATUS_COLOR.get(d.status, ACCENT))
        painter.setPen(option.palette.text().color())
        painter.drawText(r, Qt.AlignCenter, index.data(Qt.DisplayRole))
        painter.restore()


class SegmentMap(QWidget):
    """IDM-style picture of which byte ranges are downloaded, one band per segment."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.download: Download | None = None
        self.setMinimumHeight(28)

    def set_download(self, d: Download | None) -> None:
        self.download = d
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(128, 128, 128, 90)))
        p.setBrush(QColor(128, 128, 128, 30))
        p.drawRoundedRect(r, 4, 4)
        d = self.download
        if not d or d.size <= 0:
            if d and d.status == Status.COMPLETED:
                p.fillRect(r.adjusted(1, 1, -1, -1), DONE)
            p.end()
            return
        inner = r.adjusted(2, 2, -2, -2)
        scale = inner.width() / d.size
        color = DONE if d.status == Status.COMPLETED else STATUS_COLOR.get(d.status, ACCENT)
        segs = sorted(d.segments, key=lambda s: s.start)
        for s in segs:
            x = inner.left() + s.start * scale
            w = max(1.0, s.downloaded * scale) if s.downloaded else 0
            if w:
                p.fillRect(QRectF(x, inner.top(), w, inner.height()), color)
        # tick marks at segment boundaries
        p.setPen(QPen(QColor(255, 255, 255, 160), 1))
        for s in segs[1:]:
            x = inner.left() + s.start * scale
            p.drawLine(QPointF(x, inner.top()), QPointF(x, inner.bottom()))
        p.end()
