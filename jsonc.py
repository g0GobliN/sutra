"""Textual editing of a JSONC client config.

A client config may be JSONC (OpenCode's default is `opencode.jsonc`, and a
real one carries comments and other servers), so a `json.load`/`json.dump`
round trip would silently delete both. This module finds the `mcp` object,
adds or removes exactly one `"sutra"` member, and leaves every other byte
where it was. It never touches the filesystem.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

SERVER_ARGS = ("-m", "sutra.mcp")


def _skip_string(text: str, index: int) -> int:
    """Index just past the string that starts at `text[index]`."""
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


def _skip_ws(text: str, index: int) -> int:
    while index < len(text) and text[index] in " \t\r\n":
        index += 1
    return index


def _skip_comment(text: str, index: int) -> int:
    """Index past a // or /* */ comment at `index`, or `index` unchanged."""
    if text.startswith("//", index):
        end = text.find("\n", index)
        return len(text) if end < 0 else end + 1
    if text.startswith("/*", index):
        end = text.find("*/", index + 2)
        if end < 0:
            raise ValueError("unterminated comment")
        return end + 2
    return index


def _skip_trivia(text: str, index: int) -> int:
    """Whitespace and JSONC comments, which a JSONC client config may carry."""
    while True:
        index = _skip_ws(text, index)
        after = _skip_comment(text, index)
        if after == index:
            return index
        index = after


def _value_end(text: str, index: int) -> int:
    """Index just past the JSON value that starts at `text[index]`."""
    index = _skip_ws(text, index)
    if index >= len(text):
        raise ValueError("unexpected end of file")
    char = text[index]
    if char == '"':
        return _skip_string(text, index)
    if char in "{[":
        close = "}" if char == "{" else "]"
        depth = 0
        while index < len(text):
            current = text[index]
            if current == '"':
                index = _skip_string(text, index)
                continue
            if current == "/":
                index = _skip_comment(text, index)
                continue
            if current == char:
                depth += 1
            elif current == close:
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
        raise ValueError("unbalanced brackets")
    end = index
    while end < len(text) and text[end] not in ",}] \t\r\n":
        end += 1
    return end


def _members(text: str, open_index: int) -> tuple[list[tuple[int, int, int, int]], int]:
    """(key_start, key_end, value_start, value_end) per member, and the closing `}`."""
    index = open_index + 1
    found: list[tuple[int, int, int, int]] = []
    while True:
        index = _skip_trivia(text, index)
        if index >= len(text):
            raise ValueError("unterminated object")
        if text[index] == "}":
            return found, index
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
        found.append((key_start, key_end, value_start, value_end))
        index = _skip_trivia(text, value_end)


def _root_object(text: str) -> int:
    index = _skip_trivia(text, 0)
    if index >= len(text) or text[index] != "{":
        raise ValueError("the config's root is not an object")
    return index


def _find(text: str, members, key: str):
    wanted = json.dumps(key)
    for member in members:
        if text[member[0]:member[1]] == wanted:
            return member
    return None


def _line_indent(text: str, index: int) -> str:
    line_start = text.rfind("\n", 0, index) + 1
    prefix = text[line_start:index]
    return prefix[: len(prefix) - len(prefix.lstrip(" \t"))]


def _newline(text: str) -> str:
    """Preserve a config's line-ending convention for inserted text."""
    return "\r\n" if "\r\n" in text else "\n"


def _entry_block(indent: str, python: str, nl: str) -> str:
    command = ", ".join(json.dumps(part) for part in (python, *SERVER_ARGS))
    inner = indent + "  "
    return nl.join((
        indent + '"sutra": {',
        inner + '"type": "local",',
        inner + '"command": [' + command + "],",
        inner + '"enabled": true,',
        inner + '"environment": {"SUTRA_RESTORE_UNSCOPED": "1"}',
        indent + "}",
    ))


def _insert_member(text: str, obj_open: int, members, close: int,
                   key: str, value_text: str, nl: str) -> str:
    """Insert one member into an existing object without touching its peers."""
    if members:
        indent = _line_indent(text, members[0][0])
    else:
        indent = _line_indent(text, close) + "  "
    line = f"{indent}{json.dumps(key)}: {value_text}"
    if not members:
        return (text[:obj_open + 1] + nl + line + nl
                + _line_indent(text, close) + text[close:])
    last_end = members[-1][3]
    tail = text[last_end:close]
    comma = _skip_trivia(tail, 0)
    re_emit = comma < len(tail) and tail[comma] == ","
    if re_emit:
        tail = tail[:comma] + tail[comma + 1:]
    kept = tail.rstrip(" \t")
    lead = "" if kept.endswith("\n") else nl
    return (text[:last_end] + "," + kept + lead + line
            + ("," if re_emit else "") + nl + _line_indent(text, close)
            + text[close:])


