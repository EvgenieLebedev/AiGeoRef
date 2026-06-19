"""Flask backend for the georeferencing tool.

Pipeline:
  1) /api/reference  - fetch & stitch a satellite basemap mosaic for a bbox
  2) /api/upload     - store the user's image, build a working/preview copy
  3) /api/match      - auto-detect & match keypoints -> control point pairs
  4) /api/georeference - warp the full-res image to a GeoTIFF from the points

Coordinate spaces:
  - user image points are kept in *preview* pixels (the working/preview image
    is exactly what the matcher used, so the frontend and matcher agree);
    full-res = preview * preview_scale.
  - reference points are in mosaic pixels; meta converts them to EPSG:3857.
"""
import io
import json
import os

import cv2
import numpy as np
import rasterio
from flask import Flask, jsonify, request, send_from_directory, send_file
from flask_cors import CORS
from PIL import Image
from rasterio.enums import Resampling

import tiles
import matching
import georeference

Image.MAX_IMAGE_PIXELS = None  # allow very large uploads

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
UPLOADS = os.path.join(DATA, "uploads")
REFDIR = os.path.join(DATA, "reference")
OUTDIR = os.path.join(DATA, "output")
FRONTEND = os.path.join(BASE, "frontend")
for d in (UPLOADS, REFDIR, OUTDIR):
    os.makedirs(d, exist_ok=True)

WORKING_MAX_SIDE = 2200  # max side of the working/preview user image

app = Flask(__name__, static_folder=None)
CORS(app)

# Single-session state (one job at a time is plenty for this tool).
STATE = {
    "ref_meta": None,
    "image": None,   # {orig_path, preview_path, full_w, full_h, prev_w, prev_h, scale}
}


# --------------------------------------------------------------------------- #
# Static frontend
# --------------------------------------------------------------------------- #
@app.route("/")
def index():
    return send_from_directory(FRONTEND, "index.html")


@app.route("/<path:fname>")
def frontend_files(fname):
    if os.path.exists(os.path.join(FRONTEND, fname)):
        return send_from_directory(FRONTEND, fname)
    return ("Not found", 404)


@app.route("/data/<path:fname>")
def data_files(fname):
    return send_from_directory(DATA, fname)


# --------------------------------------------------------------------------- #
# 1. Reference mosaic
# --------------------------------------------------------------------------- #
@app.route("/api/reference", methods=["POST"])
def api_reference():
    body = request.get_json(force=True)
    bbox = body["bbox"]  # [west, south, east, north]
    source = body.get("source", "esri")
    zoom = body.get("zoom")  # optional override

    img, meta = tiles.fetch_mosaic(tuple(bbox), source=source, zoom=zoom)
    ref_path = os.path.join(REFDIR, "reference.png")
    Image.fromarray(img).save(ref_path)
    # cache grayscale for matching
    np.save(os.path.join(REFDIR, "reference_gray.npy"),
            cv2.cvtColor(img, cv2.COLOR_RGB2GRAY))
    meta["path"] = ref_path
    STATE["ref_meta"] = meta
    with open(os.path.join(REFDIR, "meta.json"), "w") as f:
        json.dump({k: v for k, v in meta.items() if k != "path"}, f)

    return jsonify({
        "ref_url": "/data/reference/reference.png",
        "width": meta["width"],
        "height": meta["height"],
        "zoom": meta["zoom"],
        "source": source,
        "res": meta["res"],
        "orig_x": meta["orig_x"],
        "orig_y": meta["orig_y"],
        "bbox": bbox,
    })


# --------------------------------------------------------------------------- #
# 2. Upload user image
# --------------------------------------------------------------------------- #
@app.route("/api/upload", methods=["POST"])
def api_upload():
    f = request.files["file"]
    name = f.filename or "upload.tif"
    orig_path = os.path.join(UPLOADS, name)
    f.save(orig_path)

    # Read with rasterio (handles big GeoTIFF/TIFF); fall back to PIL.
    try:
        with rasterio.open(orig_path) as src:
            full_w, full_h = src.width, src.height
            scale = max(full_w, full_h) / WORKING_MAX_SIDE
            scale = max(scale, 1.0)
            out_w = max(1, int(round(full_w / scale)))
            out_h = max(1, int(round(full_h / scale)))
            count = min(src.count, 3)
            bands = src.read(
                indexes=list(range(1, count + 1)),
                out_shape=(count, out_h, out_w),
                resampling=Resampling.bilinear,
            )
        arr = np.transpose(bands, (1, 2, 0))
        if arr.shape[2] == 1:
            arr = np.repeat(arr, 3, axis=2)
        if arr.dtype != np.uint8:
            arr = _to_uint8(arr)
        preview = Image.fromarray(arr[:, :, :3])
    except Exception:
        im = Image.open(orig_path).convert("RGB")
        full_w, full_h = im.size
        scale = max(max(full_w, full_h) / WORKING_MAX_SIDE, 1.0)
        out_w, out_h = int(full_w / scale), int(full_h / scale)
        preview = im.resize((out_w, out_h), Image.BILINEAR)

    prev_path = os.path.join(UPLOADS, "preview.jpg")
    preview.save(prev_path, quality=90)
    np.save(os.path.join(UPLOADS, "preview_gray.npy"),
            cv2.cvtColor(np.asarray(preview), cv2.COLOR_RGB2GRAY))

    STATE["image"] = {
        "orig_path": orig_path,
        "preview_path": prev_path,
        "full_w": full_w, "full_h": full_h,
        "prev_w": out_w, "prev_h": out_h,
        "scale": scale,
    }
    return jsonify({
        "img_url": "/data/uploads/preview.jpg",
        "full_width": full_w, "full_height": full_h,
        "preview_width": out_w, "preview_height": out_h,
        "scale": scale,
        "name": name,
    })


