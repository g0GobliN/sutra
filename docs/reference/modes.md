# Optimization modes

SUTRA exposes four modes: `off`, `balanced`, `aggressive` and `beast`. A mode is a
resource and search-effort policy. It is not a different compression guarantee,
and it does not change the protected-span rules: every candidate in every mode
must survive the same exact preservation check before it can replace a byte.

`balanced` is the installed default: an installation that sets nothing gets
formatting, wording, safe reuse, agent policy guidance, mode-enabled request
trimming and the enhanced parsers. `off` is the explicit full disable, identical
to `SUTRA_ENABLED=0`: no compression, no marker, no store write, no stats
record and no request edit, plus an empty policy section that leaves the prompt
byte-identical; restore, stats, doctor, mode and setup keep working. Existing
installations remain compatible: the legacy `SUTRA_SEARCH` and `SUTRA_LANGUAGE`
variables are still honored when `SUTRA_MODE` is unset, and an explicit legacy
`SUTRA_SEARCH=off` still only means "no search" and keeps base compression.
Public APIs, markers and adapters are unchanged.

## Set a mode

```bash
sutra mode                 # show the current mode, its source and its policy
sutra mode balanced        # write the mode file (~/.sutra/mode)
sutra mode off --clear     # remove the mode file
sutra mode aggressive --json
```

`--json` works for all three forms and prints one JSON document. Showing emits
`mode`, `source`, `mode_file`, `policy` and `engines`; setting and clearing emit
that same resolved state plus `action` (`"set"` or `"clear"`) and the `written`
or `cleared` path.

The mode file lives at `~/.sutra/mode`, or at `SUTRA_MODE_FILE` when set. Writing
it is atomic and validates the name first. It is read on every call.

Resolution order, highest first:

