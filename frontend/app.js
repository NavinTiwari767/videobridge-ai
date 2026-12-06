"use strict";

const navDashboardBtn = document.getElementById("navDashboardBtn");
const navSettingsBtn = document.getElementById("navSettingsBtn");
const dashboardView = document.getElementById("dashboardView");
const settingsView = document.getElementById("settingsView");
const statusBanner = document.getElementById("statusBanner");

const publicBaseUrlInput = document.getElementById("publicBaseUrlInput");
const ttlMinutesInput = document.getElementById("ttlMinutesInput");
const openaiModelSelect = document.getElementById("openaiModelSelect");
const openaiKeyInput = document.getElementById("openaiKeyInput");
const framesPerClipInput = document.getElementById("framesPerClipInput");

const videoUrlInput = document.getElementById("videoUrlInput");
const loadVideoBtn = document.getElementById("loadVideoBtn");
const videoPlayer = document.getElementById("videoPlayer");
const prevFrameBtn = document.getElementById("prevFrameBtn");
const nextFrameBtn = document.getElementById("nextFrameBtn");
const speedSelect = document.getElementById("speedSelect");
const timeDisplay = document.getElementById("timeDisplay");
const copyStreamUrlBtn = document.getElementById("copyStreamUrlBtn");
const copyChatGptBtn = document.getElementById("copyChatGptBtn");
const revokeSessionBtn = document.getElementById("revokeSessionBtn");
const shareUrlBox = document.getElementById("shareUrlBox");
const shareUrlText = document.getElementById("shareUrlText");

const statConn = document.getElementById("statConn");
const statStream = document.getElementById("statStream");
const statHttp = document.getElementById("statHttp");
const statRange = document.getElementById("statRange");
const statExpiry = document.getElementById("statExpiry");

const clipsInput = document.getElementById("clipsInput");
const loadClipsBtn = document.getElementById("loadClipsBtn");
const verifyAllBtn = document.getElementById("verifyAllBtn");
const verifySelectedBtn = document.getElementById("verifySelectedBtn");
const pauseResumeBtn = document.getElementById("pauseResumeBtn");
const retryFailedBtn = document.getElementById("retryFailedBtn");
const batchProgressBar = document.getElementById("batchProgressBar");
const batchProgressText = document.getElementById("batchProgressText");
const batchStatusBadge = document.getElementById("batchStatusBadge");
const batchProgressFill = document.getElementById("batchProgressFill");
const exportBar = document.getElementById("exportBar");
const qaSummaryBox = document.getElementById("qaSummaryBox");
const qaAnswersTextarea = document.getElementById("qaAnswersTextarea");
const copyQaAnswersBtn = document.getElementById("copyQaAnswersBtn");
const copyCorrectionsOnlyBtn = document.getElementById("copyCorrectionsOnlyBtn");
const clipsContainer = document.getElementById("clipsContainer");

const exportCsvBtn = document.getElementById("exportCsvBtn");
const exportJsonBtn = document.getElementById("exportJsonBtn");
const exportXlsxBtn = document.getElementById("exportXlsxBtn");
const exportPdfBtn = document.getElementById("exportPdfBtn");
const exportChatGptPkgBtn = document.getElementById("exportChatGptPkgBtn");
const exportSheetsBtn = document.getElementById("exportSheetsBtn");

let activeSessionId = null;
let activeShareUrl = "";
let activeFps = 30.0;
let statusPoller = null;
let batchPoller = null;
let expandedClips = new Set();
let lastRenderedState = null;

function isUnusedHand(text) {
  const t = (text || "").trim().toLowerCase();
  return !t || ["none", "n/a", "na", "not used", "idle", "no action", "-"].includes(t);
}

function inferHandTag(leftText, rightText) {
  const hasL = !isUnusedHand(leftText);
  const hasR = !isUnusedHand(rightText);
  if (hasL && hasR) return "Both Hands";
  if (hasL) return "Left Hand";
  if (hasR) return "Right Hand";
  return "Return / Unclear";
}

