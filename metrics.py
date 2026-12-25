"""Operational telemetry: one owner for the counters and the savings log.

Compression decisions, restores, cleanup and store usage are recorded here.
``snapshot()`` is the queryable surface over the process-scoped counters;
``record_compression()`` also appends rewrites to the durable JSONL savings log
from the same normalised record. There is one compression schema, not a second
log format that the counters cannot describe.

Per-process and best-effort by construction: every entry point catches its own
failure, because a metric is never worth a failed tool call.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import stat
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from . import impact

logger = logging.getLogger(__name__)

_SCOPE_NOTE = ("Counters cover this Hermes plugin-host process only; they reset on "
               "restart. The JSONL stats log is durable and retains rewritten "
               "results only.")

# Never follow a symlink planted at the stats path: appending JSON through one
# writes to whatever it points at.
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

# Canonical host labels for the durable logs. Known aliases are folded so one
# integration is one row; an unfamiliar value is kept only as a short label.
HOST_UNKNOWN = "unknown"
HOSTS = ("claude-code", "codex", "opencode", "openchamber", "hermes",
         "openclaw", "dsh", "mcp", "proxy", "cli", "sdk")
_HOST_ALIASES = {
    "claude": "claude-code",
    "claude_code": "claude-code",
    "claude-code": "claude-code",
    "claudecode": "claude-code",
    "codex": "codex",
    "codex-cli": "codex",
    "codex_cli": "codex",
    "opencode": "opencode",
    "openchamber": "openchamber",
    "open-chamber": "openchamber",
    "openchamber-desktop": "openchamber",
    "hermes": "hermes",
    "openclaw": "openclaw",
    "dsh": "dsh",
    "deepseek-harness": "dsh",
    "deepseek_harness": "dsh",
    "mcp": "mcp",
    "sutra-mcp": "mcp",
    "proxy": "proxy",
    "sutra-proxy": "proxy",
    "cli": "cli",
    "sutra-cli": "cli",
    "sdk": "sdk",
}
_HOST_CHARS = re.compile(r"[^a-z0-9._-]+")

_LOCK = threading.Lock()
_HOST_CONTEXT: ContextVar[str | None] = ContextVar("sutra_host", default=None)
_HOST_SCOPE_LOCK = threading.Lock()
_HOST_SCOPE_ENTRIES: list[dict[str, str | None]] = []
_HOST_ENV_BASE: str | None = None


def normalize_host(value: Any) -> str:
    """One canonical, bounded host label; missing or unusable values are unknown."""
    if value is None:
        return HOST_UNKNOWN
    label = _HOST_CHARS.sub("-", str(value).strip().lower())
    label = re.sub(r"-+", "-", label).strip("-._")[:32].strip("-._")
    if not label:
        return HOST_UNKNOWN
    return _HOST_ALIASES.get(label, label)


def current_host() -> str:
    """The host label for records written by this call."""
    scoped = _HOST_CONTEXT.get()
    if scoped:
        return normalize_host(scoped)
    return normalize_host(os.environ.get("SUTRA_HOST"))


@contextmanager
def host_scope(host: str):
    """Default the host for an in-process call without overriding the user.

    The record writers read :func:`current_host`, so a context variable carries
    the host across concurrent threads in one process. SUTRA_HOST is also set
    and restored while the scope is active for subprocesses and older readers;
    an explicit SUTRA_HOST in the environment always wins. Yields ``None``.
    """
    global _HOST_ENV_BASE
    with _HOST_SCOPE_LOCK:
        if not _HOST_SCOPE_ENTRIES:
            raw = os.environ.get("SUTRA_HOST")
            _HOST_ENV_BASE = raw if raw is not None and str(raw).strip() else None
        base = _HOST_ENV_BASE
        effective = normalize_host(base if base is not None else host)
        written = None
        if base is None:
            written = str(host)
            os.environ["SUTRA_HOST"] = written
        elif os.environ.get("SUTRA_HOST") != base:
            os.environ["SUTRA_HOST"] = base
        entry: dict[str, str | None] = {"written": written}
        _HOST_SCOPE_ENTRIES.append(entry)
    token = _HOST_CONTEXT.set(effective)
    try:
        yield None
    finally:
        _HOST_CONTEXT.reset(token)
        with _HOST_SCOPE_LOCK:
            try:
                _HOST_SCOPE_ENTRIES.remove(entry)
            except ValueError:
                pass
            active_default = next(
                (item["written"] for item in reversed(_HOST_SCOPE_ENTRIES)
                 if item["written"] is not None), None)
            if active_default is not None:
                os.environ["SUTRA_HOST"] = active_default
            elif _HOST_ENV_BASE is not None:
                os.environ["SUTRA_HOST"] = _HOST_ENV_BASE
            else:
                os.environ.pop("SUTRA_HOST", None)
            if not _HOST_SCOPE_ENTRIES:
                _HOST_ENV_BASE = None
_RESTORES: dict[str, int] = {}
_CLEANUP = {
    "runs": 0,
    "entries": 0,
    "bytes": 0,
    "expired": 0,
    "quota": 0,
    "orphans": 0,
    "temp": 0,
}
_COMPRESSION: dict[str, Any] = {
    "total": 0,
    "changed": 0,
    "unchanged": 0,
    "rules": {},
    "original_bytes": 0,
    "compressed_bytes": 0,
    "saved_bytes": 0,
    "omitted_bytes": 0,
    "partial": 0,
    "stored": 0,
    "fail_open": 0,
    "duration_ms_total": 0.0,
}
_REUSE: dict[str, int] = {
    "lookups": 0,
    "hits": 0,
    "skipped": 0,
    "suppressed_bytes": 0,
    "original_bytes": 0,
}
# Provider usage is observed, never controlled: these are the buckets the
# response reported, so a cache hit that did not happen cannot be counted here.
_PROVIDER: dict[str, int] = {
    "requests": 0,
    "reported": 0,
    "unreported": 0,
    "cached_requests": 0,
    "input_tokens": 0,
    "output_tokens": 0,
    "cache_read_tokens": 0,
    "cache_write_tokens": 0,
}
_USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens",
                 "cache_write_tokens")

# Request-stage rewrites are counted per mode, so the depth a mode reaches can
# be measured on real traffic instead of only on a fixture.
_PROMPT: dict[str, Any] = {
    "requests": 0,
    "rewritten": 0,
    "unchanged": 0,
    "original_bytes": 0,
    "trimmed_bytes": 0,
    "saved_bytes": 0,
    "by_mode": {},
}


def request_log_path(stats_path: str) -> str:
    """The request-stage log that sits beside the tool-result savings log."""
    stem, _ = os.path.splitext(str(stats_path))
    return stem + "-request.jsonl"


def _request_record(decision: Any, mode: str, session_id: str,
                    host: Any = None) -> dict[str, Any]:
    """One durable request-stage record; content-free by construction."""
    before = _token(getattr(decision, "bytes_before", 0))
    after = _token(getattr(decision, "bytes_after", 0))
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": str(mode or "unknown")[:24],
        "session": str(session_id or "")[:128],
        "host": (normalize_host(host) if host is not None else current_host()),
        "before": before,
        "after": after,
        "saved": max(0, before - after),
    }


def _append_request_record(path: str, record: dict[str, Any], *, limit: int = 0) -> None:
    """Append one rewrite to the durable request log, rotating at ``limit``."""
    target = request_log_path(path)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    _rotate_stats(target, int(limit or 0))
    payload = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _O_NOFOLLOW, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)


def record_request_rewrite(decision: Any, *, mode: str = "",
                           session_id: str = "", config: Any = None,
                           host: str | None = None) -> None:
    """Count one request-stage decision; append a rewrite to its durable log.

    The in-memory counters carry every decision, so the depth a mode reaches is
    visible while the process lives. The durable log keeps only the requests that
    were actually shortened, each with the host session that sent it, because
    that is what a later A/B run or ``sutra stats`` can attribute to a session it
    did not observe. Never raises."""
    try:
        changed = bool(getattr(decision, "changed", False))
        before = _token(getattr(decision, "bytes_before", 0))
        after = _token(getattr(decision, "bytes_after", 0))
        saved = max(0, before - after)
        name = str(mode or "unknown")[:24]
        with _LOCK:
            _PROMPT["requests"] += 1
            _PROMPT["rewritten" if changed else "unchanged"] += 1
            _PROMPT["original_bytes"] += before
            _PROMPT["trimmed_bytes"] += after
            _PROMPT["saved_bytes"] += saved
            row = _PROMPT["by_mode"].get(name)
            if row is None:
                row = {"requests": 0, "rewritten": 0, "saved_bytes": 0}
                _PROMPT["by_mode"][name] = row
            row["requests"] += 1
            row["rewritten"] += int(changed)
            row["saved_bytes"] += saved
        impact.record(request_samples=1, request_rewrites=int(changed),
                      request_before_bytes=before, request_after_bytes=after)
        path = getattr(config, "stats_path", "") if config is not None else ""
        if changed and path:
            _append_request_record(
                path, _request_record(
                    decision, mode, session_id,
                    host if host is not None else current_host()),
                limit=int(getattr(config, "stats_max_bytes", 0) or 0))
    except Exception:  # a metric must never break the request path
        logger.debug("sutra: could not record the request rewrite metric",
                     exc_info=True)


def _token(value: Any) -> int:
    """Read one reported token count without trusting its type."""
    if isinstance(value, bool) or value is None:
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def record_provider_usage(usage: Any) -> None:
    """Count one provider-reported usage summary, cache buckets included.

    The summary comes from the response the host already received, so this is
    observation only. A missing or malformed summary counts as unreported
    rather than as zero tokens, because "the provider did not say" and "the
    provider said zero" are different facts. Never raises.
    """
    try:
        if not isinstance(usage, dict) or not usage:
            with _LOCK:
                _PROVIDER["requests"] += 1
                _PROVIDER["unreported"] += 1
            impact.record(provider_samples=1, provider_reported=0)
            return
        counts = {name: _token(usage.get(name)) for name in _USAGE_FIELDS}
        with _LOCK:
            _PROVIDER["requests"] += 1
            _PROVIDER["reported"] += 1
            if counts["cache_read_tokens"] or counts["cache_write_tokens"]:
                _PROVIDER["cached_requests"] += 1
            for name, count in counts.items():
                _PROVIDER[name] += count
        impact.record(provider_samples=1, provider_reported=1, **{
            f"provider_{name}": counts[name] for name in _USAGE_FIELDS
            if name in usage
        })
    except Exception:  # a metric must never break the hook
        logger.debug("sutra: could not record the provider usage metric",
                     exc_info=True)


def _reason(response: dict[str, Any]) -> str:
    """Name one restore outcome for the counters.

    The response status is the primary signal; only the generic ``error``
    status needs its message inspected to separate a bad id from a bad range.
    """
    status = str(response.get("status") or "error")
    if status == "ok":
        return "ok"
    if status in {"not_found", "expired", "unavailable", "too_large", "denied"}:
        return status
    error = str(response.get("error") or "").lower()
    if "invalid id" in error or "missing required argument" in error:
        return "bad_id"
    if "range" in error:
        return "range"
    return "bad_request"


def record_restore(response: dict[str, Any]) -> None:
    """Count one restore response. Never raises."""
    try:
        reason = _reason(response)
        with _LOCK:
            _RESTORES[reason] = _RESTORES.get(reason, 0) + 1
        impact.record(restore_samples=1, restore_ok=int(reason == "ok"))
        if reason != "ok":
            logger.info("sutra: restore %s", reason)
    except Exception:  # a metric must never break the tool call
        logger.debug("sutra: could not record the restore metric", exc_info=True)


def record_reuse(result: str, *, suppressed_bytes: int = 0,
                 original_bytes: int = 0) -> None:
    """Count one exact-duplicate lookup. Never raises.

    ``skipped`` also covers a hit whose marker would be larger than the repeat
    it replaces: the index is real, but reusing it would not save context.
    """
    try:
        with _LOCK:
            _REUSE["lookups"] += 1
            if result == "hit":
                _REUSE["hits"] += 1
                _REUSE["suppressed_bytes"] += max(0, int(suppressed_bytes))
                _REUSE["original_bytes"] += max(0, int(original_bytes))
            else:
                _REUSE["skipped"] += 1
    except Exception:  # a metric must never break the tool call
        logger.debug("sutra: could not record the reuse metric", exc_info=True)


def record_cleanup(report: dict[str, int]) -> None:
    """Add one prune report to the cleanup totals. Never raises."""
    try:
        removed = sum(int(report.get(key, 0) or 0)
                      for key in ("expired", "quota", "orphans", "temp"))
        if removed <= 0:
            return
        freed = int(report.get("bytes", 0) or 0)
        with _LOCK:
            _CLEANUP["runs"] += 1
            _CLEANUP["entries"] += removed
            _CLEANUP["bytes"] += freed
            for key in ("expired", "quota", "orphans", "temp"):
                _CLEANUP[key] += int(report.get(key, 0) or 0)
        logger.info(
            "sutra: cleanup removed %d entries (%d bytes): %d expired, "
            "%d quota, %d orphan, %d temp",
            removed, freed, int(report.get("expired", 0) or 0),
            int(report.get("quota", 0) or 0), int(report.get("orphans", 0) or 0),
            int(report.get("temp", 0) or 0))
    except Exception:
        logger.debug("sutra: could not record the cleanup metric", exc_info=True)


def _rotate_stats(path: str, limit: int) -> None:
    """Keep one previous log once the current one reaches ``limit``."""
    if limit <= 0:
        return
    try:
        info = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_size < limit:
            return
        os.replace(path, path + ".1")
    except OSError:
        pass


def _compression_record(stats: dict[str, Any]) -> dict[str, Any]:
    """One durable record; this is the only definition of the JSONL schema."""
    original = max(0, int(stats.get("original_bytes") or 0))
    compressed = max(0, int(stats.get("compressed_bytes") or 0))
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "tool": str(stats.get("tool") or "")[:64],
        "rule": str(stats.get("rule") or "unknown")[:64],
        "host": (normalize_host(stats.get("host"))
                 if stats.get("host") is not None else current_host()),
        "changed": bool(stats.get("changed")),
        "original_bytes": original,
        "compressed_bytes": compressed,
        "saved_bytes": max(0, original - compressed),
        "omitted_bytes": max(0, int(stats.get("omitted_bytes") or 0)),
        "partial": bool(stats.get("partial")),
        "stored": bool(stats.get("stored")),
        "id": stats.get("id"),
        "duration_ms": stats.get("duration_ms"),
        "fail_open": bool(stats.get("fail_open")),
        "search_mode": str(stats.get("search_mode") or ""),
        "search_applied": str(stats.get("search_applied") or ""),
        "search_saved_bytes": max(0, int(stats.get("search_saved_bytes") or 0)),
    }


def _note_compression(record: dict[str, Any]) -> None:
    """Add one already-normalised compression record to the counters."""
    changed = bool(record["changed"])
    rule = str(record.get("rule") or "unknown")[:64]
    with _LOCK:
        _COMPRESSION["total"] += 1
        _COMPRESSION["changed"] += int(changed)
        _COMPRESSION["unchanged"] += int(not changed)
        _COMPRESSION["original_bytes"] += int(record["original_bytes"])
        _COMPRESSION["compressed_bytes"] += int(record["compressed_bytes"])
        _COMPRESSION["saved_bytes"] += int(record["saved_bytes"])
        _COMPRESSION["omitted_bytes"] += int(record["omitted_bytes"])
        _COMPRESSION["partial"] += int(bool(record["partial"]))
        _COMPRESSION["stored"] += int(bool(record["stored"]))
        _COMPRESSION["fail_open"] += int(bool(record["fail_open"]))
        _COMPRESSION["duration_ms_total"] += float(record.get("duration_ms") or 0)
        rules = _COMPRESSION["rules"]
        rules[rule] = rules.get(rule, 0) + 1


def record_compression(stats: dict[str, Any], cfg: Any) -> None:
    """Count one compression decision; append rewrites to the durable log.

    The in-memory counters and the durable log consume one normalised record;
    unchanged results stay in the counters because the log is a savings log.
    """
    try:
        record = _compression_record(stats)
    except Exception:  # a metric must never break the tool call
        logger.debug("sutra: could not normalise the compression metric", exc_info=True)
        return
    try:
        _note_compression(record)
    except Exception:
        logger.debug("sutra: could not count the compression metric", exc_info=True)
    if impact.is_active():
        duration = record.get("duration_ms")
        timing = {"tool_processing_us": int(duration * 1000)} if (
            isinstance(duration, (float, int)) and 0 <= duration <= 10**9
        ) else {}
        impact.record(tool_samples=1, tool_rewrites=int(record["changed"]),
                      tool_before_bytes=record["original_bytes"],
                      tool_after_bytes=record["compressed_bytes"],
                      tool_fail_open=int(record["fail_open"]), **timing)
    if not record["changed"]:
        return
    try:
        path = cfg.stats_path
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        _rotate_stats(path, int(cfg.stats_max_bytes))
        payload = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _O_NOFOLLOW, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
    except OSError:
        pass
    except Exception:
        logger.debug("sutra: could not append the compression record", exc_info=True)


def read_request_log(path: str) -> dict[str, Any]:
    """Aggregate the durable request-stage log (rewrites only, content-free)."""
    target = request_log_path(path)
    report: dict[str, Any] = {
        "path": target, "files": [], "records": 0, "before": 0, "after": 0,
        "saved": 0, "saved_pct": 0.0, "unreadable": 0, "first_at": "",
        "last_at": "", "by_mode": {}, "by_session": {}, "by_host": {},
    }
    for candidate in (target + ".1", target):
        try:
            with open(candidate, "rb") as handle:
                lines = handle.read().splitlines()
        except OSError:
            continue
        report["files"].append(candidate)
        for raw in lines:
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                report["unreadable"] += 1
                continue
            if not isinstance(record, dict):
                report["unreadable"] += 1
                continue
            try:
                before = max(0, int(record.get("before") or 0))
                after = max(0, int(record.get("after") or 0))
                saved = max(0, int(record.get("saved") or 0))
                mode = str(record.get("mode") or "unknown")[:24]
                session = str(record.get("session") or "")[:128]
                host = normalize_host(record.get("host"))
                at = str(record.get("at") or "")
            except (TypeError, ValueError):
                report["unreadable"] += 1
                continue
            report["records"] += 1
            report["before"] += before
            report["after"] += after
            report["saved"] += saved
            if at:
                report["first_at"] = report["first_at"] or at
                report["last_at"] = at
            for table, key in ((report["by_mode"], mode),
                               (report["by_session"], session),
                               (report["by_host"], host)):
                row = table.get(key)
                if row is None:
                    row = {"records": 0, "saved": 0}
                    table[key] = row
                row["records"] += 1
                row["saved"] += saved
    if report["before"] > 0:
        report["saved_pct"] = round(100 * report["saved"] / report["before"], 1)
    return report


def _percentile(values: list[float], fraction: float) -> float:
    """The value at ``fraction`` of a sorted copy, nearest rank.

    An operator reads one latency number per percentile, so nearest rank
    is used: interpolating would invent a latency between two observed
    rewrites.
    """
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(fraction * len(ordered))))
    return round(ordered[rank - 1], 2)


def read_savings_log(path: str) -> dict[str, Any]:
    """Aggregate the durable savings log written by :func:`record_compression`.

    The log holds rewritten results only, so ``records`` counts rewrites rather
    than every decision. Rotation keeps one previous file beside the current one
    and both are read, oldest first. A line that does not parse is counted in
    ``unreadable`` instead of raising: a half-written tail must still produce an
    honest number for the rest of the file.
    """
    report: dict[str, Any] = {
        "path": path,
        "files": [],
        "records": 0,
        "original_bytes": 0,
        "compressed_bytes": 0,
        "saved_bytes": 0,
        "saved_pct": 0.0,
        "omitted_bytes": 0,
        "partial": 0,
        "fail_open": 0,
        "unreadable": 0,
        "first_at": "",
        "last_at": "",
        "by_rule": {},
        "by_tool": {},
        "by_host": {},
        "duration_ms_p50": 0.0,
        "duration_ms_p95": 0.0,
        "duration_ms_samples": 0,
    }
    durations: list[float] = []
    for candidate in (path + ".1", path):
        try:
            with open(candidate, "rb") as handle:
                lines = handle.read().splitlines()
        except FileNotFoundError:
            continue
        except OSError:
            report["unreadable_files"] = report.get("unreadable_files", []) + [candidate]
            continue
        report["files"].append(candidate)
        for raw in lines:
            if not raw.strip():
                continue
            try:
                record = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                report["unreadable"] += 1
                continue
            if not isinstance(record, dict):
                report["unreadable"] += 1
                continue
            try:
                original, compressed, saved, omitted = (
                    max(0, int(record.get(name) or 0))
                    for name in ("original_bytes", "compressed_bytes",
                                 "saved_bytes", "omitted_bytes")
                )
                partial = int(bool(record.get("partial")))
                fail_open = int(bool(record.get("fail_open")))
            except (TypeError, ValueError):
                # Parsed JSON whose numbers are not numbers: the line cannot be
                # counted honestly, so it is one more unreadable record rather
                # than an exception out of a report.
                report["unreadable"] += 1
                continue
            report["records"] += 1
            report["original_bytes"] += original
            report["compressed_bytes"] += compressed
            report["saved_bytes"] += saved
            report["omitted_bytes"] += omitted
            report["partial"] += partial
            report["fail_open"] += fail_open
            spent = record.get("duration_ms")
            if spent is not None:
                try:
                    spent = float(spent)
                except (TypeError, ValueError):
                    spent = math.nan
                if math.isfinite(spent) and spent >= 0:
                    durations.append(spent)
            at = str(record.get("at") or "")
            if at:
                if not report["first_at"] or at < report["first_at"]:
                    report["first_at"] = at
                if at > report["last_at"]:
                    report["last_at"] = at
            for key, name in (("by_rule", "rule"), ("by_tool", "tool")):
                label = str(record.get(name) or "unknown")[:64]
                row = report[key].setdefault(label, {"records": 0, "saved_bytes": 0})
                row["records"] += 1
                row["saved_bytes"] += saved
            host = normalize_host(record.get("host"))
            row = report["by_host"].setdefault(host, {"records": 0, "saved_bytes": 0})
            row["records"] += 1
            row["saved_bytes"] += saved
    report["duration_ms_samples"] = len(durations)
    if durations:
        report["duration_ms_p50"] = _percentile(durations, 0.50)
        report["duration_ms_p95"] = _percentile(durations, 0.95)
    if report["original_bytes"] > 0:
        report["saved_pct"] = round(
            100.0 * report["saved_bytes"] / report["original_bytes"], 1)
    return report


def snapshot(store: Any = None) -> dict[str, Any]:
    """One process-scoped surface for compression, restores, cleanup and store size."""
    try:
        with _LOCK:
            restores = {"total": sum(_RESTORES.values()), **dict(_RESTORES)}
            cleanup = dict(_CLEANUP)
            compression = dict(_COMPRESSION)
            compression["rules"] = dict(_COMPRESSION["rules"])
            reuse = dict(_REUSE)
            provider = dict(_PROVIDER)
            prompt = dict(_PROMPT)
            prompt["by_mode"] = {name: dict(row)
                                 for name, row in _PROMPT["by_mode"].items()}
    except Exception:
        compression = {"total": 0, "changed": 0, "unchanged": 0, "rules": {},
                       "original_bytes": 0, "compressed_bytes": 0, "saved_bytes": 0,
                       "omitted_bytes": 0, "partial": 0, "stored": 0, "fail_open": 0,
                       "duration_ms_total": 0.0}
        return {"scope": "process", "scope_note": _SCOPE_NOTE,
                "compression": compression, "restores": {"total": 0},
                "cleanup": {}, "reuse": {}, "provider": {}, "prompt": {}}
    compression["duration_ms_total"] = round(float(compression["duration_ms_total"]), 2)
    data: dict[str, Any] = {
        "scope": "process",
        "scope_note": _SCOPE_NOTE,
        "restores": restores,
        "cleanup": cleanup,
        "compression": compression,
        "reuse": reuse,
        "provider": provider,
        "prompt": prompt,
    }
    if store is not None:
        try:
            entries, size = store.usage()
            data["store"] = {"entries": entries, "bytes": size,
                             "enabled": bool(store.config.enabled)}
        except Exception:
            data["store"] = {"entries": None, "bytes": None,
                             "enabled": bool(getattr(store.config, "enabled", False))}
    return data
