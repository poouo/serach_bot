"""Admin-defined content rules applied while ingesting and browsing messages.

Two actions are supported:

* reject - matching messages are not stored at all (and removed when rules are
  applied retroactively)
* hide   - matching messages are stored but flagged hidden, so they never show
  up in search results; admins can still see them in the content manager

Rules can be plain keywords (case-insensitive substring) or regular
expressions. The compiled rule set is cached briefly so the crawler does not
hit PostgreSQL for every message.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

RULES_CACHE_TTL = 5.0


@dataclass(slots=True)
class FilterVerdict:
    action: str | None = None
    rule_ids: list[int] = field(default_factory=list)

    @property
    def rejected(self) -> bool:
        return self.action == "reject"

    @property
    def hidden(self) -> bool:
        return self.action == "hide"


@dataclass(slots=True)
class CompiledRule:
    id: int
    pattern: str
    match_type: str
    action: str
    regex: re.Pattern[str] | None = None
    keywords: tuple[str, ...] = ()


class ContentFilter:
    def __init__(self, repo, *, ttl: float = RULES_CACHE_TTL) -> None:
        self._repo = repo
        self._ttl = max(1.0, float(ttl))
        self._lock = threading.Lock()
        self._rules: list[CompiledRule] = []
        self._loaded_at = 0.0

    # ------------------------------------------------------------------ rules

    def _compile(self, rows: Iterable[dict[str, Any]]) -> list[CompiledRule]:
        compiled: list[CompiledRule] = []
        for row in rows:
            pattern = str(row.get("pattern") or "")
            if not pattern:
                continue
            match_type = str(row.get("match_type") or "keyword").lower()
            regex = None
            keywords: tuple[str, ...] = ()
            if match_type == "regex":
                try:
                    regex = re.compile(pattern, re.IGNORECASE)
                except re.error:
                    continue
            else:
                # The admin UI documents '|' as an OR separator for keyword
                # rules. Split here so one rule can hold e.g. "广告|推广|加微信".
                keywords = tuple(
                    part.strip().lower() for part in pattern.split("|") if part.strip()
                )
                if not keywords:
                    continue
            compiled.append(
                CompiledRule(
                    id=int(row["id"]),
                    pattern=pattern,
                    match_type=match_type,
                    action=str(row.get("action") or "reject").lower(),
                    regex=regex,
                    keywords=keywords,
                )
            )
        # Reject rules win over hide rules when both match.
        compiled.sort(key=lambda rule: 0 if rule.action == "reject" else 1)
        return compiled

    def rules(self, *, force: bool = False) -> list[CompiledRule]:
        now = time.monotonic()
        with self._lock:
            if force or not self._rules or now - self._loaded_at > self._ttl:
                rows = self._repo.content_rules.list(enabled_only=True)
                self._rules = self._compile(rows)
                self._loaded_at = now
            return list(self._rules)

    def invalidate(self) -> None:
        with self._lock:
            self._rules = []
            self._loaded_at = 0.0

    # ------------------------------------------------------------------ match

    def check(self, text: str, link_title: str = "", link_description: str = "") -> FilterVerdict:
        rules = self.rules()
        if not rules:
            return FilterVerdict()
        haystack = "\n".join(part for part in (text or "", link_title or "", link_description or "") if part)
        if not haystack:
            return FilterVerdict()
        lowered = haystack.lower()
        verdict = FilterVerdict()
        for rule in rules:
            if rule.regex is not None:
                matched = bool(rule.regex.search(haystack))
            else:
                matched = any(keyword in lowered for keyword in rule.keywords)
            if not matched:
                continue
            if rule.action == "reject":
                verdict.action = "reject"
                verdict.rule_ids.append(rule.id)
                return verdict
            if verdict.action is None:
                verdict.action = "hide"
            verdict.rule_ids.append(rule.id)
        return verdict

    def matches_any(self, text: str) -> bool:
        return self.check(text).action is not None