function formatQaSummary(state, correctionsOnly = false) {
  if (!state || !state.order || !state.order.length) return "";
  const blocks = [];
  for (const cid of state.order) {
    const rec = state.clips[cid];
    if (!rec) continue;
    const clip = rec.clip || {};
    const ver = rec.verification;
    const header = `Clip ${cid} (${clip.start_ts || ""} - ${clip.end_ts || ""})`;

    if (!ver) {
      if (correctionsOnly) continue;
      if (rec.status === "failed") {
        blocks.push(`${header} — ⚠️ FAILED\nError: ${rec.error || "Unknown error"}`);
      } else {
        blocks.push(`${header} — ⏳ ${rec.status || "pending"}`);
      }
      continue;
    }

    const st = ver.overall_status;
    if (correctionsOnly && st === "CORRECT") continue;

    let tag = "✅ OK";
    if (st === "INCORRECT") tag = "❌ WRONG";
    else if (st === "PARTIALLY CORRECT") tag = "⚠️ PARTIAL";
    else if (st === "NOT VISIBLE" || st === "CANNOT DETERMINE") tag = "🔁 RETURN";

    const lh = (ver.left_hand?.corrected || ver.left_hand?.original || clip.left_hand || "").trim();
    const rh = (ver.right_hand?.corrected || ver.right_hand?.original || clip.right_hand || "").trim();
    const handSel = st === "NOT VISIBLE" || st === "CANNOT DETERMINE" ? "Return" : inferHandTag(lh, rh);

    const lines = [`${header} — ${tag} | Hand: ${handSel}`];
    if (st === "CORRECT") {
      if (lh && !isUnusedHand(lh)) lines.push(`Left hand: ${lh}`);
      if (rh && !isUnusedHand(rh)) lines.push(`Right hand: ${rh}`);
    } else {
      if (ver.corrected_description) {
        lines.push(ver.corrected_description.trim());
      } else {
        if (lh && !isUnusedHand(lh)) lines.push(`Left hand: ${lh}`);
        if (rh && !isUnusedHand(rh)) lines.push(`Right hand: ${rh}`);
      }
      if (ver.evidence_notes) {
        lines.push(`Note: ${ver.evidence_notes.trim()}`);
      }
    }
    blocks.push(lines.join("\n"));
  }
  return blocks.join("\n\n");
}

function setBanner(msg, type = "info") {
  statusBanner.textContent = msg;
  statusBanner.className = `banner ${type}`;
}

function formatTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "00:00:00.000";
  const msTotal = Math.round(sec * 1000);
  const h = Math.floor(msTotal / 3600000);
  const m = Math.floor((msTotal % 3600000) / 60000);
  const s = Math.floor((msTotal % 60000) / 1000);
  const ms = msTotal % 1000;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(ms).padStart(3, "0")}`;
}

function updateTimeDisplay() {
  timeDisplay.textContent = `${formatTime(videoPlayer.currentTime)} / ${formatTime(videoPlayer.duration || 0)}`;
}

function stepFrame(dir) {
  if (!activeSessionId) return;
  videoPlayer.pause();
  const step = 1 / (activeFps > 0 ? activeFps : 30);
  videoPlayer.currentTime = Math.max(0, Math.min(videoPlayer.duration || Infinity, videoPlayer.currentTime + dir * step));
  updateTimeDisplay();
}

navDashboardBtn.addEventListener("click", () => {
  navDashboardBtn.classList.add("active");
  navSettingsBtn.classList.remove("active");
  dashboardView.classList.remove("hidden");
  settingsView.classList.add("hidden");
});

navSettingsBtn.addEventListener("click", () => {
  navSettingsBtn.classList.add("active");
  navDashboardBtn.classList.remove("active");
  settingsView.classList.remove("hidden");
  dashboardView.classList.add("hidden");
});

async function refreshSessionStatus() {
  if (!activeSessionId) return;
  try {
    const res = await fetch(`/api/sessions/${activeSessionId}/status`);
    if (!res.ok) return;
    const data = await res.json();
    statHttp.textContent = data.lastHttpStatus ? `HTTP ${data.lastHttpStatus}` : "Ready";
    statRange.textContent = data.rangeSupported === true ? "206 Supported" : data.rangeSupported === false ? "Full Stream" : "Checking";
    const mins = Math.floor((data.remainingSeconds || 0) / 60);
    const secs = (data.remainingSeconds || 0) % 60;
    statExpiry.textContent = data.revoked ? "Revoked" : data.expired ? "Expired" : `${mins}m ${secs}s`;
  } catch {
    // Ignore transient poll errors
  }
}

async function loadVideo() {
  const url = videoUrlInput.value.trim();
  if (!url) {
    setBanner("Please paste a remote video URL.", "error");
    return;
  }

  loadVideoBtn.disabled = true;
  statConn.textContent = "Connecting...";
  setBanner("Creating secure video session and probing remote stream...", "info");

  try {
    const res = await fetch("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        ttlMinutes: Number(ttlMinutesInput.value) || 60,
        publicBaseUrl: publicBaseUrlInput.value.trim(),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Failed to load video.");

    activeSessionId = data.sessionId;
    activeShareUrl = data.shareUrl;
    activeFps = data.metadata?.fps || 30.0;

    videoPlayer.src = data.streamPath;
    videoPlayer.load();

    prevFrameBtn.disabled = false;
    nextFrameBtn.disabled = false;
    copyStreamUrlBtn.disabled = false;
    copyChatGptBtn.disabled = false;
    revokeSessionBtn.disabled = false;
    loadClipsBtn.disabled = false;

    shareUrlText.textContent = activeShareUrl;
    shareUrlBox.classList.remove("hidden");

    statConn.textContent = "Connected";
    statStream.textContent = "Streaming Proxy Active";
    refreshSessionStatus();

    if (statusPoller) clearInterval(statusPoller);
    statusPoller = setInterval(refreshSessionStatus, 5000);

    const httpsNote = data.isPublicHttps
      ? "Public HTTPS streaming URL is ready."
      : "Session active locally. Deploy to a public HTTPS domain (or set Public Base URL in Settings) for external ChatGPT access.";
    setBanner(`Video loaded (${data.metadata.width}x${data.metadata.height}, ${activeFps} fps). ${httpsNote}`, "success");
  } catch (err) {
    statConn.textContent = "Error";
    setBanner(err.message, "error");
  } finally {
    loadVideoBtn.disabled = false;
  }
}

async function copyUrl(isChatGpt) {
  if (!activeShareUrl) return;
  await navigator.clipboard.writeText(activeShareUrl);
  if (isChatGpt) {
    setBanner(
      "Public streaming link copied! You can paste it into ChatGPT (note: if ChatGPT cannot decode the stream directly, use Export for ChatGPT ZIP below).",
      "success"
    );
  } else {
    setBanner("Streaming URL copied to clipboard.", "success");
  }
}

async function revokeSession() {
  if (!activeSessionId) return;
  await fetch(`/api/sessions/${activeSessionId}/revoke`, { method: "POST" });
  videoPlayer.removeAttribute("src");
  videoPlayer.load();
  statStream.textContent = "Revoked";
  statExpiry.textContent = "Revoked";
  setBanner("Video session revoked. The shared URL is no longer accessible.", "info");
}

function renderVerificationState(state) {
  lastRenderedState = state;
  const total = state.total || 0;
  const done = (state.completed || 0) + (state.failed || 0);
  batchProgressBar.classList.toggle("hidden", total === 0);
  exportBar.classList.toggle("hidden", total === 0);
  qaSummaryBox.classList.toggle("hidden", total === 0);
  qaAnswersTextarea.value = formatQaSummary(state, false);

  batchProgressText.textContent = `${state.completed || 0} / ${total} completed (${state.failed || 0} failed)`;
  batchStatusBadge.textContent = state.batchStatus || "idle";
  batchProgressFill.style.width = total > 0 ? `${Math.round((done / total) * 100)}%` : "0%";

  pauseResumeBtn.textContent = state.batchStatus === "paused" ? "Resume" : "Pause";
  pauseResumeBtn.disabled = !["running", "paused"].includes(state.batchStatus);
  retryFailedBtn.disabled = (state.failed || 0) === 0;

  clipsContainer.innerHTML = "";
  for (const cid of state.order || []) {
    const rec = state.clips[cid];
    const clip = rec.clip;
    const ver = rec.verification;
    const isExpanded = expandedClips.has(cid);

    const card = document.createElement("div");
    card.className = "clip-card";

    const overallBadge = ver ? ver.overall_status : rec.status;
    const confText = ver ? `(${ver.overall_confidence}%)` : "";

    const header = document.createElement("div");
    header.className = "clip-header";
    header.innerHTML = `
      <div class="clip-title">
        <input type="checkbox" class="clip-cb" value="${cid}" checked />
        <span>Clip ${cid} (${clip.start_ts} - ${clip.end_ts})</span>
        <span class="badge ${overallBadge}">${overallBadge} ${confText}</span>
      </div>
      <div class="btn-group">
        <button class="btn btn-secondary btn-jump" type="button">Play</button>
        <button class="btn btn-primary btn-verify-one" type="button">Verify Clip</button>
        <button class="btn btn-secondary btn-toggle" type="button">${isExpanded ? "Hide Details" : "Inspect / Compare"}</button>
      </div>
    `;

    header.querySelector(".btn-jump").addEventListener("click", () => {
      videoPlayer.currentTime = clip.start_sec;
      videoPlayer.play();
    });

    header.querySelector(".btn-verify-one").addEventListener("click", async () => {
      setBanner(`Extracting frames & verifying Clip ${cid}...`, "info");
      await fetch(`/api/sessions/${activeSessionId}/verify/clip/${cid}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          apiKey: openaiKeyInput.value.trim(),
          model: openaiModelSelect.value,
          numFrames: Number(framesPerClipInput.value) || 4,
        }),
      });
      await pollBatchOnce();
    });

    header.querySelector(".btn-toggle").addEventListener("click", () => {
      if (expandedClips.has(cid)) expandedClips.delete(cid);
      else expandedClips.add(cid);
      renderVerificationState(state);
    });

    card.appendChild(header);

    if (rec.error) {
      const errP = document.createElement("p");
      errP.className = "muted";
      errP.style.color = "#fca5a5";
      errP.textContent = `Error: ${rec.error}`;
      card.appendChild(errP);
    }

    if (isExpanded) {
      const details = document.createElement("div");
      details.className = "clip-details";

      const origDesc = [
        clip.left_hand ? `Left hand: ${clip.left_hand}` : "",
        clip.right_hand ? `Right hand: ${clip.right_hand}` : "",
        clip.scene ? `Scene: ${clip.scene}` : "",
      ].filter(Boolean).join("\n") || "No original description";

      const corrDesc = ver?.corrected_description || "Run OpenAI verification (with API key in Settings) or export frames for ChatGPT.";

      details.innerHTML = `
        <div class="compare-grid">
          <div class="compare-box">
            <h4>Original AI Description</h4>
            <pre style="white-space: pre-wrap; margin: 0;">${origDesc}</pre>
          </div>
          <div class="compare-box">
            <h4>Verified / Corrected Description</h4>
            <pre style="white-space: pre-wrap; margin: 0;">${corrDesc}</pre>
          </div>
        </div>
      `;

      if (ver) {
        const rows = [
          ["Left Hand", clip.left_hand, ver.left_hand],
          ["Right Hand", clip.right_hand, ver.right_hand],
          ["Camera Motion", clip.camera_motion, ver.camera_motion],
          ["Scene", clip.scene, ver.scene],
        ];
        const table = document.createElement("table");
        table.className = "verify-table";
        table.innerHTML = `
          <thead><tr><th>Field</th><th>Original</th><th>Verification</th><th>Corrected</th></tr></thead>
          <tbody>
            ${rows.map(([label, orig, f]) => `
              <tr>
                <td><strong>${label}</strong></td>
                <td>${orig || "-"}</td>
                <td><span class="badge ${f.status}">${f.status}</span> (${f.confidence}%)<br/><span class="muted">${f.evidence_notes || ""}</span></td>
                <td>${f.corrected || "-"}</td>
              </tr>
            `).join("")}
          </tbody>
        `;
        details.appendChild(table);
      }

      if (rec.frames && rec.frames.length) {
        const framesDiv = document.createElement("div");
        framesDiv.className = "clip-frames";
        for (const f of rec.frames) {
          const img = document.createElement("img");
          img.src = f.url;
          img.alt = f.timestamp;
          framesDiv.appendChild(img);
        }
        details.appendChild(framesDiv);
      }

      card.appendChild(details);
    }

    clipsContainer.appendChild(card);
  }
}

