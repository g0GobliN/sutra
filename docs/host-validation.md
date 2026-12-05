# Host validation

SUTRA is only useful if the host actually replaces its tool result with the
compact one and can still recover the original bytes. This page describes how to
check that on a real installation, and what the test suite already covers so you
know which gaps you are closing yourself.

## The contract every host must satisfy

A host integration is correct when, for one tool result that SUTRA changed:

1. the host receives the compact text and the marker,
2. the marker quotes a recovery id, and
3. `sutra restore <id>` returns bytes identical to the original.

If any step fails, the host must keep the original text. SUTRA never trades
correctness for pressure: a failed store, an over-limit payload, a refused
rewrite or a host error all fall back to the original.

## Hosts shipped in this repository

| host | entry point | how it is wired |
|---|---|---|
| Hermes | `hermes.py` | plugin hooks that rewrite the tool result in place |
| Claude Code | `claude_code.py` | `PreToolUse`/`PostToolUse` style hooks |
| Codex | `codex.py` | command hook around the tool call |
| OpenCode | `opencode.py`, `opencode_plugin.js` | JavaScript plugin calling `python -m sutra process-result` |
| OpenClaw | `openclaw.py` | adapter that shells out per result |
| DSH | `dsh_host_index.js` | host bundle delegating to `python -m sutra process-result` |
| MCP | `mcp.py` | proxy in front of an MCP server |

The Node adapters still start Python per result; the Rust extensions make that
process cheaper, they do not remove it.

## What the suite covers

```
python3 -m pytest -q tests/test_dsh_plugin.py tests/test_hermes_adapter.py \
    tests/test_hermes_dispatch.py tests/test_host_gate.py
```

These tests drive each adapter's seam the way the host does (a fake hook or a
recorded payload), assert that the compact text carries a recoverable marker, and
assert the unchanged path when compression is off or refused. They do **not**
run a live Hermes, DSH, Claude Code, Codex or OpenCode session, so they cannot
prove that a particular host version calls the hook you think it does.

## Checking a live installation

1. Install into the host as documented for that host, then run one command whose
   output is plainly repetitive, for example `ls -R` in a large tree, or a test
   run that prints a stack trace.
2. Look for the marker in the result the model sees. It has the shape
   `[sutra:<id> … omitted …]`; the ellipsis text differs per mode but the id does
   not.
3. Copy the id and run `sutra restore <id>`. The output must be byte-identical to
   the original command output; `sutra stats` must show the entry.
4. Repeat with compression off (`SUTRA_MODE=off` or the host's own switch): the
   result must be untouched.

If step 2 shows no marker where you expected one, check `sutra stats` first: a
payload that was already small, already compressed, or marked as protected is
left alone by design.

## Reporting a validation

Record the host version, the command, the marker id and the `sutra restore` diff
in the pull request or issue. A host claim without that evidence is a guess, and
the parity rules in this repository treat it as one.
