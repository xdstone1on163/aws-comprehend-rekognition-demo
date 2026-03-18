"""AWS content moderation: text (Comprehend), image & video (Rekognition)."""

import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from config import (
    COMPREHEND_MAX_SEGMENTS_PER_CALL,
    S3_BUCKET,
    S3_PREFIX,
    VIDEO_POLL_INTERVAL,
    VIDEO_POLL_MAX_ATTEMPTS,
)
from utils import (
    TimedResult,
    chunk_text_by_bytes,
    convert_webp_to_jpeg,
    download_media,
    get_video_duration,
    timed_call,
    transcode_video_h264,
)


# ---------------------------------------------------------------------------
# Result dataclasses (frozen / immutable)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TextModerationResult:
    row_index: int
    original_text: str
    translated_text: str
    source_language: str
    translate_time_sec: float
    moderation_time_sec: float
    toxicity_score: float
    labels: dict[str, float]
    chunks_used: int
    error: str | None = None


@dataclass(frozen=True)
class ImageModerationResult:
    row_index: int
    image_url: str
    download_time_sec: float
    moderation_time_sec: float
    celebrity_time_sec: float
    image_size_bytes: int
    labels: list[dict]
    celebrities: list[dict]
    error: str | None = None


@dataclass(frozen=True)
class VideoModerationResult:
    row_index: int
    video_url: str
    video_duration_sec: float
    download_time_sec: float
    transcode_time_sec: float
    upload_time_sec: float
    moderation_time_sec: float
    celebrity_time_sec: float
    video_size_bytes: int
    labels: list[dict]
    celebrities: list[dict]
    s3_key: str
    error: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _contains_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _translate_to_english(clients: dict, text: str) -> TimedResult:
    """Translate text from zh to en using AWS Translate."""
    def _call():
        resp = clients["translate"].translate_text(
            Text=text,
            SourceLanguageCode="zh",
            TargetLanguageCode="en",
        )
        return resp["TranslatedText"]
    return timed_call(_call)


def _detect_toxicity(clients: dict, chunks: list[str]) -> TimedResult:
    """Call Comprehend detect_toxic_content in batches of up to 10 segments."""
    def _call():
        all_labels: dict[str, float] = {}
        max_toxicity = 0.0

        for i in range(0, len(chunks), COMPREHEND_MAX_SEGMENTS_PER_CALL):
            batch = chunks[i : i + COMPREHEND_MAX_SEGMENTS_PER_CALL]
            text_segments = [{"Text": seg} for seg in batch]

            resp = clients["comprehend"].detect_toxic_content(
                TextSegments=text_segments,
                LanguageCode="en",
            )

            for result_item in resp.get("ResultList", []):
                score = result_item.get("Toxicity", 0.0)
                max_toxicity = max(max_toxicity, score)
                for label in result_item.get("Labels", []):
                    name = label["Name"]
                    s = label["Score"]
                    all_labels[name] = max(all_labels.get(name, 0.0), s)

        return {"toxicity": max_toxicity, "labels": all_labels}
    return timed_call(_call)


# ---------------------------------------------------------------------------
# Public moderation functions
# ---------------------------------------------------------------------------

def moderate_text(clients: dict, row_index: int, text: str) -> TextModerationResult:
    """Moderate a single text row: translate if Chinese, then detect toxicity."""
    if not text or not text.strip():
        return TextModerationResult(
            row_index=row_index, original_text=text, translated_text="",
            source_language="unknown", translate_time_sec=0, moderation_time_sec=0,
            toxicity_score=0, labels={}, chunks_used=0, error="Empty text",
        )

    is_chinese = _contains_chinese(text)
    source_lang = "zh" if is_chinese else "en"
    english_text = text
    translate_time = 0.0
    translate_error = None

    if is_chinese:
        tr = _translate_to_english(clients, text)
        translate_time = tr.elapsed_seconds
        if tr.error:
            translate_error = f"Translation failed: {tr.error}"
        else:
            english_text = tr.result

    if translate_error:
        return TextModerationResult(
            row_index=row_index, original_text=text, translated_text="",
            source_language=source_lang, translate_time_sec=translate_time,
            moderation_time_sec=0, toxicity_score=0, labels={}, chunks_used=0,
            error=translate_error,
        )

    chunks = chunk_text_by_bytes(english_text)
    det = _detect_toxicity(clients, chunks)

    if det.error:
        return TextModerationResult(
            row_index=row_index, original_text=text, translated_text=english_text,
            source_language=source_lang, translate_time_sec=translate_time,
            moderation_time_sec=det.elapsed_seconds, toxicity_score=0,
            labels={}, chunks_used=len(chunks), error=f"Detection failed: {det.error}",
        )

    return TextModerationResult(
        row_index=row_index,
        original_text=text,
        translated_text=english_text,
        source_language=source_lang,
        translate_time_sec=translate_time,
        moderation_time_sec=det.elapsed_seconds,
        toxicity_score=det.result["toxicity"],
        labels=det.result["labels"],
        chunks_used=len(chunks),
    )


