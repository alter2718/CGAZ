"""Merged-outline PNG rendering for the region selector.

The selected ADM2 polygons are merged with shapely; every connected component
of the union is drawn with a colour taken from the chosen palette.  Rendering
happens directly into a QImage at the exact requested pixel size, so the
output has a true alpha channel and does not depend on matplotlib.
"""

from __future__ import annotations

from typing import Optional, Sequence

import numpy as np
import shapely
from shapely.geometry import Polygon

from PyQt5.QtCore import QBuffer, QByteArray, QIODevice, QPointF, Qt
from PyQt5.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF

from geo_model import project_lonlat

# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------
RESOLUTION_PRESETS = [
    ("1920 × 1080（Full HD）", 1920, 1080),
    ("2560 × 1440（2K QHD）", 2560, 1440),
    ("3840 × 2160（4K UHD）", 3840, 2160),
    ("5120 × 2880（5K）", 5120, 2880),
    ("7680 × 4320（8K UHD）", 7680, 4320),
    ("2048 × 2048（方形 2K）", 2048, 2048),
    ("4096 × 4096（方形 4K）", 4096, 4096),
    ("自定义…", 0, 0),
]

OUTPUT_PALETTES = [
    ("黑", ["#1F2937"]),
    ("蓝", ["#0B3D6B", "#155E9A", "#1F7EC2", "#4EA8DD"]),
    ("青", ["#0F5E5A", "#0E8C84", "#14B8A6", "#5EEAD4"]),
    ("橙", ["#8C2D04", "#C2410C", "#EA580C", "#FB923C"]),
    ("红", ["#831843", "#BE185D", "#EC4899", "#F9A8D4"]),
    ("绿", ["#14472B", "#166534", "#15803D", "#4ADE80"]),
    ("紫", ["#3B0764", "#6D28D9", "#8B5CF6", "#C4B5FD"]),
    ("彩虹", ["#E63946", "#F4A261", "#E9C46A", "#2A9D8F",
              "#457B9D", "#8338EC", "#FF006E", "#3A86FF"]),
    ("自定义", []),
]

BACKGROUNDS = [
    ("透明背景", None),
    ("白色背景", "#FFFFFF"),
    ("深色背景", "#0B1220"),
]


def palette_colors(name: str, custom_color: str = "#1F2937") -> list[str]:
    for palette_name, colors in OUTPUT_PALETTES:
        if palette_name == name:
            if palette_name == "自定义":
                return [custom_color]
            return list(colors)
    return ["#1F2937"]


# ---------------------------------------------------------------------------
# Geometry preparation
# ---------------------------------------------------------------------------
def compute_union(geometries) -> shapely.Geometry:
    """Merge the given lon/lat geometries into a single union geometry."""
    geoms = [g for g in geometries if g is not None and not g.is_empty]
    if not geoms:
        raise ValueError("没有可合并的几何数据。")
    try:
        union = shapely.union_all(geoms)
    except Exception:
        fixed = [shapely.make_valid(g) for g in geoms]
        union = shapely.union_all(fixed)
    if union is None or union.is_empty:
        raise ValueError("选区合并结果为空。")
    return union


def _iter_polygons(geom) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return [g for g in geom.geoms if g.geom_type == "Polygon" and not g.is_empty]
    if geom.geom_type in ("GeometryCollection", "MultiLineString", "LineString"):
        out = []
        for part in geom.geoms:
            out.extend(_iter_polygons(part))
        return out
    return []


def polygon_components(geom) -> list[Polygon]:
    """Return the polygon components of *geom*, largest area first."""
    polygons = _iter_polygons(geom)
    polygons.sort(key=lambda p: p.area, reverse=True)
    return polygons


def project_union_to_world(union: shapely.Geometry) -> shapely.Geometry:
    """Convert a lon/lat union into Web-Mercator world coordinates."""
    return shapely.transform(union, project_lonlat, interleaved=True)


def _projected_polygon_path(polygon: Polygon) -> QPainterPath:
    path = QPainterPath()
    rings = [polygon.exterior, *polygon.interiors]
    for ring in rings:
        coords = np.asarray(ring.coords, dtype=np.float64)
        if coords.shape[0] < 2:
            continue
        polygon_f = QPolygonF([QPointF(float(x), float(y)) for x, y in coords])
        path.addPolygon(polygon_f)
    path.setFillRule(Qt.OddEvenFill)
    return path


# ---------------------------------------------------------------------------
# Optional outline smoothing (controlled by the export dialog slider)
# ---------------------------------------------------------------------------
def _drop_tiny_holes(polygons, min_area: float):
    """Remove holes that became tiny rounded specks during smoothing."""
    cleaned = []
    for polygon in polygons:
        small = [ring for ring in polygon.interiors
                 if abs(Polygon(ring).area) < min_area]
        if not small:
            cleaned.append(polygon)
            continue
        holes = [ring for ring in polygon.interiors if ring not in small]
        cleaned.append(Polygon(polygon.exterior, holes))
    return cleaned


