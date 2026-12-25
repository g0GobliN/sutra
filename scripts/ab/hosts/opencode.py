"""OpenCode host adapter for the A/B runner.

OpenCode has no plugin switch on its command line: the effective arm is
whether SUTRA will be loaded, which is whether the auto-discovered plugin file
``plugins/sutra.js`` beside the OpenCode config
(``~/.config/opencode/opencode.jsonc`` unless overridden) exists. Current
OpenCode rejects a file path in the top-level ``plugin`` array
(``configured plugin path must be a directory``) and loads the discovered file
instead, so a legacy SUTRA array entry is removed rather than treated as an
arm. ``--arm on`` requires the discovered file, ``--arm off`` requires it
absent; the config and directory are read, never guessed. :func:`set_arm`
removes legacy SUTRA array entries and moves the auto-discovered file to a
non-scanned backup beside the config (``sutra.js.disabled``), restoring it
when ``on`` is requested again.

One session is::

    env OPENCODE_DB=<db> opencode run -m <provider/model> --print-logs <task>

The command names the usage database explicitly, so the store the adapter
reads afterwards is the store the session wrote; the task workspace is the
process cwd, which OpenCode records on the session row. ``run`` prints a
``session: ses_...`` banner, which is the first source of the session id; when
the banner is missing the newest session row created after the launch in that
workspace is used, and only when it is unique.

Usage comes from OpenCode's own SQLite store, so the numbers are the ones the
provider reported. The CLI writes the v1 schema::

    session(id, title, directory, time_created, time_updated)
    message(id, session_id, time_created, time_updated, data)
    part(id, message_id, session_id, time_created, time_updated, data)

``message.data`` is JSON and assistant rows carry
``data["tokens"] = {input, output, reasoning, cache: {read, write}}`` plus
``modelID`` and ``providerID``. Those counters are per message (one model
response), so they are summed across the session's assistant messages.
``total_prompt_tokens`` is derived as ``input + cache.read + cache.write``,
which is the same three-bucket definition the other hosts report: ``input``
alone is only the part the provider could not serve from its cache.

``part.data`` is JSON too, with ``type == "tool"`` rows naming ``tool`` and
carrying the result under ``state.output`` (or a ``state.content`` text list).
Those rows give the tool-call count and the SUTRA marker / ``sutra_restore``
evidence without parsing the transcript. The OpenCode plugin hardcodes
``HERMES_HOME=/home/user/.sutra``, so its compression log is
``~/.sutra/cache/sutra-stats.jsonl``; the evidence block reads rows whose
``at`` falls inside the session's time window as a cross-check, and says so.

The database is read as a consistent in-memory copy (SQLite's own backup API
over a read-only connection), never written. The provider key is not read by
this adapter: the operator supplies it through the environment before a live
run.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import shlex
import sqlite3
import sys
import tempfile
import urllib.parse
import urllib.request

NAME = "opencode"
USAGE_SOURCE = "opencode-session-store"

# The provider/model id OpenCode is launched with. It is OpenCode's own
# ``<provider>/<model>`` spelling, which is what the verified one-shot run used.
DEFAULT_MODEL = "commandcode/deepseek/deepseek-v4.1-flash"

PLUGIN_NAME = "sutra.js"

# ``opencode run --print-logs`` prints a banner naming the session it created.
SESSION_RE = re.compile(r"session:\s*(ses_[A-Za-z0-9]+)", re.IGNORECASE)

# A session row is created when the run starts. Two seconds of slack keeps a
# launch whose wall clock and stored millisecond differ from being missed.
_START_SLACK_MS = 2_000

# The stats row must land inside the session, with room for the finish write.
_STATS_TAIL_MS = 300_000
_STATS_HEAD_MS = 60_000


# --- where the host keeps its files ----------------------------------------

def config_path(args) -> pathlib.Path:
    """The OpenCode config this run's arm is read from and set in."""
    explicit = getattr(args, "opencode_config", None)
    if explicit:
        return pathlib.Path(explicit).expanduser()
    override = os.environ.get("SUTRA_OPENCODE_CONFIG")
    if override:
        return pathlib.Path(override).expanduser()
    base = pathlib.Path(
        os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "opencode"
    for name in ("opencode.jsonc", "opencode.json"):
        candidate = base / name
        if candidate.is_file():
            return candidate
    return base / "opencode.json"


def plugin_path(args) -> pathlib.Path:
    """The generated plugin file beside the config, as ``sutra install`` writes it."""
    return config_path(args).parent / "plugins" / PLUGIN_NAME


def disabled_plugin_path(args) -> pathlib.Path:
    """Where ``set_arm off`` parks the auto-discovered plugin file.

    It sits beside the config, outside the auto-scanned ``plugins`` directory,
    so OpenCode cannot discover it while the file's bytes and mode are kept.
    """
    return config_path(args).parent / (PLUGIN_NAME + ".disabled")


def db_path(args) -> pathlib.Path:
    """The SQLite store named by ``OPENCODE_DB`` (or OpenCode's default)."""
    explicit = getattr(args, "opencode_db", None)
    if explicit:
        return pathlib.Path(explicit).expanduser()
    override = os.environ.get("OPENCODE_DB")
    if override:
        return pathlib.Path(override).expanduser()
    base = pathlib.Path(
        os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser()
    return base / "opencode" / "opencode.db"


def stats_path(args) -> pathlib.Path:
    """The compression log the OpenCode plugin writes (HERMES_HOME/.sutra)."""
    explicit = getattr(args, "opencode_stats", None)
    if explicit:
        return pathlib.Path(explicit).expanduser()
    override = os.environ.get("SUTRA_STATS_FILE")
    if override:
        return pathlib.Path(override).expanduser()
    home = pathlib.Path(
        os.environ.get("SUTRA_HOME") or os.environ.get("HERMES_HOME")
        or "~/.sutra").expanduser()
    return home / "cache" / "sutra-stats.jsonl"


def _config_provider(config: dict) -> tuple[str, dict]:
    """The one provider block the config declares, with its key."""
    provider = config.get("provider")
    if not isinstance(provider, dict) or len(provider) != 1:
        raise ValueError("the config must declare exactly one provider")
    name, block = next(iter(provider.items()))
    if not isinstance(block, dict):
        raise ValueError(f"provider {name!r} is not an object")
    return name, block


def model(args) -> str:
    """The ``<provider>/<model>`` id, from the flag or from the config."""
    explicit = getattr(args, "opencode_model", None)
    if explicit:
        return explicit
    try:
        with config_path(args).open("r", encoding="utf-8") as handle:
            config = json.loads(_strip_jsonc(handle.read()))
    except (OSError, ValueError) as exc:
        raise ValueError(
            "no --opencode-model and no readable config to name one "
            f"({exc}); pass --opencode-model <provider>/<model>") from exc
    if not isinstance(config, dict):
        raise ValueError("no --opencode-model and the config is not an object")
    name, block = _config_provider(config)
    models = block.get("models")
    if not isinstance(models, dict) or len(models) != 1:
        raise ValueError(
            "no --opencode-model and the config declares no single model; "
            "pass --opencode-model <provider>/<model>")
    return f"{name}/{next(iter(models))}"


# --- the config is JSONC ----------------------------------------------------

def _skip_string(text: str, index: int) -> int:
    """Index just past the string that starts at ``text[index]``."""
    index += 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == '"':
            return index + 1
        index += 1
    raise ValueError("unterminated string")


def _skip_trivia(text: str, index: int) -> int:
    """Whitespace and // or /* */ comments, which a JSONC config may carry."""
    while True:
        while index < len(text) and text[index] in " \t\r\n":
            index += 1
        if text.startswith("//", index):
            end = text.find("\n", index)
            index = len(text) if end < 0 else end + 1
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise ValueError("unterminated comment")
            index = end + 2
            continue
        return index


def _value_end(text: str, index: int) -> int:
    """Index just past the JSON value that starts at ``text[index]``."""
    index = _skip_trivia(text, index)
    if index >= len(text):
        raise ValueError("unexpected end of file")
    char = text[index]
    if char in "{[":
        close = "}" if char == "{" else "]"
        depth = 0
        while index < len(text):
            current = text[index]
            if current == '"':
                index = _skip_string(text, index)
                continue
            if current == "/" and text.startswith(("//", "/*"), index):
                index = _skip_trivia(text, index)
                continue
            if current == char:
                depth += 1
            elif current == close:
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
        raise ValueError("unbalanced brackets")
    if char == '"':
        return _skip_string(text, index)
    end = index
    while end < len(text) and text[end] not in ",}] \t\r\n":
        end += 1
    return end


def _root_members(text: str):
    """The root object's members and its closing brace index."""
    index = _skip_trivia(text, 0)
    if index >= len(text) or text[index] != "{":
        raise ValueError("the config's root is not an object")
    members: list[tuple[int, int, int, int]] = []
    index += 1
    while True:
        index = _skip_trivia(text, index)
        if index >= len(text):
            raise ValueError("unterminated object")
        if text[index] == "}":
            return members, index
        if text[index] == ",":
            index += 1
            continue
        if text[index] != '"':
            raise ValueError("expected an object key at offset %d" % index)
        key_start = index
        key_end = _skip_string(text, index)
        index = _skip_trivia(text, key_end)
        if index >= len(text) or text[index] != ":":
            raise ValueError("expected ':' after a key")
        value_start = _skip_trivia(text, index + 1)
        value_end = _value_end(text, value_start)
        members.append((key_start, key_end, value_start, value_end))
        index = _skip_trivia(text, value_end)


def _strip_jsonc(text: str) -> str:
    """The config with comments and trailing commas removed, for ``json``."""
    out: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == '"':
            end = _skip_string(text, index)
            out.append(text[index:end])
            index = end
            continue
        if text.startswith(("//", "/*"), index):
            index = _skip_trivia(text, index)
            continue
        out.append(char)
        index += 1
    cleaned = "".join(out)
    # Drop a comma that is followed only by whitespace and a closer, outside a
    # string. Strings were preserved above, so a "," inside a value is safe.
    out = []
    index = 0
    while index < len(cleaned):
        char = cleaned[index]
        if char == '"':
            end = _skip_string(cleaned, index)
            out.append(cleaned[index:end])
            index = end
            continue
        if char == ",":
            look = index + 1
            while look < len(cleaned) and cleaned[look] in " \t\r\n":
                look += 1
            if look < len(cleaned) and cleaned[look] in "}]":
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)


def _load_config(path: pathlib.Path) -> dict | None:
    """The parsed config, or None when it is missing, unreadable or malformed."""
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            raw = handle.read()
    except OSError:
        return None
    try:
        config = json.loads(_strip_jsonc(raw))
    except ValueError:
        return None
    return config if isinstance(config, dict) else None


def _plugin_entry_target(entry: str, args) -> str | None:
    """The resolved file path one ``plugin`` entry points at, or None."""
    value = entry.strip()
    if not value:
        return None
    config_dir = config_path(args).parent
    if "://" in value:
        if not value.lower().startswith("file://"):
            return None
        parsed = urllib.parse.urlparse(value)
        path = urllib.request.url2pathname(urllib.parse.unquote(parsed.path))
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            path = "//" + parsed.netloc + path
    elif value.startswith("./") or value.startswith("../"):
        path = os.path.join(str(config_dir), value)
    elif os.path.isabs(value):
        path = value
    else:
        return None
    return os.path.normcase(os.path.normpath(
        os.path.abspath(os.path.expanduser(path))))


def _is_sutra(entry: str, args) -> bool:
    """Whether one plugin entry names the config tree's own generated plugin."""
    target = _plugin_entry_target(entry, args)
    if target is None:
        return False
    expected = os.path.normcase(os.path.normpath(
        os.path.abspath(str(plugin_path(args)))))
    return target == expected


# --- the arm is the plugin entry -------------------------------------------

def arm_state(args) -> dict:
    """The effective arm, without starting OpenCode.

    ``sutra_enabled`` is True when the auto-discovered plugin file
    ``plugins/sutra.js`` exists beside the config, and False when the config
    is readable and it is absent. Current OpenCode rejects a file path in the
    ``plugin`` array and skips it, so a legacy SUTRA array entry (reported in
    ``plugin``) does not enable SUTRA. A missing, unreadable or malformed
    config is None, so the runner aborts rather than guessing an arm.
    """
    path = config_path(args)
    auto = plugin_path(args)
    backup = disabled_plugin_path(args)
    state = {"config": str(path), "plugin": None,
             "expected": auto.as_uri(), "sutra_enabled": None,
             "plugin_file": str(auto),
             "plugin_file_present": auto.is_file(),
             "plugin_backup": str(backup),
             "plugin_backup_present": backup.is_file(),
             "sources": []}
    config = _load_config(path)
    if config is None:
        return state
    plugins = config.get("plugin", [])
    if not isinstance(plugins, list) or not all(isinstance(entry, str) for entry in plugins):
        return state
    matching = next((entry for entry in plugins if _is_sutra(entry, args)), None)
    state["plugin"] = matching
    sources = []
    if state["plugin_file_present"]:
        sources.append("auto")
    state["sources"] = sources
    state["sutra_enabled"] = bool(sources)
    return state


def state(arm: str, args) -> dict:
    """The live arm, read from the config file the session will load."""
    return arm_state(args)


def planned_state(arm: str, args) -> dict:
    """The arm a dry run can read; one file, no host process."""
    return arm_state(args)


def describe(state: dict) -> str:
    entry = f" (legacy plugin array entry {state['plugin']})" if state.get("plugin") else ""
    auto = "present" if state.get("plugin_file_present") else "absent"
    backup = "present" if state.get("plugin_backup_present") else "absent"
    return (f"opencode config {state['config']!r} declares the sutra plugin="
            f"{state['sutra_enabled']}{entry}; auto-discovered "
            f"{state.get('plugin_file', 'plugins/sutra.js')} is {auto}, "
            f"disabled backup {state.get('plugin_backup', 'sutra.js.disabled')} "
            f"is {backup}")


def matches(state: dict, arm: str) -> bool | None:
    enabled = state.get("sutra_enabled")
    if enabled is None:
        return None
    return enabled == (arm == "on")


def unknown_hint(state: dict | None = None) -> str:
    where = (state or {}).get("config") or "the OpenCode config"
    return (f"ABORT: could not read {where} (missing, unreadable or malformed "
            f"JSONC). Point --opencode-config at a real config, or open OpenCode "
            f"once so it writes one; the effective arm is auto-discovered "
            f"plugins/{PLUGIN_NAME}, never a guess.")


def mismatch_hint(state: dict | None = None) -> str:
    where = (state or {}).get("config") or "the OpenCode config"
    return (f"ABORT: {where} does not declare the sutra plugin as --arm "
            f"requires (effective state is the auto-discovered "
            f"plugins/{PLUGIN_NAME} file; legacy plugin array entries are "
            f"removed). Run the printed arm command, which parks or restores "
            f"the plugin file, then restart OpenCode; this runner records the "
            f"arm, it does not change it.")


def arm_commands(arm: str, args) -> list[str]:
    adapter = shlex.quote(str(pathlib.Path(__file__).resolve()))
    config = shlex.quote(str(config_path(args)))
    return [f"{shlex.quote(sys.executable)} {adapter} --arm {arm} --config {config}",
            "restart OpenCode so it reloads the auto-discovered "
            f"plugins/{PLUGIN_NAME} file"]


def _replace_plugin_array(text: str, entries: list[str]) -> str:
    """``text`` with only its top-level ``plugin`` array replaced."""
    members, close = _root_members(text)
    value = json.dumps(entries, ensure_ascii=False)
    wanted = json.dumps("plugin")
    match = next((member for member in members
                  if text[member[0]:member[1]] == wanted), None)
    if match is not None:
        start, end = match[2], match[3]
        if text[start] != "[":
            raise ValueError('the "plugin" key is not an array')
        return text[:start] + value + text[end:]
    if not entries:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    line_start = text.rfind("\n", 0, _skip_trivia(text, 0)) + 1
    prefix = text[line_start:_skip_trivia(text, 0)]
    indent = prefix[:len(prefix) - len(prefix.lstrip(" \t"))] + "  "
    open_index = _skip_trivia(text, 0)
    if members:
        inserted = newline + indent + '"plugin": ' + value + ","
        return text[:open_index + 1] + inserted + text[open_index + 1:]
    return (text[:open_index + 1] + newline + indent + '"plugin": ' + value
            + newline + text[close:])


def _write_config(path: pathlib.Path, text: str) -> None:
    """Atomically replace ``path`` with ``text`` via a sibling temp file."""
    descriptor, temporary = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def set_arm(arm: str, args) -> dict:
    """Select the effective arm, then read it back.

    ``on`` restores the parked ``plugins/sutra.js`` file OpenCode's directory
    discovery loads and requires that file to exist; ``off`` moves it to
    ``sutra.js.disabled`` beside the config (never deleting it). A legacy
    SUTRA file entry in the top-level ``plugin`` array is removed on either
    arm because current OpenCode rejects file paths there with
    ``configured plugin path must be a directory`` and loads the discovered
    file instead. Other plugin entries, comments, the provider block and every
    other config member keep their bytes. A plugin file and backup that both
    exist with different bytes are refused rather than overwritten; identical
    duplicates are collapsed to the active file. Writes are atomic; raises
    ``ValueError`` for a missing, unreadable or malformed config instead of
    writing a guess.
    """
    path = config_path(args)
    if not path.is_file():
        raise ValueError(f"{path} does not exist")
    with path.open("r", encoding="utf-8", newline="") as handle:
        raw = handle.read()
    config = json.loads(_strip_jsonc(raw))
    if not isinstance(config, dict):
        raise ValueError(f"{path} is not a JSON object")
    current = config.get("plugin", [])
    if not isinstance(current, list) or not all(isinstance(entry, str) for entry in current):
        raise ValueError(f'{path}: the "plugin" value is not an array of strings')

    active = plugin_path(args)
    backup = disabled_plugin_path(args)
    active_exists = active.is_file()
    backup_exists = backup.is_file()
    if active_exists and backup_exists and active.read_bytes() != backup.read_bytes():
        raise ValueError(
            f"both {active} and {backup} exist with different contents; "
            f"resolve that conflict before changing the arm")
    if arm == "on" and not active_exists and not backup_exists:
        raise ValueError(
            f"no generated plugin file at {active}; run `sutra install "
            f"--client opencode` before selecting the on arm")

    # A file path in the plugin array is a legacy shape current OpenCode
    # rejects; auto-discovery loads plugins/sutra.js instead.
    entries = [entry for entry in current if not _is_sutra(entry, args)]
    updated = raw if entries == current else _replace_plugin_array(raw, entries)
    rewritten = json.loads(_strip_jsonc(updated))
    expected = dict(config)
    if entries or "plugin" in config:
        expected["plugin"] = entries
    if rewritten != expected:
        raise ValueError(
            f"{path}: the rewritten config does not parse to the expected object")

    undo: tuple[pathlib.Path, pathlib.Path] | None = None
    if arm == "off" and active_exists:
        backup.parent.mkdir(parents=True, exist_ok=True)
        active.replace(backup)
        undo = (backup, active)
    elif arm == "on" and backup_exists:
        if active_exists:
            # Identical contents were verified above; drop the duplicate parked
            # copy so the on arm leaves only the active plugin file.
            backup.unlink()
        else:
            active.parent.mkdir(parents=True, exist_ok=True)
            backup.replace(active)
            undo = (active, backup)

    try:
        if updated != raw:
            _write_config(path, updated)
    except BaseException:
        if undo is not None:
            undo[0].replace(undo[1])
        raise
    return arm_state(args)


# --- the launch command -----------------------------------------------------

def command(prompt: str, workspace: pathlib.Path, args, arm: str) -> list[str]:
    """One OpenCode session with the usage DB it must write named explicitly."""
    return ["env", f"OPENCODE_DB={db_path(args)}", "opencode", "run",
            "--dir", str(workspace), "-m", model(args), "--print-logs", prompt]


def session_store_hint(args) -> str:
    return f"{db_path(args)} (tables session, message, part)"


def dry_run_note(args) -> str:
    return (f"NOTE: the effective arm is the auto-discovered plugin file "
            f"{plugin_path(args)}: the on arm needs it present, the off arm "
            f"needs it absent. The adapter's --arm switch removes legacy SUTRA "
            f"entries from the \"plugin\" array in {config_path(args)} and parks "
            f"the plugin file at {disabled_plugin_path(args)} for off, restoring "
            f"it for on, then OpenCode must be restarted. The command exports "
            f"OPENCODE_DB={db_path(args)} so the store read here is the store "
            f"the session writes. The provider key must already be in the "
            f"environment (`set -a; . ~/.hermes/.env; set +a`); it is never read "
            f"or printed by this adapter.")


# --- reading the SQLite store ----------------------------------------------

def _tables(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}


def _db_copy(path: pathlib.Path) -> sqlite3.Connection | None:
    """A consistent in-memory copy of the store; None when it cannot be read.

    SQLite's backup API runs over a read-only connection, so a session that is
    still finishing (or a WAL that has not been checkpointed) is copied
    atomically and the original file is never opened for writing.
    """
    if not path.is_file():
        return None
    try:
        source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    copy = sqlite3.connect(":memory:")
    try:
        source.backup(copy)
    except sqlite3.Error:
        copy.close()
        return None
    finally:
        source.close()
    return copy


def _parse(raw) -> dict | None:
    if not isinstance(raw, str):
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _number(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _message_tokens(payload: dict) -> dict | None:
    """One assistant message's token counters, or None when it reports none."""
    tokens = payload.get("tokens")
    if not isinstance(tokens, dict):
        return None
    cache = tokens.get("cache")
    cache = cache if isinstance(cache, dict) else {}
    if not any(key in tokens for key in ("input", "output", "reasoning")) and not cache:
        return None
    return {"input": _number(tokens.get("input")),
            "output": _number(tokens.get("output")),
            "reasoning": _number(tokens.get("reasoning")),
            "cache_read": _number(cache.get("read")),
            "cache_write": _number(cache.get("write"))}


def _message_model(payload: dict) -> str | None:
    model_id = payload.get("modelID")
    if isinstance(model_id, str) and model_id:
        return model_id
    nested = payload.get("model")
    if isinstance(nested, dict):
        nested_id = nested.get("id")
        if isinstance(nested_id, str) and nested_id:
            return nested_id
    return None


def _message_cost(payload: dict) -> float | None:
    cost = payload.get("cost")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)):
        return None
    return float(cost)


