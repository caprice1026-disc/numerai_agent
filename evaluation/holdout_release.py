"""固定されたラベル公開時刻と、その根拠を照合する。"""

from datetime import date, datetime, timezone
import re


_EVIDENCE_REQUIRED = "holdout label release evidence is required"


def normalize_label_release(cohort, release) -> dict:
    """評価者が登録した公開時刻を UTC の正規形にして返す。"""
    if not isinstance(release, dict) or set(release) != {"available_at", "evidence_sha256"}:
        raise ValueError(_EVIDENCE_REQUIRED)
    timestamp, digest = release["available_at"], release["evidence_sha256"]
    if not isinstance(timestamp, str) or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(_EVIDENCE_REQUIRED)
    if not isinstance(cohort, dict):
        raise ValueError(_EVIDENCE_REQUIRED)
    label_end = cohort.get("label_end")
    try:
        last_label_day = date.fromisoformat(label_end)
        available = datetime.fromisoformat(timestamp[:-1] + "+00:00" if timestamp.endswith("Z") else timestamp)
        if available.utcoffset() is None:
            raise ValueError
        available = available.astimezone(timezone.utc)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(_EVIDENCE_REQUIRED) from exc
    if last_label_day.isoformat() != label_end or available.date() < last_label_day:
        raise ValueError(_EVIDENCE_REQUIRED)
    return {"available_at": available.isoformat(), "evidence_sha256": digest}


def _utc_now():
    return datetime.now(timezone.utc)


def require_label_release(cohort, release) -> None:
    """保存された公開時刻に到達していることを確認する。"""
    normalized = normalize_label_release(cohort, release)
    if normalized != release:
        raise ValueError(_EVIDENCE_REQUIRED)
    if _utc_now() < datetime.fromisoformat(normalized["available_at"]):
        raise ValueError("holdout labels are not available")