def _ensure_restore_env(text: str, existing) -> tuple[str, bool]:
    """Ensure SUTRA's own entry opts its MCP process into recovery.

    Only the `environment` member of the `sutra` entry is touched: other
    servers, comments and bytes elsewhere in a JSONC config stay where they are.
    """
    value_start = existing[2]
    if text[value_start] != "{":
        raise ValueError("a different sutra entry already exists; run `sutra uninstall` first")
    entry_members, entry_close = _members(text, value_start)
    env_member = _find(text, entry_members, "environment")
    nl = _newline(text)
    wanted_env = json.dumps("1")
    if env_member is None:
        return _insert_member(
            text, value_start, entry_members, entry_close,
            "environment", '{"SUTRA_RESTORE_UNSCOPED": "1"}', nl), True
    env_start, env_end = env_member[2], env_member[3]
    if text[env_start] != "{":
        return (text[:env_start] + '{"SUTRA_RESTORE_UNSCOPED": "1"}'
                + text[env_end:]), True
    env_members, env_close = _members(text, env_start)
    wanted = _find(text, env_members, "SUTRA_RESTORE_UNSCOPED")
    if wanted is None:
        updated = _insert_member(
            text, env_start, env_members, env_close,
            "SUTRA_RESTORE_UNSCOPED", wanted_env, nl)
        return updated, True
    if text[wanted[2]:wanted[3]] == wanted_env:
        return text, False
    return text[:wanted[2]] + wanted_env + text[wanted[3]:], True


def has_entry(text: str, key: str = "sutra") -> bool:
    """True when the `mcp` object already names ``key`` (read-only)."""
    try:
        root = _root_object(text)
        root_members, _ = _members(text, root)
        mcp = _find(text, root_members, "mcp")
        if mcp is None or text[mcp[2]] != "{":
            return False
        members, _ = _members(text, mcp[2])
        return _find(text, members, key) is not None
    except (ValueError, IndexError):
        return False


def with_entry(text: str, python: str) -> tuple[str, bool]:
    """The config with a `sutra` MCP entry. Returns (text, changed)."""
    nl = _newline(text)
    root = _root_object(text)
    root_members, root_close = _members(text, root)
    mcp = _find(text, root_members, "mcp")
    if mcp is None:
        key_indent = _line_indent(text, root) + "  "
        block = (key_indent + '"mcp": {' + nl
                 + _entry_block(key_indent + "  ", python, nl) + nl
                 + key_indent + "}")
        before = text[:root_close].rstrip()
        separator = "," if root_members else ""
        return before + separator + nl + block + nl + text[root_close:], True
    value_start = mcp[2]
    if text[value_start] != "{":
        raise ValueError('the "mcp" key is not an object')
    members, close = _members(text, value_start)
    existing = _find(text, members, "sutra")
    if existing is not None:
        body = text[existing[2]:existing[3]]
        if not all(json.dumps(part) in body for part in (python, "-m", "sutra.mcp")):
            raise ValueError("a different sutra entry already exists; run `sutra uninstall` first")
        return _ensure_restore_env(text, existing)
    key_indent = _line_indent(text, mcp[0])
    block = _entry_block(key_indent + "  ", python, nl)
    if not members:
        return text[:value_start + 1] + nl + block + nl + key_indent + text[close:], True
    last_end = members[-1][3]
    tail = text[last_end:close]
    # An existing separator after the last member becomes the separator for the
    # new entry, and is re-emitted after it. A file that was JSONC because it
    # ended in a comma keeps that property; one that was strict JSON gets no
    # comma it did not have. Both stay reversible.
    comma = _skip_trivia(tail, 0)
    re_emit = comma < len(tail) and tail[comma] == ","
    if re_emit:
        tail = tail[:comma] + tail[comma + 1:]
    # Whatever follows that separator — a comment on the member's line, say —
    # stays where it is and keeps its owner; the new entry goes after it.
    kept = tail.rstrip(" \t")
    lead = "" if kept.endswith("\n") else nl
    return (text[:last_end] + "," + kept + lead + block
            + ("," if re_emit else "") + nl + key_indent + text[close:]), True