async function pollBatchOnce() {
  if (!activeSessionId) return null;
  const res = await fetch(`/api/sessions/${activeSessionId}/verification`);
  const state = await res.json();
  renderVerificationState(state);
  if (state.batchStatus !== "running" && batchPoller) {
    clearInterval(batchPoller);
    batchPoller = null;
    setBanner(`Batch ${state.batchStatus}: ${state.completed}/${state.total} clips completed.`, "success");
  }
  return state;
}

async function loadClips() {
  if (!activeSessionId) return;
  const rawText = clipsInput.value.trim();
  if (!rawText) {
    setBanner("Paste clip descriptions first.", "error");
    return;
  }
  const res = await fetch(`/api/sessions/${activeSessionId}/clips`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rawText }),
  });
  const data = await res.json();
  if (!res.ok) {
    setBanner(data.detail || "Could not parse clips.", "error");
    return;
  }
  verifyAllBtn.disabled = false;
  verifySelectedBtn.disabled = false;
  renderVerificationState(data);
  setBanner(`Loaded ${data.total} clips. Click VERIFY ALL CLIPS to extract frames & verify.`, "success");
}

async function startBatch(clipIds = []) {
  if (!activeSessionId) return;
  const res = await fetch(`/api/sessions/${activeSessionId}/verify/batch`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      clipIds,
      apiKey: openaiKeyInput.value.trim(),
      model: openaiModelSelect.value,
      batchSize: 1,
      numFrames: Number(framesPerClipInput.value) || 4,
    }),
  });
  const data = await res.json();
  if (!res.ok) {
    setBanner(data.detail || "Failed to start batch.", "error");
    return;
  }
  setBanner(`Batch started for ${data.started} clips...`, "info");
  if (batchPoller) clearInterval(batchPoller);
  batchPoller = setInterval(pollBatchOnce, 2000);
}

