"""FastAPI entry point for VideoBridge AI — Video Description Verification Platform."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.batch import BatchVerificationManager
from backend.exporter import (
    export_chatgpt_package_zip,
    export_combined_sheets_zip,
    export_csv_bytes,
    export_excel_bytes,
    export_json_bytes,
    export_pdf_bytes,
)
from backend.extractor import parse_timestamp, probe_video, run_extraction_job
from backend.security import SlidingWindowRateLimiter, validate_video_url
from backend.sessions import SessionStore
from backend.streaming import stream_session_video
from backend.verifier import parse_clips_input

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
)

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
JOBS_DIR = BASE_DIR / "temp_jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_TTL_MINUTES = int(os.environ.get("SESSION_TTL_MINUTES", "60"))
RATE_LIMIT_RPM = int(os.environ.get("RATE_LIMIT_RPM", "120"))

session_store = SessionStore(default_ttl_seconds=DEFAULT_TTL_MINUTES * 60)
batch_manager = BatchVerificationManager(jobs_root=JOBS_DIR)
rate_limiter = SlidingWindowRateLimiter(max_requests=RATE_LIMIT_RPM, window_seconds=60)

app = FastAPI(title="VideoBridge AI", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "HEAD", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=[
        "Content-Length",
        "Content-Range",
        "Accept-Ranges",
        "Content-Type",
        "ETag",
        "Last-Modified",
    ],
)


class CreateSessionRequest(BaseModel):
    url: str
    ttlMinutes: int = Field(default=DEFAULT_TTL_MINUTES, ge=1, le=1440)
    publicBaseUrl: str = ""


class LoadClipsRequest(BaseModel):
    rawText: str


class VerifyBatchRequest(BaseModel):
    clipIds: list[str] = Field(default_factory=list)
    apiKey: str = ""
    model: str = "gpt-4o-mini"
    batchSize: int = Field(default=3, ge=1, le=10)
    numFrames: int = Field(default=4, ge=3, le=8)


class QuickExtractRequest(BaseModel):
    sessionId: str
    mode: Literal["interval", "timestamps"] = "interval"
    format: Literal["jpg", "png"] = "jpg"
    startTime: str = "00:00"
    endTime: str = ""
    intervalSeconds: float = Field(default=2.0, gt=0, le=300)
    timestamps: list[str] = Field(default_factory=list)
    columns: int = Field(default=4, ge=1, le=8)


class ChatGPTExportRequest(BaseModel):
    clipIds: list[str] = Field(default_factory=list)


def _check_rate_limit(request: Request) -> None:
    client_ip = request.client.host if request.client else "unknown"
    if not rate_limiter.check(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded.")


def _resolve_public_base(request: Request, override_base: str = "") -> tuple[str, bool]:
    configured = (override_base or os.environ.get("PUBLIC_BASE_URL", "")).strip().rstrip("/")
    if configured:
        is_local = "localhost" in configured or "127.0.0.1" in configured
        return configured, not is_local

    fwd_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    fwd_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    host = fwd_host or request.headers.get("host", "")
    scheme = fwd_proto or request.url.scheme or "http"
    base = f"{scheme}://{host}".rstrip("/")
    is_public_https = scheme == "https" and "localhost" not in host and "127.0.0.1" not in host
    return base, is_public_https


def _get_active_session(session_id: str):
    session = session_store.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Video session not found.")
    if session.revoked:
        raise HTTPException(status_code=410, detail="Video session has been revoked.")
    if session.is_expired():
        raise HTTPException(status_code=410, detail="Video session has expired.")
    return session


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "status": "healthy", "service": "VideoBridge AI"}


@app.post("/api/sessions")
async def create_session(request: Request, payload: CreateSessionRequest):
    _check_rate_limit(request)
    try:
        valid_url = validate_video_url(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        metadata = probe_video(valid_url)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    session = session_store.create(
        target_url=valid_url,
        ttl_seconds=payload.ttlMinutes * 60,
        metadata=metadata,
    )
    base_url, is_public_https = _resolve_public_base(request, payload.publicBaseUrl)
    stream_path = f"/api/stream/session/{session.session_id}"
    share_url = f"{base_url}{stream_path}" if base_url else stream_path

    return {
        "ok": True,
        **session.public_summary(),
        "streamPath": stream_path,
        "shareUrl": share_url,
        "isPublicHttps": is_public_https,
    }


@app.get("/api/sessions/{session_id}/status")
async def get_session_status(session_id: str):
    session = session_store.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Video session not found.")
    return {"ok": True, **session.public_summary()}


@app.post("/api/sessions/{session_id}/revoke")
async def revoke_session(session_id: str):
    if not session_store.revoke(session_id):
        raise HTTPException(status_code=404, detail="Video session not found.")
    return {"ok": True, "revoked": True, "sessionId": session_id}


@app.api_route("/api/stream/session/{session_id}", methods=["GET", "HEAD"])
async def stream_by_session(request: Request, session_id: str):
    session = _get_active_session(session_id)
    return await stream_session_video(request, session)


@app.post("/api/sessions/{session_id}/clips")
async def load_clips(session_id: str, payload: LoadClipsRequest):
    _get_active_session(session_id)
    clips = parse_clips_input(payload.rawText)
    if not clips:
        raise HTTPException(status_code=400, detail="No valid clips found in input.")
    state = batch_manager.init_clips(session_id, clips)
    return {"ok": True, **state}


@app.get("/api/sessions/{session_id}/verification")
async def get_verification_state(session_id: str):
    _get_active_session(session_id)
    state = batch_manager.get_state(session_id)
    if not state:
        return {"ok": True, "total": 0, "completed": 0, "failed": 0, "batchStatus": "idle", "order": [], "clips": {}}
    return {"ok": True, **state}


@app.post("/api/sessions/{session_id}/verify/clip/{clip_id}")
async def verify_single_clip(request: Request, session_id: str, clip_id: str, payload: VerifyBatchRequest):
    _check_rate_limit(request)
    session = _get_active_session(session_id)
    try:
        entry = await batch_manager.process_clip(
            session_id=session_id,
            clip_id=clip_id,
            video_url=session.target_url,
            api_key=payload.apiKey,
            model=payload.model,
            num_frames=payload.numFrames,
        )
        return {"ok": True, "clip": entry}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/verify/batch")
async def start_batch_verification(request: Request, session_id: str, payload: VerifyBatchRequest):
    _check_rate_limit(request)
    session = _get_active_session(session_id)
    state = batch_manager.get_state(session_id)
    if not state:
        raise HTTPException(status_code=400, detail="Load clips before starting verification.")

    target_ids = payload.clipIds or [
        cid for cid in state["order"] if state["clips"][cid]["status"] in {"pending", "failed"}
    ]
    if not target_ids:
        target_ids = list(state["order"])

    batch_manager.start_batch(
        session_id=session_id,
        clip_ids=target_ids,
        video_url=session.target_url,
        api_key=payload.apiKey,
        model=payload.model,
        batch_size=payload.batchSize,
        num_frames=payload.numFrames,
    )
    return {"ok": True, "started": len(target_ids), "batchStatus": "running"}


@app.post("/api/sessions/{session_id}/verify/pause")
async def pause_batch(session_id: str):
    _get_active_session(session_id)
    try:
        state = batch_manager.pause_batch(session_id)
        return {"ok": True, "batchStatus": state["batchStatus"]}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/verify/retry-failed")
async def retry_failed_clips(request: Request, session_id: str, payload: VerifyBatchRequest):
    _check_rate_limit(request)
    session = _get_active_session(session_id)
    state = batch_manager.get_state(session_id)
    if not state:
        raise HTTPException(status_code=404, detail="No verification state found.")
    failed_ids = [
        cid for cid in state["order"] if state["clips"][cid]["status"] == "failed"
    ]
    if not failed_ids:
        return {"ok": True, "started": 0, "message": "No failed clips to retry."}
    batch_manager.start_batch(
        session_id=session_id,
        clip_ids=failed_ids,
        video_url=session.target_url,
        api_key=payload.apiKey,
        model=payload.model,
        batch_size=payload.batchSize,
        num_frames=payload.numFrames,
    )
    return {"ok": True, "started": len(failed_ids), "batchStatus": "running"}


@app.get("/api/sessions/{session_id}/clips/{clip_id}/files/{filename}")
async def get_clip_file(session_id: str, clip_id: str, filename: str):
    safe_sid = Path(session_id).name
    safe_cid = Path(clip_id).name
    safe_name = Path(filename).name
    if safe_sid != session_id or safe_cid != clip_id or safe_name != filename:
        raise HTTPException(status_code=400, detail="Invalid file path.")
    fp = JOBS_DIR / safe_sid / "clips" / f"clip_{safe_cid}" / safe_name
    if not fp.is_file():
        raise HTTPException(status_code=404, detail="File not found.")
    return FileResponse(fp)


@app.get("/api/sessions/{session_id}/export/{fmt}")
async def export_verification_report(session_id: str, fmt: Literal["csv", "json", "xlsx", "pdf"]):
    state = batch_manager.get_state(session_id)
    if not state:
        raise HTTPException(status_code=404, detail="No verification results to export.")

    if fmt == "csv":
        return Response(
            content=export_csv_bytes(state),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="verification_{session_id[:8]}.csv"'},
        )
    if fmt == "json":
        return Response(
            content=export_json_bytes(state),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="verification_{session_id[:8]}.json"'},
        )
    if fmt == "xlsx":
        return Response(
            content=export_excel_bytes(state),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="verification_{session_id[:8]}.xlsx"'},
        )
    return Response(
        content=export_pdf_bytes(state),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="verification_{session_id[:8]}.pdf"'},
    )


@app.post("/api/sessions/{session_id}/export-chatgpt")
async def export_chatgpt_bundle(session_id: str, payload: ChatGPTExportRequest):
    state = batch_manager.get_state(session_id)
    if not state:
        raise HTTPException(status_code=404, detail="No clip data found.")
    zip_bytes = export_chatgpt_package_zip(
        state=state,
        jobs_root=JOBS_DIR,
        selected_clip_ids=payload.clipIds or None,
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="chatgpt_package_{session_id[:8]}.zip"'},
    )


@app.post("/api/sessions/{session_id}/export-sheets")
async def export_combined_sheets(session_id: str, payload: ChatGPTExportRequest):
    state = batch_manager.get_state(session_id)
    if not state:
        raise HTTPException(status_code=404, detail="No clip data found.")
    try:
        zip_bytes = export_combined_sheets_zip(
            state=state,
            jobs_root=JOBS_DIR,
            selected_clip_ids=payload.clipIds or None,
        )
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="qa_sheets_{session_id[:8]}.zip"'},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/extract")
async def quick_extract_frames(request: Request, payload: QuickExtractRequest):
    _check_rate_limit(request)
    session = _get_active_session(payload.sessionId)
    start_sec = parse_timestamp(payload.startTime) if payload.startTime.strip() else 0.0
    end_sec = parse_timestamp(payload.endTime) if payload.endTime.strip() else None
    ts_list = [parse_timestamp(t) for t in payload.timestamps if t.strip()]
    result = run_extraction_job(
        raw_url=session.target_url,
        jobs_root=JOBS_DIR / payload.sessionId / "quick_extracts",
        mode=payload.mode,
        fmt=payload.format,
        start_sec=start_sec,
        end_sec=end_sec,
        interval_sec=payload.intervalSeconds,
        timestamps_sec=ts_list,
        columns=payload.columns,
    )
    return {"ok": True, **result}


@app.get("/")
async def serve_index():
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.is_file():
        return JSONResponse(status_code=404, content={"error": "Frontend not found."})
    return FileResponse(index_path)


if FRONTEND_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")
