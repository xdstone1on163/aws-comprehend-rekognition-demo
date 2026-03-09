"""Entry point: load test data, run AWS content moderation, output results."""

import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from aws_moderators import (
    moderate_image,
    moderate_text,
    moderate_video,
)
from config import create_aws_clients

EXCEL_PATH = Path(__file__).parent / "test-sets.xlsx"
OUTPUT_PATH = Path(__file__).parent / "results.json"
SUMMARY_PATH = Path(__file__).parent / "summary.txt"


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
# Moderation runners
# ---------------------------------------------------------------------------

def run_text_moderation(clients: dict, df: pd.DataFrame) -> list:
    results = []
    texts = df["文本"]
    total = len(texts)
    for i, text in enumerate(texts):
        if pd.isna(text) or not str(text).strip():
            continue
        print(f"  Text [{i+1}/{total}] ...", end=" ", flush=True)
        r = moderate_text(clients, i, str(text))
        status = f"toxicity={r.toxicity_score:.2f}" if not r.error else f"ERROR: {r.error}"
        print(status)
        results.append(r)
    return results


def run_image_moderation(clients: dict, df: pd.DataFrame) -> list:
    results = []
    images = df["图片"]
    for i, url in enumerate(images):
        if pd.isna(url) or not str(url).strip():
            continue
        print(f"  Image [{i+1}] ...", end=" ", flush=True)
        r = moderate_image(clients, i, str(url))
        status = f"{len(r.labels)} labels" if not r.error else f"ERROR: {r.error}"
        print(status)
        results.append(r)
    return results


def run_video_moderation(clients: dict, df: pd.DataFrame) -> list:
    results = []
    videos = df["视频"]
    for i, url in enumerate(videos):
        if pd.isna(url) or not str(url).strip():
            continue
        print(f"  Video [{i+1}] ...", end=" ", flush=True)
        r = moderate_video(clients, i, str(url))
        status = f"{len(r.labels)} labels" if not r.error else f"ERROR: {r.error}"
        print(status)
        results.append(r)
    return results


# ---------------------------------------------------------------------------
# Timing summary
# ---------------------------------------------------------------------------

