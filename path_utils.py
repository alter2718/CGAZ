"""Shared shapely -> QPainterPath helpers (lon/lat in, Mercator world out)."""

from __future__ import annotations

import numpy as np
from shapely.geometry import Polygon

from PyQt5.QtCore import QPointF, Qt
from PyQt5.QtGui import QPainterPath, QPolygonF

from geo_model import project_lonlat


def ring_polygon(ring_coords) -> QPolygonF | None:
    """Project one lon/lat ring and wrap it in a QPolygonF."""
    arr = np.asarray(ring_coords, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[0] < 2:
        return None
    world = project_lonlat(arr)
    return QPolygonF([QPointF(float(x), float(y)) for x, y in world])


def add_polygon_to_path(path: QPainterPath, polygon: Polygon) -> None:
    """Append one shapely Polygon (exterior + holes) to *path*."""
    try:
        rings = [polygon.exterior, *polygon.interiors]
    except AttributeError:
        return
    for ring in rings:
        polygon_f = ring_polygon(ring.coords)
        if polygon_f is not None and polygon_f.count() >= 2:
            path.addPolygon(polygon_f)


def add_geometry_to_path(path: QPainterPath, geom) -> None:
    """Append every polygon ring of *geom* (lon/lat degrees) to *path*."""
    if geom is None or geom.is_empty:
        return
    geom_type = geom.geom_type
    if geom_type == "Polygon":
        polygons = [geom]
    elif geom_type == "MultiPolygon":
        polygons = list(geom.geoms)
    elif geom_type == "GeometryCollection":
        polygons = []
        for part in geom.geoms:
            if part.geom_type == "Polygon":
                polygons.append(part)
            elif part.geom_type == "MultiPolygon":
                polygons.extend(part.geoms)
    else:
        polygons = []
    for polygon in polygons:
        add_polygon_to_path(path, polygon)


def geometry_to_path(geom) -> QPainterPath:
    path = QPainterPath()
    add_geometry_to_path(path, geom)
    path.setFillRule(Qt.OddEvenFill)
    return path
