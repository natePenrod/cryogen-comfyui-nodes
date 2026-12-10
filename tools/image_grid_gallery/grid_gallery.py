r"""
Image Grid Gallery - compare image variations laid out in a grid.

File names are split into  ROW ___ COLUMN ___ ID  (any run of 3+ underscores is
a divider; the first part is the row, the last part is the ID, everything in
between is the column). Example:
    adorbs_v10___COMPTEST_PROMPT_00____00001.png
    row = adorbs_v10, column = COMPTEST_PROMPT_00, id = 00001

Run:  .venv\Scripts\python.exe grid_gallery.py [folder]
"""

import bisect
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass

from PySide6.QtCore import (QAbstractTableModel, QFileSystemWatcher, QModelIndex,
                            QObject, QRect, QRunnable, QSettings, QSize,
                            QStandardPaths, Qt, QThreadPool, QTimer, Signal)
from PySide6.QtGui import (QAction, QColor, QImage, QImageReader, QKeySequence,
                           QPainter, QPalette, QPen, QPixmap)
from PySide6.QtWidgets import (QApplication, QFileDialog, QGraphicsPixmapItem,
                               QGraphicsScene, QGraphicsView, QHBoxLayout,
                               QHeaderView, QLabel, QMainWindow, QPushButton,
                               QSlider, QSplitter, QStyle, QStyledItemDelegate,
                               QTableView, QToolBar, QVBoxLayout, QWidget,
                               QCheckBox, QLineEdit, QTabWidget, QTableWidget,
                               QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
                               QSizePolicy, QMenu, QToolButton)

APP_NAME = "Image Grid Gallery"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp", ".gif"}
THUMB_MAX = 320          # size thumbnails are cached at (display scales down)
DIVIDER = re.compile(r"_{3,}")

# --------------------------------------------------------------------------
# File name parsing and sorting
# --------------------------------------------------------------------------


def parse_name(filename):
    """Return (row, column, id) or None if the name doesn't follow the pattern."""
    stem, ext = os.path.splitext(filename)
    if ext.lower() not in IMAGE_EXTS:
        return None
    parts = DIVIDER.split(stem)
    if len(parts) < 3:
        return None
    row, col, ident = parts[0], "___".join(parts[1:-1]), parts[-1]
    if not row or not col:
        return None
    return row, col, ident


