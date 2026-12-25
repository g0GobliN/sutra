# Configuration

Every setting is read on each call, so a change takes effect without restarting
the process. Defaults are a disk and context commitment, not just tuning knobs.

| Variable | Default | Meaning |
|---|---|---|
| `SUTRA_ENABLED` | `1` | `0` disables SUTRA completely (same as `SUTRA_MODE=off`): no compression, markers, store writes, stats or request edits |
| `SUTRA_MAX_BYTES` | `24576` | results at or below this are untouched; larger results are rewritten to fit. Test- and log-shaped text uses the mode's adaptive cap (`4096` in `balanced`, `2048` in `aggressive`/`beast`) described below |
| `SUTRA_PROMPT_MAX_BYTES` | unset | optional pre-filter in the OpenCode transform; when unset, every non-empty tool result is sent to the request stage and the Python policy's `SUTRA_PROMPT_MIN_MESSAGE_BYTES` decides eligibility, so the prompt stage never inherits the tool-stage `SUTRA_MAX_BYTES` floor |
| `SUTRA_HEAD_BYTES` | by mode | bytes kept from the start: `6144` in `balanced`, `4096` in `aggressive`, `3072` in `beast`; `off` performs no compression so its table value (`12288`) is unused; explicit values override the mode default in active modes |
| `SUTRA_TAIL_BYTES` | by mode | bytes kept from the end: `3072` in `balanced`, `2048` in `aggressive`, `1536` in `beast`; `off` performs no compression so its table value (`6144`) is unused; scaled down proportionally if head and tail exceed the cap; explicit values override the mode default in active modes |
| `SUTRA_STATS_FILE` | `$HERMES_HOME/cache/sutra-stats.jsonl` | where savings are recorded |
| `SUTRA_STATS_MAX_BYTES` | `5242880` | rotate the log at this size (one `.1` file is kept) |
| `SUTRA_HOST` | set by each adapter | host label recorded on new savings and request-stage records. Built-in defaults: `opencode` or `openchamber` (detected from `OPENCHAMBER_*` variables) for the OpenCode plugin, `claude-code` for the Claude Code hook, `codex`, `hermes`, `openclaw`, `dsh`, `mcp`, `proxy`, and `cli` for `compress`, `process-result`, `shorten-results` and `optimize-request`. An explicit value always wins; aliases (`claude`, `claude_code`, `codex-cli`, `deepseek-harness`, `sutra-mcp`, `sutra-cli`) fold to those canonical names. Other values are lowercased, restricted to `[a-z0-9._-]` and capped at 32 characters; empty or unusable values record as `unknown` |
| `SUTRA_STORE` | `1` | `0` stops retaining originals; content-eliding rewrites are then returned unchanged |
| `SUTRA_STORE_DIR` | `$HERMES_HOME/cache/sutra-store` | where originals are retained |
| `SUTRA_STORE_KEY_FILE` | `<SUTRA_STORE_DIR>.key` | store keyring file for encryption at rest; expanduser/absolute, POSIX `0600` (Windows user-profile ACLs), sibling of the store by default |
| `SUTRA_STORE_TTL_HOURS` | `168` | age at which a retained original expires (7 days) |
| `SUTRA_STORE_MAX_BYTES` | `134217728` | total size of the store (128 MiB) |
| `SUTRA_STORE_MAX_ENTRY_BYTES` | `33554432` | largest single original retained (32 MiB) |
| `SUTRA_STORE_MAX_ENTRIES` | `2000` | most originals retained |
| `SUTRA_RECOVERY_MAX_BYTES` | `8192` | default response cap for `sutra_restore` (64 KiB hard maximum) |
| `SUTRA_RECOVERY_MAX_MATCHES` | `5` | default matching lines per search (20 hard maximum) |
| `SUTRA_RESTORE_UNSCOPED` | unset | explicit operator escape: `1` allows restoring a session-owned entry when no caller session context is supplied; never bypasses a mismatched supplied session. Off by default (deny) |
| `SUTRA_POLICY` | by mode | advanced explicit override for agent guidance: `off`, `balanced` or `aggressive`; unset derives from `SUTRA_MODE` (`off`→`off`, `balanced`→`balanced`, `aggressive`/`beast`→`aggressive`) |
| `SUTRA_POLICY_VARIANT` | `compact` | policy text selector while SUTRA is active: `standard` (1,957/2,410 chars), `lean` (1,124/1,210 chars; 218/230 tokens), `tiny` (751/869 chars; 148/166 tokens), or `compact` (lean balanced, tiny aggressive/beast); an unrecognised value warns once and uses `compact`; ignored in full `off` state |
| `SUTRA_REUSE` | `1` | replace an exact repeat with a marker quoting the earlier id |
| `SUTRA_REUSE_MIN_BYTES` | `4096` | smallest output eligible for exact-duplicate reuse |
| `SUTRA_MODE` | `balanced` | the only required optimization setting: `off`, `balanced`, `aggressive` or `beast`; `off` (env or persisted mode file) is a full disable identical to `SUTRA_ENABLED=0`; also selects the agent policy level (`off`, `balanced`, `aggressive`, `aggressive`); see [modes.md](modes.md) |
| `SUTRA_MODE_FILE` | `~/.sutra/mode` | file written by `sutra mode`; read when `SUTRA_MODE` is unset |
| `SUTRA_OPENCODE_CONFIG` | unset; otherwise `$XDG_CONFIG_HOME/opencode/opencode.jsonc`, then `opencode.json`, else `opencode.json` | OpenCode config path used by install, uninstall, detect, status and doctor, including the plugin location under its directory; `--config` takes precedence |
| `SUTRA_PYTHONPATH` | parent directory of the installed `sutra` package | import path written as `pythonPath` in the generated DeepSeek Harness bundle and profile preset; the bundle passes it as `PYTHONPATH` to its Python subprocess |
| `SUTRA_SEARCH` | `off` | legacy effort switch, still honored when `SUTRA_MODE` is unset: `off`, `safe`, `balanced` or `aggressive` |
| `SUTRA_SEARCH_PASSES` | `4` | advanced legacy pass cap for `SUTRA_SEARCH=aggressive` (1-16); modes derive their own pass count |
| `SUTRA_SEARCH_BUDGET_MS` | `50` | retained for compatibility and validated (1-5000 ms), but no longer a stop condition: the pass cap is the deterministic bound (see below) |
| `SUTRA_LEDGER_FILE` | unset | optional JSONL path for scoped failure records; unset keeps the ledger in memory only |
| `SUTRA_SEARCH_OVERHEAD` | `nominal` | how SROF prices a plan's own cost: `nominal` keeps ranking host-independent, `measured` charges the share of the mode's budget the plan used. See [optimization-model.md](../architecture/optimization-model.md#srof--the-resource-objective) |
| `SUTRA_REPLAY` | `1` | reuse a read-only tool result before the call runs, where the host asks first; off in `off` mode. See [redundancy.md](../architecture/redundancy.md) |
| `SUTRA_REPLAY_FILE` | `$HERMES_HOME/cache/sutra-replay.json` | where the bounded reuse store lives; one file per user, never shared |
| `SUTRA_REPLAY_TTL_SECONDS` | `600` | how long a recorded read stays reusable |
| `SUTRA_REPLAY_MAX_ENTRIES` | `64` | most recorded reads kept; the oldest are evicted |
| `SUTRA_REPLAY_MAX_RESULT_BYTES` | `262144` | largest result worth storing (256 KiB) |
| `SUTRA_PROMPT` | by mode | trim older recoverable tool results out of the outbound request (Hermes `llm_request` stage and the OpenCode `shorten-results` seam): on in `balanced`/`aggressive`/`beast`, off in `off` mode and in the legacy `SUTRA_SEARCH` path; `0` explicitly disables it in an active mode. See [integrations.md](../integrations/integrations.md) |
| `SUTRA_PROMPT_KEEP_LAST` | by mode | how many of the newest messages are never touched: `4` in `balanced`, `3` in `aggressive`, `2` in `beast` |
| `SUTRA_PROMPT_MIN_MESSAGE_BYTES` | by mode | a tool result smaller than this is not worth trimming: `8192` in `balanced`, `1024` in `aggressive`, `512` in `beast` |
| `SUTRA_PROMPT_MIN_REQUEST_BYTES` | by mode | a request smaller than this is left alone entirely: `65536` in `balanced`, `8192` in `aggressive`, `4096` in `beast` |
| `SUTRA_PROMPT_MIN_SAVING_PERCENT` | by mode | refuse a rewrite that would remove less than this share of the request: `25` in `balanced`, `10` in `aggressive`, `0` in `beast` (and `0` on the legacy opt-in path), because a small trim still moves the cached prefix. Explicit values override the mode. See [ab-benchmark.md](../development/ab-benchmark.md#the-cost-of-the-request-stage) |
| `SUTRA_PROMPT_MAX_MESSAGES` | by mode | most tool results trimmed from one request: `8` in `balanced`, `32` in `aggressive`, `64` in `beast` |
| `SUTRA_PROMPT_STORE_HOST` | `1` | keep a copy of a host-produced tool result before shortening it, so the trimmed bytes stay restorable; when the store refuses (disabled, full, too large) that result goes out byte-identical |
| `SUTRA_PROMPT_PREVIEW` | `1` | keep a head and a tail of a trimmed result beside its marker, so the model keeps the shape it already read |
| `SUTRA_PROMPT_PREVIEW_HEAD` | by mode | bytes kept from the start of a trimmed result: `1536` in `balanced`, `512` in `aggressive`, `384` in `beast` |
| `SUTRA_PROMPT_PREVIEW_TAIL` | by mode | bytes kept from the end of a trimmed result: `768` in `balanced`, `256` in `aggressive`, `192` in `beast` |
| `SUTRA_CACHE_TTL_SECONDS` | `3600` | how long an in-memory frozen prefix snapshot stays eligible for replay; conservative because provider cache lifetimes are not guaranteed (Anthropic 5m/1h, DeepSeek "hours to days"); `0` disables freezing and replay |
| `SUTRA_CACHE_MAX_ENTRIES` | `64` | most `(namespace, provider, model, session_id)` cache-ledger rows kept in memory; oldest are evicted. Namespace includes host, profile, store and proxy upstream |
| `SUTRA_CACHE_MAX_BYTES` | `33554432` | cap on frozen prefix snapshot bytes held in memory (32 MiB) |
| `SUTRA_LANGUAGE` | `0` | advanced legacy wording gate for `SUTRA_SEARCH`; modes enable wording themselves and never apply it to code, quotes or fenced blocks |
| `SUTRA_MAX_TOKENS` | unset | advisory token ceiling per result; unset means no token budget |
| `SUTRA_TOKENIZER` | `byte-estimate` | `byte-estimate` or `tiktoken` (falls back when unavailable) |
| `SUTRA_TELEMETRY` | `0` | enable OpenTelemetry export; see [telemetry.md](telemetry.md) |
| `SUTRA_TELEMETRY_ENDPOINT` | `http://localhost:4318/v1/metrics` | OTLP HTTP metrics endpoint |
| `SUTRA_TELEMETRY_SAMPLE_RATE` | `1.0` | trace sampling ratio from `0.0` to `1.0`; metrics are not downsampled, and `0.0` disables both metric recording and spans |
| `SUTRA_IMPACT` | unset | set to `1` to collect aggregate impact measurements for `sutra impact`; any other value or unset leaves collection off |
| `SUTRA_IMPACT_DIR` | `~/.sutra/impact` | directory holding the Impact aggregate database `impact.db` |
| `SUTRA_IMPACT_HOSTS` | unset | comma-separated host names allowed to collect beyond Hermes (`codex`, `claude-code`, `mcp`); Hermes needs no entry |
| `SUTRA_JSON_ITEMS` | retired | ignored; a warning is logged if set |

The `SUTRA_IMPACT*`, `SUTRA_OPENCODE_CONFIG` and `SUTRA_PYTHONPATH` rows are
read by the impact collector, installer and DeepSeek Harness adapter rather than
`config.py`. `SUTRA_IMPACT_HOSTS` matches the integration names exactly and is
only consulted when `SUTRA_IMPACT=1`; all three impact settings are
collection controls, and upload requires explicit enrollment with `sutra impact
enroll` (see [telemetry.md](telemetry.md) and [faq.md](../guides/faq.md)).

A `by mode` default is a starting point, not a fixed value: setting any
`SUTRA_PROMPT_*` variable overrides the default for the mode in force, so an
installation can deepen one cap without adopting the rest of that mode. `off`
resolves the `balanced` caps because the stage never runs in that mode (and no
compression or other SUTRA stage runs either), and `SUTRA_PROMPT=0` disables an
otherwise mode-enabled stage. `sutra config --json` exposes the resolved
`mode_features` profile beside the scalar fields.
The `SUTRA_CACHE_*` variables size the in-memory provider-prefix ledger
(`cache_state.py`); it never persists to disk and falls back to the plain
request path when no session key is available. Rows are scoped by host,
profile (`HERMES_HOME`), store directory, proxy upstream and provider/model/
session, so profiles or upstreams sharing a process never share a ledger row.
The ledger is per-process: restarting the host or proxy, or using a fresh
subprocess per turn (the OpenCode plugin or stateless `sutra optimize-request`),
loses frozen-prefix replay and cache-hit accounting and can cold-rewrite the
prefix, while recovery stays exact. See
[cache.md](cache.md#cache-aware-request-state-in-memory).

The result stage follows the same ladder for test- and log-shaped text: its
effective cap is `4096` bytes in `balanced` and `2048` bytes in `aggressive`
and `beast`; `off` performs no result rewrite at all, so `SUTRA_MAX_BYTES` and
the preview budgets are inert. JSON documents, patches and tracebacks never
take this path. Every trim still carries the head/tail preview and recovery
marker, so omitted bytes restore by id; an explicit `SUTRA_MAX_BYTES` below the
adaptive cap still wins.

## Optimization modes

`SUTRA_MODE` is the normal switch: `balanced` (default), `off`, `aggressive` or
`beast`. A normal installation needs no other optimization variable; the plans,
passes, combination order, reuse policy, search bound, request-stage trimming,
adaptive result cap, default result head/tail preview budgets, agent-policy
level and enhanced-parser gate are all derived from the mode through the single
`ModePolicy` table in `mode_policy.py`. It selects which deterministic plans
run, how many passes they get and which repeated calls Ponytail may reuse.
`balanced`, `aggressive` and `beast` keep the base head/tail compression path and
its recovery; `off` is the full disable identical to `SUTRA_ENABLED=0`, so no
compression, marker, store write, stats record or request edit runs, and the
mode table's `off` head/tail values are inert. Explicit
`SUTRA_HEAD_BYTES`/`SUTRA_TAIL_BYTES` override the mode default in active modes.
An explicit legacy `SUTRA_SEARCH=off` still only turns off search and keeps base
compression.

Set it in the environment for one process:

```bash
SUTRA_MODE=balanced sutra compress --file result.log
```

or persistently, without editing a shell profile:

```bash
sutra mode balanced
sutra mode            # show the resolved mode and policy
sutra mode off --clear
```

`sutra mode` writes `~/.sutra/mode`, or `SUTRA_MODE_FILE` when set. The file is
re-read on every call and an unknown stored value falls through to the next
source with a warning. Precedence is `SUTRA_MODE`, then the mode file, then
legacy `SUTRA_SEARCH`, then `balanced`.

`SUTRA_SEARCH` remains supported for existing installations and maps to the
legacy one-plan policies described in [modes.md](modes.md#migration-from-sutra_search).
It preserves the historical opt-in request stage and zero savings floor; an
explicit `SUTRA_MODE`, the mode file, or the default `balanced` mode enables the
default-on request trimming and mode savings floor. Setting `SUTRA_MODE` does
not delete the legacy variable; remove it if you want the mode alone to define
behavior. `SUTRA_LANGUAGE` still gates wording in the legacy
`balanced`/`aggressive` paths but not in the four-mode policies.

## Store behaviour

Originals live under `$HERMES_HOME/cache/sutra-store/` by default, or under
`SUTRA_STORE_DIR` when set. On POSIX the directory is created `0700` (an
existing loose directory owned by the current user is tightened where chmod is
supported) and files are written atomically as `0600`; on Windows those mode
bits are not enforced and the user-profile ACLs apply. Symlink/owner/`nlink`
checks and `O_NOFOLLOW` are POSIX guarantees; Windows uses `lstat` regular-file
checks. Ids are validated against `^su_[0-9a-f]{32}$` before any path is built.
Engine recovery ids are deterministic truncated SHA-256 content hashes;
host-retainer ids are keyed with a per-store secret (`.sutra-host-key`,
`0600`, no-follow on POSIX) as a truncated HMAC-SHA256 so they stay stable on
this install without exposing a raw content fingerprint; a direct `Store.put()`
without an explicit id uses random `secrets.token_hex(16)`. None of these are
capability tokens; restore checks recorded session ownership and entry
integrity. Retention is bounded by the entry, total-size, count and age limits
above.

Originals are encrypted at rest with AES-256-GCM using a random 32-byte key
from `sutra-store.key` (`0600` on POSIX) beside the store directory, or
`SUTRA_STORE_KEY_FILE` when set. A copied store without its key cannot be read,
and metadata remains plaintext (sizes, SHA-256, tool and session labels). The
same user's processes can read the key file, and a copy of the home directory
that includes both files can decrypt the store. New writes fail closed when the
key or encryption support is unavailable; legacy v1 plaintext entries are
readable and migrate lazily. Losing the key loses the cache entries; set
`SUTRA_STORE=0` to disable retention entirely. Older version downgrade loses
encrypted cache entries. Python key/plaintext memory is not zeroized; the Rust
native store zeroizes key arrays on drop, but allocator/core-dump/swap copies
are outside SUTRA's control.

## Recovery bounds

`sutra_restore` returns at most `SUTRA_RECOVERY_MAX_BYTES` per response (8 KiB by
default, 64 KiB hard maximum) and at most `SUTRA_RECOVERY_MAX_MATCHES` matching
lines per search (5 by default, 20 hard maximum). `mode="full"` refuses above the
response cap; explicit `bytes` and `lines` pages remain available. A single line
longer than the cap is returned clipped.

A restore is also bound to the entry's recorded session owners: a supplied
caller session must match an owner, a session-owned entry with no caller session
is denied by default, and an unowned entry cannot be claimed by a supplied
session. `sutra restore --unscoped` or `SUTRA_RESTORE_UNSCOPED=1` is the explicit
operator escape for an owned entry when no session context is available; it never
overrides a mismatched supplied session. The raw MCP stdio server has no
per-call session context and ignores session arguments from the model.

## Agent policy

Agent policy guidance follows the unified optimization mode and is delivered
to every supported host as one bounded section: Hermes freezes it into each new
session through its documented `register_system_prompt_section` API, and the
other hosts carry the same text through their own prompt or request seams.
`balanced` (the installed default) enables the balanced policy level with the
lean text; `aggressive` and `beast` enable the aggressive level with the tiny
text; `off` resolves the policy to off and returns an empty section, so prompts
and requests stay byte-identical. See [agent-policy.md](agent-policy.md) for the
carrier list, variants and safeguards.

`SUTRA_POLICY` remains an advanced explicit override for developers (`off`,
`balanced` or `aggressive`) in active modes; unset, it derives from
`SUTRA_MODE` (`off`→`off`, `balanced`→`balanced`, `aggressive`/`beast`→`aggressive`).
`SUTRA_POLICY_VARIANT` overrides the default `compact` text; `standard`, `lean`
and `tiny` remain available. An explicit `SUTRA_MODE=off` (or persisted mode
file), `SUTRA_POLICY=off` and `SUTRA_ENABLED=0` all keep the carrier silent;
`SUTRA_MODE=off` and `SUTRA_ENABLED=0` are full disables that also stop
compression, new store writes, stats and request edits.

Policy text is SUTRA-authored and static. It never writes `config.yaml` or any
host prompt template, and a build without the Hermes section API falls back to
the request middleware instead. Claude Code and Codex installers add the
policy `SessionStart` hook by default, OpenClaw writes the conversation-access
manifest contract, and uninstall removes them.

## Exact-duplicate reuse

A legacy `SUTRA_SEARCH` value enables a bounded second stage that tries cheap
formatting strategies (line endings, unicode spaces, trailing spaces, blank
runs, deep indentation) on text the engine already compressed. Every candidate
must pass the protected-span check (paths, URLs, numbers, identifiers,
commands, negations, error and security terms all survive) and must be
strictly smaller; at most `SUTRA_SEARCH_PASSES` passes run. The pass count is
the bound, not a clock: `SUTRA_SEARCH_BUDGET_MS` is still parsed and range
checked but no longer stops the loop, because a wall-clock stop made two
identical inputs produce different outputs when the host was busy. `off` is the
default and changes nothing.
The modes differ in how much they are allowed to try, not in what they accept:

| Mode | Passes | Strategies | Combination search |
|---|---|---|---|
| `off` | none | none | no |
| `safe` | 1 | formatting only; never the language pass | no |
| `balanced` (also `on`) | 1 | formatting, plus language when `SUTRA_LANGUAGE=1` | no |
| `aggressive` (also `maximum`) | `SUTRA_SEARCH_PASSES` | formatting, plus language when `SUTRA_LANGUAGE=1` | yes, only after no single strategy is accepted |

Every mode applies a candidate only when it is strictly smaller and passes the
protected-span check against the text at the start of the run. The combination
search tries an ordered pair of strategies under the same validator and the
same time budget; a pair is accepted only if it saves at least
`min_saved_bytes` (one byte by default) and is the best-ranked pair.

`SUTRA_LANGUAGE=1` adds one more strategy, only while a search mode is active:
a fixed table of verbose phrases and politeness fillers is removed from prose
lines outside fenced blocks, quoted strings and marker lines. It is
deterministic, never paraphrases, and every candidate still passes the same
protected-span check, so negations, numbers, identifiers, commands, paths,
URLs, error and security terms survive or the candidate is rejected.

With `SUTRA_REUSE=1` (default), a result that exactly matches an earlier
compressed result in the same process session is replaced by a marker quoting
the earlier id. Only plain text rewritten by the `head-tail`, `dedupe` or `ansi`
rules is remembered; diffs, JSON documents and tracebacks are never replaced by
a reference. Before a marker is emitted, the store entry is checked for
existence, size, hash and TTL. The in-process index holds hashes and ids only
(not content), is bounded to 64 sessions × 128 digests, and resets on restart.
A hit is reported as rule `reuse` in the statistics log.

## Provider-side isolation

The store follows `HERMES_HOME` / `SUTRA_STORE_DIR` per profile. A Claude Code
hook and its MCP server must use the same store, or a marker written by one is
`not_found` in the other. Set `SUTRA_STORE_DIR` (or `HERMES_HOME`) in both
environments when you configure them separately.

The API form is `sutra.configuration()`, which returns every resolved value as a
frozen, inspectable object, including `policy_mode`, `reuse` and
`reuse_min_bytes`.

## Conceptual configuration, and the one resolver

Configuration is grouped by concern. SUTRA does not read a configuration file
and has no second configuration system: `config.py` is the single resolver, and
environment variables are its only input. The grouping below shows how the
settings relate, without implying a file exists:

```yaml
mode: balanced            # SUTRA_MODE=off|balanced|aggressive|beast
optimization:
  compression: true       # SUTRA_ENABLED
  reuse: true             # SUTRA_REUSE, SUTRA_REUSE_MIN_BYTES
  language: false         # SUTRA_LANGUAGE (legacy paths only)
  search:
    maximum_effort: true  # legacy SUTRA_SEARCH=aggressive
    passes: 4             # SUTRA_SEARCH_PASSES (legacy paths only)
    budget_ms: 50         # SUTRA_SEARCH_BUDGET_MS (recorded, not a stop)
safety:
  protected_spans: true   # always on; preserve.py has no off switch
  mandatory_context: true # context items marked mandatory are never dropped
  probability_cutoff: 0   # no probabilistic exclusion at any setting
cache:
  result_cache: true      # SUTRA_STORE and the SUTRA_STORE_* bounds
  tool_result: explicit   # redundancy.py; a host must ask
  provider_prompt: unobservable
accounting:
  prices: caller-supplied # sutra cost flags; no price table ships
benchmarks:
  tokenizer: o200k_base   # bench/maximum.py; labelled estimated without tiktoken
```

Two rows deserve their own sentence. `probability_cutoff: 0` is not a default
that can be raised: no rule in this project drops content because it is
probably unimportant. And `protected_spans` is not a toggle — every candidate
must pass the protected-span check or it is not applied; there is no setting
that turns safety off.


## Hybrid optimizer weights

The request-wide hybrid controller is enabled by `SUTRA_MODE` (active modes) and needs no separate switch; `off` disables it. Its relative cost weights can be overridden with `SUTRA_COST_WEIGHT_UNCACHED_INPUT`, `SUTRA_COST_WEIGHT_CACHED_INPUT`, `SUTRA_COST_WEIGHT_CACHE_WRITE`, `SUTRA_COST_WEIGHT_OUTPUT`, `SUTRA_COST_WEIGHT_RESTORE` and `SUTRA_COST_WEIGHT_RETRY`. Defaults are `1.0`, `0.1`, `1.25`, `5.0`, `1.0` and `1.0`; invalid values warn once and fall back. These are relative token weights, not provider prices; currency accounting still requires explicit `cost.Pricing`. The uniform host carrier described in [agent-policy.md](agent-policy.md) delivers policy guidance while SUTRA is active and is silent in `off` mode. The hybrid layer's conditional `policy` insertion is separate: it runs only with `--inject-policy` or explicit expected-output benefit inputs, skips a request that already carries the policy marker, and is never present in `off` mode.
