"""Single-command launcher for VideoBridge AI."""

from __future__ import annotations

import os
import threading
import webbrowser

import uvicorn


def main() -> None:
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    if os.environ.get("NO_BROWSER") != "1":
        threading.Timer(1.2, webbrowser.open, args=[f"http://{host}:{port}"]).start()
    uvicorn.run("backend.main:app", host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
