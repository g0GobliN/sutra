"""DeepSeek Harness host adapter for the A/B runner.

The arm is a *profile*, not a switch inside one profile: ``--arm on`` boots the
profile that loads the sutra host bundle, ``--arm off`` boots a profile that
does not. One session is ``dsh --profile <name> headless "<task>"`` — the
launcher flags come before the ``headless`` app, and the task workspace is the
process cwd, so the harness keys the session store by that path.

Usage is read from the harness' own session store, so the numbers are the ones
the provider reported, never a byte estimate:

~/.dsh/sessions/<encoded-cwd>/session-<uuid>/session.v4.jsonl.zstd

Each ``assistant/message`` event carries ``data.usage`` with
``inputTokens`` / ``outputTokens`` / ``totalTokens`` and, when the provider
served part of the prompt from its cache, ``cacheReadTokens``. Those are
**per-step deltas**, not running totals, so they are summed across events. In
the store, ``totalTokens`` is that step's prompt buckets plus its output
(``inputTokens + cacheReadTokens + outputTokens``), which is why it is not
summed here: ``total_prompt_tokens`` is derived from the same three buckets.
``cacheWriteTokens`` is added when the payload reports it, because a provider
that bills the write separately reports it as its own bucket; a provider that
folds it into ``inputTokens`` does not report the field, so the sum stays
honest either way.
The model is at ``data.message.source.model`` (``data.model`` is null).

The credential is not exported by default: the operator supplies it through
the environment before a live run. The adapter never reads or repeats the
key.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess

NAME = "dsh"
USAGE_SOURCE = "dsh-session-store"
BUNDLE = "dsh-sutra-host"

# The profile booted for each arm. ``sutra-verify`` loads the sutra host bundle
# through a ``link:`` dependency; ``sutra-control`` is the same base profile
# without it, so the two arms differ only in the package under test.
PROFILE_ON = "sutra-verify"
PROFILE_OFF = "sutra-control"

# ``--json`` ends with ``{"type":"final","sessionId":"session-..."}``; a plain
# headless run does not print a fresh id, so the store is the other authority.
SESSION_ID_RE = re.compile(r'"sessionId"\s*:\s*"([^"]+)"')

# A store directory is created at session start, but the file inside it may be
# written a moment later; two seconds of slack keeps a same-second launch from
# being missed without ever reaching back into an older session.
_START_SLACK_S = 2.0


def home(args) -> pathlib.Path:
    """Where the harness keeps its profiles and session stores."""
    explicit = getattr(args, "dsh_home", None)
    if explicit:
        return pathlib.Path(explicit).expanduser()
    return pathlib.Path(os.environ.get("DSH_HOME") or "~/.dsh").expanduser()


def profile(args, arm: str) -> str:
    """The harness profile this arm boots."""
    if arm == "on":
        return getattr(args, "dsh_profile_on", None) or PROFILE_ON
    return getattr(args, "dsh_profile_off", None) or PROFILE_OFF


def manifest(args, name: str) -> pathlib.Path:
    return home(args) / "profiles" / name / "package.json"


def _package(args, name: str) -> dict | None:
    """One profile manifest, or None when it is missing or not a JSON object."""
    try:
        package = json.loads(manifest(args, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return package if isinstance(package, dict) else None


def _declared_bundles(package: dict) -> list[str] | None:
    """The profile's installed bundle list (``dsh.profile.bundles``)."""
    section = package.get("dsh")
    profile_section = section.get("profile") if isinstance(section, dict) else None
    declared = (profile_section.get("bundles")
                if isinstance(profile_section, dict) else None)
    if not isinstance(declared, list):
        return None
    return [entry for entry in declared if isinstance(entry, str)]


def _dependencies(package: dict) -> dict | None:
    dependencies = package.get("dependencies")
    return dependencies if isinstance(dependencies, dict) else None


