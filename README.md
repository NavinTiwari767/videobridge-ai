# VideoBridge AI — Video Streaming & Description Verification Platform

VideoBridge AI streams remote MP4/signed URLs (Alibaba Cloud OSS, AWS S3, HTTP/HTTPS) without downloading the full video to disk, generates secure session-based streaming URLs, extracts clip-wise timestamped frames via FFmpeg + OpenCV, and verifies AI-generated clip descriptions side-by-side.

## Windows Installation
1. Install Python 3.11+ and FFmpeg:
   ```powershell
   winget install --id Python.Python.3.13 -e
   winget install --id Gyan.FFmpeg -e
   ```
2. Install dependencies:
   ```powershell
   cd videobridge-ai
   pip install -r requirements.txt
   ```
3. Launch locally (single command):
   ```powershell
   python run.py
   ```
   Or double-click `start-windows.bat`. Opens `http://127.0.0.1:8000`.

## Production Deployment (Public HTTPS Domain)
Deploy via Docker, Render, Railway, or a VPS behind HTTPS:
```bash
docker build -t videobridge-ai .
docker run -p 8000:8000 -e PUBLIC_BASE_URL=https://your-domain.com videobridge-ai
```
Set `PUBLIC_BASE_URL=https://your-domain.com` so **Copy Streaming URL** and **COPY LINK FOR CHATGPT** generate public HTTPS session links (`/api/stream/session/{session_id}`) without ever exposing your original signed OSS/S3 URL.

## Running Tests
```powershell
pytest -v
```