def moderate_image(
    clients: dict, row_index: int, image_url: str
) -> ImageModerationResult:
    """Download image, run moderation labels + celebrity recognition."""
    dl = timed_call(download_media, image_url)
    if dl.error:
        return ImageModerationResult(
            row_index=row_index, image_url=image_url,
            download_time_sec=dl.elapsed_seconds, moderation_time_sec=0,
            celebrity_time_sec=0, image_size_bytes=0, labels=[], celebrities=[],
            error=f"Download failed: {dl.error}",
        )

    image_bytes = dl.result

    # Convert WebP to JPEG (Rekognition doesn't support WebP)
    if image_url.lower().endswith(".webp"):
        conv = timed_call(convert_webp_to_jpeg, image_bytes)
        if conv.error:
            return ImageModerationResult(
                row_index=row_index, image_url=image_url,
                download_time_sec=dl.elapsed_seconds, moderation_time_sec=0,
                celebrity_time_sec=0, image_size_bytes=len(image_bytes),
                labels=[], celebrities=[],
                error=f"WebP conversion failed: {conv.error}",
            )
        image_bytes = conv.result

    size = len(image_bytes)

    if size > 5 * 1024 * 1024:
        return ImageModerationResult(
            row_index=row_index, image_url=image_url,
            download_time_sec=dl.elapsed_seconds, moderation_time_sec=0,
            celebrity_time_sec=0, image_size_bytes=size, labels=[], celebrities=[],
            error=f"Image too large: {size} bytes (max 5MB)",
        )

    # 1. Moderation labels
    def _detect():
        resp = clients["rekognition"].detect_moderation_labels(
            Image={"Bytes": image_bytes}
        )
        return [
            {"Name": lbl["Name"], "Confidence": round(lbl["Confidence"], 2),
             "ParentName": lbl.get("ParentName", "")}
            for lbl in resp.get("ModerationLabels", [])
        ]

    det = timed_call(_detect)
    if det.error:
        return ImageModerationResult(
            row_index=row_index, image_url=image_url,
            download_time_sec=dl.elapsed_seconds, moderation_time_sec=det.elapsed_seconds,
            celebrity_time_sec=0, image_size_bytes=size, labels=[], celebrities=[],
            error=f"Detection failed: {det.error}",
        )

    # 2. Celebrity recognition
    def _recognize_celebrities():
        resp = clients["rekognition"].recognize_celebrities(
            Image={"Bytes": image_bytes}
        )
        return [
            {"Name": c["Name"], "Confidence": round(c.get("MatchConfidence", 0), 2),
             "Urls": c.get("Urls", [])}
            for c in resp.get("CelebrityFaces", [])
        ]

    cel = timed_call(_recognize_celebrities)

    return ImageModerationResult(
        row_index=row_index, image_url=image_url,
        download_time_sec=dl.elapsed_seconds, moderation_time_sec=det.elapsed_seconds,
        celebrity_time_sec=cel.elapsed_seconds, image_size_bytes=size,
        labels=det.result,
        celebrities=cel.result if not cel.error else [],
    )


