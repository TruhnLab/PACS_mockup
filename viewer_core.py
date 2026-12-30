"""Viewer core: case store, view state and rendering.

One ViewerSession per case and reader (human or model). Every interaction is a
tool call (see tool_specs). The browser UI and the model harness use the same
calls and receive the same viewport PNG.
"""
from __future__ import annotations

import io
import json
import math
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
IMAGE_EXT = {".jpg", ".jpeg", ".png"}
OVERLAY_COLOR = (210, 236, 154)
MARK_COLOR = (255, 221, 0)
VIEW_TOOLS = {"open_series", "scroll", "zoom", "pan", "reset_view", "set_window", "resize_viewport",
              "mark_finding", "remove_mark"}
# What a reader can still do on a case they have submitted: look, not change.
REVIEW_TOOLS = {"get_study_info", "open_series", "scroll", "zoom", "pan", "reset_view", "set_window",
                "resize_viewport"}
DEFAULT_WINDOW = "default"      # the images in the series folder itself


def load_config(path: Path = HERE / "config.json") -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def clean_reader(reader: str | None) -> str:
    """The reader's name as it is logged and used in folder names."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", reader or "").strip("-")[:64]


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- case store

@dataclass
class Series:
    description: str
    files: list[Path]                   # the slices as the series comes: the default window
    windows: dict[str, list[Path]]      # the same slices in other brightness windows, by name


@dataclass
class Case:
    case_id: str
    modality: str | None
    age: int | str | None
    sex: str | None
    info: dict[str, str]    # further patient information, title -> text, shown in the right panel
    series: list[Series]


def _natural(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def _images(folder: Path) -> list[Path]:
    return sorted((p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXT), key=_natural)


def _windows(folder: Path, count: int) -> dict[str, list[Path]]:
    """Subfolders of a series folder that hold the same slices in another window, such as soft, lung, bone."""
    usual = ["soft", "lung", "bone"]                    # these first, in this order
    folders = sorted((d for d in folder.iterdir() if d.is_dir()),
                     key=lambda d: (usual.index(d.name) if d.name in usual else len(usual), _natural(d)))
    found = {d.name: _images(d) for d in folders}
    return {name: files for name, files in found.items() if len(files) == count}


ANAMNESIS = "Anamnesis"     # its title in the patient information


def load_metadata(file: Path) -> dict[str, dict]:
    """Case id -> entry, from the metadata file of a study: a list with one entry per case."""
    entries = json.loads(Path(file).read_text(encoding="utf-8"))
    return {str(e["case_id"]): e for e in entries}


def load_case(folder: Path, entry: dict | None = None) -> Case:
    """A case is a folder with one subfolder of images per series, and nothing else.

    What the reader is told about it is its entry in the metadata file: modality,
    age, sex, the names of the series by folder and, if given, the anamnesis.
    Without an entry the folder names are the series names.
    """
    entry = entry or {}
    names = entry.get("series") or {}
    series = [
        Series(names.get(d.name, d.name), _images(d), _windows(d, len(_images(d))))
        for d in sorted(folder.iterdir(), key=_natural)
        if d.is_dir() and _images(d)
    ]
    anamnesis = str(entry.get("anamnesis") or "").strip()
    return Case(folder.name, entry.get("modality"), entry.get("age"), entry.get("sex"),
                {ANAMNESIS: anamnesis} if anamnesis else {}, series)


class CaseStore:
    """The cases of a study. A case is read from disk once; restart to pick up changes.

    A study is a folder of images, one folder per case, and a metadata file with
    one entry per case. Everything the viewer shows about a case besides its
    images comes from that file, by default metadata.json next to the cases
    folder. Give another file to change what readers are told, such as the one
    that has the anamnesis too.
    """

    def __init__(self, root: Path, metadata: Path | None = None):
        self.root = Path(root)
        self._cases: dict[str, Case] = {}
        if metadata is not None and not Path(metadata).is_file():
            raise FileNotFoundError(f"no metadata file at {metadata}")
        self.metadata = Path(metadata) if metadata is not None else self.root.resolve().parent / "metadata.json"
        self.entries = load_metadata(self.metadata) if self.metadata.is_file() else {}
        self.anamnesis = {case_id: text for case_id, e in self.entries.items()
                          if (text := str(e.get("anamnesis") or "").strip())}

    def list(self) -> list[Case]:
        if not self.root.is_dir():
            return []
        cases = [self._load(d) for d in sorted(self.root.iterdir(), key=_natural) if d.is_dir()]
        return [c for c in cases if c.series]

    def get(self, case_id: str) -> Case:
        folder = self.root / str(case_id)
        if not case_id or folder.parent != self.root or not folder.is_dir():
            raise KeyError(case_id)
        case = self._load(folder)
        if not case.series:
            raise KeyError(case_id)
        return case

    def _load(self, folder: Path) -> Case:
        if folder.name not in self._cases:
            self._cases[folder.name] = load_case(folder, self.entries.get(folder.name))
        return self._cases[folder.name]


@lru_cache(maxsize=64)
def _load_image(path: str) -> Image.Image:
    img = Image.open(path)
    if img.mode not in ("L", "P", "RGB", "RGBA"):
        raise ValueError(f"{path}: expected an 8-bit image, got mode {img.mode}")
    return img.convert("L")


# ------------------------------------------------------------------- session

class ViewerSession:
    """View state of one reader on one case. All access goes through call()."""

    def __init__(self, case: Case, config: dict, runs_dir: Path | None = None,
                 log_images: bool = False, overlay: bool | None = None,
                 reader: str = "", interface: str = "python", review: dict | None = None,
                 revise: dict | None = None):
        self.id = uuid.uuid4().hex[:12]
        self.reader = clean_reader(reader)       # who reads: a person or a model
        self.started = time.time()
        self.case = case
        self.config = config
        self.viewport = list(config["viewport"])     # width, height in pixels
        # Burn series, image number and zoom into the image. The browser UI shows them as page text.
        self.overlay = config.get("overlay", True) if overlay is None else overlay
        self.series: int | None = None   # 1-based, None until open_series
        self.slice = 1                   # 1-based
        self._left_at: dict[int, int] = {}           # series -> slice it was left at
        # Marked findings: arrows. Each has a number, its series and slice, the tip x, y
        # and the tail, all in fractions of the image. The tip is the marked position.
        self.marks: list[dict] = []
        self._marks_made = 0
        # A reading of this case that the reader submitted before (its result.json). The
        # session then shows that reading, with its arrows, and nothing can be changed.
        self.review = review
        # Or the reader chose to edit that reading: it starts with the arrows of the earlier
        # one, and submitting it makes a new result that takes the place of the earlier one.
        self.revise = revise
        if review or revise:
            self.marks = [dict(m) for m in (review or revise).get("marks", [])]
            self._marks_made = max((m["mark"] for m in self.marks), default=0)
        self.window = DEFAULT_WINDOW     # brightness window of the open series
        self.zoom_level = 1.0            # 1 = whole image fits the viewport
        self.cx = self.cy = 0.5          # view centre in normalised image coordinates
        self.submitted: dict | None = None
        self.step = 0
        self.log_images = log_images
        self.log_dir = None
        if runs_dir is not None:
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.started))
            name = "_".join(filter(None, [stamp, self.reader, case.case_id, self.id]))
            self.log_dir = Path(runs_dir) / name
            self.log_dir.mkdir(parents=True)
            # No age, sex or patient information here: the logs hold what the reader did.
            # info_shown has only the titles of the information the reader was given.
            self._write("session.json", {
                "session": self.id, "reader": self.reader, "interface": interface,
                "case_id": case.case_id, "modality": case.modality,
                "series": [{"series": i, "description": s.description, "slices": len(s.files)}
                           for i, s in enumerate(case.series, 1)],
                "started": _iso(self.started), "started_time": self.started,
                "log_images": log_images, "info_shown": list(case.info),
                **({"review_of": review.get("session")} if review else {}),
                **({"revision_of": revise.get("session")} if revise else {}),
            })
        self._tools = {
            "get_study_info": self.get_study_info,
            "open_series": self.open_series,
            "scroll": self.scroll,
            "zoom": self.zoom,
            "pan": self.pan,
            "reset_view": self.reset_view,
            "set_window": self.set_window,
            "mark_finding": self.mark_finding,
            "remove_mark": self.remove_mark,
            "submit_diagnosis": self.submit_diagnosis,
            "resize_viewport": self.resize_viewport,   # browser UI only, not in tool_specs
        }

    # -- dispatch and logging

    def call(self, tool: str, args: dict | None = None) -> dict:
        """Run one tool call. View tools add 'image' (PNG bytes) to the result.

        Raises ValueError for calls the caller got wrong; these are logged too.
        """
        args = args or {}
        self.step += 1
        now, clock = time.time(), time.perf_counter()
        # time: clock time. t: seconds since the case was opened. ms: time the call took.
        record = {"step": self.step, "time": now, "t": round(now - self.started, 3), "tool": tool, "args": args}
        try:
            if tool not in self._tools:
                raise ValueError(f"unknown tool: {tool}")
            if self.submitted:
                raise ValueError("the diagnosis is already submitted")
            if self.review and tool not in REVIEW_TOOLS:
                raise ValueError("this case is already submitted and can only be viewed")
            try:
                result = self._tools[tool](**args)
            except TypeError as e:
                raise ValueError(f"bad arguments for {tool}: {e}") from None
        except ValueError as e:
            self._log({**record, "ms": round((time.perf_counter() - clock) * 1000, 1), "error": str(e)})
            raise
        record["result"] = result
        image = self.render() if tool in VIEW_TOOLS else None
        record["ms"] = round((time.perf_counter() - clock) * 1000, 1)
        if self.series is not None:
            # Enough to render this image again: with the marks, it is all the reader saw.
            record["state"] = {"series": self.series, "slice": self.slice, "window": self.window,
                               "zoom": round(self.zoom_level, 4),
                               "cx": round(self.cx, 5), "cy": round(self.cy, 5), "viewport": list(self.viewport)}
        if image and self.log_dir and self.log_images:
            record["image"] = f"step_{self.step:04d}.png"
            (self.log_dir / record["image"]).write_bytes(image)
        self._log(record)
        if self.submitted and self.log_dir:
            self._write("result.json", {
                "session": self.id, "reader": self.reader, "case_id": self.case.case_id,
                **self.submitted,
                **({"revision_of": self.revise.get("session")} if self.revise else {}),
                "started": _iso(self.started), "submitted": _iso(now), "duration_s": round(now - self.started, 1),
            })
        return {**result, "image": image} if image else result

    def note(self, event: str, args: dict | None = None) -> None:
        """Log something the reader did in the interface that is not a tool call, such as picking a mouse tool."""
        now = time.time()
        self._log({"time": now, "t": round(now - self.started, 3), "event": event, "args": args or {}})

    def _log(self, record: dict) -> None:
        if self.log_dir:
            with open(self.log_dir / "calls.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")

    def _write(self, name: str, data: dict) -> None:
        (self.log_dir / name).write_text(json.dumps(data, indent=2), encoding="utf-8")

    # -- tools

    def get_study_info(self) -> dict:
        return {
            "modality": self.case.modality,
            "series": [
                {"series": i, "description": s.description, "slices": len(s.files),
                 "windows": [DEFAULT_WINDOW, *s.windows]}
                for i, s in enumerate(self.case.series, 1)
            ],
        }

    def open_series(self, series: int) -> dict:
        series = int(series)
        if not 1 <= series <= len(self.case.series):
            raise ValueError(f"series must be between 1 and {len(self.case.series)}")
        if self.series is not None:
            self._left_at[self.series] = self.slice
        self.series, self.slice = series, self._left_at.get(series, 1)
        self.window = DEFAULT_WINDOW
        return self.reset_view()

    def scroll(self, delta: int) -> dict:
        n = len(self._open().files)
        self.slice = min(max(self.slice + int(delta), 1), n)
        return self._view()

    def zoom(self, factor: float) -> dict:
        self._open()
        factor = float(factor)
        if factor <= 0:
            raise ValueError("factor must be positive")
        self.zoom_level = min(max(self.zoom_level * factor, 1.0), float(self.config["max_zoom"]))
        self._move(0.0, 0.0)
        return self._view()

    def pan(self, dx: float = 0.0, dy: float = 0.0) -> dict:
        self._open()
        self._move(float(dx), float(dy))
        return self._view()

    def _move(self, dx: float, dy: float) -> None:
        """Move the view by fractions of the viewport and keep it on the image.

        The view cannot leave the image, and an axis on which the whole image
        fits stays centred. So zooming out to 1 always gives the fitted image.
        """
        w, h = self._image().size
        vw, vh = self.viewport
        scale = min(vw / w, vh / h) * self.zoom_level      # viewport px per image px
        half_x = min(vw / (2 * scale * w), 0.5)            # half the visible width, as a fraction of the image
        half_y = min(vh / (2 * scale * h), 0.5)
        self.cx = min(max(self.cx + dx * vw / (scale * w), half_x), 1 - half_x)
        self.cy = min(max(self.cy + dy * vh / (scale * h), half_y), 1 - half_y)

    def reset_view(self) -> dict:
        self._open()
        self.zoom_level, self.cx, self.cy = 1.0, 0.5, 0.5
        return self._view()

    def set_window(self, window: str) -> dict:
        """Show the open series in another brightness window. Slice, zoom and pan stay."""
        offered = [DEFAULT_WINDOW, *self._open().windows]
        if window not in offered:
            raise ValueError(f"this series has the windows {offered}")
        self.window = window
        return self._view()

    def mark_finding(self, x: float, y: float, tail_x: float | None = None, tail_y: float | None = None) -> dict:
        """Mark a finding on the current image with an arrow whose tip is at x, y.

        Positions are fractions of the viewport. Without a tail the arrow comes from the upper left.
        """
        self._open()
        if (tail_x is None) != (tail_y is None):
            raise ValueError("give both tail_x and tail_y, or neither")
        given = [float(x), float(y)] + ([float(tail_x), float(tail_y)] if tail_x is not None else [])
        if any(not 0 <= v <= 1 for v in given):
            raise ValueError("positions are fractions of the viewport, between 0 and 1")
        w, h = self._image().size
        vw, vh = self.viewport
        scale = self._scale()

        def to_image(fx, fy):       # viewport fractions -> image fractions
            return (self.cx + (fx - 0.5) * vw / (scale * w), self.cy + (fy - 0.5) * vh / (scale * h))

        tip = to_image(given[0], given[1])
        if not (0 < tip[0] < 1 and 0 < tip[1] < 1):
            raise ValueError("the tip of the arrow must be on the image")
        tail = to_image(*given[2:]) if len(given) == 4 else tip
        length = math.hypot((tail[0] - tip[0]) * w, (tail[1] - tip[1]) * h) * scale     # viewport pixels
        if length < 0.03 * min(vw, vh):
            # No tail, or too short to see: a standard arrow from the upper left, or from
            # the other side where that would leave the image.
            dx, dy = 0.07 * min(vw, vh) / (scale * w), 0.07 * min(vw, vh) / (scale * h)
            tail = (tip[0] - dx if tip[0] - dx > 0 else tip[0] + dx,
                    tip[1] - dy if tip[1] - dy > 0 else tip[1] + dy)
        tail = (min(max(tail[0], 0.0), 1.0), min(max(tail[1], 0.0), 1.0))
        self._marks_made += 1
        self.marks.append({
            "mark": self._marks_made, "series": self.series, "slice": self.slice,
            "x": round(tip[0], 4), "y": round(tip[1], 4),
            "tail_x": round(tail[0], 4), "tail_y": round(tail[1], 4),
        })
        return {**self._view(), "marks": list(self.marks)}

    def remove_mark(self, mark: int) -> dict:
        kept = [m for m in self.marks if m["mark"] != int(mark)]
        if len(kept) == len(self.marks):
            raise ValueError(f"there is no mark {mark}")
        self.marks = kept
        return {**self._view(), "marks": list(self.marks)}

    def submit_diagnosis(self, diagnosis: str) -> dict:
        """The diagnosis is free text. It is stored as written, with the marks."""
        diagnosis = str(diagnosis).strip()
        if not diagnosis:
            raise ValueError("the diagnosis is empty")
        self.submitted = {"diagnosis": diagnosis, "marks": list(self.marks)}
        return {"submitted": True, **self.submitted}

    def resize_viewport(self, width: int, height: int) -> dict:
        """Set the viewport size. The browser UI calls this to match its window."""
        width, height = int(width), int(height)
        if not (64 <= width <= 4096 and 64 <= height <= 4096):
            raise ValueError("viewport width and height must be between 64 and 4096")
        self.viewport = [width, height]
        if self.series is None:
            return {"viewport": self.viewport}
        self._move(0.0, 0.0)
        return {"viewport": self.viewport, **self._view()}

    # -- state and rendering

    def _open(self) -> Series:
        if self.series is None:
            raise ValueError("no series is open; call open_series first")
        return self.case.series[self.series - 1]

    def _image(self) -> Image.Image:
        s = self._open()
        files = s.files if self.window == DEFAULT_WINDOW else s.windows[self.window]
        return _load_image(str(files[self.slice - 1]))

    def _scale(self) -> float:
        """Viewport pixels per image pixel."""
        w, h = self._image().size
        return min(self.viewport[0] / w, self.viewport[1] / h) * self.zoom_level

    def _view(self) -> dict:
        s = self._open()
        w, h = self._image().size
        vw, vh = self.viewport
        scale = self._scale()

        def to_viewport(fx, fy):    # image fractions -> viewport fractions
            return (round((fx - self.cx) * w * scale / vw + 0.5, 4), round((fy - self.cy) * h * scale / vh + 0.5, 4))

        arrows = []                 # the arrows on this image, where they are in the viewport
        for m in self.marks:
            if (m["series"], m["slice"]) == (self.series, self.slice):
                (x, y), (tail_x, tail_y) = to_viewport(m["x"], m["y"]), to_viewport(m["tail_x"], m["tail_y"])
                arrows.append({"mark": m["mark"], "x": x, "y": y, "tail_x": tail_x, "tail_y": tail_y})
        return {
            "series": self.series,
            "description": s.description,
            "slice": self.slice,
            "slices": len(s.files),
            "zoom": round(self.zoom_level, 3),
            "window": self.window,
            "windows": [DEFAULT_WINDOW, *s.windows],
            "arrows": arrows,
        }

    def render(self) -> bytes:
        """The viewport as PNG: the image fitted and centred on black, with the overlay if it is on."""
        vw, vh = self.viewport
        canvas = Image.new("L", (vw, vh), 0)
        if self.series is not None:
            img = self._image()
            w, h = img.size
            scale = min(vw / w, vh / h) * self.zoom_level      # viewport px per image px
            x0 = self.cx * w - vw / (2 * scale)                # image coordinate of the viewport's left edge
            y0 = self.cy * h - vh / (2 * scale)
            # Part of the viewport that the image covers, in whole pixels.
            u0, u1 = max(0, math.ceil(-x0 * scale - 1e-6)), min(vw, math.floor((w - x0) * scale + 1e-6))
            v0, v1 = max(0, math.ceil(-y0 * scale - 1e-6)), min(vh, math.floor((h - y0) * scale + 1e-6))
            if u1 > u0 and v1 > v0:
                box = (max(x0 + u0 / scale, 0), max(y0 + v0 / scale, 0),
                       min(x0 + u1 / scale, w), min(y0 + v1 / scale, h))
                canvas.paste(img.resize((u1 - u0, v1 - v0), Image.BICUBIC, box=box), (u0, v0))
        marks = [m for m in self.marks if (m["series"], m["slice"]) == (self.series, self.slice)]
        if marks or self.overlay:
            canvas = canvas.convert("RGB")
        if marks:
            self._draw_marks(canvas, marks)
        if self.overlay:
            self._draw_overlay(canvas)
        out = io.BytesIO()
        canvas.save(out, "PNG", compress_level=3)   # lossless; level 3 keeps scrolling fluid
        return out.getvalue()

    def _draw_marks(self, canvas: Image.Image, marks: list[dict]) -> None:
        """Marks are part of the image: yellow arrows with their number, edged in black."""
        draw = ImageDraw.Draw(canvas)
        w, h = self._image().size
        vw, vh = self.viewport
        scale = self._scale()
        line = max(2, round(min(vw, vh) / 350))
        font = ImageFont.load_default(size=max(14, round(min(vw, vh) / 45)))

        def to_viewport(fx, fy):    # image fractions -> viewport pixels
            return ((fx - self.cx) * w * scale + vw / 2, (fy - self.cy) * h * scale + vh / 2)

        for m in marks:
            tip, tail = to_viewport(m["x"], m["y"]), to_viewport(m["tail_x"], m["tail_y"])
            length = math.hypot(tip[0] - tail[0], tip[1] - tail[1]) or 1.0
            ux, uy = (tip[0] - tail[0]) / length, (tip[1] - tail[1]) / length    # direction tail -> tip
            head = min(6 * line, 0.6 * length)                                   # length of the arrow head
            base = (tip[0] - ux * head, tip[1] - uy * head)
            wing = 0.5 * head
            triangle = [tip, (base[0] - uy * wing, base[1] + ux * wing), (base[0] + uy * wing, base[1] - ux * wing)]
            draw.line([tail, base], fill=(0, 0, 0), width=line + 2)
            draw.polygon(triangle, fill=MARK_COLOR, outline=(0, 0, 0), width=1)
            draw.line([tail, base], fill=MARK_COLOR, width=line)
            draw.text((tail[0] - ux * 2 * line, tail[1] - uy * 2 * line), str(m["mark"]), MARK_COLOR, font,
                      anchor="mm", stroke_width=2, stroke_fill=(0, 0, 0))

    def _draw_overlay(self, canvas: Image.Image) -> None:
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.load_default(size=14)
        if self.series is None:
            draw.text((8, 6), "No series open", OVERLAY_COLOR, font)
            return
        v = self._view()
        left = f"{v['description']}\nSeries {v['series']}/{len(self.case.series)}\nImage {v['slice']}/{v['slices']}"
        if len(v["windows"]) > 1:
            left += f"\nWindow: {v['window']}"
        draw.multiline_text((8, 6), left, OVERLAY_COLOR, font, spacing=3)
        draw.text((canvas.width - 8, 6), f"Zoom {v['zoom'] * 100:.0f}%", OVERLAY_COLOR, font, anchor="ra")


# ---------------------------------------------------------------- tool specs

def tool_specs(config: dict) -> list[dict]:
    """Tool definitions (JSON schema) for the model adapters."""
    def spec(name, description, properties=None, required=()):
        return {"name": name, "description": description,
                "parameters": {"type": "object", "properties": properties or {}, "required": list(required)}}

    return [
        spec("get_study_info", "List the modality and the series of the study with their slice counts and windows."),
        spec("open_series", "Open a series and reset zoom, pan and window. A series opens at its first slice, or "
             "at the slice where it was left. Returns the viewport image.",
             {"series": {"type": "integer", "description": "Series number, starting at 1."}}, ["series"]),
        spec("scroll", "Move through the slices of the open series. Returns the viewport image and the slice position.",
             {"delta": {"type": "integer", "description": "Number of slices to move. Negative moves back."}}, ["delta"]),
        spec("zoom", "Zoom around the centre of the viewport. Returns the viewport image.",
             {"factor": {"type": "number", "description":
                         f"Multiplies the current zoom: 2 zooms in, 0.5 zooms out. Zoom stays between 1 and {config['max_zoom']}."}},
             ["factor"]),
        spec("pan", "Move the view across the zoomed image. The view stops at the image border. Returns the viewport image.",
             {"dx": {"type": "number", "description": "Fraction of the viewport width. Positive moves the view right."},
              "dy": {"type": "number", "description": "Fraction of the viewport height. Positive moves the view down."}}),
        spec("reset_view", "Reset zoom and pan. Returns the viewport image."),
        spec("set_window", "Show the open series in another brightness window, as far as the series offers some "
             "(CT: soft, lung, bone). Slice, zoom and pan stay. Returns the viewport image.",
             {"window": {"type": "string", "description":
                         "One of the windows that get_study_info lists for the series; 'default' is the one it opens in."}},
             ["window"]),
        spec("mark_finding", "Mark a suspicious finding on the current image with an arrow. Positions are fractions "
             "of the viewport: 0, 0 is the top left corner and 1, 1 the bottom right. The tip of the arrow is at "
             "x, y and must be on the image. The arrow gets a number and is drawn on the image. Returns the "
             "viewport image and all marks.",
             {"x": {"type": "number", "description": "Tip of the arrow: the position of the finding."},
              "y": {"type": "number", "description": "Tip of the arrow: the position of the finding."},
              "tail_x": {"type": "number", "description": "Optional other end of the arrow."},
              "tail_y": {"type": "number", "description": "Optional other end of the arrow."}}, ["x", "y"]),
        spec("remove_mark", "Remove a mark. Returns the viewport image and the remaining marks.",
             {"mark": {"type": "integer", "description": "Number of the mark."}}, ["mark"]),
        spec("submit_diagnosis", "Submit the final diagnosis with the marks made. This ends the case.",
             {"diagnosis": {"type": "string", "description": "The diagnosis, in free text."}}, ["diagnosis"]),
    ]
