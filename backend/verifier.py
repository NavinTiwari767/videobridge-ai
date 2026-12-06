"""Clip parser, clip-wise multi-frame extractor, and OpenAI Vision verification engine."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from backend.extractor import (
    annotate_frame_opencv,
    build_contact_sheet_opencv,
    find_binary,
    format_timestamp,
    parse_timestamp,
    _extract_single_frame,
)

VerificationLabel = Literal[
    "CORRECT",
    "PARTIALLY CORRECT",
    "INCORRECT",
    "NOT VISIBLE",
    "CANNOT DETERMINE",
]


class FieldVerification(BaseModel):
    status: VerificationLabel
    confidence: int = Field(ge=0, le=100)
    original: str = ""
    corrected: str = ""
    evidence_notes: str = ""


class ClipVerificationResult(BaseModel):
    clip_id: str
    start_ts: str
    end_ts: str
    left_hand: FieldVerification
    right_hand: FieldVerification
    camera_motion: FieldVerification
    scene: FieldVerification
    objects_verified: list[str] = Field(default_factory=list)
    overall_status: VerificationLabel
    overall_confidence: int = Field(ge=0, le=100)
    corrected_description: str = ""
    evidence_notes: str = ""


def parse_clips_input(raw_text: str) -> list[dict[str, Any]]:
    """Parse raw LABOUR-style clip descriptions or JSON into structured clip records."""
    trimmed = (raw_text or "").strip()
    if not trimmed:
        return []

    if trimmed.startswith("["):
        data = json.loads(trimmed)
        clips = []
        for idx, item in enumerate(data, start=1):
            start_str = str(item.get("start_ts") or item.get("start") or "00:00")
            end_str = str(item.get("end_ts") or item.get("end") or start_str)
            start_sec = parse_timestamp(start_str)
            end_sec = max(start_sec + 0.5, parse_timestamp(end_str))
            clips.append(
                {
                    "clip_id": str(item.get("clip_id") or item.get("clip") or idx),
                    "start_ts": start_str,
                    "end_ts": end_str,
                    "start_sec": start_sec,
                    "end_sec": end_sec,
                    "left_hand": str(item.get("left_hand") or ""),
                    "right_hand": str(item.get("right_hand") or ""),
                    "hand_selection": str(item.get("hand_selection") or ""),
                    "camera_motion": str(item.get("camera_motion") or ""),
                    "scene": str(item.get("scene") or ""),
                }
            )
        return clips

    pattern = re.compile(
        r"(?:C?lip)\s+(\d+)\s+(\d{1,2}:\d{2}(?::\d{2})?)\s*-\s*(\d{1,2}:\d{2}(?::\d{2})?)?",
        re.IGNORECASE,
    )
    matches = list(pattern.finditer(trimmed))
    clips = []
    seen: set[tuple[str, str]] = set()

    for idx, m in enumerate(matches):
        clip_id = m.group(1)
        start_ts = m.group(2)
        end_ts = m.group(3) or start_ts
        key = (clip_id, start_ts)
        if key in seen:
            continue
        seen.add(key)

        start_sec = parse_timestamp(start_ts)
        end_sec = parse_timestamp(end_ts)
        if end_sec <= start_sec:
            end_sec = start_sec + 1.0

        block_start = m.end()
        block_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(trimmed)
        block = trimmed[block_start:block_end]

        left_hand = ""
        right_hand = ""
        camera_motion = ""
        scene = ""

        left_m = re.search(r"Left\s+hand:\s*(.+?)(?=(?:Right\s+hand:|Camera\s+Motion|Scene:|$))", block, re.IGNORECASE | re.DOTALL)
        if left_m:
            left_hand = " ".join(left_m.group(1).split())

        right_m = re.search(r"Right\s+hand:\s*(.+?)(?=(?:Camera\s+Motion|Scene:|$))", block, re.IGNORECASE | re.DOTALL)
        if right_m:
            right_hand = " ".join(right_m.group(1).split())

        scene_m = re.search(r"Scene:\s*([^\n▼]+)", block, re.IGNORECASE)
        if scene_m:
            scene = " ".join(scene_m.group(1).split())

        hand_sel = "Both Hands" if (left_hand and right_hand) else ("Left Hand" if left_hand else ("Right Hand" if right_hand else ""))

        clips.append(
            {
                "clip_id": clip_id,
                "start_ts": start_ts,
                "end_ts": end_ts,
                "start_sec": start_sec,
                "end_sec": end_sec,
                "left_hand": left_hand,
                "right_hand": right_hand,
                "hand_selection": hand_sel,
                "camera_motion": camera_motion,
                "scene": scene,
            }
        )

    return clips


def extract_clip_frames(
    video_url: str,
    clip: dict[str, Any],
    clip_dir: Path,
    num_frames: int = 4,
    fmt: str = "jpg",
) -> dict[str, Any]:
    """Extract beginning, middle, and end frames for a clip and build its contact sheet."""
    ffmpeg_bin = find_binary("ffmpeg")
    clip_dir.mkdir(parents=True, exist_ok=True)
    ext = "png" if fmt.lower() == "png" else "jpg"

    start_sec = float(clip["start_sec"])
    end_sec = float(clip["end_sec"])
    duration = max(0.5, end_sec - start_sec)
    count = max(3, min(8, num_frames))

    sample_times = [
        round(start_sec + (duration * i) / (count - 1), 3) for i in range(count)
    ]

    frames_meta: list[dict[str, Any]] = []
    frame_paths: list[Path] = []
    clip_id = str(clip["clip_id"])

    for idx, sec in enumerate(sample_times, start=1):
        fname = f"clip_{clip_id}_frame_{idx:02d}_{sec:.2f}s.{ext}"
        out_path = clip_dir / fname
        _extract_single_frame(ffmpeg_bin, video_url, sec, out_path)
        if out_path.is_file():
            ts_label = format_timestamp(sec)
            w, h = annotate_frame_opencv(out_path, f"Clip {clip_id} | {ts_label}")
            frame_paths.append(out_path)
            frames_meta.append(
                {
                    "index": idx,
                    "filename": fname,
                    "seconds": sec,
                    "timestamp": ts_label,
                    "width": w,
                    "height": h,
                }
            )

    if not frame_paths:
        raise RuntimeError(f"Failed to extract frames for Clip {clip_id}.")

    sheet_name = f"clip_{clip_id}_sheet.{ext}"
    build_contact_sheet_opencv(frame_paths, clip_dir / sheet_name, columns=min(4, len(frame_paths)))

    return {
        "clip_id": clip_id,
        "frames": frames_meta,
        "contact_sheet": sheet_name,
    }


async def verify_clip_with_openai(
    api_key: str,
    clip: dict[str, Any],
    frame_paths: list[tuple[Path, str]],
    model: str = "gpt-4o-mini",
) -> ClipVerificationResult:
    """Send timestamped clip frames + original description to OpenAI Vision for independent verification."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise ValueError("OpenAI API key is required for AI verification.")
    if not frame_paths:
        raise ValueError("No extracted frames available for verification.")

    system_prompt = (
        "You are an expert Video Description Verification AI. "
        "Treat the attached video frames as the ONLY ground truth. "
        "Do NOT blindly trust the original description. "
        "Verify Left Hand, Right Hand, Camera Motion, and Scene independently. "
        "Each field status MUST be one of: CORRECT, PARTIALLY CORRECT, INCORRECT, NOT VISIBLE, CANNOT DETERMINE. "
        "Confidence must be an integer 0-100 reflecting visual evidence only. "
        "Do not invent actions or guess unclear product brands. "
        "Return ONLY valid JSON matching the requested schema."
    )

    user_context = {
        "clip_id": str(clip["clip_id"]),
        "start_ts": clip["start_ts"],
        "end_ts": clip["end_ts"],
        "original_description": {
            "left_hand": clip.get("left_hand", ""),
            "right_hand": clip.get("right_hand", ""),
            "hand_selection": clip.get("hand_selection", ""),
            "camera_motion": clip.get("camera_motion", ""),
            "scene": clip.get("scene", ""),
        },
        "required_json_keys": {
            "clip_id": "string",
            "start_ts": "string",
            "end_ts": "string",
            "left_hand": {"status": "label", "confidence": "0-100", "original": "str", "corrected": "str", "evidence_notes": "str"},
            "right_hand": {"status": "label", "confidence": "0-100", "original": "str", "corrected": "str", "evidence_notes": "str"},
            "camera_motion": {"status": "label", "confidence": "0-100", "original": "str", "corrected": "str", "evidence_notes": "str"},
            "scene": {"status": "label", "confidence": "0-100", "original": "str", "corrected": "str", "evidence_notes": "str"},
            "objects_verified": ["list of visible objects"],
            "overall_status": "label",
            "overall_confidence": "0-100",
            "corrected_description": "Chronological English description of active hands only",
            "evidence_notes": "Brief visual summary",
        },
    }

    content_parts: list[dict[str, Any]] = [
        {"type": "text", "text": json.dumps(user_context, indent=2)}
    ]
    for path, ts_label in frame_paths[:8]:
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        content_parts.append({"type": "text", "text": f"Frame timestamp: {ts_label}"})
        content_parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "high"},
            }
        )

    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
        res = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {clean_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": content_parts},
                ],
                "max_tokens": 1200,
            },
        )

    if res.status_code >= 400:
        raise RuntimeError(f"OpenAI API error ({res.status_code}): {res.text[:300]}")

    raw_json = res.json()["choices"][0]["message"]["content"]
    parsed = json.loads(raw_json)
    return ClipVerificationResult.model_validate(parsed)


