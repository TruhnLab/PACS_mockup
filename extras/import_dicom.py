"""Convert a DICOM study into a case of a study for the viewer.

    python extras/import_dicom.py STUDY_DIR --out STUDY/images [--case-id ID] [--age N]

Reads every DICOM image below STUDY_DIR and writes

    <out>/<case-id>/01_<series>/0001.png ...    the images
    <out>/../metadata.json                      the entry of the case: modality, age, sex, series names

The entry is added to the metadata file next to the images folder, or replaced
if the case is in it already; --metadata names another file. Only pixels,
modality, age, sex and series names are written: no names, ids, dates or other
header data. Images are 8-bit PNG at their original size, in the
order of the scanner (instance number). Needs `pydicom` and `numpy`.
"""
import argparse
import json
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pydicom
from PIL import Image


def read_study(folder: Path) -> list[list]:
    """All image series below folder, in series order, each with its images in scanner order."""
    groups = defaultdict(list)
    for file in sorted(p for p in Path(folder).rglob("*") if p.is_file()):
        if file.name.upper() == "DICOMDIR" or file.name.startswith("."):
            continue                                   # the index, or a hidden or temporary file of a copy
        try:
            ds = pydicom.dcmread(file, stop_before_pixels=True)
        except Exception:
            continue                                   # not a DICOM file
        if "Rows" not in ds or "SeriesInstanceUID" not in ds:
            continue                                   # a report or other object without an image
        # One series can hold several kinds of image, such as magnitude and phase: keep them apart.
        groups[(ds.SeriesInstanceUID, tuple(ds.get("ImageType", [])))].append((file, ds))
    series = sorted(groups.values(), key=lambda s: (int(s[0][1].get("SeriesNumber") or 0), str(s[0][0])))
    for images in series:
        images.sort(key=lambda fd: (int(fd[1].get("InstanceNumber") or 0), str(fd[0])))
    return series


# ------------------------------------------------------------ series names

def _plane(ds) -> str:
    """ax, cor or sag, from the direction the slice faces."""
    iop = ds.get("ImageOrientationPatient")
    if not iop:
        return ""
    normal = np.cross(np.array(iop[:3], float), np.array(iop[3:], float))
    return ["sag", "cor", "ax"][int(np.argmax(np.abs(normal)))]


def describe(images: list) -> str:
    """The series name. From the header if it has one; many de-identified exports do not.

    Otherwise, for MR, a name from the acquisition: weighting from TR and TE,
    technique, fat suppression and plane, such as "PDW_TSE_FS ax". This is a
    reading of the parameters, not what the scanner called the series.
    """
    ds = images[0][1]
    name = str(ds.get("SeriesDescription") or ds.get("ProtocolName") or "").strip()
    if name:
        return name
    if ds.get("Modality") != "MR":
        return " ".join(filter(None, [str(ds.get("BodyPartExamined") or ""), str(ds.get("ViewPosition") or "")])) \
            or str(ds.get("Modality") or "Series")
    planes = {_plane(d) for _, d in images}
    if len(planes) > 1 or "LOCALIZER" in ds.get("ImageType", []):
        return "Survey"                                 # the planning scan: a few slices in each plane
    sequence = ds.get("ScanningSequence") or []
    sequence = [sequence] if isinstance(sequence, str) else list(sequence)
    options = ds.get("ScanOptions") or []
    options = [options] if isinstance(options, str) else list(options)
    tr, te = float(ds.get("RepetitionTime") or 0), float(ds.get("EchoTime") or 0)
    parts = []
    if "IR" in sequence or ds.get("InversionTime"):
        parts.append("STIR" if float(ds.get("InversionTime") or 0) < 400 else "FLAIR")
    elif "SE" in sequence:
        parts.append("T2W" if te >= 60 else "PDW" if tr >= 1500 else "T1W")
        parts.append("TSE" if int(ds.get("EchoTrainLength") or 1) > 1 else "SE")
    elif "GR" in sequence:
        parts.append("GRE")
    if "FS" in options:
        parts.append("FS")
    return " ".join(filter(None, ["_".join(parts) or "MR", planes.pop()]))


