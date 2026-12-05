"""Optional OpenAI Vision API integration using a user-provided API key."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import httpx


async def analyze_frames_with_openai(
    api_key: str,
    frame_paths: list[tuple[Path, str]],
    prompt: str,
    model: str = "gpt-4o-mini",
) -> str:
    """Analyze selected video frames with OpenAI Vision API."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise ValueError("OpenAI API key is required.")
    if not frame_paths:
        raise ValueError("Select at least one frame to analyze.")

    content_parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"{prompt.strip()}\n\n"
                "Analyze these chronological video frames for objects/products, "
                "people/activities, scene descriptions, movement across frames, "
                "events/actions, important timestamps, and scene changes:"
            ),
        }
    ]

    for path, timestamp in frame_paths[:12]:
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        content_parts.append({"type": "text", "text": f"Frame timestamp: {timestamp}"})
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
                "messages": [{"role": "user", "content": content_parts}],
                "max_tokens": 1400,
            },
        )

    if res.status_code >= 400:
        raise RuntimeError(f"OpenAI API error ({res.status_code}): {res.text[:300]}")

    data = res.json()
    return data["choices"][0]["message"]["content"].strip()