loadVideoBtn.addEventListener("click", loadVideo);
videoPlayer.addEventListener("timeupdate", updateTimeDisplay);
videoPlayer.addEventListener("loadedmetadata", updateTimeDisplay);
speedSelect.addEventListener("change", () => { videoPlayer.playbackRate = Number(speedSelect.value); });
prevFrameBtn.addEventListener("click", () => stepFrame(-1));
nextFrameBtn.addEventListener("click", () => stepFrame(1));
copyStreamUrlBtn.addEventListener("click", () => copyUrl(false));
copyChatGptBtn.addEventListener("click", () => copyUrl(true));
revokeSessionBtn.addEventListener("click", revokeSession);
loadClipsBtn.addEventListener("click", loadClips);

verifyAllBtn.addEventListener("click", () => startBatch([]));
verifySelectedBtn.addEventListener("click", () => {
  const selected = Array.from(clipsContainer.querySelectorAll(".clip-cb:checked")).map((cb) => cb.value);
  if (!selected.length) {
    setBanner("Select at least one clip.", "error");
    return;
  }
  startBatch(selected);
});

pauseResumeBtn.addEventListener("click", async () => {
  if (!activeSessionId) return;
  if (pauseResumeBtn.textContent === "Pause") {
    await fetch(`/api/sessions/${activeSessionId}/verify/pause`, { method: "POST" });
    await pollBatchOnce();
  } else {
    startBatch([]);
  }
});

