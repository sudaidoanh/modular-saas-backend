from __future__ import annotations

from pathlib import PurePosixPath

from app.shared_kernel.domain.exceptions import ValidationError

MAX_CSV_BYTES = 5 * 1024 * 1024  # 5 MiB


def _sanitize_csv_filename(filename: str | None) -> str:
    normalized = (filename or "").replace("\\", "/").replace("\x00", "").strip()
    basename = PurePosixPath(normalized).name.strip() if normalized else ""
    if not basename or basename in {".", ".."}:
        return "products.csv"
    return basename


def validate_csv_upload(raw_csv: bytes, filename: str | None) -> tuple[bytes, str]:
    if not raw_csv:
        raise ValidationError("Uploaded CSV file is empty")
    if len(raw_csv) > MAX_CSV_BYTES:
        raise ValidationError(f"Uploaded CSV exceeds maximum size of {MAX_CSV_BYTES} bytes")
    try:
        raw_csv.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError("Uploaded CSV must be valid UTF-8 text") from exc
    return raw_csv, _sanitize_csv_filename(filename)