def profile_state(args, name: str) -> dict:
    """What one profile manifest says it will load, without starting anything.

    ``sutra_enabled`` is True when ``dsh-sutra-host`` appears in either the
    installed bundle list or ``dependencies``: the bundle list is what actually
    composes the profile, while a ``link:`` dependency is how the treatment
    profile points that bundle at a working tree. Neither present means False;
    an unreadable manifest means None, so the runner aborts instead of guessing.
    """
    package = _package(args, name)
    where = str(manifest(args, name))
    if package is None:
        return {"profile": name, "sutra_enabled": None, "manifest": where,
                "bundles": None, "link": None}
    bundles = _declared_bundles(package)
    dependencies = _dependencies(package)
    if bundles is None and dependencies is None:
        enabled = None
    else:
        enabled = (BUNDLE in (bundles or [])
                   or BUNDLE in (dependencies or {}))
    link = (dependencies or {}).get(BUNDLE)
    return {"profile": name, "sutra_enabled": enabled, "manifest": where,
            "bundles": bundles, "link": link if isinstance(link, str) else None}


def state(arm: str, args) -> dict:
    """The profile this arm boots and whether it loads the sutra bundle."""
    return profile_state(args, profile(args, arm))


def planned_state(arm: str, args) -> dict:
    """The arm as the profile manifest claims it; reads one file, starts nothing."""
    return state(arm, args)


def describe(state: dict) -> str:
    link = f" (link {state['link']})" if state.get("link") else ""
    return (f"dsh profile {state['profile']!r} loads {BUNDLE}="
            f"{state['sutra_enabled']}{link}")


def matches(state: dict, arm: str) -> bool | None:
    """Whether the profile that would be launched carries the arm it should.

    ``state`` is built from the same ``profile()`` the launch command uses, so
    an override that points an arm at the wrong profile surfaces here as a
    bundle mismatch rather than being assumed correct.
    """
    enabled = state.get("sutra_enabled")
    if enabled is None:
        return None
    return enabled == (arm == "on")


def unknown_hint(state: dict | None = None) -> str:
    name = (state or {}).get("profile") or "<profile>"
    where = (state or {}).get("manifest") or "its package.json"
    return (f"ABORT: could not read the harness profile {name!r}: {where} is "
            f"missing or unreadable. Install the bundle with `dsh plugin "
            f"--profile {name} add {BUNDLE}`, or point --dsh-profile-on / "
            "--dsh-profile-off at profiles that exist.")


def mismatch_hint(state: dict | None = None) -> str:
    name = (state or {}).get("profile") or "<profile>"
    return (f"ABORT: profile {name!r} does not load {BUNDLE} as --arm requires. "
            f"Fix it with `dsh plugin --profile {name} add|remove {BUNDLE}`; "
            "this runner records the arm, it does not change it.")


def arm_commands(arm: str, args) -> list[str]:
    name = profile(args, arm)
    return [f"dsh plugin --profile {name} "
            f"{'add' if arm == 'on' else 'remove'} {BUNDLE}",
            f"dsh --profile {name} --dump-config  # check {BUNDLE} is "
            f"{'present' if arm == 'on' else 'absent'}"]


def command(prompt: str, workspace: pathlib.Path, args, arm: str) -> list[str]:
    return ["dsh", "--profile", profile(args, arm), "headless", prompt]


def session_store_hint(args) -> str:
    return str(home(args) / "sessions" / "<encoded-cwd>" / "session-<uuid>"
               / "session.v4.jsonl.zstd")


def dry_run_note(args) -> str:
    """What an operator must fix before a live harness measurement is honest."""
    return (f"NOTE: treatment profile {PROFILE_ON!r} links {BUNDLE} from "
            "/tmp/sutra-bundle (and /tmp/sutra-dsh-lib -> the MAIN checkout); "
            f"control profile {PROFILE_OFF!r} loads neither. Both must point at "
            "this worktree before a live measurement, or the run measures the "
            "wrong tree. A live run also needs the provider key in the "
            "environment: `set -a; . ~/.hermes/.env; set +a`.")


def _encoded(workspace: pathlib.Path) -> str:
    """The harness' per-cwd session directory name.

    The store on disk names a group ``--<path with separators as dashes>--``
    (verified against ``~/.dsh/sessions/--home-goblin01-…--``). A literal dash
    in the path is indistinguishable from a separator under that scheme, so a
    mismatch is possible; callers treat a missing group as "scan every group"
    instead of assuming the encoding is exact.
    """
    text = str(workspace)
    _, sep, rest = text.partition(":")
    if sep and len(text) > 1 and text[1] == ":":
        text = rest
    return "--" + text.replace("\\", "/").strip("/").replace("/", "-") + "--"