# ------------------------------------------------------------------ pixels

def _frames(file: Path, ds) -> list[np.ndarray]:
    """The image, or the frames of a multi-frame image, in display units."""
    try:
        pixels = pydicom.dcmread(file).pixel_array
    except Exception as e:
        sys.exit(f"{file}: cannot decode the pixel data ({e}).\n"
                 "Compressed DICOM needs a decoder: pip install pylibjpeg pylibjpeg-libjpeg pylibjpeg-openjpeg")
    pixels = pixels.astype(np.float64) * float(ds.get("RescaleSlope") or 1) + float(ds.get("RescaleIntercept") or 0)
    return list(pixels) if int(ds.get("NumberOfFrames") or 1) > 1 else [pixels]


def _header_window(ds) -> tuple[float, float] | None:
    c, w = ds.get("WindowCenter"), ds.get("WindowWidth")
    if c is None or w is None:
        return None
    first = lambda v: float(v[0] if isinstance(v, pydicom.multival.MultiValue) else v)
    return (first(c), first(w)) if first(w) > 1 else None


def _to_8bit(pixels: np.ndarray, window: tuple[float, float], inverted: bool) -> np.ndarray:
    c, w = window
    out = np.clip(((pixels - (c - 0.5)) / (w - 1) + 0.5), 0, 1)        # the DICOM window formula
    return np.round((1 - out if inverted else out) * 255).astype(np.uint8)


def convert_series(images: list, folder: Path, per_slice: bool) -> dict:
    """Write one series as PNGs. Returns what was done, for the report."""
    ds0 = images[0][1]
    if ds0.get("SamplesPerPixel", 1) != 1:
        return {"skipped": "colour images (a screenshot or report page, which can show patient data)"}
    slices = [(ds, frame) for file, ds in images for frame in _frames(file, ds)]
    windows = [_header_window(ds) for ds, _ in slices]
    given = [w for w in windows if w]
    if len(given) * 2 >= len(slices):
        # Scanners set a window for every slice, so brightness jumps from slice to slice.
        # One window for the series, the median, keeps a tissue at one grey value through the stack.
        # A few slices can come without one, such as an empty slice at the edge: they get the median too.
        series_window = (float(np.median([c for c, _ in given])), float(np.median([w for _, w in given])))
        windows = [w or series_window for w in windows]
        source = "header, per slice" if per_slice else "header, median of the series"
    else:
        values = np.concatenate([frame.ravel() for _, frame in slices])
        low, high = np.percentile(values, [0.5, 99.9])
        series_window = ((low + high) / 2, max(high - low, 2.0))
        windows, source, per_slice = [], "0.5 to 99.9 percentile of the series", False
    inverted = ds0.get("PhotometricInterpretation") == "MONOCHROME1"
    folder.mkdir(parents=True)
    for i, (ds, frame) in enumerate(slices, 1):
        img = Image.fromarray(_to_8bit(frame, windows[i - 1] if per_slice else series_window, inverted))
        spacing = ds.get("PixelSpacing") or ds.get("ImagerPixelSpacing")
        if spacing and abs(float(spacing[0]) / float(spacing[1]) - 1) > 0.01:
            # Pixels that are not square: stretch the image so that it has the right proportions.
            row, col = float(spacing[0]), float(spacing[1])
            small = min(row, col)
            img = img.resize((round(img.width * col / small), round(img.height * row / small)), Image.BICUBIC)
        img.save(folder / f"{i:04d}.png")
    return {"images": len(slices), "size": f"{img.width}x{img.height}",
            "window": f"{series_window[0]:.0f}/{series_window[1]:.0f} ({source})"}


