"""Export verification results to CSV, JSON, Excel (.xlsx), PDF, and ChatGPT ZIP."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _flatten_rows(state: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for cid in state.get("order", []):
        rec = state["clips"].get(cid, {})
        clip = rec.get("clip", {})
        ver = rec.get("verification") or {}

        def _f(name: str) -> dict[str, Any]:
            return ver.get(name) or {}

        rows.append(
            {
                "clip_id": cid,
                "start_ts": clip.get("start_ts", ""),
                "end_ts": clip.get("end_ts", ""),
                "processing_status": rec.get("status", ""),
                "overall_status": ver.get("overall_status", "UNVERIFIED"),
                "overall_confidence": ver.get("overall_confidence", ""),
                "orig_left_hand": clip.get("left_hand", ""),
                "left_hand_status": _f("left_hand").get("status", ""),
                "left_hand_conf": _f("left_hand").get("confidence", ""),
                "corr_left_hand": _f("left_hand").get("corrected", ""),
                "orig_right_hand": clip.get("right_hand", ""),
                "right_hand_status": _f("right_hand").get("status", ""),
                "right_hand_conf": _f("right_hand").get("confidence", ""),
                "corr_right_hand": _f("right_hand").get("corrected", ""),
                "orig_camera_motion": clip.get("camera_motion", ""),
                "camera_status": _f("camera_motion").get("status", ""),
                "corr_camera_motion": _f("camera_motion").get("corrected", ""),
                "orig_scene": clip.get("scene", ""),
                "scene_status": _f("scene").get("status", ""),
                "corr_scene": _f("scene").get("corrected", ""),
                "corrected_description": ver.get("corrected_description", ""),
                "evidence_notes": ver.get("evidence_notes", ""),
            }
        )
    return rows


def export_csv_bytes(state: dict[str, Any]) -> bytes:
    rows = _flatten_rows(state)
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def export_json_bytes(state: dict[str, Any]) -> bytes:
    payload = {
        "sessionId": state.get("sessionId"),
        "total": state.get("total"),
        "completed": state.get("completed"),
        "failed": state.get("failed"),
        "results": _flatten_rows(state),
    }
    return json.dumps(payload, indent=2).encode("utf-8")


def export_excel_bytes(state: dict[str, Any]) -> bytes:
    rows = _flatten_rows(state)
    wb = Workbook()
    ws = wb.active
    ws.title = "Verification Results"

    if rows:
        headers = list(rows[0].keys())
        ws.append(headers)
        header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
        for row in rows:
            ws.append([row[h] for h in headers])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_pdf_bytes(state: dict[str, Any]) -> bytes:
    rows = _flatten_rows(state)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28)
    styles = getSampleStyleSheet()
    elements = [
        Paragraph("VideoBridge AI — Verification Report", styles["Title"]),
        Spacer(1, 8),
        Paragraph(
            f"Session: {state.get('sessionId', '')} | Total Clips: {state.get('total', 0)} | Completed: {state.get('completed', 0)}",
            styles["Normal"],
        ),
        Spacer(1, 14),
    ]

    table_data = [["Clip", "Time", "Overall", "Conf", "Corrected Description"]]
    for r in rows:
        desc = r["corrected_description"] or r["orig_left_hand"] or r["orig_right_hand"] or "-"
        table_data.append(
            [
                f"Clip {r['clip_id']}",
                f"{r['start_ts']} - {r['end_ts']}",
                r["overall_status"],
                str(r["overall_confidence"] or "-"),
                Paragraph(desc[:260], styles["BodyText"]),
            ]
        )

    tbl = Table(table_data, colWidths=[52, 75, 95, 38, 290], repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    elements.append(tbl)
    doc.build(elements)
    return buf.getvalue()


def export_chatgpt_package_zip(
    state: dict[str, Any],
    jobs_root: Path,
    selected_clip_ids: list[str] | None = None,
) -> bytes:
    session_id = state["sessionId"]
    session_dir = jobs_root / session_id
    selected_set = set(selected_clip_ids) if selected_clip_ids else None

    prompt_lines = [
        "Verify each clip below against its attached timestamped contact sheet and frames.",
        "Treat the visual frames as ground truth. Classify Left Hand, Right Hand, Camera Motion, and Scene as:",
        "CORRECT | PARTIALLY CORRECT | INCORRECT | NOT VISIBLE | CANNOT DETERMINE (with 0-100 confidence).",
        "",
    ]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for cid in state.get("order", []):
            if selected_set is not None and cid not in selected_set:
                continue
            rec = state["clips"].get(cid, {})
            clip = rec.get("clip", {})
            clip_dir = session_dir / "clips" / f"clip_{cid}"

            prompt_lines.append(
                f"Clip {cid} ({clip.get('start_ts')} - {clip.get('end_ts')}): "
                f"Left='{clip.get('left_hand', '')}' | Right='{clip.get('right_hand', '')}' | "
                f"Camera='{clip.get('camera_motion', '')}' | Scene='{clip.get('scene', '')}'"
            )

            sheet_name = rec.get("contact_sheet_filename")
            if sheet_name and (clip_dir / sheet_name).is_file():
                zf.write(clip_dir / sheet_name, f"clips/clip_{cid}/{sheet_name}")

            for f in rec.get("frames", []):
                fp = clip_dir / f["filename"]
                if fp.is_file():
                    zf.write(fp, f"clips/clip_{cid}/frames/{f['filename']}")

        zf.writestr("verification_results.json", export_json_bytes(state))
        zf.writestr("chatgpt_verification_prompt.txt", "\n".join(prompt_lines))

    return buf.getvalue()