def session_usage(session_id: str | None, args=None) -> dict | None:
    """Provider-reported usage summed over the session's assistant messages.

    Columns read: ``message.session_id``, ``message.data`` (JSON with
    ``role``, ``tokens`` and ``modelID``) and ``message.time_created`` for the
    per-message rows. A store with no message table or no assistant token row
    yields None so the runner records ``usage_status: unreported`` instead of a
    zero that looks measured.
    """
    if not session_id:
        return None
    db = _db_copy(db_path(args))
    if db is None:
        return None
    try:
        if "message" not in _tables(db):
            return None
        rows = db.execute(
            "SELECT id, data FROM message WHERE session_id = ? "
            "ORDER BY time_created", (session_id,)).fetchall()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    calls = 0
    input_tokens = output_tokens = reasoning_tokens = 0
    cache_read = cache_write = 0
    costs: list[float] = []
    models: list[str] = []
    detail: list[dict] = []
    for message_id, raw in rows:
        payload = _parse(raw)
        if payload is None or payload.get("role") != "assistant":
            continue
        counters = _message_tokens(payload)
        if counters is None:
            continue
        calls += 1
        input_tokens += counters["input"]
        output_tokens += counters["output"]
        reasoning_tokens += counters["reasoning"]
        cache_read += counters["cache_read"]
        cache_write += counters["cache_write"]
        cost = _message_cost(payload)
        if cost is not None:
            costs.append(cost)
        reported_model = _message_model(payload)
        if reported_model and reported_model not in models:
            models.append(reported_model)
        detail.append({"message_id": message_id, "model": reported_model,
                       "input_tokens": counters["input"],
                       "output_tokens": counters["output"],
                       "reasoning_tokens": counters["reasoning"],
                       "cache_read_tokens": counters["cache_read"],
                       "cache_write_tokens": counters["cache_write"],
                       "estimated_cost_usd": cost})
    if not calls:
        return None
    total = {
        "model": models[0] if models else None,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        # A prompt is paid for in three buckets; see the module docstring.
        "total_prompt_tokens": input_tokens + cache_read + cache_write,
        "api_call_count": calls,
        "estimated_cost_usd": round(sum(costs), 6) if costs else None,
        "actual_cost_usd": None,
    }
    # OpenCode has no auxiliary-call rows separate from the main task, so the
    # main-task view and the total are the same set.
    return {"total": dict(total), "main_task": dict(total), "rows": detail,
            "source": USAGE_SOURCE}


