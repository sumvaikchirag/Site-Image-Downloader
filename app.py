"""
Web UI and API for site_image_downloader.
Run locally: uvicorn app:app --reload --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from site_image_downloader import crawl

OUTPUT_ROOT = Path(os.environ.get("DOWNLOAD_OUTPUT_DIR", "outputs"))
OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)

MAX_LOG_LINES = 8000
jobs_lock = threading.Lock()
jobs: dict[str, dict[str, Any]] = {}


class StartJobBody(BaseModel):
    url: str = Field(..., description="Site URL to crawl, or the only page when single_page is true")
    static_only: bool = False
    workers: int = Field(6, ge=1, le=32)
    single_page: bool = Field(
        False,
        description="Only this URL: scroll (Playwright) and download images from this page; no site-wide crawl",
    )


def _normalize_url(url: str) -> str:
    url = url.strip()
    if not url:
        raise ValueError("URL is empty")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    return url


def _run_job(job_id: str, url: str, static_only: bool, workers: int, single_page: bool) -> None:
    out_dir = OUTPUT_ROOT / job_id
    zip_path = OUTPUT_ROOT / f"{job_id}.zip"

    def append_log(line: str) -> None:
        with jobs_lock:
            j = jobs.get(job_id)
            if not j:
                return
            logs: list[str] = j["logs"]
            if len(logs) < MAX_LOG_LINES:
                logs.append(line)

    try:
        with jobs_lock:
            jobs[job_id]["status"] = "running"
        if zip_path.exists():
            zip_path.unlink()
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True)

        crawl(
            start_url=url,
            output_dir=out_dir,
            use_static=True,
            use_js=not static_only,
            workers=workers,
            log_callback=append_log,
            single_page=single_page,
        )

        shutil.make_archive(str(OUTPUT_ROOT / job_id), "zip", root_dir=str(out_dir))
        with jobs_lock:
            jobs[job_id]["status"] = "complete"
            jobs[job_id]["zip_name"] = f"{job_id}.zip"
    except Exception as exc:
        with jobs_lock:
            jobs[job_id]["status"] = "error"
            jobs[job_id]["error"] = str(exc)
            jobs[job_id]["logs"].append(f"\n❌ Error: {exc}")


app = FastAPI(title="Site Image Downloader")
static_dir = Path(__file__).parent / "static"
if static_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=str(static_dir)), name="assets")


def _read_static(name: str) -> str:
    path = static_dir / name
    if path.is_file():
        return path.read_text(encoding="utf-8")
    raise HTTPException(status_code=404, detail=f"Missing static/{name}")


@app.get("/", response_class=HTMLResponse)
def landing() -> str:
    return _read_static("landing.html")


@app.get("/app", response_class=HTMLResponse)
def app_ui() -> str:
    return _read_static("app.html")


@app.post("/api/jobs")
def start_job(body: StartJobBody) -> JSONResponse:
    try:
        url = _normalize_url(body.url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    job_id = uuid.uuid4().hex[:12]
    with jobs_lock:
        jobs[job_id] = {
            "status": "queued",
            "logs": [],
            "error": None,
            "zip_name": None,
            "url": url,
        }

    t = threading.Thread(
        target=_run_job,
        args=(job_id, url, body.static_only, body.workers, body.single_page),
        daemon=True,
    )
    t.start()
    return JSONResponse({"job_id": job_id})


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> dict[str, Any]:
    with jobs_lock:
        j = jobs.get(job_id)
    if not j:
        raise HTTPException(status_code=404, detail="Unknown job")
    return {
        "status": j["status"],
        "logs": j["logs"],
        "error": j["error"],
        "zip_ready": j["status"] == "complete" and j.get("zip_name"),
    }


@app.get("/api/jobs/{job_id}/download")
def download_zip(job_id: str) -> FileResponse:
    with jobs_lock:
        j = jobs.get(job_id)
    if not j or j["status"] != "complete":
        raise HTTPException(status_code=404, detail="Job not complete or missing")
    zp = OUTPUT_ROOT / f"{job_id}.zip"
    if not zp.is_file():
        raise HTTPException(status_code=404, detail="Zip not found")
    return FileResponse(
        path=str(zp),
        filename=f"site_images_{job_id}.zip",
        media_type="application/zip",
    )
