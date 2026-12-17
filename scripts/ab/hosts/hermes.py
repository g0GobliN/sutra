"""Hermes host adapter for the A/B runner.

This is the reference host and the behaviour here is the runner's original
behaviour, moved behind the host seam without edits: the arm is read from
``hermes plugins list``, the session is ``hermes chat -q`` and provider usage
comes from ``session_model_usage`` in ``~/.hermes/state.db`` — the same rows
Hermes itself bills from.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import re
import sqlite3
import subprocess

LOG = logging.getLogger(__name__)

NAME = "hermes"
USAGE_SOURCE = "hermes-session-store"

HERMES_STATE = pathlib.Path.home() / ".hermes/state.db"
# ``hermes chat -q`` prints ``session_id: local-...``; the older
# interactive form prints ``Session: ...``. Both name the same row.
SESSION_RE = re.compile(r"(?:session_id|Session):\s+(\S+)")

# The host probe is a full CLI start. `hermes plugins list` measured 26.6 s on
# one run and 44.5 s on a later loaded one, so 120 s leaves over 2x headroom over
# the slowest observed while still bounding a hung CLI. A dry run never probes;
# `plugin_state()` accepts a tighter timeout for callers that need one.
HOST_PROBE_TIMEOUT_S = 120.0


def plugin_state(timeout: float = HOST_PROBE_TIMEOUT_S) -> dict:
    """The operator-set arm, read from Hermes itself, within `timeout`."""
    try:
        out = subprocess.run(["hermes", "plugins", "list"], capture_output=True,
                             text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return {"sutra_installed": None, "sutra_enabled": None}
    row = next((line for line in out.splitlines()
                if line.strip().startswith("│ sutra")), "")
    cells = [c.strip() for c in row.split("│")]
    status = cells[2] if len(cells) > 2 else ""
    if status not in ("enabled", "disabled"):
        return {"sutra_installed": bool(row), "sutra_enabled": None}
    return {"sutra_installed": True, "sutra_enabled": status == "enabled"}

def session_usage(session_id: str) -> dict | None:
    """Provider-reported usage for the session: the total over every recorded
    row (that is what the provider billed) plus the main-task row on its own,
    so auxiliary calls (title generation) are visible rather than hidden."""
    if not HERMES_STATE.exists() or not session_id:
        return None
    try:
        db = sqlite3.connect(f"file:{HERMES_STATE}?mode=ro", uri=True)
        rows = db.execute(
            "SELECT task, model, input_tokens, output_tokens, cache_read_tokens, "
            "cache_write_tokens, api_call_count, estimated_cost_usd, "
            "actual_cost_usd, cost_status FROM session_model_usage "
            "WHERE session_id = ?", (session_id,)).fetchall()
        db.close()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    keys = ("task", "model", "input_tokens", "output_tokens", "cache_read_tokens",
            "cache_write_tokens", "api_call_count", "estimated_cost_usd",
            "actual_cost_usd", "cost_status")

    def total(selected):
        out = {"model": selected[0][1] if selected else None,
               "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
               "cache_write_tokens": 0, "api_call_count": 0,
               "estimated_cost_usd": 0.0, "actual_cost_usd": 0.0}
        for row in selected:
            for key in out:
                if key == "model":
                    continue
                if isinstance(out[key], float):
                    out[key] += float(row[keys.index(key)] or 0)
                else:
                    out[key] += int(row[keys.index(key)] or 0)
        # A prompt is paid for in three buckets, and ``input_tokens`` counts
        # only the part the provider could not serve from its cache. Reporting
        # that number alone lets a smaller uncached remainder look like a
        # smaller prompt, so the total is stated explicitly.
        out["total_prompt_tokens"] = int(out["input_tokens"]
                                         + out["cache_read_tokens"]
                                         + out["cache_write_tokens"])
        return out

    main = [row for row in rows if not row[0]] or rows
    return {"total": total(rows), "main_task": total(main),
            "rows": [dict(zip(keys, row)) for row in rows],
            "source": USAGE_SOURCE}

def _restore_status(content: str) -> str:
    """The status of one sutra_restore tool result; the Tool Search bridge may
    deliver it bare or wrapped in a batch array."""
    if content.lstrip().startswith("[hermes note:"):
        return "deduplicated-by-host"
    try:
        parsed = json.loads(content)
    except ValueError:
        return "unparseable"
    if isinstance(parsed, list):
        parsed = next((entry.get("result", entry) for entry in parsed
                       if isinstance(entry, dict)
                       and entry.get("name") in ("sutra_restore", "tool_call")),
                      None)
    if isinstance(parsed, dict):
        return str(parsed.get("status") or "no-status")
    return "unparseable"

def _request_log_path() -> pathlib.Path:
    """The request-stage log beside the configured savings log."""
    stats = pathlib.Path(os.environ.get("SUTRA_STATS_FILE")
                         or pathlib.Path.home() / ".hermes" / "cache" / "sutra-stats.jsonl")
    return stats.with_name(stats.stem + "-request.jsonl")

def _same_session(recorded, session: str) -> bool:
    """A record's session id, tolerating ids an older writer shortened to 64 characters."""
    if not recorded:
        return False
    recorded = str(recorded)
    return recorded == session or (len(recorded) >= 64 and session.startswith(recorded))

