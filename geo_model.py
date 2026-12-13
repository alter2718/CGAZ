"""Data model for the interactive CGAZ region selector.

Loads the geoBoundaries CGAZ ADM1 / ADM2 shapefiles, prepares simplified
display geometries (fast painting / hit testing) plus precise geometries
(needed for the final outline), and resolves the ADM2 -> ADM1 parent
relationship spatially.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import geopandas as gpd
import numpy as np
import shapely

from iso_names import country_name

MAX_MERCATOR_LAT = 85.0511287798066

ProgressCb = Callable[[str, float], None]


class LoadCancelled(Exception):
    """Raised from the loading thread when the user closes the window."""


# ---------------------------------------------------------------------------
# Projection helpers (lon/lat -> Web Mercator world coordinates, in radians)
# ---------------------------------------------------------------------------
def project_lonlat(coords: np.ndarray) -> np.ndarray:
    """Project an ``(N, 2)`` array of lon/lat degrees to Mercator coordinates."""
    arr = np.asarray(coords, dtype=np.float64)
    lon = arr[..., 0]
    lat = arr[..., 1]
    x = np.radians(lon)
    lat = np.radians(np.clip(lat, -MAX_MERCATOR_LAT, MAX_MERCATOR_LAT))
    y = np.log(np.tan(np.pi / 4.0 + lat / 2.0))
    return np.stack([x, y], axis=-1)


def unproject_world(coords: np.ndarray) -> np.ndarray:
    """Inverse of :func:`project_lonlat` (Mercator -> lon/lat degrees)."""
    arr = np.asarray(coords, dtype=np.float64)
    x = arr[..., 0]
    y = arr[..., 1]
    lon = np.degrees(x)
    lat = np.degrees(2.0 * np.arctan(np.exp(y)) - np.pi / 2.0)
    return np.stack([lon, lat], axis=-1)


def mercator_y(lat_deg: float) -> float:
    lat = math.radians(max(-MAX_MERCATOR_LAT, min(MAX_MERCATOR_LAT, lat_deg)))
    return math.log(math.tan(math.pi / 4.0 + lat / 2.0))


# ---------------------------------------------------------------------------
# Layer / model containers
# ---------------------------------------------------------------------------
@dataclass
class AdminLayer:
    """One administrative level (ADM1 or ADM2)."""

    kind: str                       # "ADM1" or "ADM2"
    names: list                     # English shape names
    iso3: list                      # shapeGroup (ISO3 codes)
    countries: list                 # English country names
    geoms: shapely.GeometryArray    # precise geometries (EPSG:4326)
    display: shapely.GeometryArray  # simplified geometries for display/hit tests
    bounds: np.ndarray              # (N, 4) lon/lat bounds
    labels: np.ndarray              # (N, 2) label anchor in Mercator world coords
    tree: shapely.STRtree           # spatial index over ``display``

    def __len__(self) -> int:
        return len(self.names)


@dataclass
class DataModel:
    adm1: AdminLayer
    adm2: AdminLayer
    adm2_parent: np.ndarray         # (N2,) index into adm1 or -1
    children: list                  # list[list[int]] ADM2 children per ADM1
    world_bounds: tuple             # (min lon, min lat, max lon, max lat)
    adm1_path: str = ""
    adm2_path: str = ""

    # -- convenience ------------------------------------------------------
    def children_of(self, adm1_ids) -> list:
        out = []
        for i in adm1_ids:
            out.extend(self.children[int(i)])
        return out

    def adm1_full_label(self, idx: int) -> str:
        return f"{self.adm1.countries[idx]} · {self.adm1.names[idx]}"

    def adm2_full_label(self, idx: int) -> str:
        p = int(self.adm2_parent[idx])
        if p >= 0:
            return (f"{self.adm2.countries[idx]} · {self.adm1.names[p]} · "
                    f"{self.adm2.names[idx]}")
        return f"{self.adm2.countries[idx]} · {self.adm2.names[idx]}"


# ---------------------------------------------------------------------------
# Shapefile discovery / loading
# ---------------------------------------------------------------------------
def find_shapefile(base_dir: str, filename: str) -> Optional[str]:
    """Find a shapefile by exact name, first in the standard layout, then
    anywhere below *base_dir* (first match wins)."""
    standard = Path(base_dir) / ("ADM1" if "ADM1" in filename else "ADM2") / filename
    if standard.is_file():
        return str(standard)
    if os.path.isdir(base_dir):
        for candidate in sorted(Path(base_dir).rglob(filename)):
            if candidate.is_file():
                return str(candidate)
    return None


def resolve_data_paths(base_dir: str) -> tuple[Optional[str], Optional[str]]:
    adm1 = find_shapefile(base_dir, "geoBoundariesCGAZ_ADM1.shp")
    adm2 = find_shapefile(base_dir, "geoBoundariesCGAZ_ADM2.shp")
    return adm1, adm2


def _read_gdf(path: str) -> gpd.GeoDataFrame:
    columns = ["shapeName", "shapeGroup", "geometry"]
    try:
        gdf = gpd.read_file(path, columns=columns, engine="pyogrio")
    except TypeError:
        gdf = gpd.read_file(path, columns=columns)
    if gdf.crs is not None and not gdf.crs.equals("EPSG:4326"):
        gdf = gdf.to_crs("EPSG:4326")
    gdf = gdf.reset_index(drop=True)
    return gdf


def _make_layer(kind: str, gdf: gpd.GeoDataFrame, tolerance: float) -> AdminLayer:
    geoms = gdf.geometry.values
    n = len(geoms)
    names = [str(v) if v is not None else "" for v in gdf["shapeName"].tolist()]
    iso3 = [str(v) if v is not None else "" for v in gdf["shapeGroup"].tolist()]
    countries = [country_name(code) for code in iso3]

    # simplified copy for painting / hit testing
    try:
        simplified = gdf.geometry.simplify(tolerance, preserve_topology=False)
        disp = simplified.values.copy()
        empty = simplified.is_empty.to_numpy()
        if empty.any():
            disp[empty] = geoms[empty]
    except Exception:
        disp = geoms

    bounds = np.asarray(gdf.geometry.bounds, dtype=np.float64)
    rows_bad = ~np.isfinite(bounds).all(axis=1)
    if rows_bad.any():
        bounds[rows_bad] = np.array([0.0, 0.0, 0.0, 0.0])

    # label anchor: representative point (guaranteed to be inside the polygon)
    labels_lonlat = np.full((n, 2), np.nan, dtype=np.float64)
    try:
        reps = gdf.geometry.representative_point().values
        for i, point in enumerate(reps):
            if point is not None and not point.is_empty:
                labels_lonlat[i, 0] = point.x
                labels_lonlat[i, 1] = point.y
    except Exception:
        labels_lonlat[:, 0] = 0.0
        labels_lonlat[:, 1] = 0.0
    labels = project_lonlat(labels_lonlat)

    tree = shapely.STRtree(disp)
    return AdminLayer(
        kind=kind,
        names=names,
        iso3=iso3,
        countries=countries,
        geoms=geoms,
        display=disp,
        bounds=bounds,
        labels=labels,
        tree=tree,
    )


def _match_parents(adm1: AdminLayer, adm2: AdminLayer) -> np.ndarray:
    """Return the ADM1 index for every ADM2 feature (spatial containment)."""
    n1, n2 = len(adm1), len(adm2)
    parent = np.full(n2, -1, dtype=np.int64)

    rep = adm2.geoms.representative_point()
    points = gpd.GeoDataFrame(geometry=rep, crs="EPSG:4326")
    parents_gdf = gpd.GeoDataFrame(
        {"aidx": np.arange(n1, dtype=np.int64)},
        geometry=adm1.geoms,
        crs="EPSG:4326",
    )
    joined = gpd.sjoin(points, parents_gdf, how="left", predicate="within")
    joined = joined[~joined.index.duplicated(keep="first")]
    left_idx = joined.index.to_numpy()
    aidx = joined["aidx"].to_numpy(dtype=np.float64)
    ok = ~np.isnan(aidx)
    parent[left_idx[ok]] = aidx[ok].astype(np.int64)

    # Fallback for islands / disputed areas that no ADM1 contains: assign by
    # polygon intersection (largest overlap) or nearest ADM1.
    unmatched = np.where(parent < 0)[0]
    if len(unmatched):
        tree = shapely.STRtree(adm1.geoms)
        for i in unmatched:
            geom = adm2.geoms[i]
            if geom is None or geom.is_empty:
                continue
            try:
                cand = tree.query(geom, predicate="intersects")
            except Exception:
                cand = tree.query(geom)
            if len(cand) == 0:
                nearest = tree.nearest(geom)
                if nearest is not None:
                    parent[i] = int(nearest)
                continue
            if len(cand) == 1:
                parent[i] = int(cand[0])
                continue
            try:
                inter = shapely.area(shapely.intersection(geom, adm1.geoms[cand]))
            except Exception:
                parent[i] = int(cand[0])
                continue
            if np.all(np.isnan(inter)):
                parent[i] = int(cand[0])
            else:
                parent[i] = int(cand[int(np.nanargmax(inter))])
    return parent


def _world_bounds(bounds_list) -> tuple:
    all_b = np.vstack(bounds_list)
    minx = float(np.nanmin(all_b[:, 0]))
    miny = float(np.nanmin(all_b[:, 1]))
    maxx = float(np.nanmax(all_b[:, 2]))
    maxy = float(np.nanmax(all_b[:, 3]))
    # pad antimeridian-crossing datasets a little on the x axis
    minx = max(-180.0, minx)
    maxx = min(180.0, maxx)
    return (minx, miny, maxx, maxy)


def load_model(
    adm1_path: str,
    adm2_path: str,
    progress: Optional[ProgressCb] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> DataModel:
    """Read both shapefiles and build the complete data model.

    Parameters
    ----------
    adm1_path, adm2_path : str
        Paths of the two shapefiles (``.shp``).
    progress : callable, optional
        ``progress(message, fraction)`` is called from the worker thread.
    cancelled : callable, optional
        Polled between phases; when it returns True a :class:`LoadCancelled`
        is raised.
    """

    def report(message: str, fraction: float) -> None:
        if progress is not None:
            progress(message, fraction)

    def check_cancel() -> None:
        if cancelled is not None and cancelled():
            raise LoadCancelled()

    report("正在读取 ADM1 边界数据…", 0.04)
    g1 = _read_gdf(adm1_path)
    check_cancel()

    report("正在简化 ADM1 几何…", 0.16)
    adm1 = _make_layer("ADM1", g1, tolerance=0.02)
    del g1
    check_cancel()

    report("正在读取 ADM2 边界数据（文件较大，请稍候）…", 0.30)
    g2 = _read_gdf(adm2_path)
    check_cancel()

    report("正在简化 ADM2 几何…", 0.52)
    adm2 = _make_layer("ADM2", g2, tolerance=0.012)
    del g2
    check_cancel()

    report("正在计算 ADM2 → ADM1 空间归属…", 0.70)
    parent = _match_parents(adm1, adm2)
    check_cancel()

    report("正在建立空间索引…", 0.92)
    children = [[] for _ in range(len(adm1))]
    for idx, p in enumerate(parent):
        if p >= 0:
            children[int(p)].append(idx)

    world_bounds = _world_bounds([adm1.bounds, adm2.bounds])
    report("数据加载完成", 1.0)
    return DataModel(
        adm1=adm1,
        adm2=adm2,
        adm2_parent=parent,
        children=children,
        world_bounds=world_bounds,
        adm1_path=adm1_path,
        adm2_path=adm2_path,
    )


def format_bounds(bounds: tuple) -> str:
    minx, miny, maxx, maxy = bounds
    return f"[{minx:.2f}, {miny:.2f}] – [{maxx:.2f}, {maxy:.2f}]"