def _to_uint8(arr):
    arr = arr.astype(np.float32)
    out = np.zeros_like(arr, dtype=np.uint8)
    for c in range(arr.shape[2]):
        ch = arr[:, :, c]
        lo, hi = np.percentile(ch, (2, 98))
        if hi <= lo:
            hi = lo + 1
        out[:, :, c] = np.clip((ch - lo) / (hi - lo) * 255, 0, 255).astype(np.uint8)
    return out


# --------------------------------------------------------------------------- #
# 3. Auto match
# --------------------------------------------------------------------------- #
@app.route("/api/match", methods=["POST"])
def api_match():
    if STATE["ref_meta"] is None or STATE["image"] is None:
        return jsonify({"error": "Need both a reference and an uploaded image."}), 400
    body = request.get_json(force=True) or {}
    detector = body.get("detector", "sift")
    ratio = float(body.get("ratio", 0.75))
    ransac = float(body.get("ransac", 6.0))
    max_points = int(body.get("max_points", 60))

    img_gray = np.load(os.path.join(UPLOADS, "preview_gray.npy"))
    ref_gray = np.load(os.path.join(REFDIR, "reference_gray.npy"))

    res = matching.match_images(img_gray, ref_gray, detector=detector,
                                ratio=ratio, ransac_thresh=ransac)

    img_pts = res["img_pts"]
    ref_pts = res["ref_pts"]

    # Sub-sample to a manageable, well-spread set if there are many inliers.
    if len(img_pts) > max_points:
        idx = _spread_subsample(img_pts, max_points)
        img_pts, ref_pts = img_pts[idx], ref_pts[idx]

    meta = STATE["ref_meta"]
    points = []
    for (ix, iy), (rx, ry) in zip(img_pts, ref_pts):
        lon, lat = tiles.ref_pixel_to_lonlat(float(rx), float(ry), meta)
        points.append({
            "img_x": float(ix), "img_y": float(iy),   # preview pixels
            "ref_x": float(rx), "ref_y": float(ry),   # mosaic pixels
            "lon": lon, "lat": lat,
        })

    return jsonify({
        "points": points,
        "stats": {
            "keypoints_img": res["n_kp_img"],
            "keypoints_ref": res["n_kp_ref"],
            "good_matches": res["n_good"],
            "inliers": res["n_inliers"],
            "returned": len(points),
            "detector": detector,
        },
    })


def _spread_subsample(pts, k):
    """Greedy farthest-point sampling for a spatially well-distributed subset."""
    n = len(pts)
    chosen = [0]
    d = np.linalg.norm(pts - pts[0], axis=1)
    while len(chosen) < k:
        i = int(np.argmax(d))
        chosen.append(i)
        d = np.minimum(d, np.linalg.norm(pts - pts[i], axis=1))
    return np.array(sorted(set(chosen)))


# --------------------------------------------------------------------------- #
# 4. Georeference
# --------------------------------------------------------------------------- #
@app.route("/api/georeference", methods=["POST"])
def api_georeference():
    if STATE["ref_meta"] is None or STATE["image"] is None:
        return jsonify({"error": "Missing reference or image."}), 400
    body = request.get_json(force=True)
    points = body["points"]            # [{img_x, img_y (preview), ref_x, ref_y}]
    method = body.get("method", "polynomial")
    poly_order = int(body.get("poly_order", 1))
    dst_epsg = int(body.get("dst_epsg", 4326))

    if len(points) < 3:
        return jsonify({"error": "At least 3 control points are required."}), 400

    meta = STATE["ref_meta"]
    img = STATE["image"]
    scale = img["scale"]

    gcps = []
    for p in points:
        mx, my = tiles.ref_pixel_to_meters(float(p["ref_x"]), float(p["ref_y"]), meta)
        gcps.append({
            "img_x": float(p["img_x"]) * scale,   # preview -> full res
            "img_y": float(p["img_y"]) * scale,
            "mx": mx, "my": my,
        })

    out_path = os.path.join(OUTDIR, "georeferenced.tif")
    report = georeference.georeference(
        img["orig_path"], gcps, out_path,
        dst_epsg=dst_epsg, method=method, poly_order=poly_order,
    )
    report["out_url"] = "/data/output/georeferenced.tif"
    return jsonify(report)


if __name__ == "__main__":
    print("Georef tool running at http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