def session_request_evidence(session_id: str) -> dict:
    """Request-stage rewrites the durable log attributes to this session."""
    evidence = {"request_rewrites": 0, "request_saved_bytes": 0, "request_modes": []}
    if not session_id:
        return evidence
    path = _request_log_path()
    for candidate in (path.with_name(path.name + ".1"), path):
        try:
            lines = candidate.read_bytes().splitlines()
        except OSError:
            continue
        for raw in lines:
            try:
                record = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(record, dict) or not _same_session(record.get("session"), session_id):
                continue
            evidence["request_rewrites"] += 1
            evidence["request_saved_bytes"] += max(0, int(record.get("saved") or 0))
            mode = str(record.get("mode") or "")
            if mode and mode not in evidence["request_modes"]:
                evidence["request_modes"].append(mode)
    return evidence

def session_sutra_evidence(session_id: str | None, args=None) -> dict:
    """Markers seen by the model, sutra_restore calls and request rewrites.

    The messages table records the serving tool in ``tool_name``; assistant
    ``content`` does not carry the tool call, so the tool rows are the source.
    The request log is where a rewrite appears, because a trimmed request never
    reaches the session store: the transcript keeps the full tool result.
    """
    evidence = {"tool_results_with_marker": 0, "restore_calls": 0,
                "restore_statuses": []}
    if not HERMES_STATE.exists() or not session_id:
        return evidence
    try:
        db = sqlite3.connect(f"file:{HERMES_STATE}?mode=ro", uri=True)
        for tool_name, content in db.execute(
                "SELECT tool_name, content FROM messages "
                "WHERE session_id = ? AND role = 'tool'", (session_id,)):
            if not isinstance(content, str):
                continue
            if tool_name == "sutra_restore":
                evidence["restore_calls"] += 1
                evidence["restore_statuses"].append(_restore_status(content))
            elif "[sutra:" in content:
                evidence["tool_results_with_marker"] += 1
        db.close()
    except sqlite3.Error as exc:
        LOG.debug("session evidence unavailable for %s: %s", session_id, exc)
    evidence.update(session_request_evidence(session_id))
    return evidence

def session_tool_calls(session_id: str | None, args=None) -> int:
    """Best-effort count of tool-calling assistant messages for the session.

    ``args`` is ignored: it exists so every host adapter answers the runner's
    uniform ``tool_calls(session_id, args)`` seam.

    Hermes records the served tool in ``tool_name`` on tool rows; a nonzero
    ``tool_name`` on an assistant row marks a tool-calling turn. Returns 0 when
    the store is unavailable so a missing provider never fails a run.
    """
    if not HERMES_STATE.exists() or not session_id:
        return 0
    try:
        db = sqlite3.connect(f"file:{HERMES_STATE}?mode=ro", uri=True)
        row = db.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id = ? AND role = 'assistant' "
            "AND tool_name IS NOT NULL AND tool_name != ''", (session_id,)).fetchone()
        db.close()
        return int(row[0] or 0)
    except sqlite3.Error:
        return 0


# --- the host seam ----------------------------------------------------------
def state(arm: str, args) -> dict:
    """The operator-set arm, read from Hermes itself.

    Inside the runner the probe is reached through its ``host_probe`` hook
    (``run.plugin_state``), which is the function the runner's own tests
    replace to prove the probe is bounded.
    """
    probe = getattr(args, "host_probe", None) or plugin_state
    return probe(getattr(args, "probe_timeout", HOST_PROBE_TIMEOUT_S))


def planned_state(arm: str, args) -> dict:
    """What the arm *would* be, without starting the host.

    A dry run prints this instead of probing: the probe is a full CLI start, so
    a dry run that ran it would wait on the very thing it is meant to plan.
    """
    return {"sutra_installed": None, "sutra_enabled": None}


def describe(state: dict) -> str:
    return (f"hermes reports sutra_installed={state['sutra_installed']} "
            f"sutra_enabled={state['sutra_enabled']}")


def matches(state: dict, arm: str) -> bool | None:
    enabled = state.get("sutra_enabled")
    if enabled is None:
        return None
    return enabled == (arm == "on")


def unknown_hint(state: dict | None = None) -> str:
    return ("ABORT: could not read the live plugin state: the `hermes plugins "
            "list` probe failed or timed out. Set the arm explicitly and re-run.")


def mismatch_hint(state: dict | None = None) -> str:
    return ("ABORT: the live plugin state does not match --arm. Set it with "
            "'hermes plugins disable/enable sutra' and restart the gateway "
            "first; this runner records the state, it does not guess it.")


def arm_commands(arm: str, args) -> list[str]:
    if arm == "on":
        return ["hermes plugins enable sutra", "hermes gateway restart --yes"]
    return ["hermes plugins disable sutra", "hermes gateway restart --yes"]


def command(prompt: str, workspace: pathlib.Path, args, arm: str) -> list[str]:
    return ["hermes", "chat", "-q", prompt, "--oneshot", "-Q", "--yolo",
            "--max-turns", "12", "--in", str(workspace)]


def session_id(stdout: str, stderr: str, workspace: pathlib.Path,
               started_at: float, args) -> str | None:
    """``hermes chat -q`` prints the session id on either stream."""
    match = SESSION_RE.search((stdout or "") + "\n" + (stderr or ""))
    return match.group(1) if match else None


def session_store_hint(args) -> str:
    return f"{HERMES_STATE} (table session_model_usage)"


def usage(session_id: str | None, args) -> dict | None:
    return session_usage(session_id) if session_id else None


# The uniform seam the runner dispatches through; the historical names above
# stay because tests and older records read them from the runner module.
tool_calls = session_tool_calls
evidence = session_sutra_evidence
