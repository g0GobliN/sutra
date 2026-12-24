# Hybrid request-wide cost optimizer

**Status:** implemented and validated with deterministic fixtures plus bounded live provider checks
(a single-turn request-wide A/B and a realistic four-turn pipeline A/B, one
model); broad live behavioural and billing effects remain unmeasured. This
document describes the current controller, preservation and recovery boundaries,
mode profiles, weighted cost model, host seams and verification.

Related documents: [modes.md](../reference/modes.md), [optimization-model.md](optimization-model.md),
[agent-policy.md](../reference/agent-policy.md), [contract.md](../reference/contract.md),
[benchmark.md](../development/benchmark.md), [cache.md](../reference/cache.md), [accounting.md](../reference/accounting.md),
[recovery.md](../reference/recovery.md), [integrations.md](../integrations/integrations.md) and
[ADR 0001](../adr/0001-mode-policy-seam.md).

## 1. Why a request-wide controller

SUTRA optimizes tool results and outbound requests, and active modes must treat
the request as one unit:

- **Tool results.** `core.process_result` / `core.process_text` feed
  `engine.compress` / `engine._compress_impl` (format detection, parsers, JSON
  field rewriting, patch/traceback protection, head/tail elision, dedupe, ANSI),
  then `orchestrator.optimize_text` / `optimize.optimize` (formatting and wording
  under SROF/SEOF/SACE/SMESP), the `preserve.preservation_ok` gate and the
  store/marker step. Patches stay byte-identical, JSON stays valid and
  type-preserving, and every stage fails open.
- **Outbound requests.** `prompt.prepare` trims older recoverable tool results
  through host request seams. The hybrid controller in `hybrid.py` evaluates the
  whole request in active modes where a seam exposes it: Hermes `llm_request`,
  the HTTP proxy rewrite boundary, `sutra optimize-request`, and OpenCode's
  opt-in `spoken_texts` extension.

The layers overlap: trimming an older tool result can overlap with tool-catalog
prose, assistant history, memory entries or a policy section; a saving claimed
separately on each surface is not a saving on the request, and a rewrite that
moves a cached prefix can cost more than the bytes it removes. The controller
therefore decides against one whole-request baseline and a cache-aware relative
cost.

