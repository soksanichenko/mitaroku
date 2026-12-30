"""Limits of the import pipeline."""

from datetime import timedelta

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_ROWS = 50_000
MAX_JOBS_PER_DAY = 5
RETENTION = timedelta(days=7)
STALE_AFTER = timedelta(hours=2)
CHUNK_TITLES = 25
CHUNK_SECONDS = 60
MAX_CONSECUTIVE_FAILURES = 5
REPORT_LIST_CAP = 200
