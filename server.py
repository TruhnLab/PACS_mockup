"""Local web server for the viewer UI. A thin layer over viewer_core.

    python server.py --cases DIR [--metadata FILE] [--runs DIR] [--port 8765] [--log-images]

Open the page with ?reader=NAME to log who is reading. Binds to localhost only:
the cases are private.
"""
import argparse
import base64
import json
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

from viewer_core import CaseStore, ViewerSession, clean_reader, load_config

HERE = Path(__file__).parent


def create_app(cases_dir: Path, runs_dir: Path, log_images: bool = False,
               metadata: Path | None = None) -> FastAPI:
    app = FastAPI()
    config = load_config()
    store = CaseStore(cases_dir, metadata)
    # Say at the start what readers will be told: a study started with the wrong file, or
    # with none, would otherwise be read without age, sex and series names and nobody notices.
    cases = store.list()
    listed = [c for c in cases if c.case_id in store.entries]
    print(f"Cases folder: {store.root}, {len(cases)} cases")
    if not store.metadata.is_file():
        print(f"Cases file: NONE (no {store.metadata}). Readers get the images only: "
              "no modality, age, sex or series names.")
    else:
        print(f"Cases file: {store.metadata}, {len(listed)} of the {len(cases)} cases are in it")
        if len(listed) < len(cases):
            names = [c.case_id for c in cases if c.case_id not in store.entries]
            print(f"  NOT in the file, shown without modality, age, sex and series names: {', '.join(names)}")
        absent = sorted(c for c in store.entries if not (store.root / c).is_dir())
        if absent:
            print(f"  in the file, but no case folder: {', '.join(absent)}")
        unnamed = sum(1 for c in listed for s in c.series
                      if s.files[0].parent.name not in (store.entries[c.case_id].get("series") or {}))
        if unnamed:
            print(f"  {unnamed} series have no name in the file: their folder name is shown")
    shown = sum(1 for c in cases if c.info)
    print(f"Anamnesis: shown for {shown} cases" if shown else "Anamnesis: not shown")
    sessions: dict[str, ViewerSession] = {}
    # Reader -> case -> the reading they submitted (the latest, if there are several).
    # Read from the run folders, so it survives a restart.
    submitted: dict[str, dict[str, dict]] = {}
    for file in sorted(Path(runs_dir).glob("*/result.json")):      # folder names start with the time
        result = json.loads(file.read_text(encoding="utf-8"))
        submitted.setdefault(result.get("reader", ""), {})[result["case_id"]] = result

    @app.get("/api/config")
    def get_config():
        return {"viewport": config["viewport"]}

    @app.get("/api/cases")
    def list_cases(reader: str = ""):
        done = submitted.get(clean_reader(reader), {})
        return [{"case_id": c.case_id, "modality": c.modality, "series": len(c.series),
                 "submitted": c.case_id in done} for c in store.list()]

    @app.post("/api/sessions")
    def new_session(body: dict = Body(...)):
        try:
            case = store.get(body.get("case_id"))
        except KeyError:
            raise HTTPException(404, "unknown case")
        # The page shows series, image number and zoom as text, so they are not burned into the image.
        # A case this reader has submitted opens with that reading: to look at only, or, when
        # the reader asked for it with "Edit diagnosis", as the start of a new reading.
        earlier = submitted.get(clean_reader(body.get("reader")), {}).get(case.case_id)
        edit = bool(earlier and body.get("edit"))
        session = ViewerSession(case, config, runs_dir, log_images=log_images, overlay=False,
                                reader=body.get("reader") or "", interface="browser",
                                review=None if edit else earlier, revise=earlier if edit else None)
        sessions[session.id] = session
        shown = earlier and {"diagnosis": earlier.get("diagnosis", ""),
                             "marks": earlier.get("marks", []), "submitted": earlier.get("submitted")}
        return {"session_id": session.id, "reader": session.reader, "case_id": case.case_id,
                "review": None if edit else shown, "draft": shown if edit else None,
                "modality": case.modality, "age": case.age, "sex": case.sex, "info": case.info}

    @app.post("/api/sessions/{session_id}/{tool}")
    def call_tool(session_id: str, tool: str, args: dict = Body(default={})):
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(404, "unknown session")
        try:
            result = session.call(tool, args)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if "image" in result:
            result["image"] = "data:image/png;base64," + base64.b64encode(result["image"]).decode()
        if session.submitted:
            result_file = session.log_dir / "result.json"
            submitted.setdefault(session.reader, {})[session.case.case_id] = \
                json.loads(result_file.read_text(encoding="utf-8"))
        return result

    @app.post("/api/sessions/{session_id}/event/{event}")
    def note_event(session_id: str, event: str, args: dict = Body(default={})):
        """Something the reader did on the page that is not a tool call. Only logged."""
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(404, "unknown session")
        session.note(event, args)
        return {}

    app.mount("/", StaticFiles(directory=HERE / "static", html=True))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Start the viewer on http://127.0.0.1:PORT/?reader=NAME")
    parser.add_argument("--cases", type=Path, required=True,
                        help="the images folder of the study: one folder per case")
    parser.add_argument("--runs", type=Path, default=HERE / "runs",
                        help="where the readings are logged (default: runs, next to this file)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--log-images", action="store_true",
                        help="save every viewport image in the run folder")
    parser.add_argument("--metadata", type=Path,
                        help="the metadata file of the study: modality, age, sex, series names and, if "
                             "readers are to see it, the anamnesis of each case "
                             "(default: metadata.json next to the cases folder)")
    opts = parser.parse_args()
    uvicorn.run(create_app(opts.cases, opts.runs, opts.log_images, opts.metadata),
                host="127.0.0.1", port=opts.port)
