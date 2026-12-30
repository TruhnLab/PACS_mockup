# PACS mockup

A minimal PACS-style viewer for reading imaging studies in the browser. Human
readers and AI agents use the same page, and every action is logged.

![The viewer with a synthetic demo case](docs/screenshot.png)

## Quick start

Needs Python 3.10 or newer.

    pip install -r requirements.txt
    python extras/make_demo_cases.py        # writes a synthetic demo study to demo/
    python server.py --cases demo/images

Then open <http://127.0.0.1:8765/?reader=NAME>. `NAME` is the person or model
that reads; it goes into the logs.

The image is rendered at the size of the browser window, so use the same
window size for all readers. The server listens on this computer only.

## Your own study

    study/
      images/
        case_01/
          s01/001.jpg ...         one folder per series, one JPG or PNG per slice
          s02/001.jpg ...
          s02/lung/001.jpg ...    optional: the same slices in another window
      metadata.json               what readers are told about each case

`metadata.json` is a list with one entry per case:

    [
      {"case_id": "case_01", "modality": "CT", "age": 36, "sex": "M",
       "anamnesis": "...",
       "series": {"s01": "CT axial 5 mm", "s02": "CT axial 1 mm"}}
    ]

`case_id` is the name of the case folder, and `series` gives each series
folder its name. `anamnesis` is optional: readers see it only if it is in the
file.

    python server.py --cases study/images

| Option | Meaning |
| --- | --- |
| `--metadata FILE` | Use another metadata file, such as one without the anamnesis. Default: `metadata.json` next to `images` |
| `--runs DIR` | Where the readings are logged. Default: `runs` |
| `--port N` | Default: 8765 |
| `--log-images` | Also save the image after every action |

- Images must be 8-bit and free of burned-in patient data.
- Keep reference diagnoses out of `images` and out of the metadata file. The
  viewer shows nothing else, but an agent that can read files on the computer
  can read them wherever they are.
- To convert a DICOM study into a case (needs `pip install pydicom`):

      python extras/import_dicom.py DICOM_FOLDER --out study/images --case-id case_01

  It writes pixels, modality, age, sex and series names, and no other header data.

## Logs

Each reading (one reader, one case) gets a folder in `runs/`:

| File | Content |
| --- | --- |
| `session.json` | Reader, case, series, start time, whether the anamnesis was shown |
| `calls.jsonl` | One line per action, with time and view (series, image, zoom, window) |
| `result.json` | Diagnosis, arrows, start, end and duration. Written on submission |

A submitted case can be opened again to look at it. "Edit diagnosis" starts a
revision and keeps the earlier result. No patient information is written to
the logs.

    python extras/summarize.py              # one row per reading -> runs/summary.csv
    python extras/summarize.py SESSION      # one reading, step by step

## Use from Python

A model can call the viewer's tools directly, without the browser:

    from viewer_core import CaseStore, ViewerSession, load_config, tool_specs

    config = load_config()
    case = CaseStore("demo/images").get("demo_mr_001")
    session = ViewerSession(case, config, runs_dir="runs", reader="model-name")
    result = session.call("open_series", {"series": 1})    # result["image"] is the PNG
    result = session.call("scroll", {"delta": 5})

Tools: `get_study_info`, `open_series`, `scroll`, `zoom`, `pan`, `reset_view`,
`set_window`, `mark_finding`, `remove_mark`, `submit_diagnosis`.
`tool_specs(config)` returns them as JSON schema. The image size for this use
is set in `config.json`.

## Files

| File | Purpose |
| --- | --- |
| `server.py` | Local web server |
| `viewer_core.py` | Cases, rendering, the tools and the logs |
| `static/` | Browser page |
| `config.json` | Maximum zoom; image size and overlay for use from Python |
| `extras/` | Demo data, DICOM import, log summary |
