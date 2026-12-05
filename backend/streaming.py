"""Async HTTP Range streaming proxy for VideoBridge AI sessions."""

from __future__ import annotations

import logging
from typing import AsyncIterator

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from backend.security import safe_url_label
from backend.sessions import VideoSession

logger = logging.getLogger("videobridge.streaming")

FORWARDED_REQUEST_HEADERS = (
    "range",
    "if-range",
    "if-modified-since",
    "if-none-match",
)

PRESERVED_RESPONSE_HEADERS = (
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "etag",
    "last-modified",
    "cache-control",
)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _upstream_error_message(status_code: int) -> str:
    if status_code == 403:
        return (
            "Upstream storage returned 403 Forbidden. "
            "The signed URL may be expired or have an invalid signature."
        )
    if status_code == 404:
        return "Upstream video object not found (404)."
    if status_code == 416:
        return "Requested byte range is not satisfiable (416)."
    return f"Upstream video host returned HTTP {status_code}."


def _build_response_headers(upstream_headers: httpx.Headers) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name in PRESERVED_RESPONSE_HEADERS:
        if name in upstream_headers:
            headers[name] = upstream_headers[name]
    if "accept-ranges" not in headers:
        headers["accept-ranges"] = "bytes"
    return headers


async def _handle_head(
    client: httpx.AsyncClient,
    session: VideoSession,
    forward_headers: dict[str, str],
) -> Response:
    url = session.target_url
    head_res = await client.head(url, headers=forward_headers)
    if head_res.status_code < 400:
        headers = _build_response_headers(head_res.headers)
        session.last_http_status = head_res.status_code
        session.range_supported = headers.get("accept-ranges", "").lower() == "bytes"
        logger.info("HEAD %s -> %s", safe_url_label(url), head_res.status_code)
        return Response(status_code=head_res.status_code, headers=headers)

    if head_res.status_code == 403:
        probe_headers = {**forward_headers, "range": "bytes=0-0"}
        async with client.stream("GET", url, headers=probe_headers) as probe_res:
            if probe_res.status_code < 400:
                headers = _build_response_headers(probe_res.headers)
                content_range = probe_res.headers.get("content-range", "")
                if "/" in content_range:
                    total_size = content_range.rsplit("/", 1)[-1]
                    if total_size.isdigit():
                        headers["content-length"] = total_size
                headers.pop("content-range", None)
                session.last_http_status = 200
                session.range_supported = probe_res.status_code == 206
                logger.info("HEAD(fallback) %s -> 200", safe_url_label(url))
                return Response(status_code=200, headers=headers)

            session.last_http_status = probe_res.status_code
            return Response(status_code=probe_res.status_code)

    session.last_http_status = head_res.status_code
    return Response(status_code=head_res.status_code)


async def stream_session_video(request: Request, session: VideoSession) -> Response:
    """Stream video chunks for an active VideoSession with HTTP Range / 206 support."""
    target_url = session.target_url
    forward_headers: dict[str, str] = {"user-agent": DEFAULT_USER_AGENT}
    for h in FORWARDED_REQUEST_HEADERS:
        val = request.headers.get(h)
        if val:
            forward_headers[h] = val

    timeout = httpx.Timeout(connect=15.0, read=60.0, write=15.0, pool=15.0)
    client = httpx.AsyncClient(follow_redirects=False, timeout=timeout)

    try:
        if request.method == "HEAD":
            try:
                return await _handle_head(client, session, forward_headers)
            finally:
                await client.aclose()

        req = client.build_request("GET", target_url, headers=forward_headers)
        upstream_res = await client.send(req, stream=True)

        if 300 <= upstream_res.status_code < 400 and upstream_res.status_code != 304:
            await upstream_res.aclose()
            await client.aclose()
            session.last_http_status = 502
            return JSONResponse(
                status_code=502,
                content={"error": "Unexpected redirect from upstream video host."},
            )

        if upstream_res.status_code == 416:
            headers = _build_response_headers(upstream_res.headers)
            await upstream_res.aclose()
            await client.aclose()
            session.last_http_status = 416
            return Response(status_code=416, headers=headers)

        if upstream_res.status_code >= 400:
            status = upstream_res.status_code
            await upstream_res.aclose()
            await client.aclose()
            session.last_http_status = status
            logger.warning("GET %s -> %s", safe_url_label(target_url), status)
            return JSONResponse(
                status_code=status,
                content={"error": _upstream_error_message(status), "upstreamStatus": status},
            )

        headers = _build_response_headers(upstream_res.headers)
        status_code = upstream_res.status_code
        session.last_http_status = status_code
        session.range_supported = (
            status_code == 206
            or headers.get("accept-ranges", "").lower() == "bytes"
        )
        logger.info(
            "GET %s -> %s (range=%s)",
            safe_url_label(target_url),
            status_code,
            forward_headers.get("range", "full"),
        )

        async def chunk_generator() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream_res.aiter_bytes(chunk_size=65536):
                    yield chunk
            finally:
                await upstream_res.aclose()
                await client.aclose()

        return StreamingResponse(
            chunk_generator(),
            status_code=status_code,
            headers=headers,
            media_type=headers.get("content-type", "video/mp4"),
        )

    except httpx.TimeoutException:
        await client.aclose()
        session.last_http_status = 504
        return JSONResponse(
            status_code=504,
            content={"error": "Timed out connecting to remote video server."},
        )
    except httpx.HTTPError as exc:
        await client.aclose()
        session.last_http_status = 502
        logger.warning("Upstream error for %s: %s", safe_url_label(target_url), type(exc).__name__)
        return JSONResponse(
            status_code=502,
            content={"error": "Failed to fetch stream from remote video server."},
        )