def without_entry(text: str) -> tuple[str, bool]:
    """The config with the `sutra` MCP entry removed. Returns (text, changed)."""
    root = _root_object(text)
    root_members, _ = _members(text, root)
    mcp = _find(text, root_members, "mcp")
    if mcp is None or text[mcp[2]] != "{":
        return text, False
    members, close = _members(text, mcp[2])
    target = _find(text, members, "sutra")
    if target is None:
        return text, False
    if len(members) == 1:
        # Removing the only member leaves `{}`. Collapse the whitespace the
        # insert added so a CRLF config round-trips byte-for-byte.
        return text[:mcp[2] + 1] + text[close:], True
    position = members.index(target)
    start, end = target[0], target[3]
    if position + 1 < len(members):          # not last: take the separator after it
        end = _skip_trivia(text, end)
        if end < len(text) and text[end] == ",":
            end += 1
        end = _skip_trivia(text, end)
    elif position > 0:                       # last: drop the separator before it too
        previous_end = members[position - 1][3]
        after = _skip_ws(text, target[3])
        if after < close and text[after] == ",":          # a re-emitted trailing comma
            gap = text[previous_end:start].rstrip(" \t")
            return (text[:previous_end] + gap + _line_indent(text, close)
                    + text[close:]), True
        gap = text[previous_end:start]
        if "//" in gap or "/*" in gap:
            # A comment sits between the previous member and this one. It is
            # not ours to delete: take the separator and the new entry's
            # indentation, and give the closing brace its own indentation back.
            comma = _skip_ws(gap, 0)
            if comma < len(gap) and gap[comma] == ",":
                gap = gap[:comma] + gap[comma + 1:]
            return (text[:previous_end] + gap.rstrip(" \t")
                    + _line_indent(text, close) + text[close:]), True
        start = previous_end
        comma = _skip_trivia(text, start)
        if comma < len(text) and text[comma] == ",":
            start = comma
    return text[:start] + text[end:], True


def _plugin_entry_target(entry: str, config_path: str) -> str | None:
    """The resolved file path a ``plugin`` entry points at, or None for a package."""
    value = entry.strip()
    if not value:
        return None
    config_file = os.path.abspath(os.path.expanduser(config_path))
    config_dir = os.path.dirname(config_file)
    if "://" in value:
        if not value.lower().startswith("file://"):
            return None
        parsed = urllib.parse.urlparse(value)
        path = urllib.request.url2pathname(urllib.parse.unquote(parsed.path))
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            path = "//" + parsed.netloc + path
    elif value.startswith("./") or value.startswith("../"):
        path = os.path.join(config_dir, value)
    elif os.path.isabs(value):
        path = value
    else:
        return None
    return os.path.normcase(os.path.normpath(
        os.path.abspath(os.path.join(config_dir, os.path.expanduser(path)))))


def _is_legacy_sutra_plugin_entry(entry: str, config_path: str) -> bool:
    """Whether one ``plugin`` entry names the generated plugin beside ``config_path``.

    Current OpenCode only accepts plugin directories or package names in the
    array; a file URL or path to the config directory's own
    ``plugins/sutra.js`` is rejected with ``configured plugin path must be a
    directory`` and loaded through directory auto-discovery instead.
    """
    target = _plugin_entry_target(entry, config_path)
    if target is None:
        return False
    config_file = os.path.abspath(os.path.expanduser(config_path))
    expected = os.path.normcase(os.path.normpath(
        os.path.join(os.path.dirname(config_file), "plugins", "sutra.js")))
    return target == expected


def _array_chunks(text: str, open_index: int) -> tuple[list[tuple[int, int]], int]:
    """(start, end) per top-level comma-separated chunk and the closing ``]``.

    Comments and strings are skipped while looking for separators, and nested
    objects/arrays are balanced so their commas do not split a chunk.
    """
    chunks: list[tuple[int, int]] = []
    start = open_index + 1
    index = start
    depth = 0
    while index < len(text):
        char = text[index]
        if char == '"':
            index = _skip_string(text, index)
            continue
        if char == "/":
            after = _skip_comment(text, index)
            if after != index:
                index = after
                continue
        if char in "{[":
            depth += 1
            index += 1
            continue
        if char in "}]":
            if depth:
                depth -= 1
                index += 1
                continue
            if char == "]":
                chunks.append((start, index))
                return chunks, index
            raise ValueError("unbalanced array element")
        if char == "," and depth == 0:
            chunks.append((start, index))
            start = index + 1
            index += 1
            continue
        index += 1
    raise ValueError("unterminated array")


