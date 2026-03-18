"""AWS content moderation configuration and client factory."""

import os

import boto3

AWS_REGION = "us-east-1"
S3_BUCKET = "general-demo-1"
S3_PREFIX = "baidu-wizstar-content-moderation/"

COMPREHEND_MAX_SEGMENT_BYTES = 1000
COMPREHEND_MAX_SEGMENTS_PER_CALL = 10

VIDEO_POLL_INTERVAL = 5
VIDEO_POLL_MAX_ATTEMPTS = 120

MEDIA_DOWNLOAD_TIMEOUT = 60

# Concurrency: max parallel workers per moderation type (env var override, 1 = sequential)
CONCURRENCY_TEXT = int(os.environ.get("CONCURRENCY_TEXT", "8"))
CONCURRENCY_IMAGE = int(os.environ.get("CONCURRENCY_IMAGE", "4"))
CONCURRENCY_VIDEO = int(os.environ.get("CONCURRENCY_VIDEO", "2"))

# Which categories to run: comma-separated "text,image,video" or "all" (default)
_raw_categories = os.environ.get("RUN_CATEGORIES", "all").strip().lower()
RUN_CATEGORIES: set[str] = (
    {"text", "image", "video"}
    if _raw_categories in ("all", "")
    else {c.strip() for c in _raw_categories.split(",") if c.strip()}
)


def create_aws_clients() -> dict:
    """Create and return AWS service clients."""
    session = boto3.Session(region_name=AWS_REGION)
    return {
        "translate": session.client("translate"),
        "comprehend": session.client("comprehend"),
        "rekognition": session.client("rekognition"),
        "s3": session.client("s3"),
    }
