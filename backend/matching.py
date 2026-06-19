"""Keypoint detection and matching between the user image and the reference mosaic.

Both inputs are satellite optical imagery but typically differ in date, season,
illumination, resolution and orientation. We therefore:
  - work on grayscale + CLAHE to reduce illumination differences,
  - use a scale/rotation invariant detector (SIFT, falling back to AKAZE/ORB),
  - filter putative matches with Lowe's ratio test,
  - keep only geometric inliers via a RANSAC homography.

All pixel coordinates returned for the user image are expressed in *full
resolution* (the caller passes the downscale factor it used).
"""
import cv2
import numpy as np


def _prep(gray):
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
    return clahe.apply(gray)


def _detector(name, n_features):
    name = name.lower()
    if name == "sift":
        return cv2.SIFT_create(nfeatures=n_features), "l2"
    if name == "akaze":
        return cv2.AKAZE_create(), "hamming"
    if name == "orb":
        return cv2.ORB_create(nfeatures=max(n_features, 5000)), "hamming"
    # auto: prefer SIFT
    try:
        return cv2.SIFT_create(nfeatures=n_features), "l2"
    except Exception:
        return cv2.AKAZE_create(), "hamming"


def match_images(img_gray, ref_gray, detector="sift", n_features=8000,
                 ratio=0.75, ransac_thresh=6.0, min_matches=8):
    """Return matched correspondences between two single-channel images.

    Returns dict with keys:
        img_pts:  Nx2 array of (x, y) in img_gray pixel space
        ref_pts:  Nx2 array of (x, y) in ref_gray pixel space
        n_raw, n_good, n_inliers
    """
    det, norm = _detector(detector, n_features)
    g1 = _prep(img_gray)
    g2 = _prep(ref_gray)

    kp1, des1 = det.detectAndCompute(g1, None)
    kp2, des2 = det.detectAndCompute(g2, None)
    if des1 is None or des2 is None or len(kp1) < 2 or len(kp2) < 2:
        return _empty(len(kp1 or []), len(kp2 or []))

    if norm == "l2":
        index_params = dict(algorithm=1, trees=5)            # FLANN KDTree
        search_params = dict(checks=64)
        flann = cv2.FlannBasedMatcher(index_params, search_params)
        des1f, des2f = np.float32(des1), np.float32(des2)
        knn = flann.knnMatch(des1f, des2f, k=2)
    else:
        bf = cv2.BFMatcher(cv2.NORM_HAMMING)
        knn = bf.knnMatch(des1, des2, k=2)

    good = []
    for m in knn:
        if len(m) < 2:
            continue
        a, b = m
        if a.distance < ratio * b.distance:
            good.append(a)

    n_raw = len(knn)
    if len(good) < min_matches:
        return _empty(len(kp1), len(kp2), n_raw=n_raw, n_good=len(good))

    pts1 = np.float32([kp1[m.queryIdx].pt for m in good])
    pts2 = np.float32([kp2[m.trainIdx].pt for m in good])

    H, mask = cv2.findHomography(pts1, pts2, cv2.RANSAC, ransac_thresh)
    if mask is None:
        return _empty(len(kp1), len(kp2), n_raw=n_raw, n_good=len(good))

    inliers = mask.ravel().astype(bool)
    return {
        "img_pts": pts1[inliers],
        "ref_pts": pts2[inliers],
        "n_raw": n_raw,
        "n_good": len(good),
        "n_inliers": int(inliers.sum()),
        "n_kp_img": len(kp1),
        "n_kp_ref": len(kp2),
    }


def _empty(n_kp_img=0, n_kp_ref=0, n_raw=0, n_good=0):
    return {
        "img_pts": np.zeros((0, 2), np.float32),
        "ref_pts": np.zeros((0, 2), np.float32),
        "n_raw": n_raw,
        "n_good": n_good,
        "n_inliers": 0,
        "n_kp_img": n_kp_img,
        "n_kp_ref": n_kp_ref,
    }
