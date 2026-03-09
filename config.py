"""AWS content moderation configuration and client factory."""

import boto3

AWS_REGION = "us-east-1"
S3_BUCKET = "general-demo-1"
S3_PREFIX = "baidu-wizstar-content-moderation/"

COMPREHEND_MAX_SEGMENT_BYTES = 1000
COMPREHEND_MAX_SEGMENTS_PER_CALL = 10

VIDEO_POLL_INTERVAL = 5
VIDEO_POLL_MAX_ATTEMPTS = 120

MEDIA_DOWNLOAD_TIMEOUT = 60


def create_aws_clients() -> dict:
    """Create and return AWS service clients."""
    session = boto3.Session(region_name=AWS_REGION)
    return {
        "translate": session.client("translate"),
        "comprehend": session.client("comprehend"),
        "rekognition": session.client("rekognition"),
        "s3": session.client("s3"),
    }