async def verify_clip_with_gemini(
    api_key: str,
    clip: dict[str, Any],
    frame_paths: list[tuple[Path, str]],
    model: str = "gemini-3.5-flash-lite",
) -> ClipVerificationResult:
    """Send timestamped clip frames + original description to Gemini Vision API."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise ValueError("Gemini API key is required.")
    if not frame_paths:
        raise ValueError("No extracted frames available for verification.")

    prompt_payload = {
        "instruction": (
            "You are an expert Video Description Verification AI. "
            "Treat the attached video frames as the ONLY ground truth. "
            "Verify Left Hand, Right Hand, Camera Motion, and Scene independently. "
            "Each field status MUST be one of: CORRECT, PARTIALLY CORRECT, INCORRECT, NOT VISIBLE, CANNOT DETERMINE. "
            "Confidence must be an integer 0-100 reflecting visual evidence only. "
            "Return ONLY valid JSON matching required_json_keys."
        ),
        "clip_id": str(clip["clip_id"]),
        "start_ts": clip["start_ts"],
        "end_ts": clip["end_ts"],
        "original_description": {
            "left_hand": clip.get("left_hand", ""),
            "right_hand": clip.get("right_hand", ""),
            "hand_selection": clip.get("hand_selection", ""),
            "camera_motion": clip.get("camera_motion", ""),
            "scene": clip.get("scene", ""),
        },
        "required_json_keys": {
            "clip_id": "string",
            "start_ts": "string",
            "end_ts": "string",
            "left_hand": {"status": "label", "confidence": 90, "original": "str", "corrected": "str", "evidence_notes": "str"},
            "right_hand": {"status": "label", "confidence": 90, "original": "str", "corrected": "str", "evidence_notes": "str"},
            "camera_motion": {"status": "label", "confidence": 90, "original": "str", "corrected": "str", "evidence_notes": "str"},
            "scene": {"status": "label", "confidence": 90, "original": "str", "corrected": "str", "evidence_notes": "str"},
            "objects_verified": ["list of visible objects"],
            "overall_status": "label",
            "overall_confidence": 90,
            "corrected_description": "Chronological English description of active hands only",
            "evidence_notes": "Brief visual summary",
        },
    }

    parts: list[dict[str, Any]] = [{"text": json.dumps(prompt_payload, indent=2)}]
    for path, ts_label in frame_paths[:8]:
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        parts.append({"text": f"Frame timestamp: {ts_label}"})
        parts.append({"inlineData": {"mimeType": mime, "data": b64}})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={clean_key}"
    res = None
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
        for attempt in range(3):
            res = await client.post(
                url,
                headers={"Content-Type": "application/json"},
                json={
                    "contents": [{"parts": parts}],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
            )
            if res.status_code != 429:
                break
            await asyncio.sleep(5 * (attempt + 1))

    if res is None or res.status_code >= 400:
        code = res.status_code if res else 500
        body = res.text[:300] if res else "No response"
        raise RuntimeError(f"Gemini API error ({code}): {body}")

    raw_json = res.json()["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(raw_json)
    return ClipVerificationResult.model_validate(parsed)