def _store_files(entry: pathlib.Path) -> list[pathlib.Path]:
    """The session files in one store directory (``session.lock`` excluded)."""
    try:
        return [path for path in entry.glob("session.*.jsonl*") if path.is_file()]
    except OSError:
        return []


def _fresh_sessions(group: pathlib.Path, started_at: float) -> list[tuple[float, str]]:
    """Session ids under one cwd group whose store was written after the launch."""
    found: list[tuple[float, str]] = []
    try:
        entries = list(group.iterdir())
    except OSError:
        return found
    for entry in entries:
        if not entry.is_dir():
            continue
        stores = _store_files(entry)
        if not stores:
            continue
        try:
            modified = max(store.stat().st_mtime for store in stores)
        except OSError:
            continue
        if modified <= started_at:
            continue
        found.append((modified, entry.name))
    return found


def session_id(stdout: str, stderr: str, workspace: pathlib.Path,
               started_at: float, args) -> str | None:
    """The session this launch created.

    A ``--json`` run names it in the final event. A plain headless run does not
    print a fresh id, so the store is the authority: exactly one session
    directory in the workspace's own cwd group must have been modified after
    the launch started. Two candidates are ambiguous (a retry or the
    neighbouring arm) and no candidate means the store did not record the run;
    both return None rather than attributing another session's usage to this
    record.
    """
    match = SESSION_ID_RE.search((stdout or "") + "\n" + (stderr or ""))
    if match:
        return match.group(1)
    root = home(args) / "sessions"
    if not root.is_dir():
        return None
    preferred = root / _encoded(pathlib.Path(workspace))
    found = _fresh_sessions(preferred, started_at) if preferred.is_dir() else []
    if len(found) == 1:
        return found[0][1]
    # The encoded name is the harness' own scheme, not a documented contract; a
    # path whose literal dashes collide with separators can miss its group. One
    # fresh session anywhere in the store is still this launch; two are
    # ambiguous (a retry, a neighbouring arm) and none means nothing was
    # recorded, so only the unique case falls back.
    everywhere: list[tuple[float, str]] = []
    for group in root.iterdir():
        if group.is_dir():
            everywhere.extend(_fresh_sessions(group, started_at))
    if len(everywhere) != 1:
        return None
    return everywhere[0][1]


def session_path(session_id: str | None, args) -> pathlib.Path | None:
    """The newest store file for one session id, found across the cwd groups."""
    if not session_id:
        return None
    root = home(args) / "sessions"
    if not root.is_dir():
        return None
    candidates: list[pathlib.Path] = []
    try:
        groups = [entry for entry in root.iterdir() if entry.is_dir()]
    except OSError:
        return None
    for group in groups:
        entry = group / session_id
        if entry.is_dir():
            candidates.extend(_store_files(entry))
    if not candidates:
        return None
    try:
        return max(candidates, key=lambda path: path.stat().st_mtime)
    except OSError:
        return None