def _age(ds) -> int | None:
    """Age in years from PatientAge ("034Y"), or from birth date and study date."""
    age = str(ds.get("PatientAge") or "")
    if re.fullmatch(r"\d{3}Y", age):
        return int(age[:3])
    birth, study = str(ds.get("PatientBirthDate") or ""), str(ds.get("StudyDate") or "")
    if len(birth) == 8 and len(study) == 8:
        return int(study[:4]) - int(birth[:4]) - (study[4:] < birth[4:])
    return None


def save_entry(file: Path, case_id: str, entry: dict) -> None:
    """Add a case to a metadata file, or replace its entry. The file is made if it is not there."""
    file = Path(file)
    entries = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else []
    entries = [e for e in entries if str(e.get("case_id")) != case_id] + [{"case_id": case_id, **entry}]
    natural = lambda e: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(e["case_id"]))]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(sorted(entries, key=natural), indent=1, ensure_ascii=False), encoding="utf-8")


def import_study(study: Path, out: Path, case_id: str, age: int | None = None, sex: str | None = None,
                 per_slice: bool = False, overwrite: bool = False, leave_out: str | None = None,
                 metadata: Path | None = None) -> Path:
    """leave_out: series whose name matches this pattern are not converted, such as planning scans.
    metadata: the file the case's entry goes to; default metadata.json next to the images folder out."""
    series = read_study(study)
    if not series:
        sys.exit(f"no DICOM images found below {study}")
    studies = {images[0][1].get("StudyInstanceUID") for images in series}
    if len(studies) > 1:
        sys.exit(f"{study} holds {len(studies)} studies; give the folder of one study")
    target = Path(out) / case_id
    if target.exists():
        if not overwrite:
            sys.exit(f"{target} exists already; use --overwrite to replace it")
        shutil.rmtree(target)
    first = series[0][0][1]
    names, used, index = {}, set(), 0
    print(f"case {case_id}: {first.get('Modality')}, {len(series)} series")
    for images in series:
        description = describe(images)
        if leave_out and re.search(leave_out, description, re.IGNORECASE):
            print(f"  series {images[0][1].get('SeriesNumber')}: left out, {description} ({len(images)} images)")
            continue
        slug = re.sub(r"[^a-z0-9]+", "_", description.lower()).strip("_") or "series"
        folder = f"{index + 1:02d}_{slug}"
        done = convert_series(images, target / folder, per_slice)
        number = images[0][1].get("SeriesNumber")
        if "skipped" in done:
            print(f"  series {number}: skipped, {done['skipped']}")
            continue
        index += 1
        if description in used:                          # two series of the same kind
            description = f"{description} ({index})"
        used.add(description)
        names[folder] = description
        print(f"  series {number} -> {folder}: {done['images']} images, {done['size']}, window {done['window']}")
    case = {
        "modality": str(first.get("Modality") or "") or None,
        "age": age if age is not None else _age(first),
        "sex": sex or str(first.get("PatientSex") or "") or None,
        "series": names,
    }
    metadata = Path(metadata) if metadata else Path(out).resolve().parent / "metadata.json"
    save_entry(metadata, case_id, case)
    if case["age"] is None:
        print(f"  age: not in the DICOM header; give it with --age or add it to {metadata.name}")
    print(f"  -> {target}, entry in {metadata}")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("study", type=Path, help="folder with the DICOM files of one study")
    parser.add_argument("--out", type=Path, required=True, help="images folder of the study: the case folder is made in it")
    parser.add_argument("--metadata", type=Path, help="metadata file of the study (default: metadata.json next to --out)")
    parser.add_argument("--case-id", help="name of the case; default: the name of the study folder")
    parser.add_argument("--age", type=int, help="age in years, if the header does not have it")
    parser.add_argument("--sex", help="sex, if the header does not have it")
    parser.add_argument("--window-per-slice", action="store_true",
                        help="use each slice's own window from the header instead of one window per series")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing case folder")
    opts = parser.parse_args()
    import_study(opts.study, opts.out, opts.case_id or opts.study.resolve().name, opts.age, opts.sex,
                 opts.window_per_slice, opts.overwrite, metadata=opts.metadata)
