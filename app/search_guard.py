r"""Blocked search terms configured by the administrator.

Unlike the content rules (which filter message text) and the global exclude
words (which remove matching messages from results), these entries block the
user's *search query* itself.  The guard is applied to bot, inline and public
API searches; the web admin console bypasses it so moderators can still audit
blocked content.

One entry per line, case-insensitive substring match by default:

    # comments and empty lines are ignored
    广告
    re:(?i)加\s*微信
    exact:某些完整查询

Prefixes:
    re:     regular expression (case-insensitive)
    exact:  the whole trimmed query must equal the value (case-insensitive)
"""

from __future__ import annotations

import re
import unicodedata


class BlockedSearchError(Exception):
    """Raised when a user search query matches an administrator block term."""

    def __init__(self, term: str) -> None:
        super().__init__("blocked search term")
        self.term = term


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value or "").strip().casefold()


def blocked_search_terms(raw: str | None) -> list[str]:
    terms: list[str] = []
    for line in (raw or "").splitlines():
        term = line.strip()
        if not term or term.startswith("#"):
            continue
        terms.append(term)
    return terms


def match_blocked_term(query: str, raw: str | None) -> str | None:
    """Return the first configured term matching the query, or None."""
    if not query:
        return None
    normalized_query = _normalize(query)
    if not normalized_query:
        return None
    for term in blocked_search_terms(raw):
        if term.lower().startswith("re:"):
            pattern = term[3:].strip()
            if not pattern:
                continue
            try:
                if re.search(pattern, query, re.IGNORECASE):
                    return term
            except re.error:
                continue
            continue
        if term.lower().startswith("exact:"):
            value = term[6:].strip()
            if value and _normalize(value) == normalized_query:
                return term
            continue
        if _normalize(term) in normalized_query:
            return term
    return None