def _chunk_value(text: str, start: int, end: int) -> tuple[int, int] | None:
    """The value span inside one array chunk, or None for trivia-only chunks."""
    value_start = _skip_trivia(text, start)
    if value_start >= end:
        return None
    value_end = _value_end(text, value_start)
    if value_end > end:
        raise ValueError("array element crosses a separator")
    return value_start, value_end


def _find_plugin_array(text: str) -> tuple[int, list[tuple[int, int]], int] | None:
    root = _root_object(text)
    root_members, _ = _members(text, root)
    plugin = _find(text, root_members, "plugin")
    if plugin is None:
        return None
    open_index = plugin[2]
    if text[open_index] != "[":
        raise ValueError('the "plugin" value is not an array')
    chunks, close = _array_chunks(text, open_index)
    return open_index, chunks, close


def legacy_sutra_plugin_entries(text: str, config_path: str) -> list[str]:
    """Legacy file entries for SUTRA's generated plugin in ``plugin``."""
    found = _find_plugin_array(text)
    if found is None:
        return []
    _, chunks, _ = found
    entries: list[str] = []
    for start, end in chunks:
        value = _chunk_value(text, start, end)
        if value is None or text[value[0]] != '"':
            continue
        entry = json.loads(text[value[0]:value[1]])
        if _is_legacy_sutra_plugin_entry(entry, config_path):
            entries.append(entry)
    return entries


def _same_line_comment_end(text: str, index: int) -> int:
    """Index past a comment that starts on the same line as ``index``."""
    probe = index
    while probe < len(text) and text[probe] in " \t":
        probe += 1
    if text.startswith("//", probe):
        end = text.find("\n", probe)
        return len(text) if end < 0 else end + 1
    if text.startswith("/*", probe):
        end = text.find("*/", probe + 2)
        if end < 0:
            return index
        end += 2
        line_end = text.find("\n", end)
        if line_end != -1 and not text[end:line_end].strip(" \t\r"):
            return line_end + 1
        return end
    return index


def without_legacy_sutra_plugin(text: str, config_path: str) -> tuple[str, bool]:
    """The config without legacy SUTRA file entries in ``plugin``.

    Returns ``(text, changed)``. The removed entries and their comments go;
    other plugin entries, non-string elements, comments and every other byte
    stay where they were. The array keeps an empty ``[]`` when SUTRA's entry
    was its only member.
    """
    found = _find_plugin_array(text)
    if found is None:
        return text, False
    open_index, chunks, close = found
    has_value = [_chunk_value(text, start, end) is not None
                 for start, end in chunks]
    removed = [False] * len(chunks)
    trim_start: dict[int, int] = {}
    for index, (start, end) in enumerate(chunks):
        value = _chunk_value(text, start, end)
        if value is None or text[value[0]] != '"':
            continue
        entry = json.loads(text[value[0]:value[1]])
        if _is_legacy_sutra_plugin_entry(entry, config_path):
            removed[index] = True
            if index + 1 < len(chunks):
                after = _same_line_comment_end(text, chunks[index + 1][0])
                if after > chunks[index + 1][0]:
                    trim_start[index + 1] = after
    if not any(removed):
        return text, False
    last_value = max((index for index, present in enumerate(has_value) if present),
                     default=-1)
    if last_value >= 0 and removed[last_value]:
        for index in range(last_value + 1, len(chunks)):
            removed[index] = True
    kept = [text[max(start, trim_start.get(index, start)):end]
            for index, (start, end) in enumerate(chunks)
            if not removed[index]]
    interior = ",".join(kept)
    if last_value >= 0 and removed[last_value]:
        # Keep only the original closing whitespace, never trivia or commas
        # from the removed entry.
        tail = close
        while tail > open_index + 1 and text[tail - 1] in " \t\r\n":
            tail -= 1
        interior += text[tail:close]
    updated = text[:open_index + 1] + interior + text[close:]
    # Refuse to return a damaged config: the edit must keep a valid array.
    check = _find_plugin_array(updated)
    if check is None:
        raise ValueError("the plugin array edit did not keep a valid plugin key")
    return updated, True
