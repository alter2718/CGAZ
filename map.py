"""CGAZ interactive region selector -> merged outline PNG exporter.

程序流程
--------
1. 加载 ``ADM1`` / ``ADM2`` shapefile（geoBoundaries CGAZ，自动从脚本目录
   的 ``ADM1``、``ADM2`` 文件夹查找）。
2. 阶段 1：在地图上粗选若干 ADM1；左键单击勾选，右键拖动可快速框选。
3. 点击“继续选择 ADM2”后，在所选 ADM1 范围内勾选 ADM2（地图点击、右键
   框选、右侧勾选树均可）。
4. 点击“导出总轮廓 PNG…”，选择分辨率、配色、填充/透明度、背景与轮廓
   线宽，导出所选 ADM2 并集的总轮廓曲线。

左侧列表按 “序号 / ADM0 国家 / ADM1 一级行政区 / ADM2 二级行政区”
显示当前已选区块；地图上的数字徽标与列表序号一一对应，导出的 PNG 中
不包含任何序号。
"""

from __future__ import annotations

import os
import shutil
import sys
import time
import traceback
from datetime import datetime

import numpy as np

from PyQt5.QtCore import (
    QByteArray,
    QPoint,
    QRect,
    QRectF,
    QSettings,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
)
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QShortcut,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyleFactory,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from export_png import (
    BACKGROUNDS,
    OUTPUT_PALETTES,
    RESOLUTION_PRESETS,
    compute_union,
    image_to_png_bytes,
    palette_colors,
    polygon_components,
    project_union_to_world,
    render_outline_image,
    render_preview_image,
)
from geo_model import LoadCancelled, load_model, resolve_data_paths
from map_canvas import MapCanvas
from download_data import (
    CGAZ_ITEMS,
    TOTAL_DOWNLOAD_BYTES,
    DownloadCancelled,
    download_cgaz,
    format_size,
)

APP_ORG = "GeoSelectionMap"
APP_SETTINGS = "CGAZSelector"
APP_TITLE = "CGAZ 行政区交互选区 → 轮廓 PNG"


