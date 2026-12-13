"""Interactive map canvas for the CGAZ region selector.

Implements pan / zoom, left-click toggling, right-button drag "quick
multi-select" marquee, hover highlighting and numbered selection badges.

The geometry is painted in Web-Mercator world coordinates (radians) using a
QPainter transform; pens are cosmetic so outlines stay at a constant screen
width at every zoom level.
"""

from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import Point, box

from PyQt5.QtCore import QPoint, QPointF, QRect, QRectF, Qt, pyqtSignal
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt5.QtWidgets import QMenu, QWidget

from geo_model import project_lonlat, unproject_world
from path_utils import add_geometry_to_path, geometry_to_path

# ---------------------------------------------------------------------------
# Visual theme (classic Win9x / VC++ 6.0 inspired)
# ---------------------------------------------------------------------------
OCEAN_COLOR = QColor("#D6E4EE")
LAND_FILL = QColor("#FFFFFF")
LAND_LINE = QColor("#808080")
LAND_LINE_HOVER = QColor("#000080")

STAGE2_LAND_FILL = QColor("#E8E8E8")
STAGE2_LAND_LINE = QColor("#A0A0A0")
STAGE2_PARENT_LINE = QColor("#808080")
CANDIDATE_FILL = QColor(255, 255, 255, 200)
CANDIDATE_LINE = QColor("#909090")

# Classic VGA-ish palette for selected regions.
SELECTION_COLORS = [
    "#000080", "#800000", "#008000", "#808000", "#800080", "#008080",
    "#0000C0", "#C00000", "#006400", "#C06000", "#4B0082", "#8B4513",
]

BADGE_BORDER = QColor(0, 0, 0)
BADGE_TEXT = QColor(255, 255, 255)
HOVER_PEN = QColor("#000000")


def _selection_color(position: int) -> QColor:
    return QColor(SELECTION_COLORS[position % len(SELECTION_COLORS)])


