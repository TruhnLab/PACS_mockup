"""Read the run logs.

    python extras/summarize.py [--runs DIR]           one row per reading -> DIR/summary.csv
    python extras/summarize.py SESSION [--runs DIR]   what happened in one reading, step by step

SESSION is a run folder, its name, or the session id at the end of the name.
A reading is one reader on one case, from opening the case to the diagnosis.
"""
import argparse
import csv
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
COUNTED = ["open_series", "scroll", "zoom", "pan", "reset_view", "set_window", "mark_finding", "remove_mark"]
COLUMNS = ["reader", "case_id", "session", "interface", "info_shown", "started", "submitted", "latest",
           "revision_of", "diagnosis",
           "n_marks", "marks", "duration_s", "calls", "errors", *COUNTED,
           "series_opened", "series_total", "images_seen", "images_total", "max_zoom", "folder"]


def load_run(folder: Path) -> dict | None:
    """One reading: the session's description and its log records. None if the folder is not a run."""
    log, meta_file = folder / "calls.jsonl", folder / "session.json"
    if not log.exists() or not meta_file.exists():
        return None
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    return {"folder": folder, "meta": meta, "records": records}


def load_runs(runs_dir: Path) -> list[dict]:
    if not Path(runs_dir).is_dir():
        sys.exit(f"no run folder at {runs_dir}")
    runs = [load_run(d) for d in sorted(Path(runs_dir).iterdir()) if d.is_dir()]
    return [r for r in runs if r]


def summary_row(run: dict) -> dict:
    meta, records = run["meta"], run["records"]
    start = meta.get("started_time")
    # resize_viewport is the page following the window, not something the reader does.
    calls = [r for r in records if "tool" in r and r["tool"] != "resize_viewport"]
    done = [r for r in calls if "result" in r]
    counts = Counter(r["tool"] for r in done)
    views = [r["result"] for r in done if "slice" in r["result"]]
    final = next((r for r in reversed(done) if r["tool"] == "submit_diagnosis"), None)
    end = final["time"] if final else (records[-1]["time"] if records else start)
    series = meta.get("series", [])
    marks = final["result"]["marks"] if final else []
    return {
        "reader": meta.get("reader", ""),
        "case_id": meta.get("case_id", ""),
        "session": meta.get("session", ""),
        "interface": meta.get("interface", ""),
        # Titles of the patient information the reader was given, such as Anamnesis.
        "info_shown": ", ".join(meta.get("info_shown", [])),
        "started": datetime.fromtimestamp(start).isoformat(sep=" ", timespec="seconds") if start else "",
        "submitted": int(bool(final)),
        "latest": "",                                   # filled in by write_summary
        "revision_of": meta.get("revision_of", ""),     # the session whose diagnosis was edited
        "diagnosis": final["result"]["diagnosis"] if final else "",
        "n_marks": len(marks) if final else "",
        "marks": json.dumps(marks) if final else "",
        # Until the diagnosis; for a reading without one, until the last call.
        "duration_s": round(end - start, 1) if start else "",
        "calls": len(calls),
        "errors": sum("error" in r for r in calls),
        **{tool: counts[tool] for tool in COUNTED},
        "series_opened": len({v["series"] for v in views}),
        "series_total": len(series) or "",
        "images_seen": len({(v["series"], v["slice"]) for v in views}),
        "images_total": sum(s["slices"] for s in series) or "",
        "max_zoom": max((v["zoom"] for v in views), default=""),
        "folder": run["folder"].name,
    }


