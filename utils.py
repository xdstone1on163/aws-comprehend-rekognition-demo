"""Utility functions: timing, text chunking, media download, format conversion."""

import io
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests
from PIL import Image

from config import COMPREHEND_MAX_SEGMENT_BYTES, MEDIA_DOWNLOAD_TIMEOUT


@dataclass(frozen=True)
class TimedResult:
    result: Any
    elapsed_seconds: float
    error: str | None = None


def timed_call(func: Callable, *args, **kwargs) -> TimedResult:
    """Execute func with timing. Returns TimedResult with elapsed time."""
    start = time.perf_counter()
    try:
        result = func(*args, **kwargs)
        elapsed = time.perf_counter() - start
        return TimedResult(result=result, elapsed_seconds=round(elapsed, 4))
    except Exception as e:
        elapsed = time.perf_counter() - start
        return TimedResult(
            result=None,
            elapsed_seconds=round(elapsed, 4),
            error=str(e),
        )


def chunk_text_by_bytes(
    text: str, max_bytes: int = COMPREHEND_MAX_SEGMENT_BYTES
) -> list[str]:
    """Split text into chunks at sentence boundaries, each <= max_bytes UTF-8."""
    sentences = re.split(r"(?<=[.!?。！？\n])\s*", text)
    sentences = [s for s in sentences if s.strip()]

    if not sentences:
        return [text[:max_bytes]] if text else []

    chunks = []
    current = ""

    for sentence in sentences:
        encoded_sentence = sentence.encode("utf-8")

        if len(encoded_sentence) > max_bytes:
            if current:
                chunks.append(current)
                current = ""
            # Force-split oversized sentence
            buf = b""
            for char in sentence:
                char_bytes = char.encode("utf-8")
                if len(buf) + len(char_bytes) > max_bytes:
                    chunks.append(buf.decode("utf-8"))
                    buf = char_bytes
                else:
                    buf += char_bytes
            if buf:
                current = buf.decode("utf-8")
            continue

        candidate = f"{current} {sentence}".strip() if current else sentence
        if len(candidate.encode("utf-8")) <= max_bytes:
            current = candidate
        else:
            chunks.append(current)
            current = sentence

    if current:
        chunks.append(current)

    return chunks


def download_media(url: str, timeout: int = MEDIA_DOWNLOAD_TIMEOUT) -> bytes:
    """Download media file from URL, return raw bytes."""
    response = requests.get(url, timeout=timeout)
    response.raise_for_status()
    return response.content


def convert_webp_to_jpeg(image_bytes: bytes) -> bytes:
    """Convert WebP image bytes to JPEG. Returns original if not WebP."""
    img = Image.open(io.BytesIO(image_bytes))
    if img.format != "WEBP":
        return image_bytes
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def get_video_duration(video_bytes: bytes) -> float:
    """Get video duration in seconds via ffprobe. Returns 0.0 on failure."""
    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = Path(tmpdir) / "probe.mp4"
        in_path.write_bytes(video_bytes)
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(in_path),
            ],
            capture_output=True,
            text=True,
        )
        try:
            return round(float(result.stdout.strip()), 2)
        except (ValueError, AttributeError):
            return 0.0


def transcode_video_h264(video_bytes: bytes) -> bytes:
    """Transcode video to H.264/AAC MP4 via ffmpeg. Returns new bytes."""
    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = Path(tmpdir) / "input.mp4"
        out_path = Path(tmpdir) / "output.mp4"
        in_path.write_bytes(video_bytes)
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", str(in_path),
                "-c:v", "libx264", "-preset", "fast",
                "-c:a", "aac",
                "-movflags", "+faststart",
                str(out_path),
            ],
            capture_output=True,
            check=True,
        )
        return out_path.read_bytes()