retryFailedBtn.addEventListener("click", async () => {
  if (!activeSessionId) return;
  await fetch(`/api/sessions/${activeSessionId}/verify/retry-failed`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      apiKey: openaiKeyInput.value.trim(),
      model: openaiModelSelect.value,
      batchSize: 1,
      numFrames: Number(framesPerClipInput.value) || 4,
    }),
  });
  if (batchPoller) clearInterval(batchPoller);
  batchPoller = setInterval(pollBatchOnce, 2000);
});

exportCsvBtn.addEventListener("click", () => { window.location.href = `/api/sessions/${activeSessionId}/export/csv`; });
exportJsonBtn.addEventListener("click", () => { window.location.href = `/api/sessions/${activeSessionId}/export/json`; });
exportXlsxBtn.addEventListener("click", () => { window.location.href = `/api/sessions/${activeSessionId}/export/xlsx`; });
exportPdfBtn.addEventListener("click", () => { window.location.href = `/api/sessions/${activeSessionId}/export/pdf`; });

copyQaAnswersBtn.addEventListener("click", async () => {
  const text = formatQaSummary(lastRenderedState, false);
  if (!text) return;
  await navigator.clipboard.writeText(text);
  const orig = copyQaAnswersBtn.textContent;
  copyQaAnswersBtn.textContent = "Copied!";
  setTimeout(() => { copyQaAnswersBtn.textContent = orig; }, 1600);
});

copyCorrectionsOnlyBtn.addEventListener("click", async () => {
  const text = formatQaSummary(lastRenderedState, true);
  if (!text) {
    setBanner("No corrections/returns found yet.", "info");
    return;
  }
  await navigator.clipboard.writeText(text);
  const orig = copyCorrectionsOnlyBtn.textContent;
  copyCorrectionsOnlyBtn.textContent = "Copied!";
  setTimeout(() => { copyCorrectionsOnlyBtn.textContent = orig; }, 1600);
});

exportChatGptPkgBtn.addEventListener("click", async () => {
  if (!activeSessionId) return;
  const selected = Array.from(clipsContainer.querySelectorAll(".clip-cb:checked")).map((cb) => cb.value);
  const res = await fetch(`/api/sessions/${activeSessionId}/export-chatgpt`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ clipIds: selected }),
  });
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `videobridge_chatgpt_${activeSessionId.slice(0, 8)}.zip`;
  a.click();
  URL.revokeObjectURL(url);
});

exportSheetsBtn.addEventListener("click", async () => {
  if (!activeSessionId) return;
  const selected = Array.from(clipsContainer.querySelectorAll(".clip-cb:checked")).map((cb) => cb.value);
  const res = await fetch(`/api/sessions/${activeSessionId}/export-sheets`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ clipIds: selected }),
  });
  if (!res.ok) {
    const err = await res.json();
    setBanner(err.detail || "Run VERIFY ALL CLIPS first to generate frames.", "error");
    return;
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `qa_sheets_${activeSessionId.slice(0, 8)}.zip`;
  a.click();
  URL.revokeObjectURL(url);
  setBanner("Downloaded combined QA sheets + prompt ZIP! Upload sheets to Gemini or ChatGPT.", "success");
});