def natural_key(s):
    """Sort 'cfg_2' before 'cfg_10', case-insensitively."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


@dataclass
class Entry:
    path: str
    row: str
    col: str
    ident: str
    mtime_ns: int
    size: int


def scan_folder(folder):
    """Return ({path: Entry}, unmatched_image_count)."""
    entries, unmatched = {}, 0
    try:
        it = os.scandir(folder)
    except OSError:
        return entries, unmatched
    with it:
        for de in it:
            if not de.is_file():
                continue
            if os.path.splitext(de.name)[1].lower() not in IMAGE_EXTS:
                continue
            parsed = parse_name(de.name)
            if not parsed:
                unmatched += 1
                continue
            try:
                st = de.stat()
            except OSError:
                continue
            entries[de.path] = Entry(de.path, *parsed, st.st_mtime_ns, st.st_size)
    return entries, unmatched


# --------------------------------------------------------------------------
# Background thumbnail loading (with on-disk cache)
# --------------------------------------------------------------------------


def thumb_cache_dir():
    base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    d = os.path.join(base, "thumbs")
    os.makedirs(d, exist_ok=True)
    return d


class ThumbSignals(QObject):
    loaded = Signal(str, object, QImage)   # path, mtime_ns (64-bit), image
    failed = Signal(str, object)


class ThumbJob(QRunnable):
    def __init__(self, entry, cache_dir, signals):
        super().__init__()
        self.path, self.mtime_ns, self.size = entry.path, entry.mtime_ns, entry.size
        self.cache_dir, self.signals = cache_dir, signals

    def run(self):
        key = hashlib.sha1(f"{self.path}|{self.mtime_ns}|{self.size}|{THUMB_MAX}"
                           .encode("utf-8")).hexdigest()
        cache_file = os.path.join(self.cache_dir, key + ".jpg")
        img = QImage(cache_file) if os.path.exists(cache_file) else QImage()
        if img.isNull():
            reader = QImageReader(self.path)
            reader.setAutoTransform(True)
            sz = reader.size()
            if sz.isValid() and (sz.width() > THUMB_MAX or sz.height() > THUMB_MAX):
                reader.setScaledSize(sz.scaled(THUMB_MAX, THUMB_MAX, Qt.KeepAspectRatio))
            img = reader.read()
            if img.isNull():
                self.signals.failed.emit(self.path, self.mtime_ns)
                return
            if img.hasAlphaChannel():
                flat = QImage(img.size(), QImage.Format_RGB32)
                flat.fill(QColor(40, 40, 40))
                p = QPainter(flat)
                p.drawImage(0, 0, img)
                p.end()
                img = flat
            img.save(cache_file, "JPG", 88)
        self.signals.loaded.emit(self.path, self.mtime_ns, img)


# --------------------------------------------------------------------------
# Grid model
# --------------------------------------------------------------------------

ST_EMPTY, ST_LOADING, ST_READY, ST_FAILED = range(4)


class GridModel(QAbstractTableModel):
    EntryRole = Qt.UserRole + 1
    StateRole = Qt.UserRole + 2

    def __init__(self):
        super().__init__()
        self.rows, self.cols = [], []
        self.row_keys, self.col_keys = [], []
        self.cells = {}          # (row, col) -> Entry
        self.by_path = {}        # path -> (row, col) for the image shown in that cell
        self.thumbs = {}         # path -> QPixmap
        self.failed = set()      # paths that could not be decoded
        self.pending = set()     # paths queued for loading
        self.cache_dir = thumb_cache_dir()
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(max(2, min(8, os.cpu_count() or 4)))
        self.signals = ThumbSignals()
        self.signals.loaded.connect(self._on_loaded)
        self.signals.failed.connect(self._on_failed)

    # ---- Qt model API ----
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.cols)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            labels = self.cols if orientation == Qt.Horizontal else self.rows
            if 0 <= section < len(labels):
                return labels[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        e = self.cells.get((self.rows[index.row()], self.cols[index.column()]))
        if role == self.EntryRole:
            return e
        if e is None:
            return ST_EMPTY if role == self.StateRole else None
        if role == Qt.ToolTipRole:
            return os.path.basename(e.path)
        if role == Qt.DecorationRole:
            pix = self.thumbs.get(e.path)
            if pix is None:
                self._request(e)
            return pix
        if role == self.StateRole:
            if e.path in self.thumbs:
                return ST_READY
            return ST_FAILED if e.path in self.failed else ST_LOADING
        return None

    # ---- thumbnails ----
    def _request(self, e):
        if e.path in self.pending or e.path in self.failed:
            return
        self.pending.add(e.path)
        self.pool.start(ThumbJob(e, self.cache_dir, self.signals))

    def cancel_pending(self):
        """Drop queued (not started) thumbnail jobs, e.g. after fast scrolling.
        Visible cells re-request on their next paint."""
        self.pool.clear()
        self.pending.clear()

    def _cell_index(self, path):
        key = self.by_path.get(path)
        if key is None or self.cells.get(key) is None or self.cells[key].path != path:
            return None, None
        return self.index(self._row_pos(key[0]), self._col_pos(key[1])), self.cells[key]

    def _on_loaded(self, path, mtime_ns, img):
        self.pending.discard(path)
        idx, e = self._cell_index(path)
        if e is None or e.mtime_ns != mtime_ns:
            return  # file was replaced/removed meanwhile
        self.thumbs[path] = QPixmap.fromImage(img)
        self.dataChanged.emit(idx, idx, [Qt.DecorationRole])

    def _on_failed(self, path, mtime_ns):
        self.pending.discard(path)
        idx, e = self._cell_index(path)
        if e is None or e.mtime_ns != mtime_ns:
            return
        self.failed.add(path)
        self.dataChanged.emit(idx, idx)

    # ---- content changes ----
    def _row_pos(self, r):
        return bisect.bisect_left(self.row_keys, natural_key(r))

    def _col_pos(self, c):
        return bisect.bisect_left(self.col_keys, natural_key(c))

    def clear(self):
        self.cancel_pending()
        self.beginResetModel()
        self.rows, self.cols, self.row_keys, self.col_keys = [], [], [], []
        self.cells, self.by_path, self.thumbs, self.failed = {}, {}, {}, set()
        self.endResetModel()

    def load(self, entries):
        """Replace everything (initial load / refresh)."""
        self.cancel_pending()
        self.beginResetModel()
        self.cells, self.thumbs, self.failed = {}, {}, set()
        for e in sorted(entries, key=lambda e: e.mtime_ns):
            self.cells[(e.row, e.col)] = e   # newest wins if two files share a cell
        self.by_path = {e.path: k for k, e in self.cells.items()}
        self.rows = sorted({r for r, _ in self.cells}, key=natural_key)
        self.cols = sorted({c for _, c in self.cells}, key=natural_key)
        self.row_keys = [natural_key(r) for r in self.rows]
        self.col_keys = [natural_key(c) for c in self.cols]
        self.endResetModel()

    def upsert(self, e):
        """Add a new image or replace a changed one, inserting rows/columns as needed."""
        if e.row not in self.rows:
            i = self._row_pos(e.row)
            self.beginInsertRows(QModelIndex(), i, i)
            self.rows.insert(i, e.row)
            self.row_keys.insert(i, natural_key(e.row))
            self.endInsertRows()
        if e.col not in self.cols:
            j = self._col_pos(e.col)
            self.beginInsertColumns(QModelIndex(), j, j)
            self.cols.insert(j, e.col)
            self.col_keys.insert(j, natural_key(e.col))
            self.endInsertColumns()
        old = self.cells.get((e.row, e.col))
        if old:
            self.thumbs.pop(old.path, None)
            self.failed.discard(old.path)
            self.by_path.pop(old.path, None)
        self.thumbs.pop(e.path, None)
        self.failed.discard(e.path)
        self.cells[(e.row, e.col)] = e
        self.by_path[e.path] = (e.row, e.col)
        idx = self.index(self._row_pos(e.row), self._col_pos(e.col))
        self.dataChanged.emit(idx, idx)
        return idx

    def remove_path(self, path):
        key = self.by_path.pop(path, None)
        if key is None:
            return
        r, c = key
        del self.cells[key]
        self.thumbs.pop(path, None)
        self.failed.discard(path)
        if not any(k[0] == r for k in self.by_path.values()):
            i = self._row_pos(r)
            self.beginRemoveRows(QModelIndex(), i, i)
            del self.rows[i], self.row_keys[i]
            self.endRemoveRows()
        if not any(k[1] == c for k in self.by_path.values()):
            j = self._col_pos(c)
            self.beginRemoveColumns(QModelIndex(), j, j)
            del self.cols[j], self.col_keys[j]
            self.endRemoveColumns()
        if r in self.rows and c in self.cols:
            idx = self.index(self._row_pos(r), self._col_pos(c))
            self.dataChanged.emit(idx, idx)


# --------------------------------------------------------------------------
# Cell painting
# --------------------------------------------------------------------------

ACCENT = QColor(80, 160, 255)


class WrapHeader(QHeaderView):
    """Header that wraps long labels instead of growing to fit them, and highlights
    the row/column of the current cell."""

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.setSectionResizeMode(QHeaderView.Fixed)
        self.setMinimumSectionSize(40)
        if orientation == Qt.Vertical:
            self.setFixedWidth(220)
        else:
            self.setFixedHeight(44)
        self.current = -1

    def set_current(self, section):
        if section != self.current:
            self.current = section
            self.viewport().update()

    def paintSection(self, p, rect, section):
        if not rect.isValid():
            return
        p.save()
        is_cur = section == self.current
        p.fillRect(rect, QColor(45, 60, 80) if is_cur else QColor(40, 40, 42))
        p.setPen(QColor(60, 60, 62))
        p.drawLine(rect.bottomLeft(), rect.bottomRight())
        p.drawLine(rect.topRight(), rect.bottomRight())
        label = self.model().headerData(section, self.orientation(), Qt.DisplayRole) or ""
        f = p.font()
        f.setBold(is_cur)
        p.setFont(f)
        p.setPen(QColor(235, 235, 235) if is_cur else QColor(190, 190, 190))
        align = (Qt.AlignRight | Qt.AlignVCenter) if self.orientation() == Qt.Vertical \
            else Qt.AlignCenter
        p.drawText(rect.adjusted(6, 3, -8, -3), align | Qt.TextWrapAnywhere, label)
        p.restore()


class CellDelegate(QStyledItemDelegate):
    PAD = 4

    def paint(self, p, option, index):
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = option.rect.adjusted(self.PAD, self.PAD, -self.PAD, -self.PAD)
        state = index.data(GridModel.StateRole)
        if state == ST_EMPTY:
            p.fillRect(r, QColor(34, 34, 34))
        else:
            p.fillRect(r, QColor(48, 48, 48))
            pix = index.data(Qt.DecorationRole)
            if pix is not None and not pix.isNull():
                s = pix.size().scaled(r.size(), Qt.KeepAspectRatio)
                target = QRect(0, 0, s.width(), s.height())
                target.moveCenter(r.center())
                p.drawPixmap(target, pix)
            else:
                p.setPen(QColor(130, 130, 130))
                p.drawText(r, Qt.AlignCenter, "unreadable" if state == ST_FAILED else "…")
        if option.state & QStyle.State_Selected:
            p.setPen(QPen(ACCENT, 3))
            p.drawRect(option.rect.adjusted(2, 2, -2, -2))
        p.restore()


# --------------------------------------------------------------------------
# Preview pane
# --------------------------------------------------------------------------


class PreviewView(QGraphicsView):
    zoomChanged = Signal(float)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.item = QGraphicsPixmapItem()
        self.item.setTransformationMode(Qt.SmoothTransformation)
        self.scene().addItem(self.item)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
        self.setBackgroundBrush(QColor(24, 24, 24))
        self.setFrameShape(QGraphicsView.NoFrame)
        self.fit_mode = True

    def set_pixmap(self, pix):
        self.item.setPixmap(pix if pix is not None else QPixmap())
        self.scene().setSceneRect(self.item.boundingRect())
        if self.fit_mode or pix is None:
            self.fit()
        else:
            self._emit_zoom()

    def has_image(self):
        return not self.item.pixmap().isNull()

    def fit(self):
        self.fit_mode = True
        if self.has_image():
            self.resetTransform()
            self.fitInView(self.item, Qt.KeepAspectRatio)
            if self.transform().m11() > 1.0:   # never enlarge small images when fitting
                self.resetTransform()
        self._emit_zoom()

    def actual_size(self):
        self.fit_mode = False
        self.resetTransform()
        self._emit_zoom()

    def _emit_zoom(self):
        self.zoomChanged.emit(self.transform().m11())

    def wheelEvent(self, ev):
        if not self.has_image():
            return
        factor = 1.25 if ev.angleDelta().y() > 0 else 0.8
        z = self.transform().m11() * factor
        if 0.05 <= z <= 16:
            self.fit_mode = False
            self.scale(factor, factor)
            self._emit_zoom()

    def mouseDoubleClickEvent(self, ev):
        if self.fit_mode:
            self.actual_size()
        else:
            self.fit()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.fit_mode:
            self.fit()


class PreviewPanel(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        bar = QHBoxLayout()
        self.title = QLabel("Click a thumbnail to preview")
        self.title.setStyleSheet("font-weight: bold;")
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        # Long labels clip instead of forcing the panel wide, so it can be made narrow
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bar.addWidget(self.title, 1)
        self.zoom_label = QLabel("")
        bar.addWidget(self.zoom_label)
        fit_btn = QPushButton("Fit")
        one_btn = QPushButton("100%")
        for b in (fit_btn, one_btn):
            b.setFixedWidth(46)
            b.setFocusPolicy(Qt.NoFocus)
            bar.addWidget(b)
        lay.addLayout(bar)
        self.view = PreviewView()
        lay.addWidget(self.view, 1)
        self.info = QLabel("")
        self.info.setStyleSheet("color: #9a9a9a;")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.info)
        fit_btn.clicked.connect(self.view.fit)
        one_btn.clicked.connect(self.view.actual_size)
        self.view.zoomChanged.connect(lambda z: self.zoom_label.setText(f"{z * 100:.0f}%"))
        self.current = None

    def show_entry(self, e):
        if e is None:
            self.current = None
            self.view.set_pixmap(None)
            self.title.setText("(empty cell)")
            self.info.setText("")
            self.zoom_label.setText("")
            return
        if self.current and self.current.path == e.path and self.current.mtime_ns == e.mtime_ns:
            return
        self.current = e
        reader = QImageReader(e.path)
        reader.setAutoTransform(True)
        img = reader.read()
        if img.isNull():
            self.view.set_pixmap(None)
            self.title.setText(f"{e.row}  ·  {e.col}")
            self.info.setText(f"Could not load {os.path.basename(e.path)}: {reader.errorString()}")
            return
        self.view.set_pixmap(QPixmap.fromImage(img))
        self.title.setText(f"{e.row}  ·  {e.col}")
        self.info.setText(f"{os.path.basename(e.path)}    {img.width()} × {img.height()}    "
                          f"{e.size / 1024:,.0f} KB")


# --------------------------------------------------------------------------
# Workflow tab: searchable view of the ComfyUI "prompt" metadata
# --------------------------------------------------------------------------


def read_comfy_prompt(path):
    """Return the ComfyUI 'prompt' graph {node_id: {...}} or None.
    PNG: text chunk 'prompt'. WebP/JPEG: ComfyUI stores 'Prompt:{...}' in EXIF."""
    text = QImageReader(path).text("prompt")
    obj = None
    if text:
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
    elif os.path.splitext(path)[1].lower() != ".png":
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return None
        for marker in (b"Prompt:{", b"prompt:{"):
            i = data.find(marker)
            if i >= 0:
                try:
                    obj, _ = json.JSONDecoder().raw_decode(
                        data[i + len(marker) - 1:].decode("utf-8", "ignore"))
                except ValueError:
                    obj = None
                break
    if isinstance(obj, dict) and obj and all(
            isinstance(v, dict) and "class_type" in v for v in obj.values()):
        return obj
    return None


def is_link(v, graph):
    return (isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)
            and v[0] in graph and isinstance(v[1], int))


def value_text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def node_title(node):
    return (node.get("_meta") or {}).get("title") or node["class_type"]


class WrapTable(QTableWidget):
    """Table whose rows grow to fit wrapped text, re-fitting when resized."""

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.resizeRowsToContents()


class WorkflowPanel(QWidget):
    def __init__(self):
        super().__init__()
        self.entry = None
        self.loaded_key = None
        self.graph = {}
        self.cache = {}          # (path, mtime_ns) -> graph or None (small, recent only)
        self.selected_id = None
        self.history = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search nodes — title, type, #id, input name or value  (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        top.addWidget(self.search, 1)
        self.count = QLabel("")
        self.count.setStyleSheet("color: #9a9a9a;")
        top.addWidget(self.count)
        lay.addLayout(top)

        self.message = QLabel("")
        self.message.setStyleSheet("color: #9a9a9a; padding: 12px;")
        self.message.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.message)

        self.split = QSplitter(Qt.Vertical)
        self.nodes = QTreeWidget()
        self.nodes.setColumnCount(3)
        self.nodes.setHeaderLabels(["ID", "Title", "Type"])
        self.nodes.setRootIsDecorated(False)
        self.nodes.setUniformRowHeights(True)
        self.nodes.setAlternatingRowColors(True)
        self.nodes.header().setStretchLastSection(True)
        self.nodes.setColumnWidth(0, 70)
        self.nodes.setColumnWidth(1, 260)
        self.nodes.currentItemChanged.connect(self._on_node_selected)
        self.split.addWidget(self.nodes)

        detail = QWidget()
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(0, 4, 0, 0)
        hdr = QHBoxLayout()
        self.back_btn = QPushButton("◀ Back")
        self.back_btn.setFixedWidth(70)
        self.back_btn.setEnabled(False)
        self.back_btn.clicked.connect(self._go_back)
        hdr.addWidget(self.back_btn)
        self.node_title = QLabel("")
        self.node_title.setStyleSheet("font-weight: bold;")
        self.node_title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        hdr.addWidget(self.node_title, 1)
        dl.addLayout(hdr)
        self.inputs = WrapTable(0, 2)
        self.inputs.setHorizontalHeaderLabels(["Input", "Value"])
        self.inputs.verticalHeader().setVisible(False)
        self.inputs.horizontalHeader().setStretchLastSection(True)
        self.inputs.setColumnWidth(0, 150)
        self.inputs.setWordWrap(True)
        self.inputs.setEditTriggers(QTableWidget.NoEditTriggers)
        self.inputs.setSelectionBehavior(QTableWidget.SelectRows)
        self.inputs.setVerticalScrollMode(QTableWidget.ScrollPerPixel)
        self.inputs.itemClicked.connect(self._on_input_clicked)
        self.inputs.setContextMenuPolicy(Qt.ActionsContextMenu)
        copy_act = QAction("Copy value", self.inputs)
        copy_act.setShortcut(QKeySequence.Copy)
        copy_act.setShortcutContext(Qt.WidgetShortcut)
        copy_act.triggered.connect(self._copy_value)
        self.inputs.addAction(copy_act)
        dl.addWidget(self.inputs, 1)
        self.split.addWidget(detail)
        self.split.setSizes([300, 400])
        lay.addWidget(self.split, 1)
        self._show_message("Select an image to see its workflow")

    # ---- loading ----
    def set_entry(self, e):
        self.entry = e
        if self.isVisible():
            self._load()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._load()

    def _load(self):
        e = self.entry
        key = (e.path, e.mtime_ns) if e else None
        if key == self.loaded_key:
            return
        self.loaded_key = key
        if e is None:
            self.graph = {}
            self._show_message("Empty cell — no image here")
            return
        if key not in self.cache:
            if len(self.cache) > 30:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = read_comfy_prompt(e.path)
        graph = self.cache[key]
        if not graph:
            self.graph = {}
            self._show_message("No ComfyUI metadata in this image")
            return
        self.graph = graph
        self.message.hide()
        self.split.show()
        self._fill_nodes()

    def _show_message(self, text):
        self.message.setText(text)
        self.message.show()
        self.split.hide()
        self.count.setText("")

    def _fill_nodes(self):
        keep = self.selected_id
        self.nodes.blockSignals(True)
        self.nodes.clear()
        items = []
        for nid in sorted(self.graph, key=natural_key):
            node = self.graph[nid]
            it = QTreeWidgetItem([f"#{nid}", node_title(node), node["class_type"]])
            it.setData(0, Qt.UserRole, nid)
            parts = [f"#{nid}", nid, node_title(node), node["class_type"]]
            for name, v in (node.get("inputs") or {}).items():
                parts.append(name)
                if not is_link(v, self.graph):
                    parts.append(value_text(v))
            it.setData(1, Qt.UserRole, "\n".join(parts).lower())
            items.append(it)
        self.nodes.addTopLevelItems(items)
        self.nodes.blockSignals(False)
        self._apply_filter()
        if keep and keep in self.graph:
            self._select_node(keep, record=False)
        else:
            self.node_title.setText("Select a node" if keep is None
                                    else f"Node #{keep} is not in this image")
            self.inputs.setRowCount(0)

    # ---- filtering ----
    def _terms(self):
        return [t for t in self.search.text().lower().split() if t]

    def _apply_filter(self):
        terms = self._terms()
        shown = 0
        for i in range(self.nodes.topLevelItemCount()):
            it = self.nodes.topLevelItem(i)
            hay = it.data(1, Qt.UserRole)
            hide = bool(terms) and not all(t in hay for t in terms)
            it.setHidden(hide)
            shown += not hide
        total = self.nodes.topLevelItemCount()
        self.count.setText(f"{total} nodes" if not terms else f"{shown} of {total} nodes")
        if self.selected_id in self.graph:
            self._show_inputs(self.selected_id)   # refresh match highlighting

    # ---- node detail ----
    def _item_for(self, nid):
        for i in range(self.nodes.topLevelItemCount()):
            it = self.nodes.topLevelItem(i)
            if it.data(0, Qt.UserRole) == nid:
                return it
        return None

    def _select_node(self, nid, record=True):
        it = self._item_for(nid)
        if it is None:
            return
        if it.isHidden() and record:   # jumping to a node the search hides: clear search
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            self._apply_filter()
        if record and self.selected_id and self.selected_id != nid:
            self.history.append(self.selected_id)
            self.back_btn.setEnabled(True)
        self.nodes.blockSignals(True)
        self.nodes.setCurrentItem(it)
        self.nodes.blockSignals(False)
        self.nodes.scrollToItem(it)
        self.selected_id = nid
        self._show_inputs(nid)

    def _on_node_selected(self, cur, _prev):
        if cur is not None:
            self._select_node(cur.data(0, Qt.UserRole))

    def _go_back(self):
        while self.history:
            nid = self.history.pop()
            if nid in self.graph:
                self._select_node(nid, record=False)
                break
        self.back_btn.setEnabled(bool(self.history))

    def _show_inputs(self, nid):
        node = self.graph[nid]
        self.node_title.setText(f"#{nid}  ·  {node_title(node)}  ·  {node['class_type']}")
        terms = self._terms()
        inputs = node.get("inputs") or {}
        self.inputs.setRowCount(len(inputs))
        for r, (name, v) in enumerate(inputs.items()):
            name_item = QTableWidgetItem(name)
            if is_link(v, self.graph):
                src = self.graph[v[0]]
                text = f"← #{v[0]}  {node_title(src)}"
                if v[1]:
                    text += f"  (output {v[1]})"
                lits = [x for x in (src.get("inputs") or {}).values() if not is_link(x, self.graph)]
                if len(lits) == 1:      # e.g. a primitive / string node: show its value
                    preview = value_text(lits[0])
                    text += f"\n    = {preview[:300]}{'…' if len(preview) > 300 else ''}"
                val_item = QTableWidgetItem(text)
                val_item.setData(Qt.UserRole, v[0])
                val_item.setForeground(ACCENT)
                val_item.setToolTip(f"Click to go to node #{v[0]}")
                copy_text = text
            else:
                copy_text = value_text(v)
                val_item = QTableWidgetItem(copy_text)
            val_item.setData(Qt.UserRole + 1, copy_text)
            if terms and any(t in name.lower() or t in copy_text.lower() for t in terms):
                for item in (name_item, val_item):
                    item.setBackground(QColor(70, 62, 25))
            self.inputs.setItem(r, 0, name_item)
            self.inputs.setItem(r, 1, val_item)
        self.inputs.resizeRowsToContents()

    def _on_input_clicked(self, item):
        target = item.data(Qt.UserRole) if item.column() == 1 else None
        if target and target in self.graph:
            self._select_node(target)

    def _copy_value(self):
        row = self.inputs.currentRow()
        if row >= 0 and self.inputs.item(row, 1):
            QApplication.clipboard().setText(self.inputs.item(row, 1).data(Qt.UserRole + 1))

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(self, start_folder=None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.settings = QSettings("ImageGridGallery", "ImageGridGallery")
        self.folder = None
        self.known = {}        # path -> Entry currently shown
        self.candidates = {}   # path -> (mtime_ns, size) seen once, waiting to settle
        self.unmatched = 0

        self.model = GridModel()
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegate(CellDelegate(self.table))
        self.table.setShowGrid(False)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.setSelectionBehavior(QTableView.SelectItems)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.setHorizontalScrollMode(QTableView.ScrollPerPixel)
        self.table.setVerticalScrollMode(QTableView.ScrollPerPixel)
        self.table.setCornerButtonEnabled(False)
        self.table.setHorizontalHeader(WrapHeader(Qt.Horizontal, self.table))
        self.table.setVerticalHeader(WrapHeader(Qt.Vertical, self.table))

        # Hidden rows: remembered per folder by row name; re-applied whenever rows change
        self.hidden_rows = set()
        for sig in (self.model.modelReset, self.model.rowsInserted, self.model.rowsRemoved):
            sig.connect(lambda *a: self._apply_hidden())
        vh = self.table.verticalHeader()
        vh.setContextMenuPolicy(Qt.CustomContextMenu)
        vh.customContextMenuRequested.connect(
            lambda pos: self._row_menu(vh.logicalIndexAt(pos), vh.mapToGlobal(pos)))
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(
            lambda pos: self._row_menu(self.table.indexAt(pos).row(),
                                       self.table.viewport().mapToGlobal(pos)))
        hide_act = QAction("Hide current row", self.table)
        hide_act.setShortcut(QKeySequence("H"))
        hide_act.setShortcutContext(Qt.WidgetShortcut)
        hide_act.triggered.connect(lambda: self.table.currentIndex().isValid() and self.hide_row(
            self.model.rows[self.table.currentIndex().row()]))
        self.table.addAction(hide_act)
        self.table.selectionModel().currentChanged.connect(self._on_current)
        for sb in (self.table.verticalScrollBar(), self.table.horizontalScrollBar()):
            sb.valueChanged.connect(self.model.cancel_pending)

        self.preview = PreviewPanel()
        self.workflow = WorkflowPanel()
        self.tabs = QTabWidget()
        self.tabs.addTab(self.preview, "Preview")
        self.tabs.addTab(self.workflow, "Workflow")
        self.tabs.setCurrentIndex(self.settings.value("tab", 0, type=int))
        self.tabs.currentChanged.connect(lambda i: self.settings.setValue("tab", i))
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.addWidget(self.table)
        self.splitter.addWidget(self.tabs)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.setCentralWidget(self.splitter)

        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)
        open_act = QAction("Open Folder…", self)
        open_act.setShortcut(QKeySequence.Open)
        open_act.triggered.connect(self.choose_folder)
        tb.addAction(open_act)
        refresh_act = QAction("Refresh", self)
        refresh_act.setShortcut(QKeySequence.Refresh)
        refresh_act.triggered.connect(lambda: self.open_folder(self.folder) if self.folder else None)
        tb.addAction(refresh_act)
        find_act = QAction("Search workflow", self)
        find_act.setShortcut(QKeySequence.Find)
        find_act.triggered.connect(self._focus_workflow_search)
        self.addAction(find_act)
        tb.addSeparator()
        self.watch_box = QCheckBox("Watch for new images")
        self.watch_box.setChecked(self.settings.value("watch", True, type=bool))
        self.watch_box.toggled.connect(self._on_watch_toggled)
        tb.addWidget(self.watch_box)
        tb.addSeparator()
        tb.addWidget(QLabel(" Thumbnail size "))
        self.size_slider = QSlider(Qt.Horizontal)
        self.size_slider.setRange(80, THUMB_MAX)
        self.size_slider.setFixedWidth(180)
        self.size_slider.setValue(self.settings.value("thumb_size", 180, type=int))
        self.size_slider.valueChanged.connect(self._apply_cell_size)
        tb.addWidget(self.size_slider)
        tb.addSeparator()
        self.hidden_btn = QToolButton()
        self.hidden_btn.setPopupMode(QToolButton.InstantPopup)
        self.hidden_menu = QMenu(self.hidden_btn)
        self.hidden_menu.aboutToShow.connect(self._fill_hidden_menu)
        self.hidden_btn.setMenu(self.hidden_menu)
        self.hidden_btn.setText("Hidden rows (0)")
        self.hidden_btn.setEnabled(False)
        tb.addWidget(self.hidden_btn)
        self._apply_cell_size(self.size_slider.value())

        # Live watching: the file-system watcher triggers a quick rescan; files must keep
        # the same size/time across two looks (about a second apart) before they are shown,
        # so images still being written by ComfyUI aren't loaded half-finished.
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda _: self.rescan_soon.start())
        self.rescan_soon = QTimer(self, singleShot=True, interval=300)
        self.rescan_soon.timeout.connect(self.rescan)
        self.settle_timer = QTimer(self, singleShot=True, interval=1000)
        self.settle_timer.timeout.connect(self.rescan)
        self.backup_poll = QTimer(self, interval=5000)   # in case a change notification is missed
        self.backup_poll.timeout.connect(self.rescan)

        geo = self.settings.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self.resize(1500, 900)
        # "preview_right" key: older saved layouts had the panels the other way round
        split = self.settings.value("splitter_preview_right")
        if split is not None:
            self.splitter.restoreState(split)
        else:
            self.splitter.setSizes([900, 600])

        folder = start_folder or self.settings.value("last_folder", "")
        if folder and os.path.isdir(folder):
            self.open_folder(folder)
        else:
            self._update_status()

    # ---- folder handling ----
    def choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Open image folder",
                                             self.folder or self.settings.value("last_folder", ""))
        if d:
            self.open_folder(d)

    def open_folder(self, folder):
        folder = os.path.normpath(folder)
        if self.watcher.directories():
            self.watcher.removePaths(self.watcher.directories())
        self.folder = folder
        self.settings.setValue("last_folder", folder)
        entries, self.unmatched = scan_folder(folder)
        self.known = entries
        self.candidates = {}
        self.hidden_rows = set(self._hidden_store().get(folder.lower(), []))
        self.model.load(entries.values())
        self.preview.show_entry(None)
        self.preview.title.setText("Click a thumbnail to preview")
        self.setWindowTitle(f"{APP_NAME} — {folder}")
        self._on_watch_toggled(self.watch_box.isChecked())
        first = next((i for i, r in enumerate(self.model.rows) if r not in self.hidden_rows), None)
        if first is not None and self.model.columnCount():
            self.table.setCurrentIndex(self.model.index(first, 0))
        self.table.setFocus()
        self._update_status()

    def rescan(self):
        if not self.folder:
            return
        current, self.unmatched = scan_folder(self.folder)
        for path in [p for p in self.known if p not in current]:
            del self.known[path]
            self.model.remove_path(path)
        waiting = False
        for path, e in current.items():
            old = self.known.get(path)
            if old and (old.mtime_ns, old.size) == (e.mtime_ns, e.size):
                continue
            sig = (e.mtime_ns, e.size)
            if self.candidates.get(path) == sig and e.size > 0:
                del self.candidates[path]
                self.known[path] = e
                idx = self.model.upsert(e)
                cur = self.table.currentIndex()
                if cur.isValid() and cur == idx:
                    self._on_current(cur, cur)
            else:
                self.candidates[path] = sig
                waiting = True
        self.candidates = {p: s for p, s in self.candidates.items() if p in current}
        if waiting:
            self.settle_timer.start()
        self._update_status()

    def _on_watch_toggled(self, on):
        self.settings.setValue("watch", on)
        if self.watcher.directories():
            self.watcher.removePaths(self.watcher.directories())
        if on and self.folder:
            self.watcher.addPath(self.folder)
            self.backup_poll.start()
            self.rescan_soon.start()
        else:
            self.backup_poll.stop()
        self._update_status()

    # ---- hidden rows ----
    def _hidden_store(self):
        try:
            return json.loads(self.settings.value("hidden_rows", "{}"))
        except (TypeError, ValueError):
            return {}

    def _save_hidden(self):
        if not self.folder:
            return
        store = self._hidden_store()
        if self.hidden_rows:
            store[self.folder.lower()] = sorted(self.hidden_rows)
        else:
            store.pop(self.folder.lower(), None)
        self.settings.setValue("hidden_rows", json.dumps(store))

    def _apply_hidden(self):
        for i, name in enumerate(self.model.rows):
            self.table.setRowHidden(i, name in self.hidden_rows)
        n = sum(1 for r in self.model.rows if r in self.hidden_rows)
        self.hidden_btn.setText(f"Hidden rows ({n})")
        self.hidden_btn.setEnabled(n > 0)
        self._update_status()

    def hide_row(self, name):
        cur = self.table.currentIndex()
        self.hidden_rows.add(name)
        self._save_hidden()
        self._apply_hidden()
        if cur.isValid() and self.model.rows[cur.row()] == name:
            # move the selection to the nearest visible row (below first, then above)
            rows = self.model.rows
            order = list(range(cur.row() + 1, len(rows))) + list(range(cur.row() - 1, -1, -1))
            nxt = next((i for i in order if rows[i] not in self.hidden_rows), None)
            if nxt is None:
                self.table.setCurrentIndex(QModelIndex())
            else:
                self.table.setCurrentIndex(self.model.index(nxt, cur.column()))

    def show_rows(self, names):
        self.hidden_rows -= set(names)
        self._save_hidden()
        self._apply_hidden()

    def _row_menu(self, row, global_pos):
        menu = QMenu(self)
        if 0 <= row < len(self.model.rows):
            name = self.model.rows[row]
            menu.addAction(f"Hide row “{name}”\tH", lambda: self.hide_row(name))
        present = [r for r in self.model.rows if r in self.hidden_rows]
        if present:
            menu.addSeparator()
            menu.addAction(f"Show all hidden rows ({len(present)})", lambda: self.show_rows(present))
        if not menu.isEmpty():
            menu.exec(global_pos)

    def _fill_hidden_menu(self):
        self.hidden_menu.clear()
        present = [r for r in self.model.rows if r in self.hidden_rows]
        if not present:
            return
        self.hidden_menu.addAction("Show all", lambda: self.show_rows(present))
        self.hidden_menu.addSeparator()
        for name in present:
            self.hidden_menu.addAction(f"Show “{name}”", lambda n=name: self.show_rows([n]))

    # ---- view ----
    def _apply_cell_size(self, v):
        self.settings.setValue("thumb_size", v)
        self.table.horizontalHeader().setDefaultSectionSize(v)
        self.table.verticalHeader().setDefaultSectionSize(v)

    def _on_current(self, cur, _prev):
        e = cur.data(GridModel.EntryRole) if cur.isValid() else None
        self.table.verticalHeader().set_current(cur.row() if cur.isValid() else -1)
        self.table.horizontalHeader().set_current(cur.column() if cur.isValid() else -1)
        self.preview.show_entry(e)
        self.workflow.set_entry(e)
        if e is None and cur.isValid():
            self.preview.title.setText(f"{self.model.rows[cur.row()]}  ·  "
                                       f"{self.model.cols[cur.column()]}  (empty)")

    def _update_status(self):
        if not self.folder:
            self.statusBar().showMessage("Open a folder to begin (Ctrl+O)")
            return
        m = self.model
        filled = len(m.cells)
        total = len(m.rows) * len(m.cols)
        parts = [f"{len(m.rows)} rows × {len(m.cols)} columns",
                 f"{filled} of {total} cells filled"]
        dup = len(self.known) - filled
        if dup > 0:
            parts.append(f"{dup} hidden (same cell as a newer image)")
        n_hidden = sum(1 for r in m.rows if r in self.hidden_rows)
        if n_hidden:
            parts.append(f"{n_hidden} rows hidden")
        if self.unmatched:
            parts.append(f"{self.unmatched} images don't match ROW___COLUMN___ID")
        if self.candidates:
            parts.append(f"{len(self.candidates)} new image(s) settling…")
        parts.append("watching" if self.watch_box.isChecked() else "not watching")
        self.statusBar().showMessage("    ·    ".join(parts))

    def _focus_workflow_search(self):
        self.tabs.setCurrentWidget(self.workflow)
        self.workflow.focus_search()

    def closeEvent(self, ev):
        self.model.cancel_pending()
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("splitter_preview_right", self.splitter.saveState())
        super().closeEvent(ev)


def dark_palette(app):
    app.setStyle("Fusion")
    pal = QPalette()
    base, text = QColor(30, 30, 30), QColor(220, 220, 220)
    pal.setColor(QPalette.Window, QColor(37, 37, 38))
    pal.setColor(QPalette.WindowText, text)
    pal.setColor(QPalette.Base, base)
    pal.setColor(QPalette.AlternateBase, QColor(45, 45, 45))
    pal.setColor(QPalette.Text, text)
    pal.setColor(QPalette.Button, QColor(50, 50, 52))
    pal.setColor(QPalette.ButtonText, text)
    pal.setColor(QPalette.Highlight, ACCENT)
    pal.setColor(QPalette.HighlightedText, QColor(0, 0, 0))
    pal.setColor(QPalette.ToolTipBase, QColor(50, 50, 52))
    pal.setColor(QPalette.ToolTipText, text)
    app.setPalette(pal)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("ImageGridGallery")
    app.setOrganizationName("ImageGridGallery")
    dark_palette(app)
    start = sys.argv[1] if len(sys.argv) > 1 else None
    w = MainWindow(start)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
