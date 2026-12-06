"""FFprobe metadata, FFmpeg HTTP Range frame extraction, and OpenCV contact-sheet engine."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from backend.security import validate_video_url


def find_binary(name: str) -> str:
    """Locate ffmpeg or ffprobe on PATH or WinGet Links."""
    found = shutil.which(name)
    if found:
        return found

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    exe = f"{name}.exe" if os.name == "nt" and not name.endswith(".exe") else name
    for candidate in (
        Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / exe,
        Path("C:/ffmpeg/bin") / exe,
    ):
        if candidate.is_file():
            return str(candidate)

    raise FileNotFoundError(
        f"'{name}' not found. Install FFmpeg (e.g. winget install Gyan.FFmpeg)."
    )


def format_timestamp(seconds: float) -> str:
    """Format seconds as HH:MM:SS.mmm."""
    total_ms = max(0, int(round(seconds * 1000)))
    hrs = total_ms // 3_600_000
    rem = total_ms % 3_600_000
    mins = rem // 60_000
    rem %= 60_000
    secs = rem // 1000
    ms = rem % 1000
    return f"{hrs:02d}:{mins:02d}:{secs:02d}.{ms:03d}"


def parse_timestamp(ts: str) -> float:
    """Parse SS, MM:SS, or HH:MM:SS(.mmm) into seconds."""
    text = (ts or "").strip()
    if not text:
        raise ValueError("Timestamp cannot be empty.")

    parts = text.split(":")
    if len(parts) == 1:
        val = float(parts[0])
    elif len(parts) == 2:
        val = int(parts[0]) * 60 + float(parts[1])
    elif len(parts) == 3:
        val = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    else:
        raise ValueError(f"Invalid timestamp: '{ts}'")

    if val < 0:
        raise ValueError("Timestamp cannot be negative.")
    return val


def _parse_fps(rate_str: str) -> float:
    if not rate_str or "/" not in rate_str:
        try:
            return float(rate_str) if rate_str else 30.0
        except ValueError:
            return 30.0
    num_s, den_s = rate_str.split("/", 1)
    num, den = float(num_s), float(den_s)
    return round(num / den, 3) if den > 0 else 30.0


def probe_video(raw_url: str) -> dict[str, Any]:
    """Probe remote video metadata via ffprobe (reads header via HTTP Range)."""
    valid_url = validate_video_url(raw_url)
    ffprobe_bin = find_binary("ffprobe")

    cmd = [
        ffprobe_bin,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        valid_url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError("Failed to probe remote video. URL may be expired or unsupported.")

    info = json.loads(proc.stdout or "{}")
    streams = info.get("streams", [])
    fmt_info = info.get("format", {})

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video_stream:
        raise RuntimeError("No video stream found in the remote URL.")

    duration = float(fmt_info.get("duration") or video_stream.get("duration") or 0.0)
    fps = _parse_fps(
        video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate", "30/1")
    )
    size_bytes = int(fmt_info.get("size") or 0)

    return {
        "duration": round(duration, 3),
        "durationFormatted": format_timestamp(duration),
        "fps": fps,
        "width": int(video_stream.get("width") or 0),
        "height": int(video_stream.get("height") or 0),
        "codec": video_stream.get("codec_name", "unknown"),
        "sizeBytes": size_bytes,
    }


def annotate_frame_opencv(image_path: Path, label: str) -> tuple[int, int]:
    """Overlay a timestamp badge on the frame using OpenCV."""
    img = cv2.imread(str(image_path))
    if img is None:
        raise RuntimeError(f"OpenCV could not read frame: {image_path.name}")

    h, w = img.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = max(0.55, min(1.0, w / 1280.0))
    thickness = 2
    (text_w, text_h), baseline = cv2.getTextSize(label, font, scale, thickness)

    pad = 8
    cv2.rectangle(
        img,
        (10, 10),
        (10 + text_w + pad * 2, 10 + text_h + baseline + pad * 2),
        (15, 23, 42),
        -1,
    )
    cv2.putText(
        img,
        label,
        (10 + pad, 10 + text_h + pad),
        font,
        scale,
        (248, 250, 252),
        thickness,
        cv2.LINE_AA,
    )
    cv2.imwrite(str(image_path), img)
    return w, h


def build_contact_sheet_opencv(
    frame_paths: list[Path],
    output_path: Path,
    columns: int = 4,
    tile_width: int = 440,
) -> Path:
    """Stitch extracted frames into a dark-bordered contact sheet via OpenCV."""
    if not frame_paths:
        raise ValueError("No frames available to build contact sheet.")

    tiles: list[np.ndarray] = []
    tile_height = None
    for fp in frame_paths:
        img = cv2.imread(str(fp))
        if img is None:
            continue
        h, w = img.shape[:2]
        scaled_h = max(1, int(round(h * (tile_width / w))))
        if tile_height is None:
            tile_height = scaled_h
        resized = cv2.resize(img, (tile_width, tile_height), interpolation=cv2.INTER_AREA)
        tiles.append(resized)

    if not tiles or tile_height is None:
        raise RuntimeError("No valid frames loaded for contact sheet.")

    cols = max(1, min(columns, len(tiles)))
    rows = math.ceil(len(tiles) / cols)
    gap = 6
    canvas_h = rows * tile_height + (rows + 1) * gap
    canvas_w = cols * tile_width + (cols + 1) * gap
    canvas = np.full((canvas_h, canvas_w, 3), 15, dtype=np.uint8)

    for idx, tile in enumerate(tiles):
        r = idx // cols
        c = idx % cols
        y = gap + r * (tile_height + gap)
        x = gap + c * (tile_width + gap)
        canvas[y : y + tile_height, x : x + tile_width] = tile

    cv2.imwrite(str(output_path), canvas)
    return output_path


def _extract_single_frame(
    ffmpeg_bin: str, valid_url: str, sec: float, out_path: Path
) -> None:
    is_http = valid_url.startswith(("http://", "https://"))
    cmd = [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
    ]
    if is_http:
        cmd.extend(
            ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
        )
    cmd.extend(
        [
            "-ss",
            f"{sec:.3f}",
            "-i",
            valid_url,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(out_path),
        ]
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90 if is_http else 30)
    if proc.returncode != 0:
        err = (proc.stderr or "FFmpeg failed.").strip()
        if "403" in err:
            raise RuntimeError("Upstream returned 403 Forbidden (signed URL may be expired).")
        raise RuntimeError(f"FFmpeg error at {format_timestamp(sec)}: {err}")


def run_extraction_job(
    raw_url: str,
    jobs_root: Path,
    mode: str,
    fmt: str = "jpg",
    start_sec: float = 0.0,
    end_sec: float | None = None,
    interval_sec: float = 2.0,
    timestamps_sec: list[float] | None = None,
    columns: int = 4,
    max_frames: int = 36,
) -> dict[str, Any]:
    """Extract frames using FFmpeg HTTP Range seeking + OpenCV timestamping."""
    valid_url = validate_video_url(raw_url)
    ffmpeg_bin = find_binary("ffmpeg")

    ext = "png" if fmt.lower() == "png" else "jpg"
    job_id = uuid.uuid4().hex[:10]
    job_dir = jobs_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    target_times: list[float] = []
    if mode == "timestamps":
        if not timestamps_sec:
            raise ValueError("Provide at least one timestamp.")
        target_times = sorted(set(max(0.0, round(t, 3)) for t in timestamps_sec))[:max_frames]
    else:
        if interval_sec <= 0:
            raise ValueError("Interval must be greater than 0 seconds.")
        stop = end_sec if end_sec is not None else start_sec + (interval_sec * 11)
        if stop < start_sec:
            raise ValueError("End time must be greater than or equal to start time.")
        t = start_sec
        while t <= stop + 1e-6 and len(target_times) < max_frames:
            target_times.append(round(t, 3))
            t += interval_sec

    frames_meta: list[dict[str, Any]] = []
    frame_paths: list[Path] = []

    for idx, sec in enumerate(target_times, start=1):
        filename = f"frame_{idx:03d}_{sec:.2f}s.{ext}"
        out_path = job_dir / filename
        _extract_single_frame(ffmpeg_bin, valid_url, sec, out_path)
        if not out_path.is_file():
            continue
        ts_label = format_timestamp(sec)
        w, h = annotate_frame_opencv(out_path, ts_label)
        frame_paths.append(out_path)
        frames_meta.append(
            {
                "index": idx,
                "filename": filename,
                "seconds": sec,
                "timestamp": ts_label,
                "width": w,
                "height": h,
                "url": f"/api/jobs/{job_id}/files/{filename}",
            }
        )

    if not frame_paths:
        raise RuntimeError("No frames extracted at the requested timestamps.")

    sheet_name = f"contact_sheet.{ext}"
    build_contact_sheet_opencv(frame_paths, job_dir / sheet_name, columns=columns)

    metadata = {
        "jobId": job_id,
        "format": ext,
        "mode": mode,
        "frameCount": len(frames_meta),
        "contactSheet": sheet_name,
        "frames": frames_meta,
    }
    (job_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    return {
        **metadata,
        "contactSheetUrl": f"/api/jobs/{job_id}/files/{sheet_name}",
        "metadataUrl": f"/api/jobs/{job_id}/files/metadata.json",
    }


def build_chatgpt_export_zip(
    job_dir: Path,
    selected_filenames: list[str] | None = None,
    custom_prompt: str = "",
) -> Path:
    """Create a ChatGPT-ready ZIP with contact sheet, selected frames, metadata.json, and prompt."""
    meta_path = job_dir / "metadata.json"
    if not meta_path.is_file():
        raise FileNotFoundError("Job metadata not found.")

    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    all_frames = metadata.get("frames", [])
    selected_set = set(selected_filenames) if selected_filenames else None

    chosen_frames = [
        f for f in all_frames if selected_set is None or f["filename"] in selected_set
    ]
    if not chosen_frames:
        raise ValueError("No frames selected for export.")

    export_meta = {
        **metadata,
        "selectedFrameCount": len(chosen_frames),
        "frames": chosen_frames,
    }

    prompt_lines = [
        "Analyze the attached video frames and contact sheet.",
        "Note: If ChatGPT cannot directly watch the streaming URL, use these attached timestamped frames instead.",
        "",
        "Frame Timestamps:",
    ]
    for f in chosen_frames:
        prompt_lines.append(f"- {f['filename']}: {f['timestamp']} ({f['seconds']}s)")

    if custom_prompt.strip():
        prompt_lines.extend(["", "Analysis Instructions:", custom_prompt.strip()])

    zip_path = job_dir / "chatgpt_analysis_package.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        sheet_name = metadata.get("contactSheet")
        if sheet_name and (job_dir / sheet_name).is_file():
            zf.write(job_dir / sheet_name, sheet_name)
        for f in chosen_frames:
            fp = job_dir / f["filename"]
            if fp.is_file():
                zf.write(fp, f"frames/{f['filename']}")
        zf.writestr("metadata.json", json.dumps(export_meta, indent=2))
        zf.writestr("chatgpt_prompt.txt", "\n".join(prompt_lines))

    return zip_path
