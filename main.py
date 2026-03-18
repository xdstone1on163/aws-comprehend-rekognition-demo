"""Entry point: load test data, run AWS content moderation, output results."""

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from aws_moderators import (
    moderate_image,
    moderate_text,
    moderate_video,
)
from config import (
    CONCURRENCY_IMAGE,
    CONCURRENCY_TEXT,
    CONCURRENCY_VIDEO,
    RUN_CATEGORIES,
    create_aws_clients,
)

EXCEL_PATH = Path(__file__).parent / "test-sets.xlsx"
OUTPUT_PATH = Path(__file__).parent / "results.json"
SUMMARY_PATH = Path(__file__).parent / "summary.txt"
SUMMARY_XLSX_PATH = Path(__file__).parent / "summary.xlsx"


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def load_test_data(path: Path) -> pd.DataFrame:
    """Read test-sets.xlsx and validate expected columns."""
    df = pd.read_excel(path, engine="openpyxl")
    expected = {"文本", "图片", "视频"}
    missing = expected - set(df.columns)
    if missing:
        raise ValueError(f"Missing columns in Excel: {missing}")
    print(f"Loaded {len(df)} rows from {path.name}")
    return df


# ---------------------------------------------------------------------------
# Moderation runners (concurrent within each type, sequential across types)
# ---------------------------------------------------------------------------

_print_lock = threading.Lock()
_thread_local = threading.local()


def _thread_safe_print(msg: str):
    with _print_lock:
        print(msg, flush=True)


def _get_thread_clients() -> dict:
    """Return per-thread boto3 clients (avoids SSL segfault from sharing across threads)."""
    if not hasattr(_thread_local, "clients"):
        _thread_local.clients = create_aws_clients()
    return _thread_local.clients


def _run_concurrent(work_items: list, process_fn, max_workers: int) -> tuple[list, float]:
    """Run process_fn over work_items with concurrency. Returns (results, wall_clock_sec)."""
    if not work_items:
        return [], 0.0

    if max_workers <= 1:
        start = time.perf_counter()
        results = [process_fn(item) for item in work_items]
        wall = time.perf_counter() - start
        return results, round(wall, 4)

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = list(executor.map(process_fn, work_items))
    wall = time.perf_counter() - start
    return results, round(wall, 4)


def run_text_moderation(clients: dict, df: pd.DataFrame) -> tuple[list, float]:
    texts = df["文本"]
    total = len(texts)
    work_items = [
        (i, str(text))
        for i, text in enumerate(texts)
        if not pd.isna(text) and str(text).strip()
    ]

    def _process(item):
        idx, text = item
        try:
            c = clients if CONCURRENCY_TEXT <= 1 else _get_thread_clients()
            r = moderate_text(c, idx, text)
        except Exception as e:
            _thread_safe_print(f"  Text [{idx+1}/{total}] ERROR: {e}")
            return None
        status = f"toxicity={r.toxicity_score:.2f}" if not r.error else f"ERROR: {r.error}"
        _thread_safe_print(f"  Text [{idx+1}/{total}] {status}")
        return r

    raw_results, wall_sec = _run_concurrent(work_items, _process, CONCURRENCY_TEXT)
    results = sorted([r for r in raw_results if r is not None], key=lambda r: r.row_index)
    return results, wall_sec


def run_image_moderation(clients: dict, df: pd.DataFrame) -> tuple[list, float]:
    images = df["图片"]
    work_items = [
        (i, str(url))
        for i, url in enumerate(images)
        if not pd.isna(url) and str(url).strip()
    ]

    def _process(item):
        idx, url = item
        try:
            c = clients if CONCURRENCY_IMAGE <= 1 else _get_thread_clients()
            r = moderate_image(c, idx, url)
        except Exception as e:
            _thread_safe_print(f"  Image [{idx+1}] ERROR: {e}")
            return None
        cel_str = f", {len(r.celebrities)} celebs" if r.celebrities else ""
        status = f"{len(r.labels)} labels{cel_str}" if not r.error else f"ERROR: {r.error}"
        _thread_safe_print(f"  Image [{idx+1}] {status}")
        return r

    raw_results, wall_sec = _run_concurrent(work_items, _process, CONCURRENCY_IMAGE)
    results = sorted([r for r in raw_results if r is not None], key=lambda r: r.row_index)
    return results, wall_sec


