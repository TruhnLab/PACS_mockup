"""Write a demo study with two synthetic cases (geometric phantoms, no patient data) into demo/.

    python extras/make_demo_cases.py
    python server.py --cases demo/images

It has the structure of every study: images/<case>/<series>/ and metadata.json next to images.
"""
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

STUDY = Path(__file__).parent.parent / "demo"
CASES = STUDY / "images"
rng = np.random.default_rng(0)


def ellipse(xx, yy, cx, cy, rx, ry):
    return ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2 <= 1


def save(arr, path):
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8))
    ImageDraw.Draw(img).text((6, img.height - 16), "SYNTHETIC PHANTOM", fill=90)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, quality=95)


def mr_series(folder, width, height, slices, blob):
    yy, xx = np.mgrid[0:height, 0:width]
    for i in range(slices):
        t = i / (slices - 1)
        grow = 0.85 + 0.15 * np.sin(np.pi * t)
        img = np.zeros((height, width))
        img[ellipse(xx, yy, width / 2, height / 2, 0.42 * width * grow, 0.36 * height * grow)] = 120
        img[ellipse(xx, yy, 0.55 * width, 0.42 * height, 0.17 * width * grow, 0.17 * height * grow)] = 40
        img[ellipse(xx, yy, 0.33 * width, 0.60 * height, 0.08 * width * grow, 0.09 * height * grow)] = 45
        bx, by, first, last = blob
        if first <= i <= last:
            r = 0.035 * width * np.sin(np.pi * (i - first + 1) / (last - first + 2))
            img[ellipse(xx, yy, bx * width, by * height, r, r)] = 235
        img += rng.normal(0, 9, img.shape)
        save(img, folder / f"{i + 1:04d}.jpg")


def xray(path, width=1100, height=1400):
    yy, xx = np.mgrid[0:height, 0:width]
    img = 30 + 40 * yy / height
    img[ellipse(xx, yy, width / 2, height / 2, 0.30 * width, 0.46 * height)] += 60
    img[(abs(xx - 0.42 * width) < 0.07 * width) & (yy < 0.55 * height)] += 90
    img[(abs(xx - 0.58 * width) < 0.05 * width) & (yy > 0.50 * height)] += 80
    img += rng.normal(0, 4, img.shape)
    save(img, path)


if __name__ == "__main__":
    mr = CASES / "demo_mr_001"
    mr_series(mr / "01_pdw_spair_ax", 512, 512, 24, blob=(0.70, 0.60, 9, 15))
    mr_series(mr / "02_pdw_spair_sag", 448, 512, 20, blob=(0.62, 0.66, 7, 12))
    mr_series(mr / "03_t1w_tse_sag", 448, 512, 20, blob=(0.62, 0.66, 7, 12))
    entries = [{
        "case_id": mr.name, "modality": "MR", "age": 34, "sex": "M",
        "anamnesis": "Synthetic phantom, no patient. Placeholder for the anamnesis.",
        "series": {"01_pdw_spair_ax": "PDW_SPAIR ax", "02_pdw_spair_sag": "PDW_SPAIR sag",
                   "03_t1w_tse_sag": "T1W_TSE sag"},
    }]

    xr = CASES / "demo_xr_001"
    xray(xr / "01_ap" / "0001.jpg")
    entries.append({"case_id": xr.name, "modality": "DX", "age": 58, "sex": "F", "series": {"01_ap": "AP"}})
    (STUDY / "metadata.json").write_text(json.dumps(entries, indent=1), encoding="utf-8")
    print(f"wrote the demo study to {STUDY}")