def _smooth_polygons(polygons, world_per_px: float, smooth_px: float):
    """Generalise and round the outline; returns polygons in world coords.

    ``smooth_px`` is expressed in output pixels.  A topological simplification
    removes tiny wiggles and a round-join erosion/dilation pass (morphological
    opening + closing) rounds the remaining corners.  That combination always
    produces valid polygons, unlike direct ring filtering on fjord coastlines.
    Small islands keep their original detail.
    """
    if smooth_px <= 0 or world_per_px <= 0:
        return polygons
    smooth_px = min(float(smooth_px), 8.0)
    tolerance = smooth_px * world_per_px * 0.5
    radius = smooth_px * world_per_px * 0.6
    min_feature_area = (smooth_px * world_per_px * 16.0) ** 2
    result = []
    for polygon in polygons:
        if polygon.area < min_feature_area:
            result.append(polygon)
            continue
        try:
            simplified = polygon.simplify(tolerance, preserve_topology=True)
            parts = _iter_polygons(simplified) or [polygon]
        except Exception:
            parts = [polygon]
        for part in parts:
            if part.area < min_feature_area:
                result.append(part)
                continue
            try:
                opened = part.buffer(-radius, quad_segs=16, join_style="round")
                smoothed = opened.buffer(radius, quad_segs=16, join_style="round")
                closed = smoothed.buffer(radius, quad_segs=16, join_style="round")
                smoothed = closed.buffer(-radius, quad_segs=16, join_style="round")
                smoothed_parts = _iter_polygons(smoothed)
                if not smoothed_parts:
                    result.append(part)
                    continue
                smoothed_parts = _drop_tiny_holes(
                    smoothed_parts, (smooth_px * world_per_px * 10.0) ** 2
                )
                new_area = sum(p.area for p in smoothed_parts)
                if abs(new_area - part.area) / max(part.area, 1e-12) > 0.35:
                    result.append(part)
                else:
                    result.extend(smoothed_parts)
            except Exception:
                result.append(part)
    if not result:
        return polygons
    result.sort(key=lambda p: p.area, reverse=True)
    return result


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def render_outline_image(
    union_world: shapely.Geometry,
    width: int,
    height: int,
    colors: Sequence[str],
    fill: bool = True,
    fill_alpha: float = 0.6,
    line_width_px: float = 3.0,
    background_color: Optional[str] = None,
    margin_ratio: float = 0.045,
    smooth_px: float = 0.0,
) -> QImage:
    """Render the merged outline into a fresh ARGB32 QImage.

    Parameters
    ----------
    union_world : shapely.Geometry
        Union of the selected ADM2 geometries, already projected to Mercator
        (see :func:`project_union_to_world`).
    width, height : int
        Exact output resolution in pixels.
    colors : sequence of str
        Hex fill/outline colours; components cycle through this palette.
    fill : bool
        Draw filled polygons when True, outline only when False.
    fill_alpha : float
        0..1 alpha value applied to the fill colour.
    line_width_px : float
        Outline width in output pixels.
    background_color : str or None
        ``None`` renders a transparent background.
    smooth_px : float
        Outline smoothing strength expressed in output pixels (0 = exact
        geometry, larger = smoother generalised outline).
    """
    width = max(16, int(width))
    height = max(16, int(height))
    polygons = polygon_components(union_world)
    if not polygons:
        raise ValueError("选区没有可绘制的多边形。")

    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    if background_color:
        image.fill(QColor(background_color))
    else:
        image.fill(Qt.transparent)

    x0, y0, x1, y1 = union_world.bounds
    dx = max(x1 - x0, 1e-12)
    dy = max(y1 - y0, 1e-12)
    pad_x = dx * margin_ratio
    pad_y = dy * margin_ratio
    x0 -= pad_x
    x1 += pad_x
    y0 -= pad_y
    y1 += pad_y
    span_x = x1 - x0
    span_y = y1 - y0
    scale = min(width / span_x, height / span_y)
    center_x = (x0 + x1) / 2.0
    center_y = (y0 + y1) / 2.0

    if smooth_px and smooth_px > 0.0 and scale > 0.0:
        polygons = _smooth_polygons(polygons, 1.0 / scale, float(smooth_px))
        if not polygons:
            polygons = polygon_components(union_world)

    palette = [QColor(c) for c in colors] or [QColor("#1F2937")]
    alpha = max(0.0, min(1.0, float(fill_alpha)))

    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.translate(width / 2.0, height / 2.0)
    painter.scale(scale, -scale)
    painter.translate(-center_x, -center_y)

    for index, polygon in enumerate(polygons):
        color = palette[index % len(palette)]
        if fill and alpha > 0.0:
            fill_color = QColor(color)
            fill_color.setAlphaF(alpha)
            brush = QBrush(fill_color)
            pen_color = color.darker(165)
        else:
            brush = Qt.NoBrush
            pen_color = color
        pen = QPen(pen_color, float(max(0.1, line_width_px)))
        pen.setCosmetic(True)
        pen.setJoinStyle(Qt.RoundJoin)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(brush)
        painter.drawPath(_projected_polygon_path(polygon))

    painter.end()
    return image


def render_preview_image(
    union_world: shapely.Geometry,
    max_width: int,
    max_height: int,
    colors: Sequence[str],
    fill: bool,
    fill_alpha: float,
    line_width_px: float,
    background_color: Optional[str],
    aspect_width: int,
    aspect_height: int,
    smooth_px: float = 0.0,
) -> QImage:
    """Render a small preview that keeps the aspect ratio of the final output."""
    aspect_width = max(1, int(aspect_width))
    aspect_height = max(1, int(aspect_height))
    scale = min(max_width / aspect_width, max_height / aspect_height)
    width = max(32, int(round(aspect_width * scale)))
    height = max(32, int(round(aspect_height * scale)))
    return render_outline_image(
        union_world,
        width,
        height,
        colors=colors,
        fill=fill,
        fill_alpha=fill_alpha,
        line_width_px=max(1.0, line_width_px * scale),
        background_color=background_color,
        smooth_px=max(0.0, smooth_px * scale),
    )


def image_to_png_bytes(image: QImage) -> bytes:
    array = QByteArray()
    buffer = QBuffer(array)
    buffer.open(QIODevice.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise IOError("无法把图像编码为 PNG。")
    buffer.close()
    return bytes(array)


def save_png(image: QImage, path: str) -> None:
    if not image.save(path, "PNG"):
        raise IOError(f"无法写入 PNG 文件：{path}")