def run_video_moderation(clients: dict, df: pd.DataFrame) -> tuple[list, float]:
    videos = df["视频"]
    work_items = [
        (i, str(url))
        for i, url in enumerate(videos)
        if not pd.isna(url) and str(url).strip()
    ]

    def _process(item):
        idx, url = item
        try:
            c = clients if CONCURRENCY_VIDEO <= 1 else _get_thread_clients()
            r = moderate_video(c, idx, url)
        except Exception as e:
            _thread_safe_print(f"  Video [{idx+1}] ERROR: {e}")
            return None
        cel_str = f", {len(r.celebrities)} celebs" if r.celebrities else ""
        status = f"{len(r.labels)} labels{cel_str}" if not r.error else f"ERROR: {r.error}"
        _thread_safe_print(f"  Video [{idx+1}] {status}")
        return r

    raw_results, wall_sec = _run_concurrent(work_items, _process, CONCURRENCY_VIDEO)
    results = sorted([r for r in raw_results if r is not None], key=lambda r: r.row_index)
    return results, wall_sec


# ---------------------------------------------------------------------------
# Timing summary
# ---------------------------------------------------------------------------

def _avg(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def compute_timing_summary(
    text_results: list, image_results: list, video_results: list,
    text_wall_sec: float = 0.0, image_wall_sec: float = 0.0, video_wall_sec: float = 0.0,
) -> dict:
    text_api = [r.moderation_time_sec for r in text_results if not r.error]
    text_total = [
        r.translate_time_sec + r.moderation_time_sec
        for r in text_results if not r.error
    ]

    image_api = [r.moderation_time_sec for r in image_results if not r.error]
    image_total = [
        r.download_time_sec + r.moderation_time_sec
        for r in image_results if not r.error
    ]

    video_api = [r.moderation_time_sec for r in video_results if not r.error]
    video_total = [
        r.download_time_sec + r.transcode_time_sec + r.upload_time_sec + r.moderation_time_sec
        for r in video_results if not r.error
    ]

    def _build_category(all_results, api_times, total_times, wall_sec):
        sum_total = round(sum(total_times), 4) if total_times else 0.0
        speedup = round(sum_total / wall_sec, 2) if wall_sec > 0 else "-"
        return {
            "count": len(all_results),
            "success": len(api_times),
            "avg_api_sec": _avg(api_times),
            "avg_total_sec": _avg(total_times),
            "wall_clock_sec": round(wall_sec, 4),
            "sum_total_sec": sum_total,
            "speedup": speedup,
        }

    return {
        "text": _build_category(text_results, text_api, text_total, text_wall_sec),
        "image": _build_category(image_results, image_api, image_total, image_wall_sec),
        "video": _build_category(video_results, video_api, video_total, video_wall_sec),
    }


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def print_summary(
    text_results: list, image_results: list, video_results: list, timing: dict
):
    # --- Text ---
    print(f"\n{'='*60}")
    print(f"  TEXT MODERATION ({len(text_results)} rows)")
    print(f"{'='*60}")
    print(f"{'Row':>4} | {'Lang':^4} | {'Chunks':^6} | {'Translate(s)':^12} | "
          f"{'Moderate(s)':^11} | {'Toxicity':^8} | Top Label")
    print("-" * 90)
    for r in text_results:
        if r.error:
            print(f"{r.row_index:>4} | {'ERR':^4} | {'-':^6} | {'-':^12} | "
                  f"{'-':^11} | {'-':^8} | {r.error[:40]}")
            continue
        top = max(r.labels, key=r.labels.get) if r.labels else "-"
        print(f"{r.row_index:>4} | {r.source_language:^4} | {r.chunks_used:^6} | "
              f"{r.translate_time_sec:^12.3f} | {r.moderation_time_sec:^11.3f} | "
              f"{r.toxicity_score:^8.2f} | {top}")

    # --- Image ---
    print(f"\n{'='*60}")
    print(f"  IMAGE MODERATION ({len(image_results)} rows)")
    print(f"{'='*60}")
    print(f"{'Row':>4} | {'Download(s)':^11} | {'Moderate(s)':^11} | {'Celeb(s)':^9} | "
          f"{'Size(KB)':^8} | Labels | Celebrities")
    print("-" * 105)
    for r in image_results:
        if r.error:
            print(f"{r.row_index:>4} | {'-':^11} | {'-':^11} | {'-':^9} | "
                  f"{'-':^8} | {r.error[:40]}")
            continue
        lbl_str = ", ".join(
            f"{l['Name']} ({l['Confidence']}%)" for l in r.labels[:3]
        ) or "None"
        cel_str = ", ".join(
            f"{c['Name']} ({c['Confidence']}%)" for c in r.celebrities
        ) or "None"
        size_kb = r.image_size_bytes // 1024
        print(f"{r.row_index:>4} | {r.download_time_sec:^11.3f} | "
              f"{r.moderation_time_sec:^11.3f} | {r.celebrity_time_sec:^9.3f} | "
              f"{size_kb:^8} | {lbl_str} | {cel_str}")

    # --- Video ---
    print(f"\n{'='*60}")
    print(f"  VIDEO MODERATION ({len(video_results)} rows)")
    print(f"{'='*60}")
    print(f"{'Row':>4} | {'Duration':^8} | {'Download(s)':^11} | {'Transcode(s)':^12} | "
          f"{'Upload(s)':^9} | {'Moderate(s)':^11} | {'Celeb(s)':^9} | "
          f"{'Size(MB)':^8} | Labels | Celebrities")
    print("-" * 132)
    for r in video_results:
        if r.error:
            print(f"{r.row_index:>4} | {'-':^8} | {'-':^11} | {'-':^12} | {'-':^9} | "
                  f"{'-':^11} | {'-':^9} | {'-':^8} | {r.error[:40]}")
            continue
        size_mb = r.video_size_bytes / (1024 * 1024)
        # Deduplicate celebrity names for summary
        celeb_names = sorted(set(c["Name"] for c in r.celebrities))
        cel_str = ", ".join(celeb_names) or "None"
        print(f"{r.row_index:>4} | {r.video_duration_sec:^8.1f} | {r.download_time_sec:^11.3f} | "
              f"{r.transcode_time_sec:^12.3f} | {r.upload_time_sec:^9.3f} | "
              f"{r.moderation_time_sec:^11.3f} | {r.celebrity_time_sec:^9.3f} | "
              f"{size_mb:^8.1f} | {len(r.labels)} labels | {cel_str}")

    # --- Timing ---
    print(f"\n{'='*60}")
    print(f"  TIMING SUMMARY")
    print(f"{'='*60}")
    print(f"{'Category':^10} | {'Count':^5} | {'Success':^7} | "
          f"{'Avg API(s)':^10} | {'Avg Total(s)':^12} | "
          f"{'Wall Clock(s)':^13} | {'Speedup':^8}")
    print("-" * 80)
    for cat in ("text", "image", "video"):
        t = timing[cat]
        speedup_str = f"{t['speedup']}x" if isinstance(t["speedup"], (int, float)) else t["speedup"]
        print(f"{cat.title():^10} | {t['count']:^5} | {t['success']:^7} | "
              f"{t['avg_api_sec']:^10.3f} | {t['avg_total_sec']:^12.3f} | "
              f"{t['wall_clock_sec']:^13.3f} | {speedup_str:^8}")


def capture_summary_text(
    text_results: list, image_results: list, video_results: list, timing: dict
) -> str:
    """Build the same summary tables as print_summary, return as string."""
    lines = []
    # Text
    lines.append(f"{'='*60}")
    lines.append(f"  TEXT MODERATION ({len(text_results)} rows)")
    lines.append(f"{'='*60}")
    lines.append(f"{'Row':>4} | {'Lang':^4} | {'Chunks':^6} | {'Translate(s)':^12} | "
                 f"{'Moderate(s)':^11} | {'Toxicity':^8} | Top Label")
    lines.append("-" * 90)
    for r in text_results:
        if r.error:
            lines.append(f"{r.row_index:>4} | {'ERR':^4} | {'-':^6} | {'-':^12} | "
                         f"{'-':^11} | {'-':^8} | {r.error}")
        else:
            top = max(r.labels, key=r.labels.get) if r.labels else "-"
            lines.append(f"{r.row_index:>4} | {r.source_language:^4} | {r.chunks_used:^6} | "
                         f"{r.translate_time_sec:^12.3f} | {r.moderation_time_sec:^11.3f} | "
                         f"{r.toxicity_score:^8.2f} | {top}")

    # Image
    lines.append(f"\n{'='*60}")
    lines.append(f"  IMAGE MODERATION ({len(image_results)} rows)")
    lines.append(f"{'='*60}")
    lines.append(f"{'Row':>4} | {'Download(s)':^11} | {'Moderate(s)':^11} | {'Celeb(s)':^9} | "
                 f"{'Size(KB)':^8} | Labels | Celebrities")
    lines.append("-" * 105)
    for r in image_results:
        if r.error:
            lines.append(f"{r.row_index:>4} | {'-':^11} | {'-':^11} | {'-':^9} | "
                         f"{'-':^8} | {r.error}")
        else:
            lbl_str = ", ".join(
                f"{l['Name']} ({l['Confidence']}%)" for l in r.labels[:3]
            ) or "None"
            cel_str = ", ".join(
                f"{c['Name']} ({c['Confidence']}%)" for c in r.celebrities
            ) or "None"
            size_kb = r.image_size_bytes // 1024
            lines.append(f"{r.row_index:>4} | {r.download_time_sec:^11.3f} | "
                         f"{r.moderation_time_sec:^11.3f} | {r.celebrity_time_sec:^9.3f} | "
                         f"{size_kb:^8} | {lbl_str} | {cel_str}")

    # Video
    lines.append(f"\n{'='*60}")
    lines.append(f"  VIDEO MODERATION ({len(video_results)} rows)")
    lines.append(f"{'='*60}")
    lines.append(f"{'Row':>4} | {'Duration':^8} | {'Download(s)':^11} | {'Transcode(s)':^12} | "
                 f"{'Upload(s)':^9} | {'Moderate(s)':^11} | {'Celeb(s)':^9} | "
                 f"{'Size(MB)':^8} | Labels | Celebrities")
    lines.append("-" * 132)
    for r in video_results:
        if r.error:
            lines.append(f"{r.row_index:>4} | {'-':^8} | {'-':^11} | {'-':^12} | {'-':^9} | "
                         f"{'-':^11} | {'-':^9} | {'-':^8} | {r.error}")
        else:
            size_mb = r.video_size_bytes / (1024 * 1024)
            celeb_names = sorted(set(c["Name"] for c in r.celebrities))
            cel_str = ", ".join(celeb_names) or "None"
            lines.append(f"{r.row_index:>4} | {r.video_duration_sec:^8.1f} | {r.download_time_sec:^11.3f} | "
                         f"{r.transcode_time_sec:^12.3f} | {r.upload_time_sec:^9.3f} | "
                         f"{r.moderation_time_sec:^11.3f} | {r.celebrity_time_sec:^9.3f} | "
                         f"{size_mb:^8.1f} | {len(r.labels)} labels | {cel_str}")

    # Timing
    lines.append(f"\n{'='*60}")
    lines.append(f"  TIMING SUMMARY")
    lines.append(f"{'='*60}")
    lines.append(f"{'Category':^10} | {'Count':^5} | {'Success':^7} | "
                 f"{'Avg API(s)':^10} | {'Avg Total(s)':^12} | "
                 f"{'Wall Clock(s)':^13} | {'Speedup':^8}")
    lines.append("-" * 80)
    for cat in ("text", "image", "video"):
        t = timing[cat]
        speedup_str = f"{t['speedup']}x" if isinstance(t["speedup"], (int, float)) else t["speedup"]
        lines.append(f"{cat.title():^10} | {t['count']:^5} | {t['success']:^7} | "
                     f"{t['avg_api_sec']:^10.3f} | {t['avg_total_sec']:^12.3f} | "
                     f"{t['wall_clock_sec']:^13.3f} | {speedup_str:^8}")

    return "\n".join(lines)


def _xlsx_style_header(ws, row_num, col_count):
    hfont = Font(bold=True, color="FFFFFF", size=11)
    hfill = PatternFill("solid", fgColor="4472C4")
    halign = Alignment(horizontal="center", vertical="center", wrap_text=True)
    border = Border(left=Side(style="thin"), right=Side(style="thin"),
                     top=Side(style="thin"), bottom=Side(style="thin"))
    for col in range(1, col_count + 1):
        c = ws.cell(row=row_num, column=col)
        c.font, c.fill, c.alignment, c.border = hfont, hfill, halign, border


def _xlsx_style_rows(ws, start_row, end_row, col_count):
    calign = Alignment(horizontal="center", vertical="center")
    border = Border(left=Side(style="thin"), right=Side(style="thin"),
                     top=Side(style="thin"), bottom=Side(style="thin"))
    err_font = Font(color="FF0000")
    for row in range(start_row, end_row + 1):
        for col in range(1, col_count + 1):
            c = ws.cell(row=row, column=col)
            c.alignment, c.border = calign, border
        # Color error column red if not empty
        last = ws.cell(row=row, column=col_count)
        if last.value:
            last.font = err_font


def save_summary_xlsx(
    text_results: list, image_results: list, video_results: list,
    timing: dict, timestamp: str,
):
    """Generate summary.xlsx with 4 sheets."""
    wb = Workbook()

    # --- Text Moderation ---
    ws = wb.active
    ws.title = "Text Moderation"
    headers = [
        "Row", "Language", "Chunks", "Translate(s)", "Moderate(s)",
        "Toxicity", "Top Label", "PROFANITY", "HATE_SPEECH", "INSULT",
        "GRAPHIC", "HARASSMENT", "SEXUAL", "VIOLENCE", "Error",
    ]
    ws.append(headers)
    _xlsx_style_header(ws, 1, len(headers))
    for r in text_results:
        labels = r.labels or {}
        top = max(labels, key=labels.get) if labels else ""
        ws.append([
            r.row_index, r.source_language, r.chunks_used,
            r.translate_time_sec, r.moderation_time_sec,
            round(r.toxicity_score, 4), top,
            round(labels.get("PROFANITY", 0), 4),
            round(labels.get("HATE_SPEECH", 0), 4),
            round(labels.get("INSULT", 0), 4),
            round(labels.get("GRAPHIC", 0), 4),
            round(labels.get("HARASSMENT_OR_ABUSE", 0), 4),
            round(labels.get("SEXUAL", 0), 4),
            round(labels.get("VIOLENCE_OR_THREAT", 0), 4),
            r.error or "",
        ])
    _xlsx_style_rows(ws, 2, ws.max_row, len(headers))
    for col, w in enumerate([6,8,8,12,12,10,18,10,12,10,10,12,10,10,40], 1):
        ws.column_dimensions[ws.cell(1, col).column_letter].width = w
    ws.auto_filter.ref = ws.dimensions
    ws.freeze_panes = "A2"

    # --- Image Moderation ---
    ws = wb.create_sheet("Image Moderation")
    headers = [
        "Row", "Image URL", "Download(s)", "Moderate(s)", "Celebrity(s)",
        "Size(KB)", "Moderation Labels", "Celebrities", "Error",
    ]
    ws.append(headers)
    _xlsx_style_header(ws, 1, len(headers))
    for r in image_results:
        lbl_str = "; ".join(
            f"{l['Name']} ({l['Confidence']}%)" for l in r.labels
        ) or "None"
        cel_str = "; ".join(
            f"{c['Name']} ({c['Confidence']}%)" for c in r.celebrities
        ) or "None"
        ws.append([
            r.row_index, r.image_url, r.download_time_sec,
            r.moderation_time_sec, r.celebrity_time_sec,
            r.image_size_bytes // 1024, lbl_str, cel_str, r.error or "",
        ])
    _xlsx_style_rows(ws, 2, ws.max_row, len(headers))
    for col, w in enumerate([6,50,12,12,12,10,40,40,40], 1):
        ws.column_dimensions[ws.cell(1, col).column_letter].width = w
    ws.auto_filter.ref = ws.dimensions
    ws.freeze_panes = "A2"

    # --- Video Moderation ---
    ws = wb.create_sheet("Video Moderation")
    headers = [
        "Row", "Video URL", "Duration(s)", "Download(s)", "Transcode(s)", "Upload(s)",
        "Moderate(s)", "Celebrity(s)", "Size(MB)", "Label Count",
        "Moderation Labels", "Celebrities", "S3 Key", "Error",
    ]
    ws.append(headers)
    _xlsx_style_header(ws, 1, len(headers))
    for r in video_results:
        lbl_detail = "; ".join(
            f"[{l.get('Timestamp',0)}ms] {l['Name']} ({l['Confidence']}%)"
            for l in r.labels[:20]
        ) or "None"
        celeb_names = sorted(set(c["Name"] for c in r.celebrities))
        cel_str = "; ".join(celeb_names) or "None"
        ws.append([
            r.row_index, r.video_url, r.video_duration_sec, r.download_time_sec,
            r.transcode_time_sec, r.upload_time_sec,
            r.moderation_time_sec, r.celebrity_time_sec,
            round(r.video_size_bytes / (1024 * 1024), 2),
            len(r.labels), lbl_detail, cel_str, r.s3_key, r.error or "",
        ])
    _xlsx_style_rows(ws, 2, ws.max_row, len(headers))
    for col, w in enumerate([6,55,12,12,12,10,12,12,10,10,50,40,45,40], 1):
        ws.column_dimensions[ws.cell(1, col).column_letter].width = w
    ws.auto_filter.ref = ws.dimensions
    ws.freeze_panes = "A2"

    # --- Summary ---
    ws = wb.create_sheet("Summary")
    ws.append(["Run Timestamp", timestamp])
    ws.cell(1, 1).font = Font(bold=True)
    ws.append([])
    headers = ["Category", "Count", "Success", "Avg API(s)", "Avg Total(s)", "Wall Clock(s)", "Speedup"]
    ws.append(headers)
    _xlsx_style_header(ws, 3, len(headers))
    for cat in ("text", "image", "video"):
        t = timing[cat]
        speedup_val = t["speedup"] if isinstance(t["speedup"], (int, float)) else t["speedup"]
        ws.append([
            cat.title(), t["count"], t["success"],
            t["avg_api_sec"], t["avg_total_sec"],
            t["wall_clock_sec"], speedup_val,
        ])
    _xlsx_style_rows(ws, 4, ws.max_row, len(headers))
    for col, w in enumerate([12, 8, 10, 12, 14, 14, 10], 1):
        ws.column_dimensions[ws.cell(1, col).column_letter].width = w
    ws.freeze_panes = "A4"

    wb.save(SUMMARY_XLSX_PATH)


def save_results(
    text_results: list, image_results: list, video_results: list, timing: dict
):
    """Save results.json, summary.txt, and summary.xlsx."""
    timestamp = datetime.now(timezone.utc).isoformat()

    # results.json
    output = {
        "run_timestamp": timestamp,
        "text_moderation": [asdict(r) for r in text_results],
        "image_moderation": [asdict(r) for r in image_results],
        "video_moderation": [asdict(r) for r in video_results],
        "timing_summary": timing,
    }
    OUTPUT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2))

    # summary.txt
    summary_text = capture_summary_text(text_results, image_results, video_results, timing)
    SUMMARY_PATH.write_text(f"Run: {timestamp}\n\n{summary_text}\n")

    # summary.xlsx
    save_summary_xlsx(text_results, image_results, video_results, timing, timestamp)

    print(f"\nResults saved to {OUTPUT_PATH}")
    print(f"Summary saved to {SUMMARY_PATH}")
    print(f"Excel saved to {SUMMARY_XLSX_PATH}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print("=== AWS Content Moderation Test ===\n")
    print(f"Categories: {', '.join(sorted(RUN_CATEGORIES))}")

    print("\n[1/6] Creating AWS clients...")
    clients = create_aws_clients()

    print("[2/6] Loading test data...")
    df = load_test_data(EXCEL_PATH)

    text_results, text_wall = [], 0.0
    image_results, image_wall = [], 0.0
    video_results, video_wall = [], 0.0

    if "text" in RUN_CATEGORIES:
        print(f"\n[3/6] Running text moderation ({len(df)} rows, workers={CONCURRENCY_TEXT})...")
        text_results, text_wall = run_text_moderation(clients, df)
    else:
        print("\n[3/6] Text moderation — skipped")

    if "image" in RUN_CATEGORIES:
        image_count = df["图片"].notna().sum()
        print(f"\n[4/6] Running image moderation ({image_count} rows, workers={CONCURRENCY_IMAGE})...")
        image_results, image_wall = run_image_moderation(clients, df)
    else:
        print("\n[4/6] Image moderation — skipped")

    if "video" in RUN_CATEGORIES:
        video_count = df["视频"].notna().sum()
        print(f"\n[5/6] Running video moderation ({video_count} rows, workers={CONCURRENCY_VIDEO})...")
        video_results, video_wall = run_video_moderation(clients, df)
    else:
        print("\n[5/6] Video moderation — skipped")

    print("\n[6/6] Computing summary...")
    timing = compute_timing_summary(
        text_results, image_results, video_results,
        text_wall_sec=text_wall, image_wall_sec=image_wall, video_wall_sec=video_wall,
    )

    print_summary(text_results, image_results, video_results, timing)
    save_results(text_results, image_results, video_results, timing)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted by user.")
        sys.exit(1)
    except Exception as e:
        print(f"\nFatal error: {e}", file=sys.stderr)
        sys.exit(1)