def _runtime_dir() -> str:
    """Directory of the script, or of the executable when frozen."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


SCRIPT_DIR = _runtime_dir()
# When packaged as bin\CGAZMap.exe the data lives one level above bin.
_DATA_ROOTS = [SCRIPT_DIR]
if getattr(sys, "frozen", False):
    _DATA_ROOTS.append(os.path.dirname(SCRIPT_DIR))
_OUTPUT_BASE = os.path.dirname(SCRIPT_DIR) if getattr(sys, "frozen", False) else SCRIPT_DIR
OUTPUT_DIR = os.path.join(_OUTPUT_BASE, "output")

# Keep detached worker threads alive until they finish.
_PENDING_THREADS: set = set()


# ---------------------------------------------------------------------------
# Classic (Windows 95 / VC++ 6.0 era) application style
# ---------------------------------------------------------------------------
APP_QSS = """
QTableWidget { gridline-color: #808080; }
QHeaderView::section { padding: 2px 4px; }
QLabel#Hint, QLabel#Muted { color: #404040; }
QLabel#StageChip { color: #000080; font-weight: bold; }
QStatusBar { background: #C0C0C0; }
QStatusBar QLabel { color: #000000; }
QToolTip { background: #FFFFE1; color: #000000; border: 1px solid #000000;
    padding: 2px 4px; }
"""


def _apply_classic_theme(app: QApplication) -> None:
    """Switch to the Qt 'Windows' (Win95/98) style with the classic grey
    palette and the system default font at a compact 8pt size."""
    style = QStyleFactory.create("Windows")
    if style is not None:
        app.setStyle(style)

    palette = QPalette()
    palette.setColor(QPalette.Window, QColor("#C0C0C0"))
    palette.setColor(QPalette.WindowText, QColor("#000000"))
    palette.setColor(QPalette.Base, QColor("#FFFFFF"))
    palette.setColor(QPalette.AlternateBase, QColor("#FFFFFF"))
    palette.setColor(QPalette.ToolTipBase, QColor("#FFFFE1"))
    palette.setColor(QPalette.ToolTipText, QColor("#000000"))
    palette.setColor(QPalette.Text, QColor("#000000"))
    palette.setColor(QPalette.Button, QColor("#C0C0C0"))
    palette.setColor(QPalette.ButtonText, QColor("#000000"))
    palette.setColor(QPalette.BrightText, QColor("#FFFFFF"))
    palette.setColor(QPalette.Highlight, QColor("#000080"))
    palette.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    palette.setColor(QPalette.Link, QColor("#000080"))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#808080"))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor("#808080"))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#808080"))
    palette.setColor(QPalette.Disabled, QPalette.HighlightedText, QColor("#808080"))
    app.setPalette(palette)

    default_font = QFont(app.font())
    default_font.setPointSize(8)
    app.setFont(default_font)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _format_coord(lon: float, lat: float) -> str:
    lon = ((lon + 180.0) % 360.0) - 180.0
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"{abs(lat):.2f}°{ns} {abs(lon):.2f}°{ew}"


def _make_app_icon() -> QIcon:
    """Square, classic-looking 16x16 style icon."""
    pixmap = QPixmap(32, 32)
    pixmap.fill(QColor("#C0C0C0"))
    painter = QPainter(pixmap)
    painter.fillRect(QRectF(0, 0, 32, 32), QColor("#C0C0C0"))
    painter.setPen(QPen(QColor("#000000"), 1))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(QRectF(1, 1, 30, 30))
    painter.fillRect(QRectF(4, 4, 24, 24), QColor("#FFFFFF"))
    painter.setPen(QPen(QColor("#000080"), 1))
    painter.drawRect(QRectF(4, 4, 24, 24))
    painter.drawLine(16, 5, 16, 27)
    painter.drawLine(5, 16, 27, 16)
    painter.drawEllipse(QRectF(8, 5, 16, 22))
    painter.drawEllipse(QRectF(5, 10, 22, 12))
    painter.end()
    return QIcon(pixmap)


# ---------------------------------------------------------------------------
# Worker threads
# ---------------------------------------------------------------------------
class LoadThread(QThread):
    progress = pyqtSignal(str, int)
    loaded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, adm1_path: str, adm2_path: str, parent=None):
        super().__init__(parent)
        self.adm1_path = adm1_path
        self.adm2_path = adm2_path
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            model = load_model(
                self.adm1_path,
                self.adm2_path,
                progress=lambda message, fraction: self.progress.emit(message, int(fraction * 100)),
                cancelled=lambda: self._cancel,
            )
            self.loaded.emit(model)
        except LoadCancelled:
            return
        except Exception:
            self.failed.emit(traceback.format_exc())


class UnionThread(QThread):
    unionReady = pyqtSignal(object)   # (union_world, component_count)
    failed = pyqtSignal(str)

    def __init__(self, geometries, parent=None):
        super().__init__(parent)
        self._geometries = list(geometries)

    def run(self) -> None:
        try:
            union = compute_union(self._geometries)
            world = project_union_to_world(union)
            count = len(polygon_components(world))
            self.unionReady.emit((world, count))
        except Exception:
            self.failed.emit(traceback.format_exc())


class RenderThread(QThread):
    renderReady = pyqtSignal(object)  # PNG bytes
    failed = pyqtSignal(str)

    def __init__(self, union_world, width, height, colors, fill, fill_alpha,
                 line_width, background, smooth_px=0.0, parent=None):
        super().__init__(parent)
        self._union_world = union_world
        self._width = width
        self._height = height
        self._colors = colors
        self._fill = fill
        self._fill_alpha = fill_alpha
        self._line_width = line_width
        self._background = background
        self._smooth_px = smooth_px

    def run(self) -> None:
        try:
            image = render_outline_image(
                self._union_world,
                self._width,
                self._height,
                colors=self._colors,
                fill=self._fill,
                fill_alpha=self._fill_alpha,
                line_width_px=self._line_width,
                background_color=self._background,
                smooth_px=self._smooth_px,
            )
            self.renderReady.emit(image_to_png_bytes(image))
        except Exception:
            self.failed.emit(traceback.format_exc())


class DownloadThread(QThread):
    """Download + extract the official geoBoundaries CGAZ archives."""

    progress = pyqtSignal(str, int)
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, target_root: str, parent=None):
        super().__init__(parent)
        self.target_root = target_root
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            paths = download_cgaz(
                self.target_root,
                progress=lambda message, fraction: self.progress.emit(
                    message, int(fraction * 100)
                ),
                cancelled=lambda: self._cancel,
            )
            self.finished_ok.emit(paths)
        except DownloadCancelled:
            return
        except Exception:
            self.failed.emit(traceback.format_exc())


# ---------------------------------------------------------------------------
# Loading page
# ---------------------------------------------------------------------------
class LoadingPage(QWidget):
    chooseFilesRequested = pyqtSignal()
    downloadRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        box = QGroupBox("数据加载")
        box.setFixedWidth(480)
        box.setMinimumHeight(240)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(12, 14, 12, 10)
        layout.setSpacing(8)

        self._title = QLabel("正在加载行政边界数据")
        title_font = QFont(self._title.font())
        title_font.setBold(True)
        title_font.setPointSize(9)
        self._title.setFont(title_font)
        self._subtitle = QLabel("正在读取 ADM1 / ADM2 shapefile，首次加载约 10 秒。")
        self._subtitle.setObjectName("Muted")
        self._subtitle.setWordWrap(True)
        self._subtitle.setFixedWidth(430)
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setTextVisible(False)
        self._progress.setFixedHeight(14)
        self._detail = QLabel("准备中…")
        self._detail.setObjectName("Muted")
        self._detail.setWordWrap(True)
        self._detail.setFixedWidth(430)
        self._choose_btn = QPushButton("手动选择数据文件…")
        self._choose_btn.clicked.connect(self.chooseFilesRequested)
        self._download_btn = QPushButton("自动下载官方数据（约 250 MB）")
        self._download_btn.clicked.connect(self.downloadRequested)
        self._source_note = QLabel("数据来源：geoBoundaries CGAZ · CC BY 4.0（需署名）")
        self._source_note.setObjectName("Muted")
        self._source_note.setFixedWidth(440)
        self._source_note.setWordWrap(False)

        layout.addWidget(self._title)
        layout.addWidget(self._subtitle)
        layout.addSpacing(4)
        layout.addWidget(self._progress)
        layout.addWidget(self._detail)
        layout.addSpacing(2)
        button_row = QHBoxLayout()
        button_row.setSpacing(6)
        button_row.addWidget(self._download_btn)
        button_row.addWidget(self._choose_btn)
        button_row.addStretch(1)
        layout.addLayout(button_row)
        layout.addWidget(self._source_note)

        root.addStretch(1)
        root.addWidget(box, 0, Qt.AlignHCenter)
        root.addStretch(1)

    def show_loading(self) -> None:
        self._title.setText("正在加载行政边界数据")
        self._title.setStyleSheet("")
        self._subtitle.setText("正在读取 ADM1 / ADM2 shapefile，首次加载约 10 秒。")
        self._progress.show()
        self._progress.setValue(0)
        self._detail.setStyleSheet("")
        self._detail.setText("准备中…")

    def set_progress(self, message: str, percent: int) -> None:
        self._progress.show()
        self._progress.setValue(max(0, min(100, int(percent))))
        self._detail.setText(message)

    def show_error(self, message: str) -> None:
        self._title.setText("无法加载地图数据")
        self._progress.hide()
        self._subtitle.setText(
            "未找到 ADM1 / ADM2 数据：可点击「自动下载官方数据」从 "
            "geoBoundaries 官方仓库下载（约 250 MB），或手动选择 .shp 文件。"
        )
        self._detail.setStyleSheet("color:#800000;")
        self._detail.setText(message)


# ---------------------------------------------------------------------------
# Preview widgets for the export dialog
# ---------------------------------------------------------------------------
class CheckerboardPreview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 320)
        self._pixmap: QPixmap | None = None
        self._message = "正在准备预览…"

    def set_pixmap(self, pixmap: QPixmap) -> None:
        self._pixmap = pixmap
        self._message = ""
        self.update()

    def set_message(self, text: str) -> None:
        self._pixmap = None
        self._message = text
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#C0C0C0"))
        rect = self.rect().adjusted(8, 8, -8, -8)
        if self._pixmap is not None and not self._pixmap.isNull():
            size = QSize(self._pixmap.size())
            size.scale(rect.size(), Qt.KeepAspectRatio)
            target = QRect(0, 0, max(1, size.width()), max(1, size.height()))
            target.moveCenter(rect.center())
            self._paint_checkerboard(painter, target)
            painter.drawPixmap(target, self._pixmap)
        else:
            painter.setPen(QColor("#000000"))
            painter.drawText(self.rect(), Qt.AlignCenter, self._message)
        painter.end()

    @staticmethod
    def _paint_checkerboard(painter: QPainter, rect: QRect) -> None:
        painter.save()
        painter.setClipRect(rect)
        painter.fillRect(rect, QColor("#FFFFFF"))
        tile = 12
        color = QColor("#C0C0C0")
        painter.fillRect(rect, QColor("#FFFFFF"))
        y = rect.top()
        row = 0
        while y < rect.bottom():
            x = rect.left()
            col = 0
            while x < rect.right():
                if (row + col) % 2 == 1:
                    painter.fillRect(x, y, tile, tile, color)
                x += tile
                col += 1
            y += tile
            row += 1
        painter.restore()


class PaletteSwatch(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(22)
        self._colors: list[str] = []

    def set_colors(self, colors) -> None:
        self._colors = list(colors)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        if not self._colors:
            return
        x = 0
        chips = min(len(self._colors), 8)
        width = 26
        gap = 4
        for index in range(chips):
            color = QColor(self._colors[index % len(self._colors)])
            painter.fillRect(QRect(x, 3, width, 16), color)
            painter.setPen(QPen(QColor("#000000"), 1))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(QRect(x, 3, width, 16))
            x += width + gap
        painter.end()


# ---------------------------------------------------------------------------
# Export dialog
# ---------------------------------------------------------------------------
class ExportDialog(QDialog):
    """Classic style export dialog (Win9x/VC++ 6.0 look)."""

    # Old palette names kept for settings written by earlier versions.
    PALETTE_ALIASES = {
        "墨黑（单色）": "黑",
        "深海蓝": "蓝",
        "极光青": "青",
        "熔岩橙": "橙",
        "玫瑰红": "红",
        "森林绿": "绿",
        "薰衣草紫": "紫",
        "彩虹（多色）": "彩虹",
        "自定义颜色": "自定义",
    }

    def __init__(self, model, selected_ids, union_world, component_count,
                 output_dir=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导出总轮廓 PNG")
        self.setModal(True)
        self.resize(940, 620)
        self.setMinimumSize(860, 560)
        self.model = model
        self.selected_ids = list(selected_ids)
        self.union_world = union_world
        self.component_count = int(component_count)
        self.settings = QSettings(APP_ORG, APP_SETTINGS)
        self._output_dir = output_dir or OUTPUT_DIR
        self.exported_path = ""
        self._custom_color = "#1F2937"
        self._render_thread: RenderThread | None = None
        self._rendering = False
        self._pending_path = ""
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(200)
        self._preview_timer.timeout.connect(self._update_preview)

        self._build_ui()
        self._load_defaults()
        self._apply_resolution_preset()
        self._update_palette_swatch()
        QTimer.singleShot(0, self._update_preview)

    # -- UI ------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 8)
        root.setSpacing(6)

        header = QHBoxLayout()
        title = QLabel(f"已选 {len(self.selected_ids)} 个 ADM2 区块")
        title_font = QFont(title.font())
        title_font.setBold(True)
        title_font.setPointSize(9)
        title.setFont(title_font)
        self.component_label = QLabel(f"连通轮廓：{self.component_count} 块")
        self.component_label.setObjectName("Muted")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.component_label)
        root.addLayout(header)

        content = QHBoxLayout()
        content.setSpacing(6)

        options_group = QGroupBox("输出设置")
        options_group.setFixedWidth(380)
        opts = QVBoxLayout(options_group)
        opts.setContentsMargins(10, 12, 10, 8)
        opts.setSpacing(6)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(5)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        self.resolution_combo = QComboBox()
        for name, _, _ in RESOLUTION_PRESETS:
            self.resolution_combo.addItem(name)
        self.resolution_combo.currentIndexChanged.connect(self._on_resolution_changed)
        form.addRow("分辨率", self.resolution_combo)

        size_widget = QWidget()
        size_row = QHBoxLayout(size_widget)
        size_row.setContentsMargins(0, 0, 0, 0)
        size_row.setSpacing(4)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(64, 16384)
        self.width_spin.setSuffix(" px")
        self.height_spin = QSpinBox()
        self.height_spin.setRange(64, 16384)
        self.height_spin.setSuffix(" px")
        size_row.addWidget(self.width_spin, 1)
        size_row.addWidget(QLabel("×"))
        size_row.addWidget(self.height_spin, 1)
        form.addRow("像素尺寸", size_widget)
        self.width_spin.valueChanged.connect(self._schedule_preview)
        self.height_spin.valueChanged.connect(self._schedule_preview)

        self.palette_combo = QComboBox()
        for name, _ in OUTPUT_PALETTES:
            self.palette_combo.addItem(name)
        self.palette_combo.currentIndexChanged.connect(self._on_palette_changed)
        form.addRow("颜色系统", self.palette_combo)
        self.palette_swatch = PaletteSwatch()
        form.addRow("", self.palette_swatch)
        self.custom_color_btn = QPushButton("自定义颜色…")
        self.custom_color_btn.clicked.connect(self._choose_custom_color)
        form.addRow("", self.custom_color_btn)

        self.fill_check = QCheckBox("填充（保留透明通道）")
        self.fill_check.setChecked(True)
        self.fill_check.toggled.connect(self._on_fill_toggled)
        form.addRow("", self.fill_check)

        alpha_widget = QWidget()
        alpha_row = QHBoxLayout(alpha_widget)
        alpha_row.setContentsMargins(0, 0, 0, 0)
        alpha_row.setSpacing(4)
        self.alpha_slider = QSlider(Qt.Horizontal)
        self.alpha_slider.setRange(0, 100)
        self.alpha_slider.setValue(60)
        self.alpha_slider.valueChanged.connect(self._on_alpha_changed)
        self.alpha_value = QLabel("60%")
        self.alpha_value.setMinimumWidth(34)
        self.alpha_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        alpha_row.addWidget(self.alpha_slider, 1)
        alpha_row.addWidget(self.alpha_value)
        form.addRow("填充透明度", alpha_widget)

        self.line_spin = QDoubleSpinBox()
        self.line_spin.setRange(0.5, 24.0)
        self.line_spin.setSingleStep(0.5)
        self.line_spin.setValue(3.0)
        self.line_spin.setSuffix(" px")
        self.line_spin.valueChanged.connect(self._schedule_preview)
        form.addRow("轮廓线宽", self.line_spin)

        smooth_widget = QWidget()
        smooth_row = QHBoxLayout(smooth_widget)
        smooth_row.setContentsMargins(0, 0, 0, 0)
        smooth_row.setSpacing(4)
        self.smooth_slider = QSlider(Qt.Horizontal)
        self.smooth_slider.setRange(0, 100)
        self.smooth_slider.setValue(25)
        self.smooth_slider.valueChanged.connect(self._on_smooth_changed)
        self.smooth_value = QLabel("25%")
        self.smooth_value.setMinimumWidth(34)
        self.smooth_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        smooth_row.addWidget(self.smooth_slider, 1)
        smooth_row.addWidget(self.smooth_value)
        form.addRow("轮廓平滑", smooth_widget)

        self.background_combo = QComboBox()
        for name, _ in BACKGROUNDS:
            self.background_combo.addItem(name)
        self.background_combo.currentIndexChanged.connect(self._schedule_preview)
        form.addRow("背景", self.background_combo)

        opts.addLayout(form)
        opts.addStretch(1)
        content.addWidget(options_group)

        preview_group = QGroupBox("实时预览")
        preview_layout = QVBoxLayout(preview_group)
        preview_layout.setContentsMargins(8, 12, 8, 8)
        preview_layout.setSpacing(4)
        preview_header = QHBoxLayout()
        self.preview_size_label = QLabel("")
        self.preview_size_label.setObjectName("Muted")
        preview_header.addStretch(1)
        preview_header.addWidget(self.preview_size_label)
        preview_layout.addLayout(preview_header)
        self.preview = CheckerboardPreview()
        preview_layout.addWidget(self.preview, 1)
        self.preview_note = QLabel("")
        self.preview_note.setObjectName("Muted")
        self.preview_note.setWordWrap(True)
        preview_layout.addWidget(self.preview_note)
        content.addWidget(preview_group, 1)
        root.addLayout(content, 1)

        bottom = QHBoxLayout()
        hint = QLabel("点「导出 PNG…」后弹出 Windows 另存为对话框；导出图不含序号。")
        hint.setObjectName("Muted")
        bottom.addWidget(hint)
        bottom.addStretch(1)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        self.export_btn = QPushButton("导出 PNG…")
        self.export_btn.setDefault(True)
        self.export_btn.clicked.connect(self._start_export)
        bottom.addWidget(self.cancel_btn)
        bottom.addWidget(self.export_btn)
        root.addLayout(bottom)

    # -- defaults / persistence ---------------------------------------
    def _load_defaults(self) -> None:
        palette_name = self.settings.value("export/palette", "蓝", type=str)
        palette_name = self.PALETTE_ALIASES.get(palette_name, palette_name)
        index = self.palette_combo.findText(palette_name)
        if index >= 0:
            self.palette_combo.setCurrentIndex(index)
        self._custom_color = self.settings.value("export/custom_color", "#1F2937", type=str)

        res_index = self.settings.value("export/res_index", 2, type=int)
        if 0 <= res_index < len(RESOLUTION_PRESETS):
            self.resolution_combo.setCurrentIndex(res_index)
        width = self.settings.value("export/width", 3840, type=int)
        height = self.settings.value("export/height", 2160, type=int)
        self.width_spin.setValue(max(64, int(width)))
        self.height_spin.setValue(max(64, int(height)))

        fill = self.settings.value("export/fill", True, type=bool)
        self.fill_check.setChecked(bool(fill))
        alpha = self.settings.value("export/alpha", 60, type=int)
        self.alpha_slider.setValue(max(0, min(100, int(alpha))))
        self.alpha_value.setText(f"{self.alpha_slider.value()}%")
        line_width = self.settings.value("export/line_width", 3.0, type=float)
        self.line_spin.setValue(max(0.5, float(line_width)))
        smooth = self.settings.value("export/smooth", 25, type=int)
        self.smooth_slider.setValue(max(0, min(100, int(smooth))))
        self.smooth_value.setText(f"{self.smooth_slider.value()}%")
        background = self.settings.value("export/background_index", 0, type=int)
        if 0 <= background < self.background_combo.count():
            self.background_combo.setCurrentIndex(background)
        self._on_fill_toggled(self.fill_check.isChecked())

    def _save_settings(self) -> None:
        self.settings.setValue("export/palette", self.palette_combo.currentText())
        self.settings.setValue("export/custom_color", self._custom_color)
        self.settings.setValue("export/res_index", self.resolution_combo.currentIndex())
        self.settings.setValue("export/width", self.width_spin.value())
        self.settings.setValue("export/height", self.height_spin.value())
        self.settings.setValue("export/fill", self.fill_check.isChecked())
        self.settings.setValue("export/alpha", self.alpha_slider.value())
        self.settings.setValue("export/line_width", self.line_spin.value())
        self.settings.setValue("export/smooth", self.smooth_slider.value())
        self.settings.setValue("export/background_index", self.background_combo.currentIndex())
        self.settings.sync()

    def _default_output_path(self) -> str:
        last_dir = self.settings.value("export/last_dir", "", type=str)
        folder = last_dir if last_dir and os.path.isdir(last_dir) else self._output_dir
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception:
            folder = SCRIPT_DIR
        return os.path.join(folder, f"contour_{datetime.now():%Y%m%d_%H%M%S}.png")

    # -- widget state --------------------------------------------------
    def _on_resolution_changed(self, index: int) -> None:
        self._apply_resolution_preset()
        self._schedule_preview()

    def _apply_resolution_preset(self) -> None:
        index = self.resolution_combo.currentIndex()
        custom = index == len(RESOLUTION_PRESETS) - 1
        self.width_spin.setEnabled(custom)
        self.height_spin.setEnabled(custom)
        if not custom:
            _, width, height = RESOLUTION_PRESETS[index]
            self.width_spin.blockSignals(True)
            self.height_spin.blockSignals(True)
            self.width_spin.setValue(width)
            self.height_spin.setValue(height)
            self.width_spin.blockSignals(False)
            self.height_spin.blockSignals(False)
        self._update_preview_labels()

    def _update_preview_labels(self) -> None:
        width, height = self._resolution()
        self.preview_size_label.setText(f"输出 {width} × {height} px")

    def _on_palette_changed(self, index: int) -> None:
        self._update_palette_swatch()
        self._schedule_preview()

    def _update_palette_swatch(self) -> None:
        name = self.palette_combo.currentText()
        colors = palette_colors(name, self._custom_color)
        self.palette_swatch.set_colors(colors)
        is_custom = name == "自定义"
        self.custom_color_btn.setEnabled(is_custom)
        self.custom_color_btn.setText(
            f"颜色：{self._custom_color}" if is_custom else "自定义颜色…"
        )

    def _choose_custom_color(self) -> None:
        color = QColorDialog.getColor(QColor(self._custom_color), self, "选择自定义颜色")
        if not color.isValid():
            return
        self._custom_color = color.name().upper()
        self._update_palette_swatch()
        self._schedule_preview()

    def _on_fill_toggled(self, checked: bool) -> None:
        self.alpha_slider.setEnabled(checked)
        self.alpha_value.setEnabled(checked)
        self._schedule_preview()

    def _on_alpha_changed(self, value: int) -> None:
        self.alpha_value.setText(f"{value}%")
        self._schedule_preview()

    def _on_smooth_changed(self, value: int) -> None:
        self.smooth_value.setText(f"{value}%")
        self._schedule_preview()

    # -- preview -------------------------------------------------------
    def _schedule_preview(self) -> None:
        if self.union_world is not None:
            self.preview_note.setText("正在更新预览…")
            self._preview_timer.start()

    def _resolution(self) -> tuple[int, int]:
        return int(self.width_spin.value()), int(self.height_spin.value())

    def _current_options(self) -> dict:
        palette_name = self.palette_combo.currentText()
        colors = palette_colors(palette_name, self._custom_color)
        background = BACKGROUNDS[self.background_combo.currentIndex()][1]
        return {
            "colors": colors,
            "fill": self.fill_check.isChecked(),
            "fill_alpha": self.alpha_slider.value() / 100.0,
            "line_width": float(self.line_spin.value()),
            "smooth_px": self.smooth_slider.value() / 100.0 * 8.0,
            "background": background,
        }

    def _update_preview(self) -> None:
        if self.union_world is None:
            return
        width, height = self._resolution()
        options = self._current_options()
        max_width = max(320, self.preview.width() - 16)
        max_height = max(220, self.preview.height() - 16)
        try:
            image = render_preview_image(
                self.union_world,
                max_width,
                max_height,
                colors=options["colors"],
                fill=options["fill"],
                fill_alpha=options["fill_alpha"],
                line_width_px=options["line_width"],
                smooth_px=options["smooth_px"],
                background_color=options["background"],
                aspect_width=width,
                aspect_height=height,
            )
        except Exception:
            self.preview.set_message("预览渲染失败")
            self.preview_note.setText("预览渲染失败，仍可尝试直接导出。")
            return
        self.preview.set_pixmap(QPixmap.fromImage(image))
        self.preview_note.setText(
            f"预览 {image.width()} × {image.height()} px · "
            f"输出 {width} × {height} px · 平滑 {self.smooth_slider.value()}%"
        )

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(30, self._update_preview)

    # -- export --------------------------------------------------------
    def _start_export(self) -> None:
        if self._rendering or self.union_world is None:
            return
        default_path = self._default_output_path()
        path, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "另存为 - 总轮廓 PNG",
            default_path,
            "PNG 图像 (*.png);;所有文件 (*.*)",
        )
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        folder = os.path.dirname(os.path.abspath(path))
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as exc:
            QMessageBox.critical(self, "无法创建输出目录", str(exc))
            return

        width, height = self._resolution()
        options = self._current_options()
        self._save_settings()
        self.settings.setValue("export/last_dir", folder)
        self.settings.sync()

        self._rendering = True
        self.export_btn.setEnabled(False)
        self.cancel_btn.setEnabled(False)
        self.preview_note.setText(f"正在渲染 {width} × {height} px PNG…")
        self._pending_path = path

        thread = RenderThread(
            self.union_world,
            width,
            height,
            options["colors"],
            options["fill"],
            options["fill_alpha"],
            options["line_width"],
            options["background"],
            smooth_px=options["smooth_px"],
            parent=self,
        )
        thread.renderReady.connect(self._on_render_ready)
        thread.failed.connect(self._on_render_failed)
        thread.finished.connect(thread.deleteLater)
        self._render_thread = thread
        thread.start()

    def _on_render_ready(self, data) -> None:
        self._rendering = False
        try:
            with open(self._pending_path, "wb") as handle:
                handle.write(data)
        except Exception as exc:
            QMessageBox.critical(self, "写入文件失败", f"{exc}")
            self._reset_buttons()
            return
        self.exported_path = self._pending_path
        self._reset_buttons()
        self.preview_note.setText(f"已导出：{self.exported_path}")
        self._show_success(self.exported_path)
        self.accept()

    def _on_render_failed(self, message: str) -> None:
        self._rendering = False
        self._reset_buttons()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("导出失败")
        box.setText("无法生成 PNG 图像。")
        box.setDetailedText(message)
        box.exec_()

    def _reset_buttons(self) -> None:
        self.export_btn.setEnabled(True)
        self.cancel_btn.setEnabled(True)

    def _show_success(self, path: str) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("导出完成")
        box.setText("总轮廓 PNG 已导出到：")
        box.setInformativeText(path)
        open_image = box.addButton("打开图片", QMessageBox.ActionRole)
        open_folder = box.addButton("打开文件夹", QMessageBox.ActionRole)
        box.addButton("完成", QMessageBox.AcceptRole)
        box.exec_()
        clicked = box.clickedButton()
        if clicked is open_image:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        elif clicked is open_folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))

    def reject(self) -> None:
        if self._rendering:
            self.preview_note.setText("正在渲染导出图像，请稍候…")
            return
        self._save_settings()
        super().reject()

    def closeEvent(self, event):
        if self._rendering:
            self.preview_note.setText("正在渲染导出图像，请稍候…")
            event.ignore()
            return
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings(APP_ORG, APP_SETTINGS)
        self.model = None
        self.canvas: MapCanvas | None = None
        self.stage = 1
        self._load_thread: LoadThread | None = None
        self._cancel_load = False
        self._union_thread: UnionThread | None = None
        self._exporting = False
        self._export_abandoned = False
        self._export_progress: QProgressDialog | None = None
        self._download_thread: DownloadThread | None = None
        self._download_progress: QProgressDialog | None = None
        self._download_canceled = False
        self._data_root = SCRIPT_DIR
        self._output_dir = os.path.join(SCRIPT_DIR, "output")
        self._tree_syncing = False
        self._cursor_text = ""
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self._apply_tree_filter)

        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(_make_app_icon())
        self.setMinimumSize(1100, 680)
        self._restore_window_geometry()
        self._build_ui()
        self._restore_splitter()
        QTimer.singleShot(120, self._start_loading)

    # -- window / layout ----------------------------------------------
    def _restore_window_geometry(self) -> None:
        geometry = self.settings.value("window/geometry")
        restored = False
        if isinstance(geometry, QByteArray) and not geometry.isEmpty():
            restored = self.restoreGeometry(geometry)
        if not restored:
            screen = QApplication.primaryScreen()
            rect = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 800)
            width = min(1360, max(1100, rect.width() - 50))
            height = min(840, max(680, rect.height() - 60))
            self.resize(width, height)
            self.move(rect.center().x() - width // 2, rect.center().y() - height // 2)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(6, 6, 6, 4)
        root.setSpacing(5)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        self.left_panel = self._build_left_panel()
        self.map_container = self._build_map_area()
        self.right_panel = self._build_right_panel()

        self.splitter.addWidget(self.left_panel)
        self.splitter.addWidget(self.map_container)
        self.splitter.addWidget(self.right_panel)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, False)
        self.splitter.setSizes([370, 830, 250])
        root.addWidget(self.splitter)

        self._build_menus()
        self._build_statusbar()

    def _restore_splitter(self) -> None:
        state = self.settings.value("window/splitter")
        if isinstance(state, QByteArray) and not state.isEmpty():
            self.splitter.restoreState(state)

    def _build_left_panel(self) -> QWidget:
        panel = QFrame()
        panel.setFrameShape(QFrame.StyledPanel)
        panel.setFrameShadow(QFrame.Raised)
        panel.setMinimumWidth(350)
        panel.setMaximumWidth(460)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(5)

        header = QHBoxLayout()
        header.setSpacing(4)
        title = QLabel("已选区块")
        title_font = QFont(title.font())
        title_font.setBold(True)
        title_font.setPointSize(9)
        title.setFont(title_font)
        self.stage_chip = QLabel("阶段 1/2 · ADM1 粗选")
        self.stage_chip.setObjectName("StageChip")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.stage_chip)
        layout.addLayout(header)

        self.left_hint = QLabel("")
        self.left_hint.setObjectName("Hint")
        self.left_hint.setWordWrap(True)
        layout.addWidget(self.left_hint)

        self.table_stack = QStackedWidget()
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            ["序号", "ADM0", "ADM1", "ADM2"]
        )
        for column, tip in enumerate([
            "参考序号（与地图数字徽标一致）",
            "ADM0 国家名称",
            "ADM1 一级行政区名称",
            "ADM2 二级行政区名称",
        ]):
            header_item = self.table.horizontalHeaderItem(column)
            if header_item is not None:
                header_item.setToolTip(tip)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(True)
        self.table.setWordWrap(False)
        self.table.setObjectName("SelectionTable")
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.Fixed)
        header_view.setSectionResizeMode(1, QHeaderView.Interactive)
        header_view.setSectionResizeMode(2, QHeaderView.Interactive)
        header_view.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 26)
        self.table.setColumnWidth(1, 96)
        self.table.setColumnWidth(2, 92)
        header_view.setMinimumSectionSize(22)
        header_view.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header_font = QFont(self.table.font())
        header_font.setPointSize(8)
        header_font.setBold(False)
        header_view.setFont(header_font)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.doubleClicked.connect(self._on_table_double_click)
        self._del_shortcut = QShortcut(QKeySequence("Delete"), self.table)
        self._del_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._del_shortcut.activated.connect(self._remove_selected_table_rows)
        self._del_shortcut2 = QShortcut(QKeySequence("Backspace"), self.table)
        self._del_shortcut2.setContext(Qt.WidgetWithChildrenShortcut)
        self._del_shortcut2.activated.connect(self._remove_selected_table_rows)

        empty_page = QWidget()
        empty_layout = QVBoxLayout(empty_page)
        empty_layout.setContentsMargins(8, 8, 8, 8)
        empty_label = QLabel(
            "尚未选择任何区块\n\n"
            "在地图上单击区块进行勾选，\n或按住鼠标右键拖动快速框选"
        )
        empty_label.setObjectName("Hint")
        empty_label.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(empty_label)
        self.table_stack.addWidget(self.table)
        self.table_stack.addWidget(empty_page)
        self.table_stack.setCurrentIndex(1)
        layout.addWidget(self.table_stack, 1)

        footer = QHBoxLayout()
        self.count_label = QLabel("共 0 个")
        self.count_label.setObjectName("Muted")
        footer.addWidget(self.count_label)
        footer.addStretch(1)
        self.selection_note = QLabel("序号对应地图徽标")
        self.selection_note.setObjectName("Muted")
        footer.addWidget(self.selection_note)
        layout.addLayout(footer)

        self.buttons_stack = QStackedWidget()

        stage1_page = QWidget()
        stage1_layout = QHBoxLayout(stage1_page)
        stage1_layout.setContentsMargins(0, 0, 0, 0)
        stage1_layout.setSpacing(4)
        self.clear1_btn = QPushButton("清空选择")
        self.continue_btn = QPushButton("继续选择 ADM2 →")
        stage1_layout.addWidget(self.clear1_btn)
        stage1_layout.addStretch(1)
        stage1_layout.addWidget(self.continue_btn)
        self.buttons_stack.addWidget(stage1_page)

        stage2_page = QWidget()
        stage2_layout = QVBoxLayout(stage2_page)
        stage2_layout.setContentsMargins(0, 0, 0, 0)
        stage2_layout.setSpacing(4)
        stage2_row = QHBoxLayout()
        stage2_row.setSpacing(4)
        self.back_btn = QPushButton("← 返回修改 ADM1")
        self.clear2_btn = QPushButton("清空 ADM2")
        stage2_row.addWidget(self.back_btn)
        stage2_row.addWidget(self.clear2_btn)
        stage2_row.addStretch(1)
        stage2_layout.addLayout(stage2_row)
        self.export_btn = QPushButton("导出总轮廓 PNG…")
        stage2_layout.addWidget(self.export_btn)
        self.buttons_stack.addWidget(stage2_page)
        self.buttons_stack.setCurrentIndex(0)
        layout.addWidget(self.buttons_stack)

        self.clear1_btn.clicked.connect(self._on_clear_current)
        self.clear2_btn.clicked.connect(self._on_clear_current)
        self.continue_btn.clicked.connect(self._on_continue)
        self.back_btn.clicked.connect(self._on_back)
        self.export_btn.clicked.connect(self._on_export)
        return panel

    def _build_map_area(self) -> QWidget:
        card = QFrame()
        card.setFrameShape(QFrame.StyledPanel)
        card.setFrameShadow(QFrame.Raised)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)

        bar = QWidget()
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(6, 3, 6, 3)
        bar_layout.setSpacing(4)
        self.map_hint = QLabel("等待数据加载…")
        self.map_hint.setObjectName("Hint")
        bar_layout.addWidget(self.map_hint)
        bar_layout.addStretch(1)

        self.btn_zoom_out = QPushButton("−")
        self.btn_zoom_in = QPushButton("＋")
        self.btn_fit = QPushButton("适应全图")
        self.btn_fit_sel = QPushButton("缩放到已选")
        for button in (self.btn_zoom_out, self.btn_zoom_in, self.btn_fit, self.btn_fit_sel):
            button.setEnabled(False)
            button.setFixedHeight(23)
            bar_layout.addWidget(button)
        self.btn_zoom_out.setToolTip("缩小")
        self.btn_zoom_in.setToolTip("放大")
        self.btn_zoom_out.clicked.connect(lambda: self._zoom_canvas(0.8))
        self.btn_zoom_in.clicked.connect(lambda: self._zoom_canvas(1.25))
        self.btn_fit.clicked.connect(lambda: self._fit_all())
        self.btn_fit_sel.clicked.connect(lambda: self._fit_selection())
        layout.addWidget(bar)

        self.stack = QStackedWidget()
        self.loading_page = LoadingPage()
        self.loading_page.chooseFilesRequested.connect(self._choose_data_files)
        self.loading_page.downloadRequested.connect(self._on_download_data)
        self.map_holder = QWidget()
        holder_layout = QVBoxLayout(self.map_holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.setSpacing(0)
        self.stack.addWidget(self.loading_page)
        self.stack.addWidget(self.map_holder)
        self.stack.setCurrentIndex(0)
        layout.addWidget(self.stack, 1)
        return card

    def _build_right_panel(self) -> QWidget:
        panel = QFrame()
        panel.setFrameShape(QFrame.StyledPanel)
        panel.setFrameShadow(QFrame.Raised)
        panel.setMinimumWidth(250)
        panel.setMaximumWidth(370)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(5)

        header = QHBoxLayout()
        header.setSpacing(4)
        self.right_title = QLabel("候选区块")
        right_font = QFont(self.right_title.font())
        right_font.setBold(True)
        right_font.setPointSize(9)
        self.right_title.setFont(right_font)
        self.right_count = QLabel("0 个")
        self.right_count.setObjectName("Muted")
        header.addWidget(self.right_title)
        header.addStretch(1)
        header.addWidget(self.right_count)
        layout.addLayout(header)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索国家 / 行政区名称…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        layout.addWidget(self.search_edit)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(1)
        self.tree.setIndentation(14)
        self.tree.setUniformRowHeights(True)
        self.tree.setObjectName("CandidateTree")
        self.tree.itemChanged.connect(self._on_tree_item_changed)
        layout.addWidget(self.tree, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.select_all_btn = QPushButton("全选候选")
        self.clear_sel_btn = QPushButton("清空勾选")
        self.select_all_btn.clicked.connect(self._on_select_all_candidates)
        self.clear_sel_btn.clicked.connect(self._on_clear_current)
        buttons.addWidget(self.select_all_btn)
        buttons.addWidget(self.clear_sel_btn)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        hint = QLabel("勾选树与地图同步；序号即地图上的数字徽标。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return panel

    def _build_menus(self) -> None:
        menubar = self.menuBar()
        file_menu = menubar.addMenu("文件(&F)")

        act_reload = QAction("重新加载数据", self)
        act_reload.setShortcut(QKeySequence("Ctrl+R"))
        act_reload.triggered.connect(self._start_loading)
        file_menu.addAction(act_reload)

        act_data = QAction("设置数据文件…", self)
        act_data.triggered.connect(self._choose_data_files)
        file_menu.addAction(act_data)

        self.act_download = QAction("自动下载官方 CGAZ 数据…", self)
        self.act_download.triggered.connect(self._on_download_data)
        file_menu.addAction(self.act_download)

        file_menu.addSeparator()
        self.act_export = QAction("导出总轮廓 PNG…", self)
        self.act_export.setShortcut(QKeySequence("Ctrl+E"))
        self.act_export.triggered.connect(self._on_export)
        file_menu.addAction(self.act_export)

        act_open_output = QAction("打开输出文件夹", self)
        act_open_output.triggered.connect(self._open_output_folder)
        file_menu.addAction(act_open_output)

        file_menu.addSeparator()
        act_quit = QAction("退出", self)
        act_quit.setShortcut(QKeySequence("Ctrl+Q"))
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

        view_menu = menubar.addMenu("视图(&V)")
        self.act_fit = QAction("适应全图", self)
        self.act_fit.setShortcut(QKeySequence("F"))
        self.act_fit.triggered.connect(self._fit_all)
        view_menu.addAction(self.act_fit)

        self.act_fit_sel = QAction("缩放到已选区域", self)
        self.act_fit_sel.setShortcut(QKeySequence("S"))
        self.act_fit_sel.triggered.connect(self._fit_selection)
        view_menu.addAction(self.act_fit_sel)

        act_toggle_right = QAction("显示候选勾选面板", self)
        act_toggle_right.setCheckable(True)
        act_toggle_right.setChecked(True)
        act_toggle_right.setShortcut(QKeySequence("Ctrl+B"))
        act_toggle_right.toggled.connect(self._toggle_right_panel)
        view_menu.addAction(act_toggle_right)

        help_menu = menubar.addMenu("帮助(&H)")
        act_help = QAction("操作说明", self)
        act_help.setShortcut(QKeySequence("F1"))
        act_help.triggered.connect(self._show_help)
        help_menu.addAction(act_help)
        act_about = QAction("关于", self)
        act_about.triggered.connect(self._show_about)
        help_menu.addAction(act_about)

    def _build_statusbar(self) -> None:
        status = self.statusBar()
        self.status_hint = QLabel("准备加载数据…")
        self.status_stats = QLabel("")
        status.addWidget(self.status_hint, 1)
        status.addPermanentWidget(self.status_stats)
        status.setSizeGripEnabled(True)

    # -- data loading --------------------------------------------------
    def _start_loading(self, *_args) -> None:
        if self._load_thread is not None and self._load_thread.isRunning():
            return
        self._reset_loaded_state()
        paths = self._resolve_paths()
        adm1_path, adm2_path = paths if paths else (None, None)
        if not adm1_path or not adm2_path:
            self.stack.setCurrentIndex(0)
            self.loading_page.show_error(
                "未能在程序目录中找到 ADM1 / ADM2 shapefile。"
                "可点击「自动下载官方数据」从 geoBoundaries 官方仓库获取，"
                "或手动选择对应的 .shp 文件。"
            )
            self.status_hint.setText("未找到地图数据，可自动下载或手动选择。")
            return
        self._set_data_root(adm1_path)
        self.settings.setValue("data/adm1", adm1_path)
        self.settings.setValue("data/adm2", adm2_path)
        self.loading_page.show_loading()
        self.stack.setCurrentIndex(0)
        self.status_hint.setText("正在加载数据…")
        self._cancel_load = False
        self._load_thread = LoadThread(adm1_path, adm2_path, parent=self)
        self._load_thread.progress.connect(self._on_load_progress)
        self._load_thread.loaded.connect(self._on_loaded)
        self._load_thread.failed.connect(self._on_load_failed)
        self._load_thread.finished.connect(self._on_load_thread_finished)
        self._load_thread.start()

    def _resolve_paths(self):
        saved1 = self.settings.value("data/adm1", "", type=str)
        saved2 = self.settings.value("data/adm2", "", type=str)
        if saved1 and saved2 and os.path.isfile(saved1) and os.path.isfile(saved2):
            return saved1, saved2
        for root in _DATA_ROOTS:
            adm1_path, adm2_path = resolve_data_paths(root)
            if adm1_path and adm2_path:
                return adm1_path, adm2_path
        return None

    def _set_data_root(self, adm1_path: str) -> None:
        """Remember where the ADM1/ADM2 folders live so that the output
        directory, download target and EXE-at-repo-root layout all work."""
        adm1_dir = os.path.dirname(os.path.abspath(adm1_path))
        if os.path.basename(adm1_dir).upper() == "ADM1":
            root = os.path.dirname(adm1_dir)
        else:
            root = SCRIPT_DIR
        self._data_root = root
        self._output_dir = os.path.join(root, "output")

    def _data_target_root(self) -> str:
        """Directory that contains (or should contain) ADM1 / ADM2."""
        candidates = [self._data_root] + list(_DATA_ROOTS) + [SCRIPT_DIR]
        seen = set()
        for root in candidates:
            if not root or root in seen:
                continue
            seen.add(root)
            if os.path.isdir(os.path.join(root, "ADM1")) or \
                    os.path.isdir(os.path.join(root, "ADM2")):
                return root
        return SCRIPT_DIR

    def _on_load_progress(self, message: str, percent: int) -> None:
        self.loading_page.set_progress(message, percent)

    def _on_load_thread_finished(self) -> None:
        self._load_thread = None

    def _on_load_failed(self, message: str) -> None:
        self._load_thread = None
        self.loading_page.show_error("数据加载失败，请检查 shapefile 完整性。")
        self.stack.setCurrentIndex(0)
        self.status_hint.setText("数据加载失败")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("数据加载失败")
        box.setText("无法读取行政边界数据。")
        box.setDetailedText(message)
        box.exec_()

    def _on_loaded(self, model) -> None:
        self.model = model
        self.loading_page.set_progress("正在生成地图画面…", 100)
        QTimer.singleShot(20, self._finish_loading)

    def _finish_loading(self) -> None:
        if self.model is None:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.stage = 1
            self.canvas = MapCanvas(self.model, self.map_holder)
            self.map_holder.layout().addWidget(self.canvas)
            self.canvas.selectionChanged.connect(self._on_canvas_selection_changed)
            self.canvas.hoverChanged.connect(self._on_hover_changed)
            self.canvas.cursorMoved.connect(self._on_cursor_moved)
            self.stack.setCurrentIndex(1)
            self._build_tree()
            self._refresh_all_ui()
            self.setWindowTitle(
                f"{APP_TITLE}  ·  ADM1 {len(self.model.adm1)} / ADM2 {len(self.model.adm2)}"
            )
            QTimer.singleShot(80, self._fit_all)
            self.status_hint.setText("数据就绪：先在地图上粗选 ADM1，再点击“继续选择 ADM2”。")
        finally:
            QApplication.restoreOverrideCursor()

    def _reset_loaded_state(self) -> None:
        self.model = None
        self.stage = 1
        if self.canvas is not None:
            self.canvas.setParent(None)
            self.canvas.deleteLater()
            self.canvas = None
        self.tree.clear()
        self.table.setRowCount(0)
        self.table_stack.setCurrentIndex(1)
        self._cursor_text = ""
        self._exporting = False
        self._export_abandoned = False
        self.status_stats.setText("")
        self._update_stage_ui()

    def _choose_data_files(self, *_args) -> None:
        saved1 = self.settings.value("data/adm1", "", type=str)
        start_dir = os.path.dirname(saved1) if saved1 else SCRIPT_DIR
        path1, _ = QFileDialog.getOpenFileName(
            self, "选择 ADM1 shapefile", start_dir, "Shapefile (*.shp);;所有文件 (*.*)"
        )
        if not path1:
            return
        start_dir2 = os.path.dirname(path1) or SCRIPT_DIR
        path2, _ = QFileDialog.getOpenFileName(
            self, "选择 ADM2 shapefile", start_dir2, "Shapefile (*.shp);;所有文件 (*.*)"
        )
        if not path2:
            return
        self.settings.setValue("data/adm1", path1)
        self.settings.setValue("data/adm2", path2)
        self.settings.sync()
        self._start_loading()

    # -- official data download ---------------------------------------
    def _on_download_data(self) -> None:
        if self._download_thread is not None and self._download_thread.isRunning():
            return
        if self._load_thread is not None and self._load_thread.isRunning():
            QMessageBox.information(self, "请稍候", "数据正在加载中，请加载完成后再下载。")
            return
        target = self._data_target_root()
        try:
            free = shutil.disk_usage(target).free
        except OSError:
            free = None
        if free is not None and free < 1_600_000_000:
            QMessageBox.critical(
                self,
                "磁盘空间不足",
                f"下载并解压官方 CGAZ 数据需要约 1.6 GB 空间，\n"
                f"当前目标目录可用空间只有 {format_size(free)}。\n\n{target}",
            )
            return
        size_lines = "\n".join(
            f"    {item['level']}：{format_size(item['size'])}"
            for item in CGAZ_ITEMS
        )
        message = (
            "将从 geoBoundaries 官方 GitHub 仓库下载 CGAZ 边界数据：\n"
            f"{size_lines}\n"
            f"    合计约 {format_size(TOTAL_DOWNLOAD_BYTES)}"
            "（解压后约 400 MB）\n\n"
            f"保存位置：{target}\n\n"
            "数据许可：CC BY 4.0 / ODbL，发布成果时需署名 geoBoundaries。\n"
            "已有的 ADM1 / ADM2 shapefile 将被覆盖。\n\n"
            "是否开始下载？"
        )
        answer = QMessageBox.question(
            self, "下载官方 CGAZ 数据", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            return

        self._download_canceled = False
        self.act_download.setEnabled(False)
        progress = QProgressDialog(
            "正在连接 geoBoundaries 官方仓库…", "取消", 0, 100, self
        )
        progress.setWindowTitle("下载官方 CGAZ 数据")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumWidth(540)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setValue(0)
        progress.canceled.connect(self._on_download_canceled)
        progress.show()
        self._download_progress = progress

        self._download_thread = DownloadThread(target, parent=self)
        self._download_thread.progress.connect(self._on_download_progress)
        self._download_thread.finished_ok.connect(self._on_download_finished)
        self._download_thread.failed.connect(self._on_download_failed)
        self._download_thread.finished.connect(self._on_download_thread_finished)
        self._download_thread.start()
        self.status_hint.setText("正在下载官方 CGAZ 数据…")

    def _on_download_progress(self, message: str, percent: int) -> None:
        progress = self._download_progress
        if progress is None:
            return
        progress.setLabelText(message)
        progress.setValue(max(0, min(100, int(percent))))

    def _on_download_canceled(self) -> None:
        self._download_canceled = True
        if self._download_thread is not None:
            self._download_thread.cancel()
        if self._download_progress is not None:
            self._download_progress.setLabelText("正在取消下载，请稍候…")
        self.status_hint.setText("正在取消官方数据下载…")

    def _close_download_progress(self) -> None:
        progress = self._download_progress
        if progress is None:
            return
        self._download_progress = None
        try:
            progress.blockSignals(True)
            progress.canceled.disconnect()
        except (TypeError, RuntimeError):
            pass
        progress.close()
        progress.deleteLater()

    def _on_download_finished(self, paths) -> None:
        self._close_download_progress()
        self.act_download.setEnabled(True)
        self.settings.setValue("data/adm1", paths.get("ADM1", ""))
        self.settings.setValue("data/adm2", paths.get("ADM2", ""))
        self.settings.sync()
        self.status_hint.setText("官方 CGAZ 数据下载完成，正在加载…")
        QMessageBox.information(
            self,
            "官方数据下载完成",
            "geoBoundaries CGAZ 数据已下载并解压：\n\n"
            f"ADM1：{paths.get('ADM1', '')}\n"
            f"ADM2：{paths.get('ADM2', '')}\n\n"
            "数据许可：CC BY 4.0 / ODbL。\n"
            "发布使用该数据的成果时，请署名 geoBoundaries"
            "（https://www.geoboundaries.org/）。\n\n"
            "点击“确定”开始加载数据。",
        )
        self._start_loading()

    def _on_download_failed(self, message: str) -> None:
        self._close_download_progress()
        self.act_download.setEnabled(True)
        self.status_hint.setText("官方数据下载失败。")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("官方数据下载失败")
        box.setText(
            "无法下载 geoBoundaries CGAZ 数据。\n"
            "请检查网络连接后重试，或从 https://www.geoboundaries.org/ "
            "手动下载后选择 shapefile。"
        )
        box.setDetailedText(message)
        box.exec_()

    def _on_download_thread_finished(self) -> None:
        if self._download_progress is not None:
            self._close_download_progress()
        self._download_thread = None
        self.act_download.setEnabled(True)
        if self._download_canceled:
            self.status_hint.setText("已取消官方数据下载。")
            self._download_canceled = False

    # -- stage workflow ------------------------------------------------
    def _on_continue(self) -> None:
        if self.model is None or self.canvas is None:
            return
        selected = list(self.canvas.adm1_sel)
        if not selected:
            QMessageBox.information(self, "请先选择 ADM1", "请先在地图上粗选至少一个 ADM1 区块。")
            return
        candidates = self.model.children_of(selected)
        if not candidates:
            QMessageBox.warning(self, "没有可用 ADM2", "所选 ADM1 下没有找到 ADM2 区块。")
            return
        if len(candidates) > 8000:
            answer = QMessageBox.question(
                self,
                "选区较大",
                f"所选 ADM1 包含 {len(candidates)} 个 ADM2 区块，"
                "地图绘制和勾选面板的加载可能需要几秒钟，是否继续？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if answer != QMessageBox.Yes:
                return
        selected_set = set(selected)
        valid_adm2 = [
            idx for idx in self.canvas.adm2_sel
            if int(self.model.adm2_parent[idx]) in selected_set
        ]
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.stage = 2
            self.canvas.set_selection("adm2", valid_adm2, notify=False)
            self.canvas.set_stage(2, candidates)
            self._build_tree()
            self._refresh_all_ui()
            bounds = self.model.adm1.bounds[np.asarray(selected, dtype=np.int64)]
            minx = float(np.nanmin(bounds[:, 0]))
            miny = float(np.nanmin(bounds[:, 1]))
            maxx = float(np.nanmax(bounds[:, 2]))
            maxy = float(np.nanmax(bounds[:, 3]))
            self.canvas.fit_lonlat_bounds(minx, miny, maxx, maxy, padding=0.08)
            self.status_hint.setText(
                f"阶段 2：已载入 {len(candidates)} 个候选 ADM2，请勾选后导出。"
            )
        finally:
            QApplication.restoreOverrideCursor()

    def _on_back(self) -> None:
        if self.model is None or self.canvas is None or self.stage != 2:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.stage = 1
            self.canvas.set_stage(1)
            self._build_tree()
            self._refresh_all_ui()
            self.status_hint.setText("已返回阶段 1：可调整 ADM1 选择后再次继续。")
        finally:
            QApplication.restoreOverrideCursor()

    def _on_clear_current(self, *_args) -> None:
        if self.canvas is None:
            return
        kind = "adm1" if self.stage == 1 else "adm2"
        self.canvas.clear_selection(kind)

    def _on_select_all_candidates(self) -> None:
        if self.model is None or self.canvas is None:
            return
        if self.stage == 1:
            total = len(self.model.adm1)
        else:
            total = len(self.canvas.candidate_ids())
        if total == 0:
            return
        if total > 400:
            answer = QMessageBox.question(
                self,
                "确认全选",
                f"将勾选 {total} 个候选区块，是否继续？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        self.canvas.select_all_candidates()

    # -- selection syncing --------------------------------------------
    def _on_canvas_selection_changed(self, kind: str) -> None:
        self._refresh_table()
        self._sync_tree_checks()
        self._update_stage_ui()
        self._update_status()

    def _refresh_all_ui(self) -> None:
        if self.model is None or self.canvas is None:
            self._update_stage_ui()
            return
        self._refresh_table()
        self._sync_tree_checks()
        self._update_stage_ui()
        self._update_status()

    def _build_tree(self) -> None:
        if self.model is None or self.canvas is None:
            return
        self.tree.blockSignals(True)
        self._tree_syncing = True
        try:
            self.tree.clear()
            if self.stage == 1:
                self._build_adm1_tree()
            else:
                self._build_adm2_tree()
        finally:
            self._tree_syncing = False
            self.tree.blockSignals(False)
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self._apply_tree_filter()
        self._sync_tree_checks()

    def _build_adm1_tree(self) -> None:
        groups: dict[str, list[int]] = {}
        for index, iso in enumerate(self.model.adm1.iso3):
            groups.setdefault(iso, []).append(index)
        ordered = sorted(
            groups.items(),
            key=lambda item: self.model.adm1.countries[item[1][0]].lower(),
        )
        top_items = []
        for iso, indices in ordered:
            country = self.model.adm1.countries[indices[0]]
            group_item = QTreeWidgetItem([country])
            group_item.setData(0, Qt.UserRole, ("group", "adm1", iso))
            group_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            group_item.setCheckState(0, Qt.Unchecked)
            group_item.setToolTip(0, f"{country}（ISO3: {iso}）· {len(indices)} 个 ADM1")
            for index in sorted(indices, key=lambda i: self.model.adm1.names[i].lower()):
                child = QTreeWidgetItem([self.model.adm1.names[index]])
                child.setData(0, Qt.UserRole, ("region", "adm1", index))
                child.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                child.setCheckState(0, Qt.Unchecked)
                child.setToolTip(0, self.model.adm1_full_label(index))
                group_item.addChild(child)
            top_items.append(group_item)
        self.tree.addTopLevelItems(top_items)
        self.tree.collapseAll()

    def _build_adm2_tree(self) -> None:
        candidates = self.canvas.candidate_ids()
        by_parent: dict[int, list[int]] = {}
        for index in candidates:
            parent = int(self.model.adm2_parent[index])
            by_parent.setdefault(parent, []).append(index)
        top_items = []
        for parent in self.canvas.adm1_sel:
            children = by_parent.get(int(parent), [])
            country = self.model.adm1.countries[parent]
            group_item = QTreeWidgetItem([f"{country} · {self.model.adm1.names[parent]}"])
            group_item.setData(0, Qt.UserRole, ("group", "adm2", parent))
            group_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            group_item.setCheckState(0, Qt.Unchecked)
            group_item.setToolTip(
                0, f"{country} / {self.model.adm1.names[parent]} · {len(children)} 个 ADM2"
            )
            for index in sorted(children, key=lambda i: self.model.adm2.names[i].lower()):
                child = QTreeWidgetItem([self.model.adm2.names[index]])
                child.setData(0, Qt.UserRole, ("region", "adm2", index))
                child.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                child.setCheckState(0, Qt.Unchecked)
                child.setToolTip(0, self.model.adm2_full_label(index))
                group_item.addChild(child)
            top_items.append(group_item)
        self.tree.addTopLevelItems(top_items)
        if len(candidates) <= 600:
            self.tree.expandAll()
        else:
            self.tree.collapseAll()

    def _sync_tree_checks(self) -> None:
        if self.model is None or self.canvas is None:
            return
        if self.stage == 1:
            selected = set(self.canvas.adm1_sel)
        else:
            selected = set(self.canvas.adm2_sel)
        self._tree_syncing = True
        try:
            for group_index in range(self.tree.topLevelItemCount()):
                group_item = self.tree.topLevelItem(group_index)
                checked = 0
                for child_index in range(group_item.childCount()):
                    child = group_item.child(child_index)
                    data = child.data(0, Qt.UserRole)
                    if not data:
                        continue
                    index = int(data[2])
                    state = Qt.Checked if index in selected else Qt.Unchecked
                    if child.checkState(0) != state:
                        child.setCheckState(0, state)
                    if state == Qt.Checked:
                        checked += 1
                total = group_item.childCount()
                if total == 0 or checked == 0:
                    group_state = Qt.Unchecked
                elif checked == total:
                    group_state = Qt.Checked
                else:
                    group_state = Qt.PartiallyChecked
                if group_item.checkState(0) != group_state:
                    group_item.setCheckState(0, group_state)
        finally:
            self._tree_syncing = False

    def _on_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._tree_syncing or self.canvas is None:
            return
        data = item.data(0, Qt.UserRole)
        if not data:
            return
        kind = data[1]
        if data[0] == "group":
            target = Qt.Unchecked if item.checkState(0) == Qt.Unchecked else Qt.Checked
            self._tree_syncing = True
            try:
                for child_index in range(item.childCount()):
                    item.child(child_index).setCheckState(0, target)
            finally:
                self._tree_syncing = False
        ids = []
        for group_index in range(self.tree.topLevelItemCount()):
            group_item = self.tree.topLevelItem(group_index)
            for child_index in range(group_item.childCount()):
                child = group_item.child(child_index)
                child_data = child.data(0, Qt.UserRole)
                if child_data and child.checkState(0) == Qt.Checked:
                    ids.append(int(child_data[2]))
        self.canvas.set_selection(kind, ids)

    def _apply_tree_filter(self) -> None:
        text = self.search_edit.text().strip().lower()
        for group_index in range(self.tree.topLevelItemCount()):
            group_item = self.tree.topLevelItem(group_index)
            if not text:
                group_item.setHidden(False)
                for child_index in range(group_item.childCount()):
                    group_item.child(child_index).setHidden(False)
                continue
            group_match = text in group_item.text(0).lower()
            visible = 0
            for child_index in range(group_item.childCount()):
                child = group_item.child(child_index)
                match = group_match or text in child.text(0).lower()
                child.setHidden(not match)
                if match:
                    visible += 1
            group_item.setHidden(visible == 0)
            if visible:
                group_item.setExpanded(True)
        if not text:
            return

    def _update_stage_ui(self) -> None:
        has_model = self.model is not None and self.canvas is not None
        if not has_model:
            self.stage_chip.setText("等待数据")
            self.stage_chip.setStyleSheet("color:#606060;")
            self.buttons_stack.setCurrentIndex(0)
            self.continue_btn.setEnabled(False)
            self.export_btn.setEnabled(False)
            self.clear1_btn.setEnabled(False)
            self.clear2_btn.setEnabled(False)
            self.back_btn.setEnabled(False)
            self.select_all_btn.setEnabled(False)
            self.clear_sel_btn.setEnabled(False)
            self.btn_zoom_out.setEnabled(False)
            self.btn_zoom_in.setEnabled(False)
            self.btn_fit.setEnabled(False)
            self.btn_fit_sel.setEnabled(False)
            self.act_fit.setEnabled(False)
            self.act_fit_sel.setEnabled(False)
            self.act_export.setEnabled(False)
            self.count_label.setText("共 0 个")
            self.map_hint.setText("等待数据加载…")
            return

        stage = self.stage
        if stage == 1:
            self.stage_chip.setText("阶段 1/2 · ADM1 粗选")
            self.stage_chip.setStyleSheet("color:#000080;")
            self.left_hint.setText(
                "左键单击地块勾选 / 取消；按住右键拖动可快速框选多个地块"
                "（Shift+右键拖动或 Ctrl+右键拖动为取消框选）。"
            )
            self.map_hint.setText("阶段 1 · ADM1 粗选")
            self.continue_btn.setEnabled(bool(self.canvas.adm1_sel))
            self.clear1_btn.setEnabled(bool(self.canvas.adm1_sel))
            self.count_label.setText(f"已选 ADM1：{len(self.canvas.adm1_sel)} 个")
            self.selection_note.setText("序号对应地图徽标")
        else:
            self.stage_chip.setText("阶段 2/2 · ADM2 细选")
            self.stage_chip.setStyleSheet("color:#006400;")
            self.left_hint.setText(
                "在地图或右侧勾选树中选择 ADM2；左侧列表中的序号与地图数字徽标一致，"
                "导出图不包含序号。"
            )
            self.map_hint.setText("阶段 2 · ADM2 细选")
            self.export_btn.setEnabled(bool(self.canvas.adm2_sel) and not self._exporting)
            self.clear2_btn.setEnabled(bool(self.canvas.adm2_sel))
            self.count_label.setText(f"已选 ADM2：{len(self.canvas.adm2_sel)} 个")
            self.selection_note.setText("序号对应地图徽标")
        self.buttons_stack.setCurrentIndex(stage - 1)
        self.back_btn.setEnabled(stage == 2)
        self.select_all_btn.setEnabled(True)
        self.clear_sel_btn.setEnabled(True)
        self.btn_zoom_out.setEnabled(True)
        self.btn_zoom_in.setEnabled(True)
        self.btn_fit.setEnabled(True)
        self.btn_fit_sel.setEnabled(True)
        self.act_fit.setEnabled(True)
        self.act_fit_sel.setEnabled(True)
        self.act_export.setEnabled(stage == 2 and bool(self.canvas.adm2_sel) and not self._exporting)

        total = len(self.model.adm1) if stage == 1 else len(self.canvas.candidate_ids())
        chosen = len(self.canvas.adm1_sel) if stage == 1 else len(self.canvas.adm2_sel)
        self.right_title.setText("ADM1 粗选" if stage == 1 else "ADM2 勾选")
        self.right_count.setText(f"已选 {chosen} / {total}")
        self.search_edit.setPlaceholderText(
            "搜索国家 / ADM1 名称…" if stage == 1 else "搜索 ADM2 名称…"
        )
        self._set_default_status_hint()

    def _set_default_status_hint(self) -> None:
        if self.model is None:
            return
        if self.stage == 1:
            self.status_hint.setText("阶段 1：左键勾选 ADM1，右键拖动快速多选。")
        else:
            self.status_hint.setText(
                f"阶段 2：已选 ADM1 {len(self.canvas.adm1_sel)} 个，请勾选 ADM2 后导出。"
            )

    def _refresh_table(self) -> None:
        if self.model is None or self.canvas is None:
            self.table.setRowCount(0)
            self.table_stack.setCurrentIndex(1)
            return
        if self.stage == 1:
            kind = "adm1"
            indices = list(self.canvas.adm1_sel)
        else:
            kind = "adm2"
            indices = list(self.canvas.adm2_sel)
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(indices))
            for row, index in enumerate(indices):
                if self.stage == 1:
                    country = self.model.adm1.countries[index]
                    adm1_name = self.model.adm1.names[index]
                    adm2_name = "—"
                    tooltip = self.model.adm1_full_label(index)
                else:
                    parent = int(self.model.adm2_parent[index])
                    country = self.model.adm2.countries[index]
                    adm1_name = self.model.adm1.names[parent] if parent >= 0 else "—"
                    adm2_name = self.model.adm2.names[index]
                    tooltip = self.model.adm2_full_label(index)
                number_item = QTableWidgetItem(str(row + 1))
                number_item.setTextAlignment(Qt.AlignCenter)
                number_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                number_item.setData(Qt.UserRole, (kind, int(index)))
                number_item.setForeground(self.canvas.color_for_position(row))
                font = number_item.font()
                font.setBold(True)
                number_item.setFont(font)
                country_item = QTableWidgetItem(country)
                country_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                adm1_item = QTableWidgetItem(adm1_name)
                adm1_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                adm2_item = QTableWidgetItem(adm2_name)
                adm2_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                for item in (number_item, country_item, adm1_item, adm2_item):
                    item.setToolTip(tooltip)
                self.table.setItem(row, 0, number_item)
                self.table.setItem(row, 1, country_item)
                self.table.setItem(row, 2, adm1_item)
                self.table.setItem(row, 3, adm2_item)
        finally:
            self.table.blockSignals(False)
        self.table_stack.setCurrentIndex(0 if indices else 1)

    # -- table interactions -------------------------------------------
    def _table_kind_and_ids(self):
        kind = "adm1" if self.stage == 1 else "adm2"
        if self.canvas is None:
            return kind, []
        return kind, list(self.canvas.selection(kind))

    def _on_table_double_click(self, index) -> None:
        if self.canvas is None or not index.isValid():
            return
        item = self.table.item(index.row(), 0)
        if item is None:
            return
        data = item.data(Qt.UserRole)
        if data:
            self.canvas.fit_region(data[0], int(data[1]))

    def _on_table_context_menu(self, pos: QPoint) -> None:
        index = self.table.indexAt(pos)
        if not index.isValid() or self.canvas is None:
            return
        row = index.row()
        item = self.table.item(row, 0)
        if item is None:
            return
        data = item.data(Qt.UserRole)
        menu = QMenu(self)
        act_locate = menu.addAction("在地图上定位")
        act_remove = menu.addAction("从选择中移除")
        chosen = menu.exec_(self.table.viewport().mapToGlobal(pos))
        if chosen is act_locate and data:
            self.canvas.fit_region(data[0], int(data[1]))
        elif chosen is act_remove:
            self._remove_table_rows([row])

    def _remove_selected_table_rows(self) -> None:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        self._remove_table_rows(rows)

    def _remove_table_rows(self, rows) -> None:
        if self.canvas is None or not rows:
            return
        kind, current = self._table_kind_and_ids()
        remove = {current[row] for row in rows if 0 <= row < len(current)}
        if not remove:
            return
        remaining = [index for index in current if index not in remove]
        self.canvas.set_selection(kind, remaining)

    # -- status --------------------------------------------------------
    def _on_hover_changed(self, text: str) -> None:
        if text:
            self.status_hint.setText("▸ " + text)
        else:
            self._set_default_status_hint()

    def _on_cursor_moved(self, lon: float, lat: float) -> None:
        self._cursor_text = _format_coord(lon, lat)
        self._update_status()

    def _update_status(self) -> None:
        if self.canvas is None:
            self.status_stats.setText("")
            return
        text = f"ADM1 {len(self.canvas.adm1_sel)} · ADM2 {len(self.canvas.adm2_sel)}"
        if self._cursor_text:
            text += "   |   " + self._cursor_text
        self.status_stats.setText(text)

    # -- map toolbar / menus ------------------------------------------
    def _zoom_canvas(self, factor: float) -> None:
        if self.canvas is not None:
            self.canvas.zoom_by(factor)

    def _fit_all(self) -> None:
        if self.canvas is not None:
            self.canvas.fit_all()

    def _fit_selection(self) -> None:
        if self.canvas is not None:
            self.canvas.fit_selection()

    def _toggle_right_panel(self, visible: bool) -> None:
        self.right_panel.setVisible(visible)

    def _open_output_folder(self) -> None:
        try:
            os.makedirs(self._output_dir, exist_ok=True)
        except Exception:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._output_dir))

    def _show_help(self) -> None:
        QMessageBox.information(
            self,
            "操作说明",
            "<h3>两阶段选区流程</h3>"
            "<ol>"
            "<li><b>阶段 1：</b>在地图上粗选 ADM1 一级行政区，然后点击"
            "“继续选择 ADM2”。</li>"
            "<li><b>阶段 2：</b>在所选 ADM1 范围内勾选 ADM2 二级行政区，"
            "然后点击“导出总轮廓 PNG…”。</li>"
            "</ol>"
            "<h3>地图操作</h3>"
            "<ul>"
            "<li><b>左键单击</b>：勾选 / 取消地块</li>"
            "<li><b>右键拖动</b>：框选多个地块（快速多选）；"
            "按住 <b>Shift</b>（或 <b>Ctrl</b>）右键拖动为取消框选</li>"
            "<li><b>左键 / 中键拖动</b>：平移地图；<b>滚轮</b>：缩放</li>"
            "<li><b>F</b>：适应全图；<b>S</b>：缩放到已选区域</li>"
            "<li>右键单击（不拖动）可打开快捷菜单</li>"
            "</ul>"
            "<h3>列表与序号</h3>"
            "<p>左侧列表显示已选区块（序号 / ADM0 / ADM1 / ADM2），"
            "地图上的数字徽标与列表序号一致；导出的 PNG 不包含序号。</p>"
            "<h3>导出设置</h3>"
            "<p>可选择分辨率（最高 8K）、颜色系统、是否填充及填充透明度、"
            "轮廓线宽、<b>轮廓平滑度</b>（0% = 原始细节，100% = 强力平滑）与背景；"
            "默认输出带透明通道的 PNG。</p>"
            "<p>点击“导出 PNG…”后会弹出 <b>Windows 系统另存为对话框</b>，"
            "由您决定保存位置；导出完成后可直接打开图片或所在文件夹。</p>"
            "<h3>数据下载</h3>"
            "<p>启动页的「自动下载官方数据」或菜单「文件 → 自动下载官方 CGAZ 数据…」"
            "可从 geoBoundaries 官方仓库下载 ADM1 / ADM2（约 250 MB）。"
            "数据许可为 CC BY 4.0 / ODbL，发布成果时请署名 geoBoundaries。</p>",
        )

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "关于",
            "<h3>CGAZ 行政区交互选区 → 轮廓 PNG</h3>"
            "<p>基于 PyQt5 + geopandas / shapely 的交互式行政区选区工具，" 
            "界面采用 Windows 95 / VC++ 6.0 经典风格。</p>"
            "<p>地图数据：geoBoundaries CGAZ（ADM1 / ADM2，EPSG:4326）。<br>"
            "数据许可：CC BY 4.0 / ODbL，使用或发布成果需署名 "
            "geoBoundaries（https://www.geoboundaries.org/）。</p>"
            "<p>运行环境：Python 3.14 · PyQt5 5.15 · geopandas 1.2 · shapely 2.2</p>"
            "<p>程序支持放在项目根目录（与 ADM1 / ADM2 同级），"
            "也支持 bin 目录下运行（自动读取上一级数据）。</p>",
        )

    # -- export --------------------------------------------------------
    def _on_export(self) -> None:
        if self.model is None or self.canvas is None or self.stage != 2:
            return
        if self._exporting:
            return
        ids = list(self.canvas.adm2_sel)
        if not ids:
            QMessageBox.information(self, "请先勾选 ADM2", "请先勾选至少一个二级行政区区块。")
            return
        if len(ids) > 6000:
            answer = QMessageBox.question(
                self,
                "选区较大",
                f"选区包含 {len(ids)} 个 ADM2 区块，合并总轮廓可能需要较长时间，是否继续？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if answer != QMessageBox.Yes:
                return
        self._exporting = True
        self._export_abandoned = False
        self._update_stage_ui()
        progress = QProgressDialog("正在计算选区总轮廓…", "取消", 0, 0, self)
        progress.setWindowTitle("生成总轮廓")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumWidth(460)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        progress.canceled.connect(self._on_export_progress_canceled)
        progress.show()
        self._export_progress = progress
        geometries = [self.model.adm2.geoms[index] for index in ids]
        self._union_thread = UnionThread(geometries, parent=self)
        self._union_thread.unionReady.connect(
            lambda payload: self._on_export_union_ready(ids, payload)
        )
        self._union_thread.failed.connect(self._on_export_union_failed)
        self._union_thread.finished.connect(self._on_union_thread_finished)
        self._union_thread.finished.connect(self._union_thread.deleteLater)
        self._union_thread.start()

    def _close_export_progress(self) -> None:
        """Close/delete the busy dialog without re-entering the cancel slot.

        QProgressDialog.close() emits ``canceled``; without blocking it the
        cancel handler would recursively clear ``_export_progress`` and the
        outer call would then touch a None object (this used to break the
        whole export flow after the outline union finished).
        """
        progress = self._export_progress
        if progress is None:
            return
        self._export_progress = None
        try:
            progress.blockSignals(True)
            progress.canceled.disconnect()
        except (TypeError, RuntimeError):
            pass
        progress.close()
        progress.deleteLater()

    def _on_export_progress_canceled(self) -> None:
        """The union computation cannot be interrupted, but its result can be
        discarded once it finishes."""
        self._export_abandoned = True
        self._close_export_progress()
        self.status_hint.setText("已取消轮廓计算。")

    def _on_union_thread_finished(self) -> None:
        self._union_thread = None

    def _on_export_union_ready(self, ids, payload) -> None:
        self._close_export_progress()
        if self._export_abandoned or not self.isVisible():
            self._export_abandoned = False
            self._exporting = False
            self._update_stage_ui()
            return
        self._exporting = False
        self._update_stage_ui()
        union_world, count = payload
        dialog = ExportDialog(
            self.model, ids, union_world, count,
            output_dir=self._output_dir, parent=self,
        )
        dialog.exec_()
        if dialog.exported_path:
            self.status_hint.setText("已导出：" + dialog.exported_path)
        self._update_stage_ui()
        self._update_status()

    def _on_export_union_failed(self, message: str) -> None:
        self._close_export_progress()
        abandoned = self._export_abandoned
        self._export_abandoned = False
        self._exporting = False
        self._update_stage_ui()
        if abandoned or not self.isVisible():
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("轮廓计算失败")
        box.setText("无法合并所选区块的轮廓。")
        box.setDetailedText(message)
        box.exec_()

    # -- shutdown ------------------------------------------------------
    @staticmethod
    def _detach_thread(thread) -> None:
        """Keep a running worker alive after the window is gone."""
        if thread is None:
            return
        try:
            if isinstance(thread, LoadThread):
                thread.progress.disconnect()
                thread.loaded.disconnect()
                thread.failed.disconnect()
            elif isinstance(thread, UnionThread):
                thread.unionReady.disconnect()
                thread.failed.disconnect()
            elif isinstance(thread, DownloadThread):
                thread.progress.disconnect()
                thread.finished_ok.disconnect()
                thread.failed.disconnect()
        except TypeError:
            pass
        thread.setParent(None)
        _PENDING_THREADS.add(thread)
        thread.finished.connect(lambda t=thread: _PENDING_THREADS.discard(t))

    def closeEvent(self, event):
        if self._load_thread is not None and self._load_thread.isRunning():
            self._load_thread.cancel()
            if not self._load_thread.wait(15000):
                # Detach the still-running thread so it cannot be destroyed
                # together with the window (it will exit on its own).
                self._detach_thread(self._load_thread)
                self._load_thread = None
        if self._union_thread is not None and self._union_thread.isRunning():
            if not self._union_thread.wait(2000):
                self._detach_thread(self._union_thread)
                self._union_thread = None
        if self._download_thread is not None and self._download_thread.isRunning():
            self._download_thread.cancel()
            if not self._download_thread.wait(5000):
                self._detach_thread(self._download_thread)
                self._download_thread = None
        self._close_download_progress()
        self._close_export_progress()
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("window/splitter", self.splitter.saveState())
        self.settings.sync()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def _install_crash_handler() -> None:
    """Write unexpected exceptions to crash.log and show a message box."""

    def handler(exc_type, exc_value, tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, tb))
        try:
            with open(os.path.join(SCRIPT_DIR, "crash.log"), "a", encoding="utf-8") as fh:
                fh.write(datetime.now().strftime("%Y-%m-%d %H:%M:%S") + "\n")
                fh.write(text + "\n")
        except Exception:
            pass
        try:
            box = QMessageBox()
            box.setIcon(QMessageBox.Critical)
            box.setWindowTitle("程序错误")
            box.setText("程序发生未处理的异常，详情已写入 crash.log。")
            box.setDetailedText(text)
            box.exec_()
        except Exception:
            pass

    sys.excepthook = handler


def _run_selftest() -> int:
    """Headless self test used when packaging / verifying the EXE.

    Loads the real shapefiles, renders a small outline PNG and writes the
    result to ``selftest.log`` next to the executable.  Returns 0 on success.
    """
    log_path = os.path.join(SCRIPT_DIR, "selftest.log")
    lines = []
    code = 0
    try:
        paths = None
        for root in _DATA_ROOTS:
            candidate = resolve_data_paths(root)
            if candidate[0] and candidate[1]:
                paths = candidate
                break
        if not paths:
            raise RuntimeError("ADM1/ADM2 data not found under: " + "; ".join(_DATA_ROOTS))
        lines.append(f"data: {paths[0]} | {paths[1]}")
        model = load_model(paths[0], paths[1])
        lines.append(f"ADM1={len(model.adm1)} ADM2={len(model.adm2)}")
        selected = None
        for idx, children in enumerate(model.children):
            if len(children) >= 3:
                selected = idx
                break
        if selected is None:
            raise RuntimeError("no ADM1 with at least 3 ADM2 children")
        ids = model.children[selected][:5]
        geoms = [model.adm2.geoms[i] for i in ids]
        union = compute_union(geoms)
        world = project_union_to_world(union)
        image = render_outline_image(
            world, 800, 600,
            colors=palette_colors("蓝"),
            fill=True, fill_alpha=0.6, line_width_px=2.0, smooth_px=4.0,
        )
        out_png = os.path.join(SCRIPT_DIR, "_selftest.png")
        if not image.save(out_png, "PNG"):
            raise RuntimeError("failed to save test PNG")
        lines.append(f"render OK: {out_png} {image.width()}x{image.height()}")
        lines.append("OK")
        try:
            os.remove(out_png)
        except OSError:
            pass
    except Exception:
        code = 1
        lines.append("FAILED")
        lines.append(traceback.format_exc())
    try:
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except Exception:
        pass
    return code


def _run_export_selftest() -> int:
    """Internal automated check of the complete export pipeline.

    Drives the real MainWindow (invisible) through ADM1 selection, ADM2
    selection, ``_on_export`` union computation, the export dialog, a stubbed
    native Save-As dialog and the final PNG write.  Used to verify the packaged
    EXE; writes the result to ``export_selftest.log``.
    """
    app = QApplication.instance()
    if app is None:
        return 1
    log_path = os.path.join(SCRIPT_DIR, "export_selftest.log")
    target = os.path.join(SCRIPT_DIR, "_export_selftest.png")
    for path in (log_path, target):
        try:
            os.remove(path)
        except OSError:
            pass

    errors: list = []
    result: list = []

    def hook(exc_type, exc_value, tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, tb))
        errors.append(text)
        try:
            print(text, file=sys.stderr, flush=True)
        except Exception:
            pass

    old_hook = sys.excepthook
    sys.excepthook = hook
    original_get_save = QFileDialog.getSaveFileName
    original_success = ExportDialog._show_success
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (target, "PNG 图像 (*.png)"))
    ExportDialog._show_success = lambda self, path: None

    window = MainWindow()
    window.setAttribute(Qt.WA_DontShowOnScreen, True)
    window.resize(1360, 820)
    window.show()
    state = {"t0": time.time(), "clicked": False, "selected": False}

    def finish(ok: bool, message: str) -> None:
        if ok and os.path.isfile(target) and os.path.getsize(target) > 1000:
            image = QImage(target)
            result.append(
                f"OK {image.width()}x{image.height()} alpha={image.hasAlphaChannel()}"
            )
            try:
                os.remove(target)
            except OSError:
                pass
        else:
            result.append("FAILED: " + message)
        try:
            window.close()
        except Exception:
            pass
        app.quit()

    def file_poll() -> None:
        if os.path.isfile(target) and os.path.getsize(target) > 1000:
            finish(True, "")
        elif time.time() - state["t0"] > 150:
            finish(False, "export timed out")
        else:
            QTimer.singleShot(250, file_poll)

    def dialog_poll() -> None:
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, ExportDialog):
            dialog.export_btn.click()
            QTimer.singleShot(250, file_poll)
        elif time.time() - state["t0"] > 150:
            finish(False, "export dialog did not open")
        else:
            QTimer.singleShot(250, dialog_poll)

    def poll() -> None:
        try:
            if window.model is None or window.canvas is None:
                if time.time() - state["t0"] > 150:
                    finish(False, "data loading timed out")
                else:
                    QTimer.singleShot(300, poll)
                return
            if window.stage == 1 and not state["selected"]:
                ca = [i for i, n in enumerate(window.model.adm1.names) if n == "California"][0]
                tx = [i for i, n in enumerate(window.model.adm1.names) if n == "Texas"][0]
                window.canvas.set_selection("adm1", [ca, tx])
                window._on_continue()
                state["selected"] = True
                QTimer.singleShot(300, poll)
            elif window.stage == 2 and not state["clicked"]:
                ids = window.canvas.candidate_ids()[:9]
                window.canvas.set_selection("adm2", ids)
                window._on_export()
                state["clicked"] = True
                QTimer.singleShot(250, dialog_poll)
            elif time.time() - state["t0"] > 150:
                finish(False, "selection/export did not complete")
            else:
                QTimer.singleShot(300, poll)
        except Exception:
            errors.append(traceback.format_exc())
            finish(False, "exception while driving the export flow")

    QTimer.singleShot(300, poll)
    app.exec_()

    sys.excepthook = old_hook
    QFileDialog.getSaveFileName = original_get_save
    ExportDialog._show_success = original_success
    ok = bool(result) and result[0].startswith("OK") and not errors
    lines = result + errors
    try:
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except Exception:
        pass
    return 0 if ok else 1


def _run_net_selftest() -> int:
    """Check that HTTPS + redirects to the official CGAZ download work in the
    packaged EXE (used for build verification)."""
    import urllib.request

    from download_data import CGAZ_BASE_URL

    log_path = os.path.join(SCRIPT_DIR, "net_selftest.log")
    lines = []
    code = 0
    try:
        url = CGAZ_BASE_URL + CGAZ_ITEMS[0]["zip"]
        request = urllib.request.Request(
            url, method="HEAD", headers={"User-Agent": "CGAZMap/1.0"}
        )
        with urllib.request.urlopen(request, timeout=45) as response:
            lines.append(
                f"status={getattr(response, 'status', '?')} "
                f"size={response.headers.get('Content-Length')} "
                f"url={response.url}"
            )
        lines.append("OK")
    except Exception:
        code = 1
        lines.append("FAILED")
        lines.append(traceback.format_exc())
    try:
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except Exception:
        pass
    return code


def main() -> int:
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_SETTINGS)
    app.setOrganizationName(APP_ORG)
    _apply_classic_theme(app)
    app.setStyleSheet(APP_QSS)
    _install_crash_handler()
    if "--selftest" in sys.argv:
        return _run_selftest()
    if "--export-selftest" in sys.argv:
        return _run_export_selftest()
    if "--net-selftest" in sys.argv:
        return _run_net_selftest()
    window = MainWindow()
    window.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
