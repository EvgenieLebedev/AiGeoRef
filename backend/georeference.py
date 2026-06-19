"""Georeference an ungeoreferenced image from ground control points.

A GCP links a pixel in the source image (col,row at full resolution) to a
projected location (EPSG:3857 meters). We attach the GCPs to the source via a
GDAL VRT and warp to a GeoTIFF. Web Mercator (3857) is used internally because
the reference mosaic pixel<->meters mapping is linear; output is reprojected to
the requested CRS (default EPSG:4326).
"""
import os

import numpy as np
from osgeo import gdal, osr

gdal.UseExceptions()


def _affine_fit(src_xy, dst_xy):
    """Least-squares affine mapping src(col,row)->dst(X,Y). Returns (params, rmse_m)."""
    n = len(src_xy)
    A = np.zeros((2 * n, 6))
    b = np.zeros(2 * n)
    for i, ((c, r), (X, Y)) in enumerate(zip(src_xy, dst_xy)):
        A[2 * i] = [c, r, 1, 0, 0, 0]
        A[2 * i + 1] = [0, 0, 0, c, r, 1]
        b[2 * i] = X
        b[2 * i + 1] = Y
    params, *_ = np.linalg.lstsq(A, b, rcond=None)
    # residuals
    res = []
    for (c, r), (X, Y) in zip(src_xy, dst_xy):
        px = params[0] * c + params[1] * r + params[2]
        py = params[3] * c + params[4] * r + params[5]
        res.append(((px - X) ** 2 + (py - Y) ** 2) ** 0.5)
    rmse = float(np.sqrt(np.mean(np.square(res)))) if res else 0.0
    return params, rmse, res


def _gcp_residuals(ds_with_gcps, src_xy, dst_xy, tps, order):
    """Per-GCP residuals (meters) using GDAL's GCP transformer for this method."""
    try:
        if tps:
            opts = ["METHOD=GCP_TPS"]
        else:
            opts = ["METHOD=GCP_POLYNOMIAL", f"MAX_GCP_ORDER={order}"]
        tr = gdal.Transformer(ds_with_gcps, None, opts)
        res = []
        for (c, r), (X, Y) in zip(src_xy, dst_xy):
            ok, pnt = tr.TransformPoint(0, float(c), float(r))  # pixel -> georef
            if not ok:
                return None, None
            res.append(((pnt[0] - X) ** 2 + (pnt[1] - Y) ** 2) ** 0.5)
        rmse = float(np.sqrt(np.mean(np.square(res)))) if res else 0.0
        return rmse, res
    except Exception:
        return None, None


def georeference(src_path, gcps, out_path, dst_epsg=4326, method="polynomial",
                 poly_order=1, resampling="bilinear"):
    """gcps: list of dicts {img_x, img_y, mx, my} (mx,my in EPSG:3857 meters).

    Returns a report dict with per-point and overall RMSE (meters).
    """
    if len(gcps) < 3:
        raise ValueError("Need at least 3 control points to georeference.")

    src_xy = [(g["img_x"], g["img_y"]) for g in gcps]
    dst_xy = [(g["mx"], g["my"]) for g in gcps]

    src_srs = osr.SpatialReference()
    src_srs.ImportFromEPSG(3857)
    src_wkt = src_srs.ExportToWkt()

    gdal_gcps = [
        gdal.GCP(g["mx"], g["my"], 0.0, g["img_x"], g["img_y"])
        for g in gcps
    ]

    src_ds = gdal.Open(src_path)
    mem = gdal.GetDriverByName("VRT").CreateCopy("", src_ds)
    mem.SetGCPs(gdal_gcps, src_wkt)

    tps = method == "tps"
    order = 0 if tps else int(poly_order)

    # Residuals from the *actual* transform used for warping (honest per-method RMSE).
    rmse_m, residuals = _gcp_residuals(mem, src_xy, dst_xy, tps, order)
    if rmse_m is None:   # transformer unavailable -> affine baseline
        _, rmse_m, residuals = _affine_fit(src_xy, dst_xy)

    warp_opts = gdal.WarpOptions(
        dstSRS=f"EPSG:{dst_epsg}",
        tps=tps,
        polynomialOrder=(None if tps else order),
        resampleAlg=resampling,
        format="GTiff",
        creationOptions=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER"],
        multithread=True,
        dstAlpha=True,
    )
    gdal.Warp(out_path, mem, options=warp_opts)
    mem = None
    src_ds = None

    return {
        "out_path": out_path,
        "n_gcps": len(gcps),
        "rmse_meters": rmse_m,
        "residuals_meters": [float(r) for r in residuals],
        "method": "tps" if tps else f"polynomial(order={order})",
        "dst_epsg": dst_epsg,
    }