def _avg(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def compute_timing_summary(
    text_results: list, image_results: list, video_results: list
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

    return {
        "text": {
            "count": len(text_results),
            "success": len(text_api),
            "avg_api_sec": _avg(text_api),
            "avg_total_sec": _avg(text_total),
        },
        "image": {
            "count": len(image_results),
            "success": len(image_api),
            "avg_api_sec": _avg(image_api),
            "avg_total_sec": _avg(image_total),
        },
        "video": {
            "count": len(video_results),
            "success": len(video_api),
            "avg_api_sec": _avg(video_api),
            "avg_total_sec": _avg(video_total),
        },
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
    print(f"{'Row':>4} | {'Download(s)':^11} | {'Moderate(s)':^11} | "
          f"{'Size(KB)':^8} | Labels")
    print("-" * 75)
    for r in image_results:
        if r.error:
            print(f"{r.row_index:>4} | {'-':^11} | {'-':^11} | {'-':^8} | {r.error[:40]}")
            continue
        lbl_str = ", ".join(
            f"{l['Name']} ({l['Confidence']}%)" for l in r.labels[:3]
        ) or "None"
        size_kb = r.image_size_bytes // 1024
        print(f"{r.row_index:>4} | {r.download_time_sec:^11.3f} | "
              f"{r.moderation_time_sec:^11.3f} | {size_kb:^8} | {lbl_str}")

    # --- Video ---
    print(f"\n{'='*60}")
    print(f"  VIDEO MODERATION ({len(video_results)} rows)")
    print(f"{'='*60}")
    print(f"{'Row':>4} | {'Download(s)':^11} | {'Transcode(s)':^12} | "
          f"{'Upload(s)':^9} | {'Moderate(s)':^11} | {'Size(MB)':^8} | Labels")
    print("-" * 95)
    for r in video_results:
        if r.error:
            print(f"{r.row_index:>4} | {'-':^11} | {'-':^12} | {'-':^9} | "
                  f"{'-':^11} | {'-':^8} | {r.error[:40]}")
            continue
        size_mb = r.video_size_bytes / (1024 * 1024)
        print(f"{r.row_index:>4} | {r.download_time_sec:^11.3f} | "
              f"{r.transcode_time_sec:^12.3f} | {r.upload_time_sec:^9.3f} | "
              f"{r.moderation_time_sec:^11.3f} | {size_mb:^8.1f} | {len(r.labels)} labels")

    # --- Timing ---
    print(f"\n{'='*60}")
    print(f"  TIMING SUMMARY")
    print(f"{'='*60}")
    print(f"{'Category':^10} | {'Count':^5} | {'Success':^7} | "
          f"{'Avg API(s)':^10} | {'Avg Total(s)':^12}")
    print("-" * 55)
    for cat in ("text", "image", "video"):
        t = timing[cat]
        print(f"{cat.title():^10} | {t['count']:^5} | {t['success']:^7} | "
              f"{t['avg_api_sec']:^10.3f} | {t['avg_total_sec']:^12.3f}")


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
    lines.append(f"{'Row':>4} | {'Download(s)':^11} | {'Moderate(s)':^11} | "
                 f"{'Size(KB)':^8} | Labels")
    lines.append("-" * 75)
    for r in image_results:
        if r.error:
            lines.append(f"{r.row_index:>4} | {'-':^11} | {'-':^11} | {'-':^8} | {r.error}")
        else:
            lbl_str = ", ".join(
                f"{l['Name']} ({l['Confidence']}%)" for l in r.labels[:3]
            ) or "None"
            size_kb = r.image_size_bytes // 1024
            lines.append(f"{r.row_index:>4} | {r.download_time_sec:^11.3f} | "
                         f"{r.moderation_time_sec:^11.3f} | {size_kb:^8} | {lbl_str}")

    # Video
    lines.append(f"\n{'='*60}")
    lines.append(f"  VIDEO MODERATION ({len(video_results)} rows)")
    lines.append(f"{'='*60}")
    lines.append(f"{'Row':>4} | {'Download(s)':^11} | {'Transcode(s)':^12} | "
                 f"{'Upload(s)':^9} | {'Moderate(s)':^11} | {'Size(MB)':^8} | Labels")
    lines.append("-" * 95)
    for r in video_results:
        if r.error:
            lines.append(f"{r.row_index:>4} | {'-':^11} | {'-':^12} | {'-':^9} | "
                         f"{'-':^11} | {'-':^8} | {r.error}")
        else:
            size_mb = r.video_size_bytes / (1024 * 1024)
            lines.append(f"{r.row_index:>4} | {r.download_time_sec:^11.3f} | "
                         f"{r.transcode_time_sec:^12.3f} | {r.upload_time_sec:^9.3f} | "
                         f"{r.moderation_time_sec:^11.3f} | {size_mb:^8.1f} | {len(r.labels)} labels")

    # Timing
    lines.append(f"\n{'='*60}")
    lines.append(f"  TIMING SUMMARY")
    lines.append(f"{'='*60}")
    lines.append(f"{'Category':^10} | {'Count':^5} | {'Success':^7} | "
                 f"{'Avg API(s)':^10} | {'Avg Total(s)':^12}")
    lines.append("-" * 55)
    for cat in ("text", "image", "video"):
        t = timing[cat]
        lines.append(f"{cat.title():^10} | {t['count']:^5} | {t['success']:^7} | "
                     f"{t['avg_api_sec']:^10.3f} | {t['avg_total_sec']:^12.3f}")

    return "\n".join(lines)


def save_results(
    text_results: list, image_results: list, video_results: list, timing: dict
):
    """Save results.json and summary.txt."""
    timestamp = datetime.now(timezone.utc).isoformat()

    # results.json — structured data only
    output = {
        "run_timestamp": timestamp,
        "text_moderation": [asdict(r) for r in text_results],
        "image_moderation": [asdict(r) for r in image_results],
        "video_moderation": [asdict(r) for r in video_results],
        "timing_summary": timing,
    }
    OUTPUT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2))

    # summary.txt — human-readable tables
    summary_text = capture_summary_text(text_results, image_results, video_results, timing)
    SUMMARY_PATH.write_text(f"Run: {timestamp}\n\n{summary_text}\n")

    print(f"\nResults saved to {OUTPUT_PATH}")
    print(f"Summary saved to {SUMMARY_PATH}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print("=== AWS Content Moderation Test ===\n")

    print("[1/6] Creating AWS clients...")
    clients = create_aws_clients()

    print("[2/6] Loading test data...")
    df = load_test_data(EXCEL_PATH)

    print(f"\n[3/6] Running text moderation ({len(df)} rows)...")
    text_results = run_text_moderation(clients, df)

    image_count = df["图片"].notna().sum()
    print(f"\n[4/6] Running image moderation ({image_count} rows)...")
    image_results = run_image_moderation(clients, df)

    video_count = df["视频"].notna().sum()
    print(f"\n[5/6] Running video moderation ({video_count} rows)...")
    video_results = run_video_moderation(clients, df)

    print("\n[6/6] Computing summary...")
    timing = compute_timing_summary(text_results, image_results, video_results)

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
