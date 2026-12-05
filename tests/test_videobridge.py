"""Comprehensive automated tests for VideoBridge AI."""

from __future__ import annotations

import io
import json
import subprocess
import threading
import time
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.extractor import find_binary
from backend.main import app, session_store
from backend.security import safe_url_label, validate_video_url
from backend.verifier import parse_clips_input


class _RangeHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        pass

    def do_HEAD(self) -> None:
        if self.path.startswith("/get-only/") or self.path.startswith("/expired/"):
            self.send_response(403)
            self.end_headers()
            return
        super().do_HEAD()

    def do_GET(self) -> None:
        if self.path.startswith("/expired/"):
            self.send_response(403)
            self.end_headers()
            return
        if self.path.startswith("/get-only/"):
            self.path = "/" + self.path.removeprefix("/get-only/")

        file_path = Path(self.directory) / self.path.lstrip("/").split("?", 1)[0]
        if not file_path.is_file():
            self.send_response(404)
            self.end_headers()
            return

        data = file_path.read_bytes()
        total = len(data)
        range_hdr = self.headers.get("Range")
        if range_hdr and range_hdr.startswith("bytes="):
            start_s, _, end_s = range_hdr.removeprefix("bytes=").partition("-")
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else total - 1
            if start >= total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.end_headers()
                return
            end = min(end, total - 1)
            chunk = data[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            self.wfile.write(chunk)
            return

        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(total))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def sample_server(tmp_path_factory):
    serve_dir = tmp_path_factory.mktemp("vb_videos")
    mp4_path = serve_dir / "sample.mp4"
    ffmpeg_bin = find_binary("ffmpeg")
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=4:size=320x240:rate=10",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(mp4_path),
        ],
        check=True,
    )
    handler = partial(_RangeHandler, directory=str(serve_dir))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", mp4_path.read_bytes()
    server.shutdown()


def test_ssrf_and_credential_redaction(monkeypatch):
    monkeypatch.delenv("ALLOW_LOCAL_URLS_FOR_TESTS", raising=False)
    for bad in (
        "",
        "ftp://example.com/v.mp4",
        "https://user:pass@example.com/v.mp4",
        "http://127.0.0.1:8000/v.mp4",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost/v.mp4",
    ):
        with pytest.raises(ValueError):
            validate_video_url(bad)

    signed = "https://egoscale-v5.oss-cn-shenzhen.aliyuncs.com/v.mp4?OSSAccessKeyId=SECRET&Signature=SIG"
    redacted = safe_url_label(signed)
    assert "SECRET" not in redacted and "SIG" not in redacted


def test_parse_63_clips():
    blocks = []
    for i in range(1, 64):
        s_min, s_sec = divmod(i * 2, 60)
        e_min, e_sec = divmod(i * 2 + 1, 60)
        blocks.append(
            f"Clip {i} {s_min:02d}:{s_sec:02d} - {e_min:02d}:{e_sec:02d}\n"
            f"Left hand: The left hand holds item {i}. Right hand: The right hand adjusts item {i}.\n"
            f"Scene: store shelf\n"
        )
    clips = parse_clips_input("\n".join(blocks))
    assert len(clips) == 63
    assert clips[0]["clip_id"] == "1"
    assert clips[-1]["clip_id"] == "63"


def test_session_streaming_range_expiry_and_revocation(sample_server, monkeypatch):
    monkeypatch.setenv("ALLOW_LOCAL_URLS_FOR_TESTS", "1")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://videobridge.example.com")
    base_url, mp4_bytes = sample_server
    client = TestClient(app)

    # Create session
    signed_url = f"{base_url}/get-only/sample.mp4?OSSAccessKeyId=KEY&Signature=SIG"
    r_sess = client.post("/api/sessions", json={"url": signed_url, "ttlMinutes": 30})
    assert r_sess.status_code == 200
    sess = r_sess.json()
    sid = sess["sessionId"]
    assert len(sid) >= 32
    assert sess["shareUrl"] == f"https://videobridge.example.com/api/stream/session/{sid}"
    assert "Signature" not in sess["shareUrl"]
    assert "127.0.0.1" not in sess["shareUrl"]

    # Range 206
    r_206 = client.get(f"/api/stream/session/{sid}", headers={"Range": "bytes=0-511"})
    assert r_206.status_code == 206
    assert r_206.content == mp4_bytes[:512]

    # Range 416
    r_416 = client.get(f"/api/stream/session/{sid}", headers={"Range": f"bytes={len(mp4_bytes) + 100}-"})
    assert r_416.status_code == 416

    # HEAD fallback on GET-only signed URL
    r_head = client.head(f"/api/stream/session/{sid}")
    assert r_head.status_code == 200
    assert r_head.headers["content-length"] == str(len(mp4_bytes))

    # Expiry check
    session_obj = session_store.get(sid)
    session_obj.expires_at = time.time() - 1
    r_exp = client.get(f"/api/stream/session/{sid}")
    assert r_exp.status_code == 410

    # Revoke check
    session_obj.expires_at = time.time() + 600
    assert client.post(f"/api/sessions/{sid}/revoke").status_code == 200
    assert client.get(f"/api/stream/session/{sid}").status_code == 410


def test_clip_extraction_and_all_exports(sample_server, monkeypatch):
    monkeypatch.setenv("ALLOW_LOCAL_URLS_FOR_TESTS", "1")
    base_url, _ = sample_server
    client = TestClient(app)

    r_sess = client.post("/api/sessions", json={"url": f"{base_url}/sample.mp4"})
    sid = r_sess.json()["sessionId"]

    raw_clips = (
        "Clip 2 00:00 - 00:02\n"
        "Left hand: The left hand holds a box.\n"
        "Scene: store shelf\n"
        "Clip 7 00:02 - 00:04\n"
        "Right hand: The right hand moves an item.\n"
        "Scene: warehouse shelf\n"
    )
    r_load = client.post(f"/api/sessions/{sid}/clips", json={"rawText": raw_clips})
    assert r_load.status_code == 200
    assert r_load.json()["total"] == 2

    # Extract frames for Clip 2
    r_verify = client.post(
        f"/api/sessions/{sid}/verify/clip/2",
        json={"numFrames": 3},
    )
    assert r_verify.status_code == 200
    clip_data = r_verify.json()["clip"]
    assert clip_data["status"] == "completed"
    assert len(clip_data["frames"]) == 3

    # Exports: CSV, JSON, XLSX, PDF, ChatGPT ZIP
    assert client.get(f"/api/sessions/{sid}/export/csv").status_code == 200
    r_json = client.get(f"/api/sessions/{sid}/export/json")
    assert r_json.status_code == 200
    assert len(r_json.json()["results"]) == 2
    assert client.get(f"/api/sessions/{sid}/export/xlsx").status_code == 200
    r_pdf = client.get(f"/api/sessions/{sid}/export/pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.content.startswith(b"%PDF")

    r_zip = client.post(f"/api/sessions/{sid}/export-chatgpt", json={"clipIds": ["2"]})
    assert r_zip.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
        names = set(zf.namelist())
        assert "verification_results.json" in names
        assert "chatgpt_verification_prompt.txt" in names
        assert any(n.startswith("clips/clip_2/frames/") for n in names)

    r_sheets = client.post(f"/api/sessions/{sid}/export-sheets", json={"clipIds": ["2"]})
    assert r_sheets.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_sheets.content)) as zf:
        names = set(zf.namelist())
        assert "sheets/sheet_1.jpg" in names
        assert "qa_prompt_for_gemini_chatgpt.txt" in names