def moderate_video(
    clients: dict, row_index: int, video_url: str
) -> VideoModerationResult:
    """Download video, upload to S3, run async Rekognition content moderation."""
    # 1. Download
    dl = timed_call(download_media, video_url)
    if dl.error:
        return VideoModerationResult(
            row_index=row_index, video_url=video_url, video_duration_sec=0,
            download_time_sec=dl.elapsed_seconds, transcode_time_sec=0,
            upload_time_sec=0, moderation_time_sec=0, celebrity_time_sec=0,
            video_size_bytes=0, labels=[], celebrities=[], s3_key="",
            error=f"Download failed: {dl.error}",
        )

    video_bytes = dl.result
    duration = get_video_duration(video_bytes)

    # Transcode to H.264 to avoid "Unsupported codec/format" errors
    tc = timed_call(transcode_video_h264, video_bytes)
    if tc.error:
        return VideoModerationResult(
            row_index=row_index, video_url=video_url, video_duration_sec=duration,
            download_time_sec=dl.elapsed_seconds, transcode_time_sec=tc.elapsed_seconds,
            upload_time_sec=0, moderation_time_sec=0, celebrity_time_sec=0,
            video_size_bytes=len(video_bytes), labels=[], celebrities=[], s3_key="",
            error=f"Transcode failed: {tc.error}",
        )
    video_bytes = tc.result
    size = len(video_bytes)

    # Extract filename from URL
    parsed = urllib.parse.urlparse(video_url)
    filename = parsed.path.split("/")[-1] or f"video_{row_index}.mp4"
    s3_key = f"{S3_PREFIX}{filename}"

    # 2. Upload to S3
    def _upload():
        clients["s3"].put_object(Bucket=S3_BUCKET, Key=s3_key, Body=video_bytes)

    up = timed_call(_upload)
    if up.error:
        return VideoModerationResult(
            row_index=row_index, video_url=video_url, video_duration_sec=duration,
            download_time_sec=dl.elapsed_seconds, transcode_time_sec=tc.elapsed_seconds,
            upload_time_sec=up.elapsed_seconds, moderation_time_sec=0,
            celebrity_time_sec=0, video_size_bytes=size, labels=[], celebrities=[],
            s3_key=s3_key, error=f"S3 upload failed: {up.error}",
        )

    # 3. Content moderation + Celebrity recognition (parallel async jobs)
    s3_video = {"S3Object": {"Bucket": S3_BUCKET, "Name": s3_key}}

    def _moderate():
        rek = clients["rekognition"]
        job_id = rek.start_content_moderation(Video=s3_video)["JobId"]

        interval = VIDEO_POLL_INTERVAL
        for _ in range(VIDEO_POLL_MAX_ATTEMPTS):
            time.sleep(interval)
            resp = rek.get_content_moderation(JobId=job_id, SortBy="TIMESTAMP")
            status = resp["JobStatus"]

            if status == "SUCCEEDED":
                all_labels = []
                for item in resp.get("ModerationLabels", []):
                    ml = item.get("ModerationLabel", {})
                    all_labels.append({
                        "Timestamp": item.get("Timestamp", 0),
                        "Name": ml.get("Name", ""),
                        "Confidence": round(ml.get("Confidence", 0), 2),
                        "ParentName": ml.get("ParentName", ""),
                    })
                next_token = resp.get("NextToken")
                while next_token:
                    resp = rek.get_content_moderation(
                        JobId=job_id, SortBy="TIMESTAMP", NextToken=next_token
                    )
                    for item in resp.get("ModerationLabels", []):
                        ml = item.get("ModerationLabel", {})
                        all_labels.append({
                            "Timestamp": item.get("Timestamp", 0),
                            "Name": ml.get("Name", ""),
                            "Confidence": round(ml.get("Confidence", 0), 2),
                            "ParentName": ml.get("ParentName", ""),
                        })
                    next_token = resp.get("NextToken")
                return all_labels

            if status == "FAILED":
                raise RuntimeError(
                    f"Video moderation failed: {resp.get('StatusMessage', 'unknown')}"
                )
            interval = min(interval * 1.5, 30)

        raise TimeoutError(
            f"Video moderation timed out after {VIDEO_POLL_MAX_ATTEMPTS} attempts"
        )

    def _celebrity():
        rek = clients["rekognition"]
        job_id = rek.start_celebrity_recognition(Video=s3_video)["JobId"]

        interval = VIDEO_POLL_INTERVAL
        for _ in range(VIDEO_POLL_MAX_ATTEMPTS):
            time.sleep(interval)
            resp = rek.get_celebrity_recognition(JobId=job_id, SortBy="TIMESTAMP")
            status = resp["JobStatus"]

            if status == "SUCCEEDED":
                all_celebs = []
                for item in resp.get("Celebrities", []):
                    cel = item.get("Celebrity", {})
                    if cel.get("Name"):
                        all_celebs.append({
                            "Timestamp": item.get("Timestamp", 0),
                            "Name": cel["Name"],
                            "Confidence": round(cel.get("Confidence", 0), 2),
                            "Urls": cel.get("Urls", []),
                        })
                next_token = resp.get("NextToken")
                while next_token:
                    resp = rek.get_celebrity_recognition(
                        JobId=job_id, SortBy="TIMESTAMP", NextToken=next_token
                    )
                    for item in resp.get("Celebrities", []):
                        cel = item.get("Celebrity", {})
                        if cel.get("Name"):
                            all_celebs.append({
                                "Timestamp": item.get("Timestamp", 0),
                                "Name": cel["Name"],
                                "Confidence": round(cel.get("Confidence", 0), 2),
                                "Urls": cel.get("Urls", []),
                            })
                    next_token = resp.get("NextToken")
                return all_celebs

            if status == "FAILED":
                raise RuntimeError(
                    f"Celebrity recognition failed: {resp.get('StatusMessage', 'unknown')}"
                )
            interval = min(interval * 1.5, 30)

        raise TimeoutError("Celebrity recognition timed out")

    # Launch both jobs in parallel threads
    with ThreadPoolExecutor(max_workers=2) as pool:
        mod_future = pool.submit(timed_call, _moderate)
        cel_future = pool.submit(timed_call, _celebrity)
        mod = mod_future.result()
        cel = cel_future.result()

    return VideoModerationResult(
        row_index=row_index, video_url=video_url, video_duration_sec=duration,
        download_time_sec=dl.elapsed_seconds, transcode_time_sec=tc.elapsed_seconds,
        upload_time_sec=up.elapsed_seconds, moderation_time_sec=mod.elapsed_seconds,
        celebrity_time_sec=cel.elapsed_seconds, video_size_bytes=size,
        labels=mod.result or [], celebrities=cel.result or [],
        s3_key=s3_key,
        error=mod.error or cel.error or None,
    )