def usage(session_id: str | None, args=None) -> dict | None:
    return session_usage(session_id, args)


def usage_reason(session_id: str | None, args=None) -> str:
    """Why :func:`usage` is None, for a run record or a test."""
    if not session_id:
        return "no session id was discovered after the launch"
    path = db_path(args)
    if not path.is_file():
        return f"the OpenCode usage DB {path} does not exist (set OPENCODE_DB)"
    db = _db_copy(path)
    if db is None:
        return "the OpenCode usage DB could not be read"
    try:
        tables = _tables(db)
        if "message" not in tables:
            return "the store has no message table (not the OpenCode CLI v1 schema)"
        rows = db.execute("SELECT data FROM message WHERE session_id = ?",
                          (session_id,)).fetchall()
    except sqlite3.Error:
        return "the OpenCode usage DB could not be queried"
    finally:
        db.close()
    if not rows:
        return "no message rows were recorded for this session"
    if not any((_parse(raw) or {}).get("role") == "assistant"
               and _message_tokens(_parse(raw) or {}) is not None
               for (raw,) in rows):
        return "no assistant message carried token counters"
    return "unknown"


# --- session discovery ------------------------------------------------------

def session_id(stdout: str, stderr: str, workspace: pathlib.Path,
               started_at: float, args) -> str | None:
    """The session this launch created.

    The ``session: ses_...`` banner names it directly. When the banner is
    absent, the store is the fallback: exactly one session row created after
    the launch (with two seconds of clock slack) in this workspace. Two
    candidates are ambiguous (a retry or the neighbouring arm) and none means
    the store did not record the run; both return None rather than attributing
    another session's usage to this record.
    """
    match = SESSION_RE.search((stdout or "") + "\n" + (stderr or ""))
    if match:
        return match.group(1)
    db = _db_copy(db_path(args))
    if db is None:
        return None
    try:
        if "session" not in _tables(db):
            return None
        columns = {row[1] for row in db.execute("PRAGMA table_info(session)")}
        since = int(started_at * 1000) - _START_SLACK_MS
        if "directory" in columns:
            rows = db.execute(
                "SELECT id FROM session WHERE time_created >= ? AND directory = ?",
                (since, str(workspace))).fetchall()
        else:
            rows = db.execute(
                "SELECT id FROM session WHERE time_created >= ?",
                (since,)).fetchall()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    found = [row[0] for row in rows]
    return found[0] if len(found) == 1 else None


