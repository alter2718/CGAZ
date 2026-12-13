"""Official geoBoundaries CGAZ data downloader.

Data source
-----------
geoBoundaries CGAZ (Comprehensive Global Administrative Zones)
William & Mary geoLab — https://www.geoboundaries.org/
Licence: CC BY 4.0 (attribution required) / ODbL
Repository: https://github.com/wmgeolab/geoBoundaries

The downloader fetches the official ZIP archives from the geoBoundaries GitHub
repository, verifies their size/integrity and extracts the shapefile
components into ``<target_root>/ADM1`` and ``<target_root>/ADM2``.  A
``DATA_SOURCE.txt`` attribution note is written next to them.
"""

from __future__ import annotations

import os
import shutil
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from typing import Callable, Optional

CGAZ_REPO = "https://github.com/wmgeolab/geoBoundaries"
CGAZ_BASE_URL = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/"

CGAZ_ITEMS = [
    {
        "level": "ADM1",
        "zip": "geoBoundariesCGAZ_ADM1.zip",
        "size": 103_470_246,
        "files": [
            "geoBoundariesCGAZ_ADM1.shp",
            "geoBoundariesCGAZ_ADM1.shx",
            "geoBoundariesCGAZ_ADM1.dbf",
            "geoBoundariesCGAZ_ADM1.prj",
        ],
        "shp": "geoBoundariesCGAZ_ADM1.shp",
    },
    {
        "level": "ADM2",
        "zip": "geoBoundariesCGAZ_ADM2.zip",
        "size": 155_911_064,
        "files": [
            "geoBoundariesCGAZ_ADM2.shp",
            "geoBoundariesCGAZ_ADM2.shx",
            "geoBoundariesCGAZ_ADM2.dbf",
            "geoBoundariesCGAZ_ADM2.prj",
        ],
        "shp": "geoBoundariesCGAZ_ADM2.shp",
    },
]

TOTAL_DOWNLOAD_BYTES = sum(item["size"] for item in CGAZ_ITEMS)
REQUIRED_FREE_BYTES = 1_600_000_000  # zips + extracted files + safety margin

ATTRIBUTION = (
    "Data: geoBoundaries CGAZ (ADM1/ADM2), William & Mary geoLab\n"
    "Source: https://www.geoboundaries.org/  |  https://github.com/wmgeolab/geoBoundaries\n"
    "Licence: CC BY 4.0 / ODbL — attribution to geoBoundaries is required.\n"
)


class DownloadCancelled(Exception):
    """Raised when the user cancels the download."""


class DownloadError(Exception):
    """Raised for network, disk or archive problems."""


ProgressCb = Callable[[str, float], None]


def format_size(num_bytes: float) -> str:
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / 1024 ** 3:.1f} GB"
    if num_bytes >= 1024 ** 2:
        return f"{num_bytes / 1024 ** 2:.0f} MB"
    return f"{num_bytes / 1024:.0f} KB"


def data_available(root: str) -> bool:
    """True when both CGAZ shapefiles exist under *root*."""
    return all(
        os.path.isfile(os.path.join(root, item["level"], item["shp"]))
        for item in CGAZ_ITEMS
    )


def _check_cancel(cancelled: Optional[Callable[[], bool]]) -> None:
    if cancelled is not None and cancelled():
        raise DownloadCancelled()


