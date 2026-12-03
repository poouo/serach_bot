"""Normalized content fingerprints and batch duplicate cleanup.

Exact search-result dedupe lives in SQL; this module is for storage-level
cleanup. It normalizes only harmless formatting differences (Unicode NFKC,
zero-width characters and repeated whitespace) and never strips words, links or
punctuation, so posts with different visible content keep separate.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
WHITESPACE_RE = re.compile(r"\s+")


def normalize_content(text: str | None) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = ZERO_WIDTH_RE.sub("", value)
    return WHITESPACE_RE.sub(" ", value).strip()


def content_fingerprint(text: str | None) -> str:
    normalized = normalize_content(text)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def content_length(text: str | None) -> int:
    return len(normalize_content(text))


def apply_existing_dedupe(
    db,
    *,
    delete_duplicates: bool = False,
    cross_channel_only: bool = True,
    min_chars: int = 20,
) -> dict[str, int]:
    """Backfill fingerprints and hide/delete duplicate rows in id order.

    Keeping the oldest row as canonical preserves crawl history. With
    cross_channel_only duplicates in the same channel are left alone; only
    copies found in another channel are hidden/deleted.
    """
    min_chars = max(1, int(min_chars))
    seen: dict[str, dict[str, object]] = {}
    stats = {
        "scanned": 0,
        "fingerprinted": 0,
        "duplicates": 0,
        "hidden": 0,
        "deleted": 0,
    }
    last_id = 0
    while True:
        rows = db.query(
            "SELECT id, channel_id, text, dedupe_key FROM messages WHERE id > ? "
            "ORDER BY id ASC LIMIT 500",
            (last_id,),
        )
        if not rows:
            break
        for row in rows:
            last_id = int(row["id"])
            stats["scanned"] += 1
            text = str(row.get("text") or "")
            key = content_fingerprint(text)
            if key and row.get("dedupe_key") != key:
                db.execute("UPDATE messages SET dedupe_key = ? WHERE id = ?", (key, last_id))
                stats["fingerprinted"] += 1
            if row.get("hidden"):
                continue
            if not key or content_length(text) < min_chars:
                continue
            canonical = seen.get(key)
            if canonical is None:
                seen[key] = {"id": last_id, "channel_id": int(row["channel_id"])}
                continue
            if cross_channel_only and int(row["channel_id"]) == int(canonical["channel_id"]):
                continue
            stats["duplicates"] += 1
            if delete_duplicates:
                db.execute("DELETE FROM messages WHERE id = ?", (last_id,))
                stats["deleted"] += 1
            else:
                db.execute(
                    "UPDATE messages SET hidden = 1, duplicate_of = ? "
                    "WHERE id = ? AND (hidden = 0 OR duplicate_of IS DISTINCT FROM ?)",
                    (canonical["id"], last_id, canonical["id"]),
                )
                stats["hidden"] += 1
    if stats["deleted"]:
        db.execute(
            "UPDATE channels SET message_count = "
            "(SELECT COUNT(*) FROM messages WHERE channel_id = channels.id)"
        )
    return stats