1. `SUTRA_MODE` in the environment;
2. the mode file;
3. the legacy `SUTRA_SEARCH` value (see [Migration](#migration-from-sutra_search));
4. `balanced`.

An unknown `SUTRA_MODE` logs a warning and falls through to the next source
instead of silently forcing a mode. An unknown value passed to `sutra mode` is
rejected and nothing is written.

## What each mode enables

`balanced`, `aggressive` and `beast` keep the base compression path: a result
larger than `SUTRA_MAX_BYTES` is rewritten to a head and tail with a recovery
marker, using mode-default preview budgets of `6144`/`3072` bytes in `balanced`,
`4096`/`2048` in `aggressive` and `3072`/`1536` in `beast` (explicit
`SUTRA_HEAD_BYTES`/`SUTRA_TAIL_BYTES` override them). `off` performs no
compression at all, so the `12288`/`6144` values in the mode table are inert.
Test- and log-shaped text (not JSON, diffs or tracebacks) uses an adaptive cap
lower than the configured threshold: `4096` bytes in `balanced` and `2048`
bytes in `aggressive` and `beast`, so smaller test and log results still get a
recoverable preview and marker. The tabular (CSV, TSV, Markdown, SQL-style
rows) and structured test-report (JUnit XML, pytest JSON, Jest JSON) parsers
run in the active modes on every host automatically; `off` skips all
compression (and legacy `SUTRA_SEARCH=off` keeps the earlier parser set
byte-for-byte).

| Mode | Optimization plans | Passes | Reuse policy | Approx. search bound | Request stage | Adaptive cap | Agent policy |
|---|---|---:|---|---:|---|---:|---|
| `off` | none (full disable, same as `SUTRA_ENABLED=0`) | 0 | off | none | off | none | off (empty prompt section) |
| `balanced` | formatting, wording | 2 | `SAFE_TO_REUSE` only | 50 ms nominal | on, 25% savings floor | 4096 B | balanced |
| `aggressive` | formatting, wording, formatting+wording | 4, pair combinations | `SAFE_TO_REUSE` and `REQUIRES_REVALIDATION` | 150 ms nominal | on, 10% savings floor | 2048 B | aggressive |
| `beast` | same as aggressive | 8, pair and triple combinations | same as aggressive | 400 ms nominal | on, 0% savings floor | 2048 B | aggressive |

- **Formatting** is the deterministic set already described in
  [configuration.md](configuration.md): line endings, unicode spaces, trailing
  spaces, blank runs and deep indentation.
- **Wording** removes filler and repeated prose from ordinary sentences with
  three deterministic passes: a verbose-phrase table (`in order to` → `to`), a
  subordination compaction that keeps the conjunction and drops the relative
  clause (`X, which means that Y` → `X, meaning Y`), and a line-opening reminder
  removal (`Note that X` → `X`). It keeps the sentence's grammatical skeleton —
  no paraphrase, no synonym selection, no clause reordering — and it skips code,
  fenced blocks, commands, quoted material and any line carrying shell or
  template syntax.
- **Ponytail** runs where a host asks before dispatching. `redundancy.py`
  classifies a repeated call as `SAFE_TO_REUSE`, `REQUIRES_REVALIDATION`,
  `MUST_EXECUTE` or `UNKNOWN` from dependency snapshots, and `replay.py` serves
  the recorded result in the Hermes `tool_execution` middleware, the one shipped
  frame that can hand back a stored result instead of re-running the call. Reuse is limited to
  structured read-only tools naming a regular file in the same session, with
  the dependency stamp still matching. Tests, lint, type checks, security scans,
  writes, commands, directory listings and remote fetches are never reused, in
  any mode. A host with a pre-execution stage asks `sutra pre-execute` about
  the call — the DSH plugin on `tools/pre-execute`, the generated OpenClaw
  plugin on `before_tool_call` — and the answer is `allow`, or `deny` quoting the recovery id of the
  result that identical call already produced, which the agent exchanges for
  the exact bytes with `sutra_restore`. The post-call compression forwards the
  session and the arguments to `sutra compress`, so the entry carries the same
  identity the pre-call lookup uses; a compression that omits them stores a
  result no repeat can match. The index is keyed on the tool name and
  the canonical JSON of its arguments inside one session, keeps a bounded
  number of calls, and verifies the store before it suggests one, so a pruned
  or expired entry is never offered. Only a tool whose effect is its output can
  be skipped this way: the same read-only predicate the reuse index uses gates
  the index, so a write, a command or a fetch is recorded and suggested never,
  because its bytes are not its outcome. A record also carries the dependency
  stamp of every file its arguments named, on the same size, mtime and hash
  basis `redundancy.py` uses. A lookup whose stamp cannot be reproduced — the
  file changed, or a relative path now resolves from another working directory
  — is never offered, and the record is dropped so the next call does the read.
  Retaining a call identity also needs a
  result of a single text entry, since one recovery id restores one entry. A
  post-tool hook (Claude Code, Codex, MCP, CLI) cannot skip a call that already
  ran, so those surfaces compress results
  instead of skipping
  them. See [redundancy.md](../architecture/redundancy.md).
- **Agent policy guidance** follows the optimization mode. `balanced` enables
  the standard bounded guidance through the Hermes per-session prompt section;
  `aggressive` and `beast` enable the stronger guidance; `off` resolves the
  policy to off and returns an empty section, so the prompt stays byte-identical.
  `SUTRA_POLICY` remains an advanced explicit override (`off`, `balanced` or
  `aggressive`) in active modes, but cannot add guidance in `off` mode. See
  [agent-policy.md](agent-policy.md).
- **Request trimming** is enabled by the mode on the Hermes `llm_request` stage
  and the OpenCode `shorten-results` seam: older tool results in the outbound
  copy are shortened to a head, a tail and the recovery marker they already
  carry, so the removed bytes remain restorable by id. Both stages apply the
  same keep-last window, request-size floor, per-message floor, savings floor,
  citation/dependency protection, duplicate collapse and message cap. The stored conversation is
  not modified, the newest messages are never touched, and a result SUTRA never
  compressed is retained in the recovery store first and then shortened against
  the id that write returned; when the store refuses, that result is left
  byte-identical. A payload that appears repeatedly in the older window keeps its
  first copy and every later copy becomes a pointer to that copy's id, so
  redundancy is removed before size is. Which older results
  go first is a context-value
  decision (`V = w_r R + w_i I + w_d D + w_u U + w_t T` over citation, overlap with
  the latest question, restorability and position), not an age order, and a result
  that a later assistant or user message cites by its recovery id — or refers to by
  a distinctive name it contains, such as a path or a symbol — is never touched.
  `off` mode always disables the stage; an explicit `SUTRA_PROMPT=0` disables it
  in an active mode. The legacy `SUTRA_SEARCH` path keeps the older opt-in
  default (`SUTRA_PROMPT=1`). See [integrations.md](../integrations/integrations.md).

  Because a rewrite moves the cached prompt prefix, each active mode has a
  minimum saving floor: `balanced` rewrites only when the trim removes at least
  25% of the request, `aggressive` accepts 10% and `beast` accepts any positive
  saving. This follows the live paired-trial evidence in
  [ab-benchmark.md](../development/ab-benchmark.md#the-cost-of-the-request-stage): a rewrite of
  18–24% of the request cost more prompt tokens than it saved, while a 25% floor
  removed that net cost. `SUTRA_PROMPT_MIN_SAVING_PERCENT` remains an explicit
  override for every mode.

  The depth of that trimming follows the mode: the size a result must exceed, the
  request-size floor, how many results one request may lose, how many recent
  messages stay untouched, how large the preview is and the savings floor all
  deepen together. With the savings floor lifted (`SUTRA_PROMPT_MIN_SAVING_PERCENT=0`),
  `bench/request_stage.py` measures on one 513 KB request carrying 40 recoverable
  results: `balanced` removes 15.3% (8 results), `aggressive` 71.7% (32
  results), `beast` 91.1% (40 results); on a 73 KB request of 40 smaller results
  the deeper caps remove 15.7% and 31.5% where `balanced` leaves the request
  alone. With the default floors, `balanced` refuses that 15.3% rewrite and
  `aggressive`/`beast` accept their deeper trims. Every mode keeps a preview
  beside the marker; `beast` keeps a smaller one (384 bytes of head, 192 of
  tail) because a marker alone made an agent re-read the file in pieces, which
  cost more than the removed bytes saved. A result the request cites by its
  recovery id, or by a distinctive name it contains, is still never touched in
  any mode, and an explicit `SUTRA_PROMPT_*` variable replaces the mode default
  for that cap. Each rewrite is counted for the mode that made it, so
  `sutra.metrics_snapshot()["prompt"]` reports live `requests`, `rewritten`,
  `unchanged` and `saved_bytes` per mode instead of only the fixture above.

The nominal bound is not a deadline. The pass count and the payload size cap are
the deterministic bounds, so the same input selects the same plan on an idle and
a loaded machine. Elapsed milliseconds are measured and reported, but they are
not converted into tokens or currency and do not change the winning candidate.

## The decision, in one place

`mode_policy.py` owns the immutable `ModePolicy` table for every mode feature:
optimizer plans, passes and search bounds, request-stage caps and savings
floor, adaptive result cap, agent-policy level and the enhanced-parser gate.
`config.py` resolves the environment once and applies explicit advanced
overrides on top of that profile; `orchestrator.py` consumes the optimizer
portion. For an active mode it:

1. lists the applicable plans;
2. orders them with the SMESP priority rule;
3. runs each plan's bounded passes through the existing engines;
4. validates every accepted candidate with `preserve.preservation_ok`;
5. rejects a plan whose net benefit is not positive (SROF, `SUTRA_SEARCH_OVERHEAD`);
6. ranks the survivors with SEOF and selects the lowest-cost admissible plan
   with SACE, reporting the Pareto front.

The report includes the plans evaluated, the chosen plan, the measured saving,
the trace and the reason when nothing was chosen. A mode with a larger budget
therefore has a larger recorded trace, not a promise of a larger saving.

Quality is `1.0` when the exact validator accepted the candidate and `0.0`
otherwise. Risk is `0.0` because there is no semantic model to estimate it. The
honest description is "unknown, bounded by exact validation", not "safe".

## Structured payloads and patches

JSON documents and patches are never passed to the optimization engines. A patch
is returned byte for byte. A JSON document may still be reduced by the base
engine's string-field elision, with the original recoverable, and must still
parse after the rewrite; the optimization layer does not touch it.

This is deliberate: modes must not turn a patch into a modified diff or make a
JSON document invalid in exchange for a few bytes.

## Migration from `SUTRA_SEARCH`

`SUTRA_SEARCH` is still read and still selects the legacy policies:

| `SUTRA_SEARCH` | Equivalent result |
|---|---|
| `off` (explicit opt-out) | no search |
| `safe` | one formatting pass, wording disabled |
| `balanced` | one formatting pass; wording only when `SUTRA_LANGUAGE=1` |
| `aggressive` | `SUTRA_SEARCH_PASSES` passes with pair combinations; wording only when `SUTRA_LANGUAGE=1` |

Setting `SUTRA_MODE` takes precedence over `SUTRA_SEARCH` but does not erase it:
remove `SUTRA_SEARCH` when you want the mode alone to describe the policy. An
explicit `SUTRA_MODE=off` or persisted `sutra mode off` is the full disable
described above; only the legacy `SUTRA_SEARCH=off` value is the search-only
opt-out. The legacy path keeps its historical compression policies and its
opt-in request stage with a zero savings floor; explicit, file-selected or
default `balanced` mode gets the default-on request trimming, mode savings floor
and enhanced parsers. Mode-gated policy guidance, enhanced parsers, the adaptive
result cap and default result head/tail preview budgets follow the resolved
active mode as before; the legacy request stage keeps its historical caps and
opt-in default.

`SUTRA_LANGUAGE=1` no longer gates wording in `balanced`, `aggressive` or
`beast`; those modes enable it as part of their policy. It still gates wording
in the legacy `balanced` and `aggressive` paths.

## Reuse in `off`

Exact-duplicate reuse is disabled when `off` is selected explicitly through
`SUTRA_MODE` or the mode file, because that is a full disable: no compression
or reuse runs and existing entries stay restorable. It remains enabled for the
legacy `SUTRA_SEARCH=off` path, where `off` only means "no search", so an
existing installation that uses the old variables keeps its previous behavior.
`SUTRA_REUSE=0` disables it in every case.

## Measured behavior

The mode benchmark in `bench/modes.py` compares the four modes through
`core.process_text` with a fresh local store per trial. It reports exact bytes,
`o200k` token counts of what the model would read, whether the text changed,
recovery status, elapsed time and the orchestrator trace. It does not call a
model, does not see a provider's own counters and makes no cost claim: the token
column is a tokenizer measurement of the payload, not a billed-usage figure.

Every committed fixture is smaller than the default `SUTRA_MAX_BYTES`, so none
exercises head/tail elision on its own, while the generated large payloads are
dominated by it. `off` is a full disable (identical to `SUTRA_ENABLED=0`), so
the `off` column is a true raw-passthrough baseline: every input is returned
byte-for-byte with no marker, store write, stats record or request edit.

The recorded run over the eleven workloads (830,619 input bytes, 236,175 tokens
on this host) measured 830,619 bytes in `off` and 569,834 in each active mode.
The 260,785-byte difference is the base head/tail/JSON elision on the large
generated payloads plus the wording pass on prose: `synthetic-prose` 98.91%,
`synthetic-log` 90.02%, `synthetic-json` 89.90%, `verbose-instructions` 22.07%,
`compiler-errors` 4.53% and `repeated-test-output` 1.79% smaller than `off`.
`aggressive` and `beast` returned the same bytes as `balanced` on this corpus
because none of these fixtures has a second applicable transformation for the
extra combinations to find. That is a statement about the corpus, not a
guarantee that deeper search never helps: the modes differ in plans evaluated
and passes run, and the recorded trace shows it. Elapsed medians depend on the
host, load and whether native extensions are built, and are reported without
treating them as a mode ranking.

The same run counts tokens as well as bytes, with the `o200k_base` tokenizer
applied to the text the model would read. Bytes and tokens are reported
separately because they are different measurements and do not move together:

| Mode | Bytes out | Byte cut | Tokens out | Token cut | Summed median |
|---|---:|---:|---:|---:|---:|
| off | 830,619 | 0.00% | 236,175 | 0.00% | 0.21 s |
| balanced | 569,834 | 31.40% | 157,778 | 33.19% | 0.26 s |
| aggressive | 569,834 | 31.40% | 157,778 | 33.19% | 0.26 s |
| beast | 569,834 | 31.40% | 157,778 | 33.19% | 0.24 s |

Two things follow from that table and neither is a rounding artefact. The token
cut is not the byte cut: `verbose-instructions` loses 22.07% of its bytes and
24.17% of its tokens, while `synthetic-log` loses 90.02% of its bytes and
89.48% of its tokens, because a saved byte is not a fixed fraction of a token.
All three active modes returned the same token count on this corpus because the
same base elision and wording pass are the only transformations triggered; the
timing spread is host noise, so no mode ranking should be read into it.

`bench/modes.json` is the raw record: it names the commit and host it measured.
Re-running `python3 bench/modes.py` regenerates it for the current checkout,
which is the only way those numbers should be quoted.

## Limits

- A mode cannot make a host call an API it does not expose. Ponytail reuse runs
  in the Hermes middleware because it is the only shipped pre-dispatch frame;
  context selection needs a host that hands SUTRA the conversation before
  prompt assembly, which none of the shipped adapters do (`sutra context` takes
  the items explicitly).
- Wording is a deterministic prose rule set: a phrase table, a relative-clause
  compaction and a line-opening reminder removal. It does not paraphrase
  sentences or select synonyms, and it abstains on anything that looks like
  code, a command, a path or a template.
- The mode bounds are effort bounds. `beast` tries more combinations; it does
  not guarantee a better result, and it still returns the original when no
  candidate passes validation with a positive saving.
- There is no learned policy. Failure tracking is a bounded local ledger, and
  probabilities are not estimated from it.


## Request-wide hybrid optimizer

Active modes also run the request-wide hybrid controller (`hybrid.py`) on outbound requests at the seams that expose them: Hermes `llm_request`, the HTTP proxy, the `sutra optimize-request` CLI command, and the opt-in OpenCode `spoken_texts` extension (`SUTRA_OPENCODE_SPOKEN_TEXT=1`). It composes the existing recoverable tool-result trimming with deterministic preview and compaction layers for system/developer instructions (including nested text blocks), top-level and nested tool-schema descriptions (schema structure and other keys unchanged, `$schema` annotations stripped recursively and descriptions capped by mode), older assistant messages (recoverable previews, including re-preview of existing previews), memory entries, conditional policy guidance, and an additional `tool_history` layer that shortens older tool results beyond the request-stage message cap when a retainer is available. `off` disables it and leaves requests byte-identical; legacy `SUTRA_SEARCH` installs keep it disabled.

| Mode | Min layer ratio | Min layer bytes | Max rounds | History min bytes / max msgs | History preview head/tail | Cited max lines / fence keep | Extra tool min bytes / max msgs | Extra tool preview head/tail |
|---|---:|---:|---:|---|---|---|---|---|
| `off` | — | — | — | — | — | — | — | — |
| `balanced` | 5% | 64 B | 6 | 64 B / 128 | 48 / 24 | 24 / 1024 B | 64 B / 256 | 32 / 16 |
| `aggressive` | 2% | 32 B | 6 | 64 B / 128 | 32 / 16 | 24 / 768 B | 64 B / 256 | 24 / 12 |
| `beast` | 0% | 16 B | 6 | 64 B / 128 | 24 / 12 | 32 / 512 B | 64 B / 256 | 16 / 8 |

| Mode | Instruction preview head/tail | Instruction directives / budget | Instruction fence bytes | Schema strip / description caps (top / nested) | Cache guard | Policy injection |
|---|---|---|---|---|---:|---|
| `off` | disabled | disabled | — | false / 0 / 0 | — | — |
| `balanced` | 384 / 64 | on, 192 B | 256 B | true / 16 / 8 | yes | explicit benefit only |
| `aggressive` | 384 / 64 | on, 192 B | 256 B | true / 16 / 8 | yes | explicit benefit only |
| `beast` | 96 / 48 | off, 0 B | 256 B | true / 16 / 8 | yes | explicit benefit only |

Active modes use the same six hybrid layers in fixed order: `instructions`, `tool_catalog`, `assistant_history`, `tool_history`, `memory` and `policy`, with `tool_results` (`prompt.prepare`) always run first. `off` has `enabled=False` and an empty layer tuple; `legacy_policy()` also returns a disabled profile. `max_rounds` is 6 in every active mode so all six configured layers fit within the bound in one call, and each layer applies at most once so a second pass is idempotent.

**Preview and recovery behaviour**

- **Citation windows and closed fences.** Cited non-fence lines are kept visible; if a cited line is too long to keep whole, the preview uses a bounded UTF-8 citation-window excerpt around the matched distinctive tokens, keeping every cited token span whole. Later-text citation checks read only later user and assistant spoken text, excluding later tool results and assistant tool-call arguments. Cited lines are capped per mode (24/24/32) so overflow is bounded deterministically. A closed cited fence is kept whole when it fits within the mode's fence cap (`fence_keep_bytes`) and budget; a larger closed cited fence becomes a bounded, syntactically closed excerpt with its opening line, cited/selected lines, deterministic omission marker and closing fence line. An unclosed cited fence refuses safely instead of being split.
- **Re-preview of older previews.** Older assistant messages and tool results that already carry a preview notice are re-previewed at the active mode's budgets by stripping the old notice and body selection while preserving existing recovery marker lines exactly. A preview already carrying the current compact notice is treated as up to date and skipped; older/legacy preview notices still re-preview at the mode budgets. No new store write is needed for an existing marker, and the result is idempotent per mode.
- **Instruction previews.** Top-level `system`/`instructions` values and system/developer message text segments can become a strictly smaller line-based preview that keeps head/tail lines, headings and directive keyword lines within the mode's directive byte budget, and complete small fences up to `instruction_preview_fence_bytes`. Container shapes, keys, non-text blocks and metadata are preserved. The preview marker uses a reserved placeholder until the final candidate passes layer gates and the savings floor; the original is retained and the marker finalized only then. When a retainer is unavailable or no preview is strictly smaller, the layer falls back to preserve-gated prose compaction.
- **Compact notices and markers.** Engine-generated preview notices and host/duplicate markers are compact: the host marker is 70 bytes instead of about 140 (47 → 32 `o200k_base` tokens with the benchmark placeholder id), the duplicate marker drops from 55 to 39 tokens, the preview notice from 17 to 10, the history preview notice from 23 to 10, the instruction notice from 18 to 12, the prompt-removal notice from 42 to 17 and the repeat-collapse notice from 67 to 20. A fresh host-marker preview folds notice and marker into one header line, 79 bytes / 33 tokens (`[sutra: request copy · id="su_…" sutra_restore]`) instead of 111 bytes / 42 tokens, and the instruction form into 93 bytes / 35 tokens (`[sutra: request copy · instructions; id="su_…" sutra_restore]`) instead of 125 bytes / 44 tokens. The `[sutra: request copy ·` prefix, `su_` plus 32 lowercase hex id grammar, `sutra_restore` pointer and exact byte recovery are unchanged; older separate markers and legacy preview notices remain recognised.
- **Marker ids.** All recovery ids match `su_` plus 32 lowercase hex characters. Engine recovery ids are content-addressed truncated SHA-256 hashes; host-retainer ids (including hybrid previews retained through `prompt.host_retainer`) are keyed with a per-store local secret (HMAC-SHA256 truncated to 32 hex characters) so the same payload maps to a stable opaque id on this install without exposing a raw content fingerprint. Ids are identifiers, not capability tokens; restore verifies entry integrity and recorded session ownership.

The controller uses relative weighted token costs (not currency prices) over uncached input, cached input, cache writes, output, restores and retries, charges a cache-invalidation penalty once to the final combined candidate relative to the baseline/warm prefix when cache state is supplied (including the initial `prompt.prepare` tool-result changes), and reports combined savings as the actual baseline-to-final delta rather than adding isolated percentages. Individual layers are not each charged the full penalty, so a combined saving that beats one invalidation still applies. A final combined check refuses any candidate whose weighted objective (input cost plus the single cache penalty minus explicit output benefit) does not beat the baseline; cold/no-cache decisions stay unchanged. Every layer is preserve-gated or recoverable; user messages, patches, JSON shapes and all non-description tool-schema fields are immutable. See [hybrid-optimizer-design.md](../architecture/hybrid-optimizer-design.md) and [ADR 0003](../adr/0003-hybrid-cost-optimizer.md).

When a host supplies a session id, the Hermes `llm_request` stage and the HTTP
proxy keep a bounded in-memory copy of the prefix they last sent and the
provider usage they observed. While that prefix remains warm within
`SUTRA_CACHE_TTL_SECONDS` and the raw request extends the same prefix, SUTRA
replays the already-sent system, instructions, tools and messages byte-for-byte
and optimizes only newly appended messages, even as older messages leave
`keep_last`; the savings floor gates that appended suffix only, while the warm
frozen prefix is replayed as-is because it already passed the floor and its
bytes are unchanged; a cold miss, TTL expiry, new session/model/provider,
config/mode change or raw-prefix mismatch allows one full optimization pass and
freezes the new output. The default `keep_last` windows (4/3/2) still govern how much new
content is compressed on first send; lowering `SUTRA_PROMPT_KEEP_LAST` (for
example to `0`) is an explicit opt-in trade-off and is not the default without
quality evaluation. See [cache.md](cache.md#cache-aware-request-state-in-memory).
