"""Controlled batch verification manager with pause, resume, retry, and progress persistence."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any

import httpx

from backend.verifier import (
    extract_clip_frames,
    verify_clip_with_gemini,
    verify_clip_with_openai,
)


class BatchVerificationManager:
    """Manages clip verification jobs (supports 63+ clips in controlled batches)."""

    def __init__(self, jobs_root: Path) -> None:
        self.jobs_root = jobs_root
        self._jobs: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._download_locks: dict[str, asyncio.Lock] = {}
        self._lock = threading.Lock()

    async def _ensure_local_video(self, session_id: str, video_url: str) -> str:
        """Download remote proxy MP4 once per session so ffmpeg seeks locally in <0.1s."""
        if not video_url.startswith(("http://", "https://")):
            return video_url

        session_dir = self.jobs_root / session_id
        session_dir.mkdir(parents=True, exist_ok=True)
        local_path = session_dir / "source_video.mp4"
        lock = self._download_locks.setdefault(session_id, asyncio.Lock())

        async with lock:
            if local_path.is_file() and local_path.stat().st_size > 1024:
                return str(local_path)

            tmp_path = session_dir / "source_video.mp4.part"
            max_bytes = 500 * 1024 * 1024  # 500 MB safety cap for ephemeral disk
            try:
                timeout = httpx.Timeout(120.0, connect=20.0)
                async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                    async with client.stream("GET", video_url) as resp:
                        if resp.status_code != 200:
                            return video_url
                        total = 0
                        with tmp_path.open("wb") as fh:
                            async for chunk in resp.aiter_bytes(chunk_size=262_144):
                                total += len(chunk)
                                if total > max_bytes:
                                    fh.close()
                                    tmp_path.unlink(missing_ok=True)
                                    return video_url
                                fh.write(chunk)
                if tmp_path.is_file() and tmp_path.stat().st_size > 1024:
                    tmp_path.replace(local_path)
                    return str(local_path)
            except Exception:
                tmp_path.unlink(missing_ok=True)
            return video_url

    def _state_path(self, session_id: str) -> Path:
        return self.jobs_root / session_id / "verification_state.json"

    def _save_state(self, session_id: str) -> None:
        job = self._jobs.get(session_id)
        if not job:
            return
        p = self._state_path(session_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(job, indent=2), encoding="utf-8")

    def get_state(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            if session_id in self._jobs:
                return self._jobs[session_id]
        p = self._state_path(session_id)
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            with self._lock:
                self._jobs[session_id] = data
            return data
        return None

    def init_clips(self, session_id: str, clips: list[dict[str, Any]]) -> dict[str, Any]:
        clip_records = {}
        for c in clips:
            cid = str(c["clip_id"])
            clip_records[cid] = {
                "clip": c,
                "status": "pending",  # pending | extracting | verifying | completed | failed
                "error": "",
                "frames": [],
                "contact_sheet": "",
                "verification": None,
            }

        state = {
            "sessionId": session_id,
            "batchStatus": "idle",  # idle | running | paused | completed
            "total": len(clips),
            "completed": 0,
            "failed": 0,
            "order": [str(c["clip_id"]) for c in clips],
            "clips": clip_records,
        }
        with self._lock:
            self._jobs[session_id] = state
            self._save_state(session_id)
        return state

    async def process_clip(
        self,
        session_id: str,
        clip_id: str,
        video_url: str,
        api_key: str = "",
        model: str = "gpt-4o-mini",
        num_frames: int = 4,
    ) -> dict[str, Any]:
        state = self.get_state(session_id)
        if not state or clip_id not in state["clips"]:
            raise KeyError(f"Clip {clip_id} not found in session.")

        entry = state["clips"][clip_id]
        clip = entry["clip"]
        clip_dir = self.jobs_root / session_id / "clips" / f"clip_{clip_id}"

        try:
            entry["status"] = "extracting"
            entry["error"] = ""
            self._save_state(session_id)

            video_source = await self._ensure_local_video(session_id, video_url)
            extracted = await asyncio.to_thread(
                extract_clip_frames,
                video_source,
                clip,
                clip_dir,
                num_frames,
            )
            entry["frames"] = [
                {
                    **f,
                    "url": f"/api/sessions/{session_id}/clips/{clip_id}/files/{f['filename']}",
                }
                for f in extracted["frames"]
            ]
            entry["contact_sheet"] = (
                f"/api/sessions/{session_id}/clips/{clip_id}/files/{extracted['contact_sheet']}"
            )
            entry["contact_sheet_filename"] = extracted["contact_sheet"]

            if api_key.strip():
                entry["status"] = "verifying"
                self._save_state(session_id)
                frame_inputs = [
                    (clip_dir / f["filename"], f["timestamp"])
                    for f in extracted["frames"]
                ]
                result = await verify_clip_with_openai(
                    api_key=api_key,
                    clip=clip,
                    frame_paths=frame_inputs,
                    model=model,
                )
                entry["verification"] = result.model_dump()
            elif os.environ.get("GEMINI_API_KEY", "").strip():
                entry["status"] = "verifying"
                self._save_state(session_id)
                frame_inputs = [
                    (clip_dir / f["filename"], f["timestamp"])
                    for f in extracted["frames"]
                ]
                gemini_model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
                result = await verify_clip_with_gemini(
                    api_key=os.environ["GEMINI_API_KEY"],
                    clip=clip,
                    frame_paths=frame_inputs,
                    model=gemini_model,
                )
                entry["verification"] = result.model_dump()

            entry["status"] = "completed"
        except Exception as exc:
            entry["status"] = "failed"
            entry["error"] = str(exc)

        self._recount(state)
        self._save_state(session_id)
        return entry

    def _recount(self, state: dict[str, Any]) -> None:
        clips = state["clips"].values()
        state["completed"] = sum(1 for c in clips if c["status"] == "completed")
        state["failed"] = sum(1 for c in clips if c["status"] == "failed")

    def start_batch(
        self,
        session_id: str,
        clip_ids: list[str],
        video_url: str,
        api_key: str = "",
        model: str = "gpt-4o-mini",
        batch_size: int = 3,
        num_frames: int = 4,
    ) -> None:
        state = self.get_state(session_id)
        if not state:
            raise KeyError("Session clips not initialized.")

        state["batchStatus"] = "running"
        self._save_state(session_id)

        async def _runner() -> None:
            for i in range(0, len(clip_ids), max(1, batch_size)):
                if state["batchStatus"] == "paused":
                    return
                chunk = clip_ids[i : i + max(1, batch_size)]
                await asyncio.gather(
                    *(
                        self.process_clip(
                            session_id, cid, video_url, api_key, model, num_frames
                        )
                        for cid in chunk
                    )
                )
            if state["batchStatus"] == "running":
                state["batchStatus"] = "completed"
                self._save_state(session_id)

        task = asyncio.create_task(_runner())
        self._tasks[session_id] = task

    def pause_batch(self, session_id: str) -> dict[str, Any]:
        state = self.get_state(session_id)
        if not state:
            raise KeyError("Session not found.")
        state["batchStatus"] = "paused"
        self._save_state(session_id)
        return state