def write_summary(runs_dir: Path) -> Path:
    # Looking at a submitted case again is logged, but it is not a reading.
    runs = load_runs(runs_dir)
    rows = [summary_row(r) for r in runs if not r["meta"].get("review_of")]
    # A reader can edit a submitted diagnosis, which makes a further reading of the case.
    # latest marks the one that counts: the last one submitted by this reader for this case.
    last = {}
    for row in rows:                                    # in the order of their start
        if row["submitted"]:
            row["latest"] = 0
            last[(row["reader"], row["case_id"])] = row
    for row in last.values():
        row["latest"] = 1
    out = Path(runs_dir) / "summary.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"{'reader':<20} {'case':<20} {'diagnosis':<40} {'marks':>5} {'time':>8} {'calls':>6}")
    for r in rows:
        text = " ".join(r["diagnosis"].split()) if r["submitted"] else "(not submitted)"
        text = text if len(text) <= 40 else text[:37] + "..."
        print(f"{r['reader'] or '-':<20} {r['case_id']:<20} {text:<40} {r['n_marks']:>5} "
              f"{str(r['duration_s']) + ' s':>8} {r['calls']:>6}")
    print(f"\n{len(rows)} readings, {sum(r['submitted'] for r in rows)} with a diagnosis -> {out}")
    if len(runs) > len(rows):
        print(f"{len(runs) - len(rows)} sessions that only looked at a submitted case are left out")
    return out


# ------------------------------------------------------------- one reading

def _args(args: dict) -> str:
    def show(v):        # text on one line
        return round(v, 3) if isinstance(v, float) else " ".join(v.split()) if isinstance(v, str) else v
    return " ".join(f"{k}={show(v)}" for k, v in args.items())


def _where(result: dict) -> str:
    if "slice" not in result:
        return ""
    return f"series {result['series']}, image {result['slice']}/{result['slices']}, zoom {result['zoom'] * 100:.0f}%"


def timeline(run: dict) -> None:
    meta, records = run["meta"], run["records"]
    start = meta.get("started_time") or (records[0]["time"] if records else 0)
    print(f"case {meta.get('case_id')}   reader {meta.get('reader') or '-'}   session {meta.get('session')}   "
          f"started {datetime.fromtimestamp(start).isoformat(sep=' ', timespec='seconds')}")
    print(f"{'at':>9}  {'pause':>7}  what")
    previous, i = start, 0
    while i < len(records):
        r = records[i]
        # A drag in the browser is many calls in a row: show them as one line.
        j = i
        while (r.get("tool") in ("scroll", "zoom", "pan") and "result" in r and j + 1 < len(records)
               and records[j + 1].get("tool") == r["tool"] and "result" in records[j + 1]
               and records[j + 1]["time"] - records[j]["time"] < 0.5):
            j += 1
        last = records[j]
        if "event" in r:
            what = f"[{r['event']} {_args(r['args'])}]"
        elif "error" in r:
            what = f"{r['tool']} {_args(r['args'])}  ERROR: {r['error']}"
        elif j > i:
            what = f"{r['tool']} x{j - i + 1}"
            if r["tool"] == "scroll":
                what += f" (delta {sum(x['args']['delta'] for x in records[i:j + 1]):+d})"
            what = f"{what:<34} -> {_where(last['result'])}"
        elif r["tool"] == "submit_diagnosis":
            what = f"submit_diagnosis {_args(r['args'])}  ({len(r['result']['marks'])} marks)"
        else:
            what = f"{(r['tool'] + ' ' + _args(r['args'])).strip():<34}"
            if _where(r["result"]):
                what += f" -> {_where(r['result'])}"
        print(f"{r['time'] - start:>7.1f} s  {r['time'] - previous:>5.1f} s  {what.rstrip()}")
        previous, i = last["time"], j + 1


def find_run(runs_dir: Path, name: str) -> dict:
    direct = Path(name)
    folders = [direct] if direct.is_dir() else [d for d in Path(runs_dir).iterdir()
                                                if d.is_dir() and (d.name == name or d.name.endswith("_" + name))]
    run = load_run(folders[0]) if len(folders) == 1 else None
    if not run:
        sys.exit(f"no single run found for {name!r} in {runs_dir}")
    return run


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("session", nargs="?", help="show one reading step by step")
    parser.add_argument("--runs", type=Path, default=ROOT / "runs",
                        help="the runs folder (default: runs, next to server.py)")
    opts = parser.parse_args()
    if opts.session:
        timeline(find_run(opts.runs, opts.session))
    else:
        write_summary(opts.runs)