The provider-reported token gap is why the controller measures the whole
request: on one OpenCode `deepseek-v4.1-flash` task in the repository README,
prompt tokens fell 28,479 -> 23,702 (-16.8%) while tool bytes fell 38,410 ->
18,519 (-51.8%). [ab-benchmark.md](../development/ab-benchmark.md#the-cost-of-the-request-stage)
also records why the request stage has a savings floor: an 18-24% rewrite could
cost more prompt tokens than it saved; the mode floors are 25% / 10% / 0%.

## 2. Design goals and invariants

1. **One controller, one baseline.** Allowed layers are evaluated against the
   same whole request; isolated per-layer percentages are never added. Every
   decision compares the original baseline with the current candidate.
2. **No baseline mutation.** The baseline is frozen for the call. The controller
   returns a new request or the original with a refusal reason, and fails open on
   every error.
3. **Preservation first.** Every text rewrite passes `preserve.preservation_ok`.
   JSON stays valid and type-preserving, patches stay untouched, tool schemas
   keep names, parameters, `required`, `enum`, `default`, types and key order,
   and roles and containers stay intact.
4. **Recoverability stays explicit.** Tool results keep the marker/retention
   contract. Assistant-history previews, re-previewed older previews, additional
   tool-history trimming and retained instruction previews require a retainer and
   a marker that restores the omitted bytes; otherwise the message stays
   byte-identical or falls back to prose. Prose compaction of instructions (when
   no preview is retained), tool descriptions and memory is preserve-gated
   wording reduction and carries no recovery id.
5. **No invented measurements.** Tokens come from `config.estimated_tokens` or a
   named tokenizer; weights are relative defaults, not currency; dollars require
   caller-supplied `cost.Pricing`.
6. **Determinism and idempotence.** Fixed layer order, tie-breaking and round
   bound; a second pass applies nothing new.
7. **One mode seam.** `HybridPolicy` is frozen, nested in `ModePolicy`, reported
   by `as_dict()`, and disabled in `off` and `legacy_policy()`.

## 3. Module structure and ownership

| Module | Responsibility |
|---|---|
| `prompt.py` | Existing tool-result request trimming, compact preview notices and host/duplicate markers, and `Decision` report fields (`tokens_before/after`, `weighted_before/after`, `layers`, tokenizer, weights, baseline digest, output benefit, cache penalty). `prompt.prepare` defaults are unchanged; the hybrid controller composes it. |
| `prose.py` | Deterministic terse-prose compaction. Reuses `language.py` wording rules, protects code fences, inline code, markers, quotes and templates, requires `preserve.preservation_ok`, runs in-process without calling a model, and returns the original when no validated smaller candidate exists. |
| `hybrid.py` | The request-wide controller: layer evaluators, weighted cost, bounded greedy selection, report and fail-open wrapper. |
| `mode_policy.py` | Frozen `HybridPolicy` dataclass nested in `ModePolicy`, included in `as_dict()`, disabled for `off` and `legacy_policy()`. |
| `config.py` | Resolves `HybridPolicy` from the mode and applies each active mode's default result head/tail preview budget; explicit `SUTRA_*` overrides stay unchanged. |
| `cost.py` | Price authority: caller-supplied `Pricing`, no built-in price table, explicit cache-write rate required for cache writes. |
| `language.py` | Deterministic wording engine reused by `prose.py` and `language.compress_tool_description`. |

`hybrid.optimize_request` receives a request mapping and optional context:
resolved config, `retain` callable, `CostWeights`, observed/projected
`cached_prefix_tokens`, expected output tokens/fraction/confidence, restore and
retry counts, optional floor override and policy injection flag. It returns an
extended `prompt.Decision` with `changed`, `request` (only when changed),
`reason`, byte/token/weighted totals, `layers` (one record per evaluated layer
with name, applied state, reason, saved bytes/tokens, net weighted cost, cache
penalty and output benefit), tokenizer, weights and baseline SHA-256. Dollars
are `None` unless the caller supplies `Pricing` and requests currency accounting
through `cost.savings_report`.

## 4. Mode policy

`HybridPolicy` is a frozen dataclass with these fields:

- `enabled: bool = False`
- `layers: tuple[str, ...]` (ordered allowed layers; active modes use
  `instructions`, `tool_catalog`, `assistant_history`, `tool_history`, `memory`,
  `policy`, with `tool_results` always run first through `prompt.prepare`)
- `min_layer_ratio: float = 0.05` — a layer candidate must save at least this
  share of the layer's evaluated bytes/tokens (0.0 accepts any positive saving)
- `min_layer_bytes: int = 64` — minimum absolute saving before a layer is worth
  a rewrite
- `max_rounds: int = 5` — maximum greedy iterations per request; active modes set
  6 so all six hybrid layers fit within the bound and each layer still applies at
  most once for idempotence
- `max_history_messages: int = 8` — maximum older assistant messages evaluated
  (also the item bound for memory entries)
- `history_min_bytes: int = 4096` — assistant message size floor
- `preview_head: int = 768`, `preview_tail: int = 384` — preview sizes for
  recoverable history elision
- `cited_max_lines: int = 12` — maximum cited lines selected into one history
  preview; overflow is bounded deterministically
- `fence_keep_bytes: int = 0` — largest closed cited code fence kept whole in a
  history preview; a larger closed cited fence becomes a bounded, syntactically
  closed excerpt, while an unclosed cited fence refuses safely
- `extra_tool_min_bytes: int = 0`, `extra_tool_max_messages: int = 0`,
  `extra_tool_preview_head: int = 0`, `extra_tool_preview_tail: int = 0` —
  thresholds for the additional recoverable `tool_history` layer; zero disables
  it
- `instruction_preview: bool = False`, `instruction_preview_head: int = 0`,
  `instruction_preview_tail: int = 0` — whether top-level
  `system`/`instructions` and system/developer text segments may become a
  recoverable line-based preview and its head/tail line budgets
- `instruction_preview_directives: bool = False`,
  `instruction_preview_directive_bytes: int = 0` — whether headings and hard/soft
  directive keyword lines are selected into an instruction preview and their byte
  budget (hard directives and headings are prioritized; zero disables)
- `instruction_preview_fence_bytes: int = 0` — largest complete fence kept whole
  inside an instruction preview; larger or unclosed fences are not split
- `strip_schema_annotations: bool = True` — remove `$schema` keys recursively
  from tool schemas
- `top_description_cap: int = 0`, `nested_description_cap: int = 0` — maximum
  UTF-8 bytes for top-level and nested tool-description text after prose
  compaction; zero means no cap
- `cache_guard: bool = True` — charge the cached-prefix invalidation penalty
  when cache state is supplied
- `policy_inject: bool = False` — whether the controller may evaluate policy
  insertion; net benefit is still required

| Mode | Min ratio | Min bytes | Max rounds | Max history msgs | History min bytes | History preview head/tail | Cited max lines / fence keep | Extra tool min bytes / max msgs | Extra tool preview head/tail |
|---|---:|---:|---:|---:|---:|---|---|---|---|
| `off` | n/a | n/a | 0 | 0 | n/a | n/a | n/a | 0 / 0 | 0 / 0 |
| `balanced` | 0.05 | 64 | 6 | 128 | 64 | 48 / 24 | 24 / 1024 | 64 / 256 | 32 / 16 |
| `aggressive` | 0.02 | 32 | 6 | 128 | 64 | 32 / 16 | 24 / 768 | 64 / 256 | 24 / 12 |
| `beast` | 0.0 | 16 | 6 | 128 | 64 | 24 / 12 | 32 / 512 | 64 / 256 | 16 / 8 |

| Mode | Instruction preview head/tail | Instructions directives / budget | Instruction fence bytes | Schema strip / top cap / nested cap | Cache guard | Policy injection |
|---|---|---|---|---:|---|
| `off` | disabled | disabled | 0 | false / 0 / 0 | n/a | n/a |
| `balanced` | 384 / 64 | true / 192 | 256 | true / 16 / 8 | true | false |
| `aggressive` | 384 / 64 | true / 192 | 256 | true / 16 / 8 | true | false |
| `beast` | 96 / 48 | false / 0 | 256 | true / 16 / 8 | true | false |

All active modes use the same six hybrid layers: `instructions`, `tool_catalog`,
`assistant_history`, `tool_history`, `memory` and `policy`, with `tool_results`
always run first through `prompt.prepare`. `off` has `enabled=False` and an
empty layer tuple. `legacy_policy()` also returns `HybridPolicy(enabled=False)`
so existing `SUTRA_SEARCH` installations keep historical output.
`ModePolicy.as_dict()` includes the serialized `HybridPolicy`; `sutra mode
--json` and `sutra config --json` expose it through `mode_features`. Active
profiles set `policy_inject=false`; the policy layer still requires
`--inject-policy` or explicit expected-output benefit inputs to be evaluated.
Tool-result trimming remains controlled by `RequestStagePolicy`; its caps for
balanced/aggressive/beast are keep_last 4/3/2, min_message_bytes
8192/1024/512, min_request_bytes 65536/8192/4096, max_messages 8/32/64, preview
1536/768, 512/256, 384/192, and savings floor 25/10/0%. The base result stage
uses mode-default head/tail preview budgets of 6144/3072 bytes in balanced,
4096/2048 in aggressive and 3072/1536 in beast (off and legacy off keep
12288/6144); explicit `SUTRA_HEAD_BYTES`/`SUTRA_TAIL_BYTES` override them.

## 5. Layers, allowed mutations and protection

All layers run in deterministic order. The table is the complete allowed
mutation surface; anything not listed is preserved byte-identically.

| # | Layer | Scope | Allowed mutation | Protection and recovery |
|---|---|---|---|---|
| 1 | `tool_results` | Older recoverable tool results in `messages`/`input` shapes, outside `keep_last` | Existing `prompt.prepare` trimming, duplicate collapse and marker retention | Existing `RequestStagePolicy` caps, citation/dependency protection, `preserve.preservation_ok`, store `retain`; newest messages, system/user/assistant text untouched; JSON valid and type-preserving; patches untouched |
| 2 | `instructions` | Top-level `system` / `instructions` and `role` system/developer messages in `messages`/`input` shapes, including nested text blocks | Recoverable line-based preview of string text and `text` fields when enabled, retained and strictly smaller (head/tail lines, headings/directive lines within budget, complete small fences); otherwise preserve-gated terse-prose compaction | Role distinctions, container shapes and non-text blocks preserved in place; `preserve.preservation_ok`; marker id and byte-exact restore for retained previews; prose fallback omits nothing and carries no marker; pending marker written only after selection and final floor |
| 3 | `tool_catalog` | Top-level tool descriptions (OpenAI nested `function.description`, Anthropic flat `description`) and string `description` fields nested in `parameters` / `input_schema` dicts and lists; `$schema` keys in those schemas | `$schema` keys removed recursively; description strings compacted with `language.compress_tool_description` / `prose.py` and capped at a sentence/word boundary | Tool names, `title`, `$id`, `$schema_extra`, schema structure, `required`, `enum`, `default`, types, order and all other keys untouched; `preserve.preservation_ok`; candidate must be smaller and idempotent; no recovery marker or id |
| 4 | `assistant_history` | Older assistant messages outside `keep_last`, at least `history_min_bytes` (64/64/64), up to `max_history_messages` (128/128/128) | Prose wording compaction, then recoverable head/tail/salient preview with marker when strictly smaller; cited long lines use bounded citation windows, cited lines are capped per mode, closed cited fences are kept whole up to the fence cap or excerpted with a valid close, unclosed cited fences refuse, and existing previews are re-previewed at current budgets preserving markers | Never user or system messages; skip messages containing `tool_calls` / `function_call`; protect recovery ids and distinctive tokens referenced by later spoken user and assistant text (later tool results and assistant tool-call arguments are excluded); cited messages keep cited tokens/lines visible; code fences are never split; metadata/keys/container shape preserved; `retain` refusal leaves message byte-identical; retention deferred until selection and final floor |
| 5 | `tool_history` | Older tool results in `messages`/`input` shapes that the mode's `RequestStagePolicy` cap left untouched, outside `keep_last`, using extra-tool thresholds and smaller previews | `prompt.prepare` pass, then a citation-preserving preview pass for older results left untouched, and re-preview of already-previewed messages at the extra-tool budgets preserving existing markers; no-op without a retainer | Reuses `prompt.prepare` citation/dependency protection, duplicate collapse, value ordering and retention; newest `keep_last` messages and non-tool fields unchanged; candidate must be strictly smaller; protected containers (`tool_use_id`, `cache_control`, Responses `call_id`/`id`) preserved |
| 6 | `memory` | `memory`, `memories`, `memory_entries` string entries or dict `content`/`text` entries; `role: memory` messages if present | Prose compaction only | Bounded to `max_history_messages` entries; dict keys, types and non-text fields untouched; `preserve.preservation_ok`; no marker or recovery id |
| 7 | `policy` | Cost-policy guidance section | Append terse-output and YAGNI/minimal-code guidance when explicit output benefit makes it net-positive | Idempotent via the literal `"SUTRA cost policy"` marker; mode-scoped; never in `off`; keeps the safety floor and host/user/repository precedence; added input and cache cost counted; no insertion when net benefit is not positive; unmodeled system content is never overwritten |

### 5.1 Tool results

Layer 1 is `prompt.prepare` called with the mode's `RequestStagePolicy` caps and
`retain`. Its result becomes the state for later layers, while the combined
savings floor is enforced on the final request, not once per layer.
`prompt.prepare` remains callable on its own unchanged.

`prompt.prepare` writes compact notices and markers while preserving the
`[sutra: request copy ·` prefix, the `su_` plus 32 lowercase hex id grammar, the
`sutra_restore` pointer and exact byte recovery. With the benchmark placeholder
id, the host marker is 70 bytes (140 before; 47 → 32 `o200k_base` tokens), the
duplicate marker drops from 55 to 39 tokens, the preview notice from 17 to 10
tokens, the history/instruction preview notices from 23/18 to 10/12 tokens, the
prompt-removal notice from 42 to 17 tokens and the repeat-collapse notice from
67 to 20 tokens. A fresh preview with one host marker folds the notice and
marker into one header line, `[sutra: request copy · id="su_…" sutra_restore]`
(79 bytes / 33 `o200k_base` tokens with the placeholder id, instead of 111
bytes / 42 tokens as two lines), with the instruction form
`[sutra: request copy · instructions; id="su_…" sutra_restore]` at 93 bytes / 35
tokens instead of 125 bytes / 44 tokens. Same-line bodies and existing recovery
marker lines are unchanged; legacy host and duplicate markers and legacy
separate preview notices remain recognised; a preview already carrying the
current compact header is treated as up to date, while legacy notices still
re-preview at the active mode's budgets. Existing recovery marker lines are
preserved on re-preview.

### 5.2 Instructions

The controller locates top-level `system`/`instructions` and `role` system or
developer messages in `messages`/`input`, including content-block lists and
nested lists/dicts. Only top-level strings and string `text` fields in text
blocks are candidates; all other blocks (images, tool definitions, signatures,
cache control) keep position and metadata.

When the profile enables `instruction_preview` and a retainer is available, the
layer first builds a deterministic line-based preview that keeps head/tail lines
within the mode budgets, headings and hard-then-soft directive keyword lines
within the directive byte budget (when `instruction_preview_directives` is on),
and complete small fences up to `instruction_preview_fence_bytes`; a larger or
unclosed fence is not split. The preview must be strictly smaller, keep marker
and fences valid, and is used only after the layer is selected and the final
floor accepts the request: the original is then retained and the reserved
placeholder marker replaced with the real recovery marker. When no preview
applies or no retainer exists, the layer falls back to `prose.py`, re-validates
with `preserve.preservation_ok`, and accepts only a strictly smaller idempotent
candidate. Prose fallback has no marker and wording is not stored for recovery;
retained instruction previews are byte-recoverable by marker id.

### 5.3 Tool catalog

Each top-level tool description and every string value under a `description`
key nested inside `parameters` or `input_schema` (dicts and lists traversed
recursively) runs deterministic prose compaction and the preservation gate.
Before description compaction, `$schema` keys are removed recursively from the
schema; `$schema_extra`, `$id`, `title`, schema structure, `required`, `enum`,
`default`, types, nesting, ordering and unknown keys are never rewritten. Tools
without a string description are still checked for `$schema` annotations.
Descriptions are capped at the mode's top-level/nested byte caps at a sentence
or word boundary. The candidate must reduce bytes/tokens and survive a second
pass unchanged. Description and annotation changes carry no recovery marker
because the schema contract is unchanged and only prose/annotations are capped.

### 5.4 Assistant history

Only older assistant messages outside `keep_last`, at least
`history_min_bytes` each and at most `max_history_messages` per request, are
candidates. Messages with `tool_calls` or `function_call` are skipped. A
message is mandatory if a later assistant or user message cites its recovery id
or quotes a distinctive token (path, symbol, dotted name, identifier-like
token) it contains, using the same dependency logic as `prompt.py`. Citation
detection for later text reads only later spoken user and assistant text;
later tool results and assistant tool-call arguments are excluded.

Wording compaction comes first. A message may become a recoverable preview
(profile head/tail plus salient lines where applicable) when `retain` is
callable and the preview, marker included, is strictly smaller than the
wording-compacted candidate; preview head/tail sizes shrink through halves to a
marker-only copy for short/medium messages, and a larger preview never replaces
a prose-only saving. A fence present in the original or candidate is kept whole
if it fits or omitted whole, so a cut cannot split a code block. Several
preview strategies are compared and the smallest valid candidate wins: legacy
whole-line selection, modern citation-window selection, and excerpt shrinking
of a legacy preview.

Cited non-fence lines that would not shrink as whole lines use a bounded UTF-8
citation-window excerpt around the matched distinctive tokens, keeping every
cited token span whole and respecting the remaining body budget. Cited lines are
bounded by `cited_max_lines` (24/24/32). A closed cited fence is kept whole up
to `fence_keep_bytes` (1024/768/512); a larger closed cited fence becomes a
bounded, syntactically closed excerpt with its opening line, cited/selected
lines, deterministic omission marker and closing fence line. An unclosed cited
fence refuses safely.

A message that already carries a preview notice is re-previewed at the active
mode's budgets by stripping the old notice and body selection while preserving
existing recovery marker lines exactly. A preview already carrying the current
compact notice is treated as up to date and skipped; older/legacy preview
notices still re-preview at the mode budgets. No new store write is needed for
an existing marker, and output is idempotent per mode. Non-text blocks and metadata
stay put; count and roles never change. Pending markers are unique per message
and written to the store only after the controller selects the layer and the
final floor accepts the request; a refusal leaves the message unchanged and
returns the original request.

### 5.5 Tool history

`tool_history` is an additional bounded pass over older tool results the mode's
`RequestStagePolicy` cap left untouched. It is a no-op unless `retain` is
callable; without a retainer the layer changes nothing, preserving historical
caps-only behavior. The layer calls `prompt.prepare` on a copy with
`keep_last=cfg.prompt_keep_last`, `min_request_bytes=0`,
`min_saving_percent=0`, the profile's `extra_tool_min_bytes`,
`extra_tool_max_messages`, `extra_tool_preview_head` and
`extra_tool_preview_tail`, plus adapter `_message_groups`/`_message_count`.
A second pass previews older tool results that were cited or protected and left
untouched, preserving cited and existing marker lines. Later-text citation
checks read only later spoken user and assistant text, excluding later tool
results and assistant tool-call arguments. Older messages that already carry a
preview notice (including previews created by the baseline request-stage pass)
are re-previewed at the extra-tool budgets while preserving their existing
markers exactly and without a new store write; a preview carrying the current
compact notice is treated as up to date. Citation/dependency protection and
duplicate collapse are unchanged, and every changed message retains its
`tool_call_id`, container shape and provider metadata (`cache_control`,
`call_id`, `id`). The candidate must be strictly smaller before the controller
evaluates its layer ratio, byte floor, net weighted cost and cache guard.

### 5.6 Memory

Memory entries are scanned only in the named request fields and `role: memory`
messages, at most `max_history_messages` per request. String entries and string
`content`/`text` fields are prose-compacted under the preservation gate. Dict
keys, key set, types and non-text values never change. The current memory layer
is prose-only: it does not emit a preview or recovery marker.

### 5.7 Policy guidance

`policy.py` already provides a bounded, mode-derived section. The hybrid layer
reports or appends it only when policy is allowed (`inject_policy`,
`policy_inject`, or positive expected-output inputs) and its explicit
expected-output benefit makes the layer net-positive after added input cost and
any cache penalty. Absent expected benefit the added input cost makes the layer
negative, so it is rejected even when the inject flag is set. The layer checks
for the literal `"SUTRA cost policy"` marker and is idempotent. It prefers
top-level `system`/`instructions`, then a system/developer message, and never
overwrites unmodeled structured system content; if no system slot exists it
inserts a system message. Inserted text keeps the safety floor and the precedence
rule that host instructions, the user's task and repository rules win. `off`
never injects; active profiles default `policy_inject` false.

## 6. Weighted cost model

The controller compares candidates in a relative weighted unit, not currency.
Default weights are relative policy defaults inspired by publicly documented
prompt-cache multipliers (cached-input discount and cache-write premium), not
universal prices. The 5.0 output weight gives output-cost reduction a clear role
in selection; callers can override it per model or deployment:

```python
CostWeights(
    uncached_input=1.0,
    cached_input=0.1,
    cache_write=1.25,
    output=5.0,
    restore=1.0,
    retry=1.0,
)
```

Weights are configurable by environment or caller via
`SUTRA_COST_WEIGHT_UNCACHED_INPUT`, `SUTRA_COST_WEIGHT_CACHED_INPUT`,
`SUTRA_COST_WEIGHT_CACHE_WRITE`, `SUTRA_COST_WEIGHT_OUTPUT`,
`SUTRA_COST_WEIGHT_RESTORE` and `SUTRA_COST_WEIGHT_RETRY`; invalid values warn
once and fall back to defaults. Caller-supplied `CostWeights` overrides env.

Validation rules (raise `ValueError` at construction, never clamp):

- every weight is a finite non-negative number;
- token counts (`input_tokens`, `output_tokens`, `cached_input_tokens`,
  `cache_write_tokens`, `restores`, `retries`) are non-negative integers;
- `cached_input_tokens + cache_write_tokens <= input_tokens`;
- `uncached_input_tokens = input_tokens - cached_input_tokens -
  cache_write_tokens`.

Equations:

```
uncached = input_tokens - cached_input_tokens - cache_write_tokens

weighted_cost = uncached * w.uncached_input
              + cached_input_tokens * w.cached_input
              + cache_write_tokens * w.cache_write
              + output_tokens * w.output
              + restores * w.restore
              + retries * w.retry

cache_invalidation_penalty =
    cached_prefix_tokens * max(0, w.cache_write - w.cached_input)

expected_output_benefit =
    expected_output_tokens * output_saving_fraction
    * expected_output_confidence * w.output

net_saving(action) = weighted_cost(current) - weighted_cost(candidate)
                     - cache_invalidation_penalty
                     + (expected_output_benefit if action adds policy guidance)
```

Token estimation uses `config.estimated_tokens` or a named tokenizer on the
serialized request payload including markers, not isolated field strings. The
report names the estimator (`byte-estimate`, `cl100k_base` via tiktoken, or
`o200k_base` in benchmarks). Baseline and final actual request counts are
compared; per-layer records are diagnostics, never summed. The cache penalty is
charged once for the whole final candidate relative to the baseline/warm prefix
when the caller supplies observed or projected `cached_prefix_tokens`, the
initial `prompt.prepare`/tool-result changes are included, and `cache_guard` is
true. Individual layer candidates are evaluated on their savings and explicit
output benefit without subtracting the full invalidation penalty, so a combined
saving is not rejected merely because each layer alone was smaller than the
penalty; the single penalty is attributed once on the final decision (and to
one applied layer record when records are inspected). With cache state, all
active modes accept only a positive net saving after penalty; without cache
state SUTRA invents nothing and the cold/no-cache path stays byte-identical.
Restore and retry weights apply when those counts are supplied or projected.

A non-policy layer is accepted only when its net weighted saving is positive,
its tokens do not increase, its serialized size does not increase, its saved
bytes meet `min_layer_bytes`, and its saving share meets `min_layer_ratio` (or
the request is under 32 bytes). The policy layer additionally computes explicit
`output_benefit`. After the greedy rounds finish, the combined candidate must
satisfy the existing `min_saving_percent` floor semantics over request text
bytes (a policy-only injection justified by its explicit net output benefit
skips this input-byte floor) and must have a lower final weighted objective than
the baseline, where the objective is final input cost minus applied output
benefit plus the single cache-invalidation penalty. If the final candidate fails
the floor or offers no net weighted benefit, the controller returns the original
request unchanged with a reason and leaves the decision report describing the
refusal, including the charged penalty when cache state applied. When the
caller supplies `cost.Pricing`, dollar figures and their basis are produced by
`cost.savings_report`; otherwise currency stays `None` with
`basis: "unavailable: no pricing supplied"`. `cost.py` never invents prices, and
cache-write token pricing returns `None` when no explicit cache-write rate is
supplied.

### Frozen prefix replay

When `optimize_request` receives a `cache_state` (from the in-memory
`cache_state.py` ledger) whose frozen snapshot matches the current raw prefix,
it replays the previously sent `system`/`instructions`/`tools`/memory fields and
message prefix byte-for-byte, disables policy injection for the frozen segment,
and runs the normal core optimizer only on newly appended messages. The frozen
prefix keeps its markers and recovery ids; a later citation cannot mutate an
already-sent preview. The decision records a `frozen_prefix` layer and charges
no prefix-invalidation penalty because the cached prefix is unchanged. A
malformed snapshot, mismatched raw prefix, expired TTL, changed session/model/
provider or changed optimization configuration falls back to one full pass and
freezes the new output. The mode's savings floor applies to the appended suffix
only: the frozen prefix already passed the floor and replay leaves its bytes
unchanged, so the final replay decision requires only a smaller byte-sized
request and a lower weighted cost rather than re-applying a whole-request floor
that would defeat a stable cached prefix as the conversation grows. The ledger
is bounded, in-memory only, scoped by host/profile/store/upstream as well as
provider/model/session, and never reads credentials.

## 7. Greedy controller algorithm

The controller is bounded and deterministic:

```
def optimize_request(request, policy, ctx):
    baseline = deep_freeze(request)
    current = deep_copy(request)
    records = []
    applied = set()
    if not policy.enabled:
        return refuse(current, "hybrid optimizer disabled")
    # Layer 1: prompt.prepare tool_results; current becomes its request if changed.

    for round_index in range(policy.max_rounds):
        candidates = []
        for layer in policy.layers:          # deterministic order
            if layer in applied:
                continue
            if layer == "policy" and not policy_allowed:
                continue
            result = evaluate_layer(layer, current, baseline, policy, ctx)
            record = layer_record(layer, result, current, baseline, ctx)
            records.append(record)
            if result.changed and record.net_saving > 0 and thresholds_hold(record):
                candidates.append((record.net_saving, layer_order, layer, result))

        if not candidates:
            break
        # highest net saving; tie breaks on canonical layer order
        candidates.sort(key=lambda item: (-item[0], item[1]))
        chosen = candidates[0]
        current = chosen.result.request       # new object; baseline untouched
        applied.add(chosen.layer)
        collect_pending(chosen.pending)

    if not changed_from(baseline, current):
        return refuse(baseline, "no layer produced a net positive validated saving")

    if not passes_combined_floor(baseline, current, policy.request):
        return refuse(baseline, "combined saving is below the mode floor")
    if final_weighted_objective(current) >= final_weighted_objective(baseline):
        return refuse(baseline, "combined weighted cost did not improve")
    if not retain_and_replace_pending_markers(current):
        return refuse(baseline, "retention unavailable")
    return accept(current, records, baseline)
```

Key details:

- Every allowed layer is evaluated on the *current* request each round, so later
  layers see earlier edits and overlap is measured, not double-counted.
- Each layer applies at most once per call (`applied`), so a second controller
  pass finds nothing to apply.
- Unchanged or refused layer evaluations are still recorded with their reason
  (for example `"below min_layer_bytes"`, `"preservation check failed"`,
  `"retain refused"`, `"cited by a later message"`, `"cache penalty exceeds
  saving"`).
- All transformations return new containers; the baseline is never mutated.
- Assistant-history, tool-history and retained instruction previews use unique
  marker placeholders of the final marker length during evaluation. Store writes
  happen only for the selected pending placeholders after layer gates and the
  final floor accept the request; a refused retention or placeholder collision
  returns the original request. A partial multi-message failure after selection
  can leave only a bounded orphan entry in the store.
- Host-retainer ids come from the store's per-directory per-store key
  (`Store.host_entry_id`): HMAC-SHA256 over the payload, truncated to 32 hex
  characters and prefixed with `su_`. The key lives in the store directory as a
  `0600`, `O_NOFOLLOW` file, is created atomically on first use, and is never
  derived from the payload; the same payload therefore maps to the same opaque
  id on this install but cannot be derived. Engine recovery ids stay
  content-addressed truncated SHA-256 hashes. Both are identifiers, not
  capability tokens; restore checks integrity and recorded session ownership.
- Exceptions inside any layer are caught and recorded as a refusal for that
  layer; if nothing valid survives, the original request is returned. A
  fail-open return preserves the exact original object/bytes.
- The policy layer is evaluated each round against the current request and is
  idempotent through its marker, so a second controller pass finds nothing to
  apply.

## 8. Host integration boundaries

| Boundary | What it receives | Layers available at this seam | Notes |
|---|---|---|---|
| Hermes request middleware (`__init__.py:request_middleware`) | Full request dict | All layers (`tool_results` + six hybrid layers) | Calls `hybrid.optimize_request` with the store retainer; existing `policy.py` registration stays per-session and host-frozen, and the controller does not duplicate an existing `SUTRA cost policy` marker. Returns `None` when unchanged so the host keeps its payload byte-identical. |
| HTTP proxy (`proxy.py:rewrite_body`) | Full JSON on `/v1/messages` and `/chat/completions` | All layers | Calls `hybrid.optimize_request`, then re-serializes the whole body compactly; the candidate must serialize smaller than the original bytes or the original body is forwarded. Credentials, paths and responses stay untouched; errors fail open. |
| CLI request stage (`sutra optimize-request`) | Full request JSON on stdin, optional session id and expected-output/cache options | All layers | Operator entry point with the same policy, report JSON and store rules. `off` prints the original object unchanged; malformed JSON exits 1; controller failures return the original object with a changed=false report. |
| OpenCode plugin (`experimental.chat.messages.transform` -> `sutra shorten-results`) | Message list with tool-result strings writable; spoken text is descriptor-only by default | `tool_results`; hybrid prose/history/system layers on opt-in spoken text | Default writeback remains tool-result only. With `SUTRA_OPENCODE_SPOKEN_TEXT=1`, writable system/developer/assistant spoken text is sent as `spoken_texts` and `_shorten_spoken_results` runs `hybrid.optimize_request` over a synthetic message list; top-level system prompt and tool catalog are absent from the `messages.transform` payload, so those layers need Hermes or the proxy. The legacy payload shape keeps its exact keys. |
| OpenClaw, DSH, Claude Code, Codex, MCP | Post-call result or pre-execute call hooks | Tool-result stage only | No full-request seam today; no request-wide claim is made for them. Route such a host through `sutra proxy` when request-wide layers are needed. |

## 9. Verification

The implementation is covered by:

- `tests/test_hybrid.py` — weighted-cost validation and formula, cache guard,
  one-time combined penalty, tool-decision charging,
  combined floor refusal, layer thresholds, baseline immutability, idempotence,
  fail-open, policy benefit gating, assistant/tool history recovery, spoken-only
  citation scope, legacy marker recognition and re-preview, cross-mode preview
  shrinkage, tool-catalog `$schema` stripping and description caps,
  schema-contract preservation, protocol message groups and pending-retain
  behavior.
- `tests/test_hybrid_hosts.py` — Hermes full-request hybrid integration, CLI
  `optimize-request` round trip (including `off` and invalid JSON), and the
  OpenCode opt-in spoken-text extension with the legacy payload shape preserved.
- `tests/test_prose.py` — deterministic prose compaction, protected spans, code
  fences, markers, templates, instruction-layer whitespace and nested text
  blocks.
- `tests/test_mode_policy.py` — mode profiles and thresholds (including hybrid
  profiles).
- `tests/test_prompt.py`, `tests/test_policy.py`, `tests/test_proxy.py` and
  `tests/test_opencode_request_stage.py` — request-stage byte-identity, compact
  markers and legacy id grammar, policy, proxy and OpenCode contracts.

Deterministic benchmark: `bench/hybrid_stack.py` builds a representative request with
verbose instructions (including a compact fenced directive block), nested
tool-schema descriptions, older assistant history including short, medium,
answered, cited and already-previewed turns, old tool results beyond the
request-stage cap, a single-line cited tool output, an oversized cited fence, a
protected task and memory entries. It runs every mode through
`hybrid.optimize_request` with a fresh store and reports bytes, `o200k_base`
tokens, weighted cost, applied layers, recovery verification and unchanged-field
checks (including instruction preview restore, re-preview marker preservation,
single-line cited restore and oversized-fence closure). Run:

```bash
python3 bench/hybrid_stack.py
python3 bench/hybrid_stack.py --json
```

It is deterministic and runs in-process; it is a fixture measurement, not a
billing or live task-success claim. The current recorded numbers are kept in the README
and CHANGELOG rather than duplicated here.

## 10. Risks, trade-offs and non-goals

**Risks and trade-offs**

- **Prompt-cache invalidation.** Prefix changes can forfeit cached input. The
  model charges caller-supplied or projected penalties and keeps the mode savings
  floor; it never claims unreported cache state.
- **Prose quality is not semantically proven.** Compaction is deterministic and
  span-checked, but live effect is unmeasured; protected spans, schema/role
  invariants and ambiguity favor the original. Tool descriptions are capped up
  to a sentence or word boundary, so tool-selection quality can change and
  should be evaluated on real workloads. Retained instruction previews are
  byte-recoverable; prose fallback, description compaction and memory compaction
  are lossy by design and carry no recovery id.
- **Tighter preview budgets reduce visible context.** Smaller head/tail budgets
  (including the mode-default plain-text result previews of 6/3 KiB in
  balanced, 4/2 KiB in aggressive and 3/1.5 KiB in beast), cited-line caps,
  closed-fence caps and description caps trade visible context for token
  savings; cited tokens, protected diffs/JSON shapes and existing marker lines
  remain intact, and `beast` keeps no directive lines in its instruction
  preview. Mid-file facts omitted by smaller result previews are byte-exact
  recoverable through `sutra_restore`. Bounded live
  checks on one model — a single-turn A/B on three small synthetic tasks and a
  realistic four-turn pipeline A/B — found lower provider prompt tokens and list
  cost, though one `aggressive` turn returned empty content and broad
  coding-workload task quality under these budgets remains unmeasured.
- **Policy guidance can be net-negative.** The measured 406/498-token per-turn
  policy cost is charged against expected output benefit; injection remains
  opt-in/benefit-gated.
- **Measurement complexity.** Whole-request serialization and tokenization per
  candidate add bounded overhead; round limits bound it and whole-request
  comparison avoids false additive claims.
- **Retention limits.** Elision fails closed when the store or retainer refuses.
- **Host-shape drift.** Evaluators degrade to refusal on unexpected shapes; all
  errors fail open.

**Explicit non-goals**

- Compression uses deterministic rule application in-process; learned models, semantic rewriting and embedding search are out of scope for this design.
- No new mode name such as `greedy`; the four modes and one `ModePolicy` seam
  remain authoritative.
- No provider price table or currency conversion in runtime code; prices only
  come from caller-supplied `Pricing`.
- No change that breaks patch/diff protection, JSON schema/type validity,
  marker grammar, recovery semantics or existing store guarantees.
- No forced always-on prompt policy on hosts where it may cost more than it
  saves.
- No bypass of Codex or other host upstream behavior; adapters translate only
  through documented seams.
- No change to `prompt.prepare` defaults or existing public contracts; the
  hybrid controller is an explicit additional stage.