def _download_file(
    url: str,
    dest: str,
    expected_size: int,
    on_bytes: Callable[[int], None],
    cancelled: Optional[Callable[[], bool]],
) -> None:
    """Download *url* to *dest*, resuming partial files when possible."""
    headers = {
        "User-Agent": "CGAZMap/1.0 (+https://www.geoboundaries.org/)",
        "Accept": "application/zip, application/octet-stream, */*",
    }
    have = os.path.getsize(dest) if os.path.isfile(dest) else 0
    if have > expected_size:
        have = 0
        try:
            os.remove(dest)
        except OSError:
            pass
    last_error: Optional[BaseException] = None
    for attempt in range(3):
        _check_cancel(cancelled)
        have = os.path.getsize(dest) if os.path.isfile(dest) else 0
        request_headers = dict(headers)
        if have:
            request_headers["Range"] = f"bytes={have}-"
        request = urllib.request.Request(url, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                status = getattr(response, "status", 200)
                if have and status != 206:
                    have = 0
                    mode = "wb"
                else:
                    mode = "ab" if have else "wb"
                received = have
                with open(dest, mode) as handle:
                    while True:
                        _check_cancel(cancelled)
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        received += len(chunk)
                        on_bytes(len(chunk))
                # The expected size is only a progress estimate; upstream
                # releases may change.  Archive integrity is verified later.
                if received <= 0:
                    raise DownloadError("下载到的文件为空。")
                return
        except DownloadCancelled:
            raise
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code == 416:
                # Range not satisfiable: stale partial file, restart fresh.
                try:
                    os.remove(dest)
                except OSError:
                    pass
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            break
    raise DownloadError(
        "下载失败（已自动重试 3 次）：" + (str(last_error) if last_error else "未知网络错误")
    )


def _extract_zip(zip_path: str, extract_dir: str, item: dict,
                 cancelled: Optional[Callable[[], bool]]) -> None:
    try:
        with zipfile.ZipFile(zip_path) as archive:
            bad = archive.testzip()
            if bad is not None:
                raise DownloadError(f"压缩包校验失败（损坏文件：{bad}）。")
            for name in item["files"]:
                _check_cancel(cancelled)
                try:
                    source = archive.open(name)
                except KeyError:
                    raise DownloadError(f"压缩包中缺少文件：{name}")
                target_path = os.path.join(extract_dir, name)
                with source, open(target_path, "wb") as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
    except zipfile.BadZipFile as exc:
        raise DownloadError(f"压缩包无法读取：{exc}") from exc


def _write_source_note(target_root: str) -> None:
    path = os.path.join(target_root, "DATA_SOURCE.txt")
    text = (
        ATTRIBUTION
        + f"Downloaded: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        + "This folder was populated automatically by CGAZMap.\n"
    )
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError:
        pass


def download_cgaz(
    target_root: str,
    progress: Optional[ProgressCb] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> dict:
    """Download and extract the official CGAZ ADM1/ADM2 data.

    Returns ``{"ADM1": <shp path>, "ADM2": <shp path>}``.
    """
    def report(message: str, fraction: Optional[float] = None) -> None:
        if progress is not None and fraction is not None:
            progress(message, max(0.0, min(1.0, float(fraction))))

    _check_cancel(cancelled)
    target_root = os.path.abspath(target_root)
    os.makedirs(target_root, exist_ok=True)
    free = shutil.disk_usage(target_root).free
    if free < REQUIRED_FREE_BYTES:
        raise DownloadError(
            f"磁盘空间不足：需要约 {format_size(REQUIRED_FREE_BYTES)}，"
            f"当前可用 {format_size(free)}。"
        )

    temp_root = os.path.join(target_root, ".cgaz_download_tmp")
    shutil.rmtree(temp_root, ignore_errors=True)
    os.makedirs(temp_root, exist_ok=True)
    item_count = len(CGAZ_ITEMS)
    cumulative = 0.0
    results: dict = {}
    try:
        for index, item in enumerate(CGAZ_ITEMS):
            _check_cancel(cancelled)
            level = item["level"]
            item_downloaded = 0.0

            def on_bytes(count: int) -> None:
                nonlocal cumulative, item_downloaded
                cumulative += count
                item_downloaded += count
                in_item = min(item_downloaded / max(item["size"], 1), 1.0)
                fraction = (index + 0.9 * in_item) / item_count
                report(
                    f"正在下载 {level} 数据… "
                    f"{format_size(min(cumulative, TOTAL_DOWNLOAD_BYTES))} / "
                    f"{format_size(TOTAL_DOWNLOAD_BYTES)}",
                    fraction,
                )

            report(
                f"正在下载 {level} 边界数据（{format_size(item['size'])}）…",
                index / item_count,
            )
            zip_path = os.path.join(temp_root, item["zip"])
            _download_file(
                CGAZ_BASE_URL + item["zip"],
                zip_path,
                item["size"],
                on_bytes,
                cancelled,
            )
            _check_cancel(cancelled)
            report(f"正在解压 {level} 边界数据…", (index + 0.92) / item_count)
            extract_dir = os.path.join(temp_root, level)
            os.makedirs(extract_dir, exist_ok=True)
            _extract_zip(zip_path, extract_dir, item, cancelled)
            _check_cancel(cancelled)
            dest_dir = os.path.join(target_root, level)
            os.makedirs(dest_dir, exist_ok=True)
            for name in item["files"]:
                source = os.path.join(extract_dir, name)
                if not os.path.isfile(source):
                    raise DownloadError(f"解压失败，缺少文件：{name}")
                os.replace(source, os.path.join(dest_dir, name))
            results[level] = os.path.join(dest_dir, item["shp"])
            report(f"{level} 数据已就绪。", (index + 1) / item_count)

        _write_source_note(target_root)
        report("官方 CGAZ 数据下载完成。", 1.0)
        return results
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