# --- tool calls and marker evidence ----------------------------------------

def _part_output(data: dict) -> str:
    """The text of one tool part's result, flattened for marker scanning."""
    state = data.get("state")
    if isinstance(state, dict):
        output = state.get("output")
        if isinstance(output, str):
            return output
        content = state.get("content")
        if isinstance(content, list):
            parts = [block.get("text") for block in content
                     if isinstance(block, dict) and isinstance(block.get("text"), str)]
            if parts:
                return "\n".join(parts)
    output = data.get("output")
    if isinstance(output, str):
        return output
    try:
        return json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError):
        return ""


def _tool_parts(db: sqlite3.Connection, session_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT data FROM part WHERE session_id = ? ORDER BY time_created",
        (session_id,)).fetchall()
    parts = []
    for (raw,) in rows:
        payload = _parse(raw)
        if payload is not None and payload.get("type") == "tool":
            parts.append(payload)
    return parts


def _session_window(db: sqlite3.Connection, session_id: str) -> tuple[int, int] | None:
    """The session's stored [start, finish] window in milliseconds."""
    try:
        row = db.execute(
            "SELECT time_created, time_updated FROM session WHERE id = ?",
            (session_id,)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    start = row[0] if isinstance(row[0], int) else None
    end = row[1] if isinstance(row[1], int) else start
    if start is None:
        return None
    return start, end or start


def _stats_evidence(db: sqlite3.Connection, session_id: str,
                    args) -> dict:
    """Compression-log rows inside the session's time window, as a cross-check.

    The plugin's log has no session column, so attribution is by ``at`` time:
    rows within the session row's window (a minute of head and five of tail
    for the finish writes). It is a cross-check on the ON arm, not a per-tool
    join, and the marker scan above remains the direct evidence.
    """
    path = stats_path(args)
    evidence = {"stats_file": str(path), "stats_rows": 0,
                "stats_saved_bytes": 0}
    window = _session_window(db, session_id)
    if window is None or not path.is_file():
        evidence["stats_note"] = (
            f"no compression log at {path}"
            if not path.is_file() else "the session window is unreadable")
        return evidence
    low = window[0] - _STATS_HEAD_MS
    high = window[1] + _STATS_TAIL_MS
    rows = 0
    saved = 0
    try:
        lines = path.read_bytes().splitlines()
    except OSError:
        return evidence
    for raw in lines:
        try:
            record = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(record, dict):
            continue
        stamp = record.get("at")
        if not isinstance(stamp, str):
            continue
        try:
            moment = int(datetime.datetime.fromisoformat(stamp).timestamp() * 1000)
        except ValueError:
            continue
        if low <= moment <= high:
            rows += 1
            saved += max(0, _number(record.get("saved_bytes")))
    evidence["stats_rows"] = rows
    evidence["stats_saved_bytes"] = saved
    return evidence


def _session_row_state(db: sqlite3.Connection, session_id: str) -> bool | None:
    """Whether the store knows this session; None when it has no session table."""
    if "session" not in _tables(db):
        return None
    row = db.execute("SELECT 1 FROM session WHERE id = ?", (session_id,)).fetchone()
    return row is not None


def session_tool_calls(session_id: str | None, args=None) -> int | None:
    """Tool-call parts recorded for the session; None when it cannot be attributed.

    A session the store does not know returns None rather than 0, the same
    contract the other adapters use: an absent count must not read as a
    measured zero.
    """
    if not session_id:
        return None
    db = _db_copy(db_path(args))
    if db is None:
        return None
    try:
        if "part" not in _tables(db):
            return None
        if _session_row_state(db, session_id) is False:
            return None
        parts = _tool_parts(db, session_id)
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return len(parts)


def session_sutra_evidence(session_id: str | None, args=None) -> dict | None:
    """SUTRA markers, restore calls and the plugin's compression log.

    The part table is the durable transcript of the tool results the model was
    shown, so a ``[sutra:`` marker in a tool part's output is direct evidence
    that the treatment rewrote that result. None means the store could not be
    read or does not know the session; a readable session with no tool parts
    yields zero counts.
    """
    if not session_id:
        return None
    db = _db_copy(db_path(args))
    if db is None:
        return None
    try:
        if "part" not in _tables(db):
            return None
        if _session_row_state(db, session_id) is False:
            return None
        parts = _tool_parts(db, session_id)
        evidence = _stats_evidence(db, session_id, args)
    except sqlite3.Error:
        return None
    finally:
        db.close()
    evidence.update({
        "tool_results": len(parts),
        "tool_results_with_marker": sum(
            1 for part in parts if "[sutra:" in _part_output(part)),
        "restore_calls": sum(
            1 for part in parts if part.get("tool") == "sutra_restore"),
        "marker_scan": "opencode-part-output",
    })
    return evidence


tool_calls = session_tool_calls
evidence = session_sutra_evidence


# --- operator switch for the arm -------------------------------------------

def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Set the effective SUTRA plugin arm in an OpenCode config "
                    "tree (plugin array entry and auto-discovered plugin file).")
    parser.add_argument("--arm", choices=("on", "off"), required=True)
    parser.add_argument("--config", default=None,
                        help="OpenCode config (default: $SUTRA_OPENCODE_CONFIG "
                             "or ~/.config/opencode/opencode.jsonc)")
    parser.add_argument("--db", default=None, help="usage DB override")
    parser.add_argument("--model", default=None, help="provider/model override")
    parser.add_argument("--stats", default=None,
                        help="compression log override")
    options = parser.parse_args(argv)
    try:
        current = set_arm(options.arm, options)
    except ValueError as exc:
        print(f"ABORT: {exc}", file=sys.stderr)
        return 2
    print(describe(current))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