def _decompress(path: pathlib.Path) -> str | None:
    """The store's bytes: the ``zstandard`` module when present, else ``zstd``."""
    if path.suffix != ".zstd":
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    try:
        import zstandard  # type: ignore[import-not-found]
    except ImportError:
        zstandard = None
    if zstandard is not None:
        try:
            with path.open("rb") as handle:
                reader = zstandard.ZstdDecompressor().stream_reader(handle)
                with reader:
                    return reader.read().decode("utf-8", "replace")
        except Exception:
            return None
    binary = "/usr/bin/zstd" if os.path.exists("/usr/bin/zstd") else shutil.which("zstd")
    if not binary:
        return None
    try:
        proc = subprocess.run([binary, "-dc", "--", str(path)],
                              capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace")


def _events(session_id: str | None, args) -> list[dict] | None:
    """Every JSON event in one session store; None when it cannot be read."""
    path = session_path(session_id, args)
    if path is None:
        return None
    text = _decompress(path)
    if text is None:
        return None
    events: list[dict] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _number(payload: dict, *names: str) -> int | None:
    """One usage counter, tolerating camelCase and snake_case writers."""
    lowered = {str(key).lower(): value for key, value in payload.items()}
    for name in names:
        value = lowered.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        return int(value)
    return None


def parse_usage(text: str) -> tuple[dict | None, str]:
    """Provider usage summed over one store's assistant messages.

    Returns ``(usage, reason)``; a store with no reported usage yields
    ``(None, reason)`` so the caller can record *why* it is unreported instead
    of writing a zero that looks measured.
    """
    calls = 0
    input_tokens = output_tokens = cache_read = cache_write = 0
    models: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "assistant/message":
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        reported = data.get("usage")
        if not isinstance(reported, dict):
            continue
        calls += 1
        input_tokens += _number(reported, "inputtokens", "input_tokens") or 0
        output_tokens += _number(reported, "outputtokens", "output_tokens") or 0
        cache_read += _number(reported, "cachereadtokens", "cache_read_tokens") or 0
        cache_write += _number(reported, "cachewritetokens", "cache_write_tokens") or 0
        message = data.get("message")
        model = message.get("source", {}).get("model") if isinstance(message, dict) else None
        if isinstance(model, str) and model not in models:
            models.append(model)
    if not calls:
        return None, "no assistant/message event carried data.usage"
    total = {
        "model": models[0] if models else None,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        # A prompt is paid for in three buckets: ``input_tokens`` is only the
        # part the provider could not serve from cache, so reporting it alone
        # would let a smaller uncached remainder look like a smaller prompt.
        "total_prompt_tokens": input_tokens + cache_read + cache_write,
        "api_call_count": calls,
        "estimated_cost_usd": None,
        "actual_cost_usd": None,
    }
    return ({"total": dict(total), "main_task": dict(total),
             "rows": [dict(total)], "source": USAGE_SOURCE}, "")


def usage(session_id: str | None, args) -> dict | None:
    """Provider-reported usage for the session, or None when unreported."""
    path = session_path(session_id, args)
    if path is None:
        return None
    text = _decompress(path)
    if text is None:
        return None
    return parse_usage(text)[0]


def usage_reason(session_id: str | None, args) -> str:
    """Why ``usage()`` is None, for the run record."""
    if not session_id:
        return "no session id was discovered after the launch"
    path = session_path(session_id, args)
    if path is None:
        return "the session store file was not found"
    text = _decompress(path)
    if text is None:
        return "the session store could not be decompressed"
    return parse_usage(text)[1] or "unknown"


def tool_calls(session_id: str | None, args) -> int | None:
    """Tool calls recorded in the store; None when the store cannot be read."""
    events = _events(session_id, args)
    if events is None:
        return None
    return sum(1 for event in events if event.get("type") == "tool/call")


def _result_text(data: dict) -> str:
    """The text of one ``tool/result`` payload, flattened for marker scanning."""
    message = data.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    parts: list[str] = []
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
    if parts:
        return "\n".join(parts)
    try:
        return json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError):
        return ""


def evidence(session_id: str | None, args) -> dict | None:
    """SUTRA markers and restore calls seen in the store's tool events.

    The session store is the only durable transcript of what the model was
    shown, so a ``[sutra:`` marker in a ``tool/result`` is direct evidence that
    the treatment rewrote that tool result. None means the store could not be
    read; an empty store is not an error and yields zero counts.
    """
    events = _events(session_id, args)
    if events is None:
        return None
    tool_results = 0
    with_marker = 0
    restore_calls = 0
    for event in events:
        kind = event.get("type")
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        if kind == "tool/result":
            tool_results += 1
            if "[sutra:" in _result_text(data):
                with_marker += 1
        elif kind == "tool/call" and data.get("name") == "sutra_restore":
            restore_calls += 1
    return {"tool_results": tool_results,
            "tool_results_with_marker": with_marker,
            "restore_calls": restore_calls,
            "marker_scan": "session-jsonl-text"}