# ---------------------------------------------------------------------------
# Canvas
# ---------------------------------------------------------------------------
class MapCanvas(QWidget):
    selectionChanged = pyqtSignal(str)   # "adm1" / "adm2"
    hoverChanged = pyqtSignal(str)
    viewChanged = pyqtSignal()
    cursorMoved = pyqtSignal(float, float)  # lon, lat degrees

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.model = model
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(420, 320)
        self.setCursor(Qt.ArrowCursor)

        self.stage = 1
        self.adm1_sel: list[int] = []
        self.adm2_sel: list[int] = []

        # ADM2 candidates of the current stage-2 session
        self._cand_ids = np.empty(0, dtype=np.int64)
        self._cand_mask = np.zeros(len(model.adm2), dtype=bool)

        # vector paths
        self._adm1_paths = [geometry_to_path(g) for g in model.adm1.display]
        self._adm1_bounds = [p.boundingRect() for p in self._adm1_paths]
        self._adm1_combined = QPainterPath()
        for path in self._adm1_paths:
            self._adm1_combined.addPath(path)
        self._adm1_combined.setFillRule(Qt.WindingFill)
        self._adm1_combined_bounds = self._adm1_combined.boundingRect()

        self._adm2_combined = QPainterPath()
        self._adm2_combined_bounds = QRectF()
        self._adm2_cache: dict[int, QPainterPath] = {}
        self._adm2_cache_bounds: dict[int, QRectF] = {}

        self._hover_kind: str | None = None
        self._hover_index = -1

        # interaction state
        self._press_pos: QPoint | None = None
        self._last_pos: QPoint | None = None
        self._pan_button = None
        self._panning = False
        self._brush_start: QPoint | None = None
        self._brush_rect: QRect | None = None
        self._brush_mode = "add"

        # view state (world coordinates, Mercator radians)
        self._center = (0.0, 0.0)
        self._scale = 0.0
        self._fit_scale = 1.0
        self._min_scale = 1e-4
        self._max_scale = 2.0e6
        self._needs_initial_fit = True

        self._default_font = QFont(self.font())
        self._default_font.setPointSizeF(7.0)

    # ------------------------------------------------------------------
    # View helpers
    # ------------------------------------------------------------------
    def _view_world_rect(self) -> QRectF:
        if self._scale <= 0:
            return QRectF()
        half_w = (self.width() / 2.0) / self._scale
        half_h = (self.height() / 2.0) / self._scale
        cx, cy = self._center
        return QRectF(cx - half_w, cy - half_h, 2 * half_w, 2 * half_h)

    def world_to_screen_xy(self, wx: float, wy: float) -> tuple[float, float]:
        sx = (wx - self._center[0]) * self._scale + self.width() / 2.0
        sy = self.height() / 2.0 - (wy - self._center[1]) * self._scale
        return sx, sy

    def screen_to_world(self, pos: QPoint | QPointF) -> tuple[float, float]:
        wx = (pos.x() - self.width() / 2.0) / self._scale + self._center[0]
        wy = self._center[1] - (pos.y() - self.height() / 2.0) / self._scale
        return wx, wy

    def _clamp_scale(self, scale: float) -> float:
        return max(self._min_scale, min(self._max_scale, scale))

    def _set_view(self, center: tuple[float, float], scale: float, notify: bool = True) -> None:
        self._center = center
        self._scale = self._clamp_scale(scale)
        self.update()
        if notify:
            self.viewChanged.emit()

    def fit_bounds_world(self, x0: float, y0: float, x1: float, y1: float,
                         padding: float = 0.06) -> None:
        width = max(50, self.width())
        height = max(50, self.height())
        dx = max(x1 - x0, 1e-9)
        dy = max(y1 - y0, 1e-9)
        scale = min(width * (1.0 - 2 * padding) / dx,
                    height * (1.0 - 2 * padding) / dy)
        scale = self._clamp_scale(scale)
        self._fit_scale = scale
        self._center = ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
        self._scale = scale
        self.update()
        self.viewChanged.emit()

    def fit_all(self) -> None:
        if self.model is None or self.width() <= 2:
            return
        minx, miny, maxx, maxy = self.model.world_bounds
        world = project_lonlat(np.array([[minx, miny], [maxx, maxy]]))
        x0, x1 = float(world[0, 0]), float(world[1, 0])
        y0, y1 = float(world[0, 1]), float(world[1, 1])
        self.fit_bounds_world(x0, y0, x1, y1, padding=0.045)
        self._fit_scale = self._scale
        self._min_scale = self._fit_scale * 0.55
        self._max_scale = max(2.0e6, self._fit_scale * 20000.0)

    def fit_lonlat_bounds(self, minx: float, miny: float, maxx: float, maxy: float,
                          padding: float = 0.10) -> None:
        world = project_lonlat(np.array([[minx, miny], [maxx, maxy]]))
        self.fit_bounds_world(float(world[0, 0]), float(world[0, 1]),
                              float(world[1, 0]), float(world[1, 1]),
                              padding=padding)

    def fit_region(self, kind: str, index: int) -> None:
        layer = self.model.adm1 if kind == "adm1" else self.model.adm2
        if index < 0 or index >= len(layer):
            return
        minx, miny, maxx, maxy = layer.bounds[index]
        if not np.isfinite([minx, miny, maxx, maxy]).all():
            return
        # Make tiny features visible with a sensible minimum span.
        span_x = max(maxx - minx, 0.02)
        span_y = max(maxy - miny, 0.02)
        cx = (minx + maxx) / 2.0
        cy = (miny + maxy) / 2.0
        self.fit_lonlat_bounds(cx - span_x / 2, cy - span_y / 2,
                               cx + span_x / 2, cy + span_y / 2, padding=0.12)

    def fit_selection(self) -> None:
        ids = self.adm1_sel if self.stage == 1 else self.adm2_sel
        layer = self.model.adm1 if self.stage == 1 else self.model.adm2
        if not ids and self.stage == 2:
            # Nothing checked yet: frame the selected ADM1 parents instead.
            ids = self.adm1_sel
            layer = self.model.adm1
        if not ids:
            self.fit_all()
            return
        bounds = layer.bounds[np.asarray(ids, dtype=np.int64)]
        minx = float(np.nanmin(bounds[:, 0]))
        miny = float(np.nanmin(bounds[:, 1]))
        maxx = float(np.nanmax(bounds[:, 2]))
        maxy = float(np.nanmax(bounds[:, 3]))
        span_x = max(maxx - minx, 0.05)
        span_y = max(maxy - miny, 0.05)
        cx = (minx + maxx) / 2.0
        cy = (miny + maxy) / 2.0
        self.fit_lonlat_bounds(cx - span_x * 0.6, cy - span_y * 0.6,
                               cx + span_x * 0.6, cy + span_y * 0.6, padding=0.08)

    def zoom_by(self, factor: float, anchor: QPoint | None = None) -> None:
        if anchor is None:
            anchor = QPoint(self.width() // 2, self.height() // 2)
        self._zoom_at(anchor, factor)

    def _zoom_at(self, pos: QPoint, factor: float) -> None:
        if self._scale <= 0:
            return
        wx, wy = self.screen_to_world(pos)
        new_scale = self._clamp_scale(self._scale * factor)
        if abs(new_scale - self._scale) < 1e-12:
            return
        cx = wx - (pos.x() - self.width() / 2.0) / new_scale
        cy = wy + (pos.y() - self.height() / 2.0) / new_scale
        self._set_view((cx, cy), new_scale)

    # ------------------------------------------------------------------
    # Selection helpers
    # ------------------------------------------------------------------
    def set_stage(self, stage: int, candidates=None) -> None:
        self.stage = stage
        if candidates is not None:
            self.set_candidates(candidates)
        self._hover_kind = None
        self._hover_index = -1
        self.update()
        self.viewChanged.emit()

    def set_candidates(self, indices) -> None:
        ids = np.asarray(sorted(set(int(i) for i in indices)), dtype=np.int64)
        self._cand_ids = ids
        mask = np.zeros(len(self.model.adm2), dtype=bool)
        if len(ids):
            mask[ids] = True
        self._cand_mask = mask

        combined = QPainterPath()
        for idx in ids:
            add_geometry_to_path(combined, self.model.adm2.display[idx])
        combined.setFillRule(Qt.WindingFill)
        self._adm2_combined = combined
        self._adm2_combined_bounds = combined.boundingRect()
        self._adm2_cache.clear()
        self._adm2_cache_bounds.clear()
        self.update()

    def candidate_ids(self) -> list[int]:
        return [int(i) for i in self._cand_ids]

    def selection(self, kind: str) -> list[int]:
        return list(self.adm1_sel if kind == "adm1" else self.adm2_sel)

    def set_selection(self, kind: str, indices, notify: bool = True) -> None:
        unique: list[int] = []
        seen = set()
        for idx in indices:
            idx = int(idx)
            if idx in seen:
                continue
            seen.add(idx)
            unique.append(idx)
        if kind == "adm1":
            self.adm1_sel = unique
        else:
            self.adm2_sel = unique
        self.update()
        if notify:
            self.selectionChanged.emit(kind)

    def toggle_region(self, kind: str, index: int) -> None:
        target = self.adm1_sel if kind == "adm1" else self.adm2_sel
        index = int(index)
        if index in target:
            target.remove(index)
        else:
            target.append(index)
        self.update()
        self.selectionChanged.emit(kind)

    def clear_selection(self, kind: str | None = None) -> None:
        changed = False
        if kind in (None, "adm1") and self.adm1_sel:
            self.adm1_sel = []
            changed = True
        if kind in (None, "adm2") and self.adm2_sel:
            self.adm2_sel = []
            changed = True
        if changed:
            self.update()
            self.selectionChanged.emit(kind or "adm2")

    def color_for_position(self, position: int) -> QColor:
        return _selection_color(position)

    # ------------------------------------------------------------------
    # Gestures
    # ------------------------------------------------------------------
    def _feature_at(self, pos: QPoint):
        if self.model is None or self._scale <= 0:
            return None
        wx, wy = self.screen_to_world(pos)
        lonlat = unproject_world(np.array([[wx, wy]], dtype=np.float64))[0]
        point = Point(float(lonlat[0]), float(lonlat[1]))
        if self.stage == 1:
            layer = self.model.adm1
            for idx in layer.tree.query(point):
                if layer.display[idx].intersects(point):
                    return "adm1", int(idx)
            return None
        layer = self.model.adm2
        for idx in layer.tree.query(point):
            idx = int(idx)
            if self._cand_mask[idx] and layer.display[idx].intersects(point):
                return "adm2", idx
        return None

    def _features_in_screen_rect(self, rect: QRect) -> list[int]:
        if self.model is None or self._scale <= 0:
            return []
        p0 = self.screen_to_world(rect.topLeft())
        p1 = self.screen_to_world(rect.bottomRight())
        corners = unproject_world(np.array([p0, p1], dtype=np.float64))
        lon_min = float(np.clip(corners[:, 0].min(), -180.0, 180.0))
        lon_max = float(np.clip(corners[:, 0].max(), -180.0, 180.0))
        lat_min = float(np.clip(corners[:, 1].min(), -89.9, 89.9))
        lat_max = float(np.clip(corners[:, 1].max(), -89.9, 89.9))
        if lon_max - lon_min <= 0 or lat_max - lat_min <= 0:
            return []
        query = box(lon_min, lat_min, lon_max, lat_max)
        if self.stage == 1:
            layer = self.model.adm1
            hits = layer.tree.query(query, predicate="intersects")
            return [int(i) for i in hits]
        layer = self.model.adm2
        hits = layer.tree.query(query, predicate="intersects")
        return [int(i) for i in hits if self._cand_mask[int(i)]]

    def _apply_brush(self, rect: QRect) -> None:
        ids = self._features_in_screen_rect(rect)
        if self._brush_mode == "remove":
            target = self.adm1_sel if self.stage == 1 else self.adm2_sel
            drop = set(ids)
            target[:] = [i for i in target if i not in drop]
        else:
            target = self.adm1_sel if self.stage == 1 else self.adm2_sel
            existing = set(target)
            layer = self.model.adm1 if self.stage == 1 else self.model.adm2
            # order by on-screen label position for predictable numbering
            def sort_key(idx):
                wx, wy = layer.labels[idx]
                sx, sy = self.world_to_screen_xy(wx, wy)
                return (sy, sx)
            for idx in sorted(ids, key=sort_key):
                if idx not in existing:
                    target.append(idx)
                    existing.add(idx)
        self.update()
        self.selectionChanged.emit("adm1" if self.stage == 1 else "adm2")

    def _select_all_in_view(self) -> None:
        if self._scale <= 0:
            return
        rect = self.rect().adjusted(1, 1, -1, -1)
        ids = self._features_in_screen_rect(rect)
        target = self.adm1_sel if self.stage == 1 else self.adm2_sel
        existing = set(target)
        layer = self.model.adm1 if self.stage == 1 else self.model.adm2

        def sort_key(idx):
            wx, wy = layer.labels[idx]
            sx, sy = self.world_to_screen_xy(wx, wy)
            return (sy, sx)

        for idx in sorted(ids, key=sort_key):
            if idx not in existing:
                target.append(idx)
                existing.add(idx)
        self.update()
        self.selectionChanged.emit("adm1" if self.stage == 1 else "adm2")

    def select_all_candidates(self) -> None:
        target_kind = "adm1" if self.stage == 1 else "adm2"
        if self.stage == 1:
            ids = list(range(len(self.model.adm1)))
        else:
            ids = [int(i) for i in self._cand_ids]
        target = self.adm1_sel if self.stage == 1 else self.adm2_sel
        existing = set(target)
        for idx in ids:
            if idx not in existing:
                target.append(idx)
                existing.add(idx)
        self.update()
        self.selectionChanged.emit(target_kind)

    # ------------------------------------------------------------------
    # Event handling
    # ------------------------------------------------------------------
    def mousePressEvent(self, event):
        self.setFocus(Qt.MouseFocusReason)
        pos = event.pos()
        if event.button() == Qt.RightButton:
            self._brush_start = pos
            self._brush_rect = QRect(pos, pos)
            subtract = bool(
                event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)
            )
            self._brush_mode = "remove" if subtract else "add"
            self.setCursor(Qt.CrossCursor)
            self.update()
            return
        if event.button() in (Qt.LeftButton, Qt.MiddleButton):
            self._press_pos = pos
            self._last_pos = pos
            self._pan_button = event.button()
            self._panning = False
            return

    def mouseMoveEvent(self, event):
        pos = event.pos()
        if self._scale > 0:
            try:
                wx, wy = self.screen_to_world(pos)
                lonlat = unproject_world(np.array([[wx, wy]], dtype=np.float64))[0]
                self.cursorMoved.emit(float(lonlat[0]), float(lonlat[1]))
            except Exception:
                pass
        if self._brush_start is not None and (event.buttons() & Qt.RightButton):
            self._brush_rect = QRect(self._brush_start, pos).normalized()
            self.update()
            return
        if self._press_pos is not None and self._scale > 0:
            if self._panning or (pos - self._press_pos).manhattanLength() > 3:
                if not self._panning:
                    self._panning = True
                    self.setCursor(Qt.ClosedHandCursor)
                if self._last_pos is not None:
                    dx = pos.x() - self._last_pos.x()
                    dy = pos.y() - self._last_pos.y()
                    cx, cy = self._center
                    self._center = (cx - dx / self._scale, cy + dy / self._scale)
                    self._last_pos = pos
                    self.update()
                return
        if event.buttons() == Qt.NoButton:
            hit = self._feature_at(pos)
            if hit is None:
                if self._hover_kind is not None:
                    self._hover_kind = None
                    self._hover_index = -1
                    self.update()
                    self.hoverChanged.emit("")
            else:
                kind, idx = hit
                if (kind, idx) != (self._hover_kind, self._hover_index):
                    self._hover_kind = kind
                    self._hover_index = idx
                    self.update()
                    if kind == "adm1":
                        self.hoverChanged.emit(self.model.adm1_full_label(idx))
                    else:
                        self.hoverChanged.emit(self.model.adm2_full_label(idx))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.RightButton and self._brush_start is not None:
            rect = QRect(self._brush_start, event.pos()).normalized()
            small = rect.width() < 5 and rect.height() < 5
            self._brush_start = None
            self._brush_rect = None
            self.setCursor(Qt.ArrowCursor)
            self.update()
            if small:
                self._show_context_menu(event.pos())
            else:
                self._apply_brush(rect)
            return
        if event.button() in (Qt.LeftButton, Qt.MiddleButton):
            was_panning = self._panning
            self._press_pos = None
            self._last_pos = None
            self._pan_button = None
            self._panning = False
            if self._scale > 0:
                self.setCursor(Qt.ArrowCursor)
            if not was_panning and event.button() == Qt.LeftButton:
                hit = self._feature_at(event.pos())
                if hit is not None:
                    self.toggle_region(hit[0], hit[1])
                else:
                    self._hover_kind = None
                    self._hover_index = -1
                    self.update()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0 or self._scale <= 0:
            return
        steps = delta / 120.0
        self._zoom_at(event.pos(), 1.25 ** steps)
        event.accept()

    def leaveEvent(self, event):
        if self._hover_kind is not None:
            self._hover_kind = None
            self._hover_index = -1
            self.update()
            self.hoverChanged.emit("")
        super().leaveEvent(event)

    def _show_context_menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        act_all_view = menu.addAction("全选当前视图内的区块")
        menu.addSeparator()
        act_fit = menu.addAction("适应全图 (F)")
        act_fit_sel = menu.addAction("缩放到已选区域 (S)")
        menu.addSeparator()
        act_clear = menu.addAction("清空当前选择")
        chosen = menu.exec_(self.mapToGlobal(pos))
        if chosen is act_all_view:
            self._select_all_in_view()
        elif chosen is act_fit:
            self.fit_all()
        elif chosen is act_fit_sel:
            self.fit_selection()
        elif chosen is act_clear:
            self.clear_selection("adm1" if self.stage == 1 else "adm2")

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_F:
            self.fit_all()
        elif key == Qt.Key_S:
            self.fit_selection()
        elif key == Qt.Key_Escape:
            if self._brush_start is not None:
                self._brush_start = None
                self._brush_rect = None
                self.setCursor(Qt.ArrowCursor)
                self.update()
        elif key in (Qt.Key_Plus, Qt.Key_Equal):
            self.zoom_by(1.25)
        elif key == Qt.Key_Minus:
            self.zoom_by(0.8)
        else:
            super().keyPressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._needs_initial_fit and self.width() > 120 and self.height() > 80:
            self._needs_initial_fit = False
            self.fit_all()

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def _visible_rect(self) -> QRectF:
        return self._view_world_rect()

    def _draw_base_layer(self, painter: QPainter, path: QPainterPath, bounds: QRectF,
                         fill: QColor, line: QColor, width: float) -> None:
        """Draw a large multi-polygon layer quickly.

        Antialiased filling of the combined world path is very expensive
        (hundreds of ms); a hard-edged fill plus an antialiased outline looks
        virtually identical at these colours and is ~15x faster.
        """
        if path.isEmpty() or not bounds.intersects(self._visible_rect()):
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(fill))
        painter.drawPath(path)
        painter.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(line, width)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        painter.restore()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), OCEAN_COLOR)
        if self.model is None or self._scale <= 0:
            painter.end()
            return

        visible = self._visible_rect()
        painter.save()
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        painter.scale(self._scale, -self._scale)
        painter.translate(-self._center[0], -self._center[1])

        if self.stage == 1:
            self._draw_base_layer(painter, self._adm1_combined, self._adm1_combined_bounds,
                                  LAND_FILL, LAND_LINE, 0.8)
            painter.setBrush(Qt.NoBrush)
            for position, idx in enumerate(self.adm1_sel):
                bbox = self._adm1_bounds[idx]
                if not bbox.intersects(visible):
                    continue
                color = _selection_color(position)
                pen = QPen(color.darker(150), 1.7)
                pen.setCosmetic(True)
                painter.setPen(pen)
                fill = QColor(color)
                fill.setAlpha(238)
                painter.setBrush(QBrush(fill))
                painter.drawPath(self._adm1_paths[idx])
        else:
            self._draw_base_layer(painter, self._adm1_combined, self._adm1_combined_bounds,
                                  STAGE2_LAND_FILL, STAGE2_LAND_LINE, 0.8)
            painter.setBrush(Qt.NoBrush)
            for idx in self.adm1_sel:
                if 0 <= idx < len(self._adm1_paths) and self._adm1_bounds[idx].intersects(visible):
                    pen = QPen(STAGE2_PARENT_LINE, 1.4)
                    pen.setCosmetic(True)
                    painter.setPen(pen)
                    painter.drawPath(self._adm1_paths[idx])
            if not self._adm2_combined.isEmpty():
                self._draw_base_layer(painter, self._adm2_combined,
                                      self._adm2_combined_bounds,
                                      CANDIDATE_FILL, CANDIDATE_LINE, 0.7)
            for position, idx in enumerate(self.adm2_sel):
                path = self._adm2_feature_path(idx)
                bbox = self._adm2_feature_bounds(idx)
                if not bbox.intersects(visible):
                    continue
                color = _selection_color(position)
                pen = QPen(color.darker(150), 1.6)
                pen.setCosmetic(True)
                painter.setPen(pen)
                fill = QColor(color)
                fill.setAlpha(238)
                painter.setBrush(QBrush(fill))
                painter.drawPath(path)

        # hover highlight
        if self._hover_index >= 0:
            if self._hover_kind == "adm1" and self.stage == 1:
                pen = QPen(HOVER_PEN, 2.2)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(self._adm1_paths[self._hover_index])
            elif self._hover_kind == "adm2" and self.stage == 2:
                pen = QPen(HOVER_PEN, 2.2)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(self._adm2_feature_path(self._hover_index))

        painter.restore()
        self._draw_badges(painter)
        self._draw_brush(painter)
        painter.end()

    def _adm2_feature_path(self, idx: int) -> QPainterPath:
        path = self._adm2_cache.get(idx)
        if path is None:
            path = geometry_to_path(self.model.adm2.display[idx])
            self._adm2_cache[idx] = path
            self._adm2_cache_bounds[idx] = path.boundingRect()
        return path

    def _adm2_feature_bounds(self, idx: int) -> QRectF:
        bounds = self._adm2_cache_bounds.get(idx)
        if bounds is None:
            self._adm2_feature_path(idx)
            bounds = self._adm2_cache_bounds[idx]
        return bounds

    def _draw_badges(self, painter: QPainter) -> None:
        if self.stage == 1:
            layer = self.model.adm1
            ids = self.adm1_sel
        else:
            layer = self.model.adm2
            ids = self.adm2_sel
        if not ids:
            return
        painter.save()
        compact = len(ids) > 120
        font = QFont(self._default_font)
        if compact:
            font.setPointSizeF(6.5)
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = self.width()
        height = self.height()
        bubble_h = 15.0 if compact else 17.0
        text_pad = 7.0 if compact else 10.0
        drawn_rects: list[QRectF] = []
        for position, idx in enumerate(ids):
            if idx < 0 or idx >= len(layer.labels):
                continue
            wx, wy = layer.labels[idx]
            if not np.isfinite([wx, wy]).all():
                continue
            sx, sy = self.world_to_screen_xy(float(wx), float(wy))
            if sx < -40 or sx > width + 40 or sy < -40 or sy > height + 40:
                continue
            text = str(position + 1)
            text_w = metrics.horizontalAdvance(text)
            bubble_w = max(bubble_h, text_w + text_pad)
            rect = QRectF(sx - bubble_w / 2.0, sy - bubble_h / 2.0, bubble_w, bubble_h)
            if compact:
                expanded = rect.adjusted(-1.0, -1.0, 1.0, 1.0)
                if any(expanded.intersects(other) for other in drawn_rects):
                    # Crowded view: keep a small colour square instead of a tag.
                    painter.setPen(QPen(BADGE_BORDER, 1.0))
                    painter.setBrush(QBrush(_selection_color(position)))
                    painter.drawRect(QRectF(sx - 3.0, sy - 3.0, 6.0, 6.0))
                    continue
                drawn_rects.append(rect)
            painter.setPen(QPen(BADGE_BORDER, 1.0))
            painter.setBrush(QBrush(_selection_color(position)))
            painter.drawRect(rect)
            painter.setPen(BADGE_TEXT)
            painter.drawText(rect, Qt.AlignCenter, text)
        painter.restore()

    def _draw_brush(self, painter: QPainter) -> None:
        if self._brush_rect is None:
            return
        pen = QPen(QColor("#2563EB"), 1.2, Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(QBrush(QColor(37, 99, 235, 34)))
        painter.drawRect(self._brush_rect)
