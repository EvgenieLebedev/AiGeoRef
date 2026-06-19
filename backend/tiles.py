"""Web Mercator tile math and basemap mosaic fetching.

We build a reference mosaic in EPSG:3857 (Web Mercator) so that the mapping
pixel <-> projected meters is purely linear (an affine transform). This makes
georeferencing from matched pixels straightforward.
"""
import io
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests
from PIL import Image

TILE_SIZE = 256
# Web Mercator world extent in meters.
ORIGIN_SHIFT = math.pi * 6378137.0  # 20037508.342789244

# Available basemap sources. {s} is substituted for subdomain rotation.
SOURCES = {
    "esri": {
        "url": "https://server.arcgisonline.com/ArcGIS/rest/services/"
               "World_Imagery/MapServer/tile/{z}/{y}/{x}",
        "subdomains": [""],
        "attribution": "Esri World Imagery",
    },
    "google": {
        "url": "https://mt{s}.google.com/vt/lyrs=s&x={x}&y={y}&z={z}",
        "subdomains": ["0", "1", "2", "3"],
        "attribution": "Google Satellite",
    },
}

_HEADERS = {"User-Agent": "georef-tool/1.0 (educational)"}


def lonlat_to_meters(lon, lat):
    """EPSG:4326 -> EPSG:3857 meters."""
    mx = lon * ORIGIN_SHIFT / 180.0
    my = math.log(math.tan((90.0 + lat) * math.pi / 360.0)) / (math.pi / 180.0)
    my = my * ORIGIN_SHIFT / 180.0
    return mx, my


def meters_to_lonlat(mx, my):
    lon = mx / ORIGIN_SHIFT * 180.0
    lat = my / ORIGIN_SHIFT * 180.0
    lat = 180.0 / math.pi * (2 * math.atan(math.exp(lat * math.pi / 180.0)) - math.pi / 2.0)
    return lon, lat


def resolution(zoom):
    """Meters per pixel at the given zoom (at the equator)."""
    return (2 * ORIGIN_SHIFT) / (TILE_SIZE * (2 ** zoom))


def meters_to_pixels(mx, my, zoom):
    res = resolution(zoom)
    px = (mx + ORIGIN_SHIFT) / res
    py = (ORIGIN_SHIFT - my) / res  # y grows downward
    return px, py


def pixels_to_tile(px, py):
    return int(px // TILE_SIZE), int(py // TILE_SIZE)


def choose_zoom(bbox, target_px=3000, max_zoom=20):
    """Pick the highest zoom whose mosaic width stays under ~target_px.

    bbox = (west, south, east, north) in lon/lat.
    """
    west, south, east, north = bbox
    for z in range(max_zoom, 0, -1):
        mx0, my0 = lonlat_to_meters(west, north)
        mx1, my1 = lonlat_to_meters(east, south)
        px0, _ = meters_to_pixels(mx0, my0, z)
        px1, _ = meters_to_pixels(mx1, my1, z)
        width = abs(px1 - px0)
        if width <= target_px:
            return z
    return 1


def fetch_mosaic(bbox, source="esri", zoom=None, max_tiles=144, progress=None):
    """Download and stitch tiles covering bbox.

    Returns (image_rgb_ndarray, meta) where meta describes the affine mapping
    from mosaic pixel coordinates to EPSG:3857 meters:
        mx = orig_x + px * res
        my = orig_y - py * res
    """
    west, south, east, north = bbox
    if zoom is None:
        zoom = choose_zoom(bbox)

    # Clamp zoom down until tile count is acceptable.
    while True:
        mx_w, my_n = lonlat_to_meters(west, north)
        mx_e, my_s = lonlat_to_meters(east, south)
        px_min, py_min = meters_to_pixels(mx_w, my_n, zoom)
        px_max, py_max = meters_to_pixels(mx_e, my_s, zoom)
        tx_min, ty_min = pixels_to_tile(px_min, py_min)
        tx_max, ty_max = pixels_to_tile(px_max, py_max)
        n_tiles = (tx_max - tx_min + 1) * (ty_max - ty_min + 1)
        if n_tiles <= max_tiles or zoom <= 1:
            break
        zoom -= 1

    cols = tx_max - tx_min + 1
    rows = ty_max - ty_min + 1
    mosaic = Image.new("RGB", (cols * TILE_SIZE, rows * TILE_SIZE))

    src = SOURCES[source]
    subdomains = src["subdomains"]
    done = {"n": 0}
    lock = threading.Lock()
    total = cols * rows

    def get_tile(tx, ty):
        s = subdomains[(tx + ty) % len(subdomains)]
        url = src["url"].format(s=s, x=tx, y=ty, z=zoom)
        for attempt in range(3):
            try:
                r = requests.get(url, headers=_HEADERS, timeout=20)
                if r.status_code == 200:
                    return Image.open(io.BytesIO(r.content)).convert("RGB")
            except Exception:
                pass
        return Image.new("RGB", (TILE_SIZE, TILE_SIZE), (40, 40, 40))

    def worker(args):
        i, j = args  # column, row indices
        tx = tx_min + i
        ty = ty_min + j
        tile = get_tile(tx, ty)
        with lock:
            mosaic.paste(tile, (i * TILE_SIZE, j * TILE_SIZE))
            done["n"] += 1
            if progress:
                progress(done["n"], total)

    jobs = [(i, j) for j in range(rows) for i in range(cols)]
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(worker, jobs))

    res = resolution(zoom)
    # Mosaic pixel (0,0) corresponds to the top-left corner of tile (tx_min, ty_min).
    orig_x = -ORIGIN_SHIFT + (tx_min * TILE_SIZE) * res
    orig_y = ORIGIN_SHIFT - (ty_min * TILE_SIZE) * res

    meta = {
        "zoom": zoom,
        "source": source,
        "res": res,           # meters per pixel
        "orig_x": orig_x,     # mercator x of mosaic pixel column 0
        "orig_y": orig_y,     # mercator y of mosaic pixel row 0
        "width": cols * TILE_SIZE,
        "height": rows * TILE_SIZE,
        "bbox": bbox,
        "crs": "EPSG:3857",
    }
    return np.asarray(mosaic), meta


def ref_pixel_to_meters(px, py, meta):
    mx = meta["orig_x"] + px * meta["res"]
    my = meta["orig_y"] - py * meta["res"]
    return mx, my


def ref_pixel_to_lonlat(px, py, meta):
    mx, my = ref_pixel_to_meters(px, py, meta)
    return meters_to_lonlat(mx, my)
