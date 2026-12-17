# Hybrid request-wide cost optimizer: design specification

**Status:** implemented and offline-validated (2026-12-17); live behavioural effect unmeasured. This document specifies the controller,
security and preservation boundaries, mode profiles, cost model, host seams and
delivery stages. The evidence, related work and open questions live in the
companion [research paper](research/hybrid-cost-optimizer.md).

Related documents: [modes.md](modes.md), [optimization-model.md](optimization-model.md),
[agent-policy.md](agent-policy.md), [contract.md](contract.md),
[benchmark.md](benchmark.md), [cache.md](cache.md), [accounting.md](accounting.md),
[recovery.md](recovery.md), [integrations.md](integrations.md) and
[ADR 0001](adr/0001-mode-policy-seam.md).

## 1. Why a request-wide controller

SUTRA currently optimizes two kinds of surface independently:

- **Tool results.** `core.process_result` / `core.process_text` feed
  `engine.compress` / `engine._compress_impl` (format detection, parsers, JSON
  field rewriting, patch/traceback protection, head/tail elision, dedupe, ANSI),
  then `orchestrator.optimize_text` / `optimize.optimize` (formatting and wording
  under SROF/SEOF/SACE/SMESP), the `preserve.preservation_ok` gate and the
  store/marker step. Patches stay byte-identical, JSON stays valid and
  type-preserving, and every stage fails open.
- **Outbound requests.** `prompt.prepare` trims older recoverable tool results
  through Hermes `__init__.py:request_middleware`, proxy
  `proxy.py:rewrite_body`, and the OpenCode plugin's
  `experimental.chat.messages.transform` -> `sutra shorten-results` ->
  `prompt.prepare_structured` path. The newest `keep_last` messages, top-level
  system/instructions, every user message and all assistant text stay untouched;
  `tests/test_prompt.py` pins this contract (for example
  `test_system_user_and_assistant_text_stays_byte_identical` and
  `test_the_responses_system_prompt_and_message_text_are_untouched`).

Several request layers already exist as unused or partially wired building
blocks: `language.compress_tool_description` has no caller, `context.py` value
selection and near-duplicate support are library/CLI-only, `repomap.py` and
`cache.py` advice are CLI-only, `replay.py` is Hermes-only, and `calls.py` wires
pre-execute checks for OpenClaw and DSH. `mode_policy.reuse` is not consumed by
reuse/replay/calls; they read `cfg.reuse_active`. `ModePolicy` in
`mode_policy.py` owns `passes`, `combine`, `triple`, `language`, `plans`,
`budget`, `reuse`, `request`, `adaptive_result_cap`, `policy_level` and
`enhanced_parsers`; `legacy_policy()` preserves historical `SUTRA_SEARCH`
behavior. [ADR 0001](adr/0001-mode-policy-seam.md) requires one `ModePolicy`
seam for every mode-controlled feature.

The gap is that each surface is considered in isolation. Trimming an older tool
result can overlap with tool-catalog prose, assistant history, memory entries or
an injected policy section; a saving claimed separately on each surface is not a
saving on the request. A rewrite that moves a cached prefix may cost more than
the bytes it removes. On one OpenCode `deepseek-v4.1-flash` task in the
repository README, the provider reported 28,479 -> 23,702 prompt tokens
(-16.8%) while tool bytes fell 38,410 -> 18,519 (-51.8%). That gap between byte
and token reduction is why the controller measures the whole request.

`docs/benchmark.md` records why the request stage has a savings floor: on 200
replayed sessions request-stage trimming alone removed 4.1% of conversation
bytes in balanced, 6.8% in aggressive and 13.3% in beast, and paired live trials
showed that an 18-24% rewrite could cost more prompt tokens than it saved. The
existing floors are 25% / 10% / 0% per mode.

## 2. Design goals and invariants

1. **One controller, one baseline.** Allowed layers are evaluated against the
   same whole request; isolated per-layer percentages are never added. Every
   decision compares the original baseline with the current candidate.
2. **No baseline mutation.** The baseline is frozen for the call. The controller
   returns a new request or the original with a refusal reason, and fails open on
   every error.
3. **Preservation first.** Every text rewrite passes `preserve.preservation_ok`.
   JSON stays valid and type-preserving, patches stay untouched, tool schemas
   keep names/parameters/required/enums/defaults, and roles and containers stay
   intact.
4. **Recoverability stays explicit.** Tool results keep the marker/retention
   contract. Assistant history and memory elision require a retainer and a marker
   that restores the omitted bytes; otherwise the message stays byte-identical.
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
| `prompt.py` | Existing tool-result request trimming. `Decision` may gain optional report fields (`tokens_before`, `tokens_after`, `weighted_before`, `weighted_after`, `layers`) while keeping existing fields and behavior. `prompt.prepare` defaults stay unchanged; the controller is a separate explicit stage. |
| `prose.py` (new) | Deterministic terse-prose compaction. Reuses `language.py` wording rules, protects code fences, inline code, markers, quotes and templates, requires `preserve.preservation_ok`, never calls a model, and returns the original when no validated smaller candidate exists. |
| `hybrid.py` (new; final name may differ) | The request-wide controller: layer evaluators, weighted cost, greedy selection, report and fail-open wrapper. |
| `mode_policy.py` | Frozen `HybridPolicy` dataclass, nested in `ModePolicy`, included in `as_dict()`, disabled for `off` and `legacy_policy()`. |
| `config.py` | Resolves `HybridPolicy` and cost weights from mode plus explicit environment/caller overrides, without changing existing config defaults. |
| `cost.py` | Unchanged price authority: caller-supplied `Pricing`, no built-in price table, explicit cache-write rate required for cache writes. |
| `language.py` | Existing deterministic wording engine reused by `prose.py` and `language.compress_tool_description`. |

The controller receives a request mapping and a context object containing the
resolved `HybridPolicy`, `RequestStagePolicy` caps, `CostWeights`, `retain`
callable, optional tokenizer and optional observed/projected cache state. It
returns a JSON-serializable `HybridDecision` with `changed`, `request` (only
when changed), `reason`, byte/token counts and weighted cost before and after,
one record per evaluated layer (name, applied, reason, saved bytes, saved
tokens, net weighted saving, cache invalidation penalty), the tokenizer name
and weight set, and a baseline digest for verification. Dollars are `None`
unless the caller supplies `Pricing` and requests currency accounting through
`cost.savings_report`.

## 4. Mode policy additions

`HybridPolicy` is a frozen dataclass with these fields:

- `enabled: bool = False`
- `layers: tuple[str, ...]` (ordered allowed layers; the canonical order is
  `tool_results`, `instructions`, `tool_catalog`, `assistant_history`,
  `tool_history`, `memory`, `policy`)
- `min_layer_ratio: float = 0.05` — a layer candidate must save at least this
  share of the layer's evaluated bytes/tokens (0.0 accepts any positive saving)
- `min_layer_bytes: int = 64` — minimum absolute saving before a layer is worth
  a rewrite
- `max_rounds: int = 5` — maximum greedy iterations per request; active modes set 6 so all six hybrid layers fit within the bound and each layer still applies at most once for idempotence
- `max_history_messages: int = 8` — maximum older assistant messages evaluated
  (also the item bound for memory entries)
- `history_min_bytes: int = 4096` — assistant message size floor
- `preview_head: int = 768`, `preview_tail: int = 384` — preview sizes for
  recoverable history elision
- `extra_tool_min_bytes: int = 0`, `extra_tool_max_messages: int = 0`,
  `extra_tool_preview_head: int = 0`, `extra_tool_preview_tail: int = 0` —
  thresholds for the additional recoverable `tool_history` layer; zero
  disables it in `off`
- `cache_guard: bool = True` — charge the cached-prefix invalidation penalty
  when cache state is supplied
- `policy_inject: bool = False` — whether the controller may insert cost-policy
  guidance when no frozen host section exists

| Mode | Layers | Min ratio | Min bytes | Max rounds | Max history msgs | History min bytes | History preview head/tail | Extra tool min bytes / max msgs | Extra tool preview head/tail | Cache guard | Policy inject |
|---|---|---:|---:|---:|---:|---:|---|---|---|---|---|
| `off` | disabled | n/a | n/a | 0 | 0 | n/a | n/a | 0 / 0 | 0 / 0 | n/a | n/a |
| `balanced` | instructions, tool_catalog, assistant_history, tool_history, memory, policy (plus tool_results through `prompt.prepare`) | 0.05 | 64 | 6 | 32 | 256 | 384 / 192 | 512 / 64 | 384 / 192 | true | false |
| `aggressive` | same | 0.02 | 32 | 6 | 64 | 128 | 256 / 128 | 256 / 128 | 256 / 128 | true | false |
| `beast` | same | 0.0 | 16 | 6 | 128 | 64 | 192 / 96 | 128 / 256 | 192 / 96 | true | false |

`off` has `enabled=False` and an empty layer tuple. `legacy_policy()` also
returns `HybridPolicy(enabled=False)` so existing `SUTRA_SEARCH` installations
keep historical output. `ModePolicy.as_dict()` includes the serialized
`HybridPolicy`; `sutra mode --json` and `sutra config --json` expose it through
`mode_features`. In balanced, `instructions` and `tool_catalog` remain allowed
but cache-guard conditioned: when a cached prefix is reported, they apply only
if payback survives the penalty. Tool-result trimming remains controlled by
`RequestStagePolicy`; its caps for balanced/aggressive/beast remain keep_last
6/5/4, min_message_bytes 8192/1024/512, min_request_bytes 65536/8192/4096,
max_messages 8/32/64, preview 1536/768, 512/256, 384/192, and savings floor
25/10/0%.

## 5. Layers, allowed mutations and protection

All layers run in deterministic order. The table is the complete allowed
mutation surface; anything not listed is preserved byte-identically.

| # | Layer | Scope | Allowed mutation | Protection and recovery |
|---|---|---|---|---|
| 1 | `tool_results` | Older recoverable tool results in `messages`/`input` shapes, outside `keep_last` | Existing `prompt.prepare` trimming, duplicate collapse and marker retention | Existing `RequestStagePolicy` caps, citation/dependency protection, `preserve.preservation_ok`, store `retain`; newest messages, system/user/assistant text untouched; JSON valid and type-preserving; patches untouched |
| 2 | `instructions` | Top-level `system` / `instructions` and `role` system/developer messages in `messages`/`input` shapes, including nested text blocks | Deterministic terse-prose compaction of string text and `text` fields only; no head/tail elision in v1 | Role distinctions preserved; non-text blocks preserved in place; `preserve.preservation_ok`; code fences, inline code, URLs, paths, numbers and identifiers survive; wording-only rewrite omits nothing and carries no marker |
| 3 | `tool_catalog` | Top-level tool descriptions (OpenAI nested `function.description`, Anthropic flat `description`) and string `description` fields nested in `parameters` / `input_schema` dicts and lists | `language.compress_tool_description` / `prose.py` wording compaction on description strings only | Tool names, schema structure, `title`, `parameters`, `required`, `enum`, `default`, types, order and all other keys untouched; `preserve.preservation_ok`; candidate must be smaller and idempotent |
| 4 | `assistant_history` | Older assistant messages outside `keep_last`, at least `history_min_bytes` (256/128/64), up to `max_history_messages` (32/64/128) | Prose wording compaction, then recoverable head/tail/salient preview with marker when strictly smaller; preview sizes shrink toward a marker-only copy for short/medium messages | Never user or system messages; skip messages containing `tool_calls` / `function_call`; protect recovery ids and distinctive tokens referenced by later messages (trailing sentence punctuation is ignored for ordinary words while dotted names remain protected); fenced blocks are never previewed; metadata/keys/container shape preserved; `retain` refusal leaves message byte-identical |
| 5 | `tool_history` | Older tool results in `messages`/`input` shapes that the mode's `RequestStagePolicy` cap left untouched, outside `keep_last`, using `prompt.prepare` with extra-tool thresholds (512/64, 256/128, 128/256) and smaller previews | Additional recoverable `prompt.prepare` pass when a retainer is callable; no-op without a retainer | Reuses `prompt.prepare` citation/dependency protection, duplicate collapse, value ordering, `NOTICE_PREFIX` idempotence and retention; newest `keep_last` messages and non-tool fields unchanged; candidate must be strictly smaller |
| 6 | `memory` | `memory`, `memories`, `memory_entries` string entries or dict `content`/`text` entries; `role: memory` messages if present | Prose compaction; recoverable preview with marker for oversized string entries when a retainer is supplied | Bounded to `max_history_messages` entries; dict keys, types and non-text fields untouched; `preserve.preservation_ok`; `retain` refusal leaves entry unchanged |
| 7 | `policy` | Cost-policy guidance section | Insert terse-output and YAGNI/minimal-code guidance when the conditional benefit gate passes, or report an existing host-frozen section | Idempotent via the literal `"SUTRA cost policy"` marker; mode-scoped; never in `off`; retains existing safety floor and host/user/repository precedence; added tokens and cache cost counted; no insertion when net benefit is not positive |

### 5.1 Tool results

Layer 1 is `prompt.prepare` called with the mode's `RequestStagePolicy` caps and
`retain`. Its result becomes the state for later layers, while the combined
savings floor is enforced on the final request, not once per layer.
`prompt.prepare` remains callable on its own unchanged.

### 5.2 Instructions

The controller locates top-level `system`/`instructions` and `role` system or
developer messages in `messages`/`input`, including content-block lists and
nested lists/dicts. Only top-level strings and string `text` fields in text
blocks are candidates; all other blocks (images, tool definitions, signatures,
cache control) keep position and metadata. The layer applies `prose.py`, re-validates with
`preserve.preservation_ok`, and accepts only a strictly smaller idempotent
candidate. Instructions get no head/tail elision or marker in v1; any future
lossy form would require `retain` and a marker.

### 5.3 Tool catalog

Each top-level tool description and every string value under a `description`
key nested inside `parameters` or `input_schema` (dicts and lists traversed
recursively) runs deterministic prose compaction and the preservation gate.
Names, schema structure, title fields, JSON schema keys (`required`, `enum`,
`default`, `type`, nesting, ordering) and unknown keys are never rewritten;
tools without a string description are skipped. The candidate must reduce
bytes and tokens and survive a second pass unchanged. This is the first caller
of `language.compress_tool_description` and adds no tool semantics.

### 5.4 Assistant history

Only older assistant messages outside `keep_last`, at least
`history_min_bytes` each and at most `max_history_messages` per request, are
candidates. Messages with `tool_calls` or `function_call` are skipped. A
message is mandatory if a later assistant or user message cites its recovery id
or quotes a distinctive token (path, symbol, dotted name, identifier-like
token) it contains, using the same dependency logic as `prompt.py`.

Wording compaction comes first. A message may become a recoverable preview
(profile head/tail plus salient lines where applicable) when `retain` is
callable and the preview, marker included, is strictly smaller than the
wording-compacted candidate; preview head/tail sizes shrink through halves to a
marker-only copy for short/medium messages, and a larger preview never replaces
a prose-only saving. A fence present in the original or candidate disables
previewing so a cut cannot split a code block. Non-text blocks and metadata
stay put; count and roles never change. Pending markers are unique per message
and written to the store only after the controller selects the layer and the
final floor accepts the request.

### 5.5 Tool history

`tool_history` is an additional bounded pass over older tool results the mode's
`RequestStagePolicy` cap left untouched. It is a no-op unless `retain` is
callable; without a retainer the layer changes nothing, preserving historical
caps-only behavior. The layer calls `prompt.prepare` on a copy with
`keep_last=cfg.prompt_keep_last`, `min_request_bytes=0`,
`min_saving_percent=0`, the profile's `extra_tool_min_bytes`,
`extra_tool_max_messages`, `extra_tool_preview_head` and
`extra_tool_preview_tail`, plus adapter `_message_groups`/`_message_count`.
Already trimmed `NOTICE_PREFIX` copies are skipped, citation/dependency
protection and duplicate collapse are unchanged, and every changed message
retains its `tool_call_id` and container shape. The candidate must be strictly
smaller before the controller evaluates its layer ratio, byte floor, net
weighted cost and cache guard.

### 5.6 Memory

Memory entries are scanned only in the named request fields and `role: memory`
messages, at most `max_history_messages` per request. String entries and string
`content`/`text` fields are prose-compacted under the preservation gate.
Oversized standalone strings may use a recoverable preview and marker with
`retain`; dict keys, key set, types and non-text values never change. A refused
retention leaves the entry byte-identical.

### 5.7 Policy guidance

The existing `policy.py` section is Hermes-only, bounded to 4,000 characters,
and measures 406 tokens in balanced and 498 in aggressive per turn; its live
behavioral effect is unmeasured. The hybrid layer never duplicates a host-frozen
section. Without one and with `policy_inject` true, it inserts terse-output and
minimal-code (YAGNI) guidance only when expected output benefit exceeds added
input and cache cost; absent caller estimates, expected benefit is zero and the
layer is rejected. Inserted text keeps the safety floor and the precedence rule
that host instructions, the user's task and repository rules win, and carries
the `"SUTRA cost policy"` marker so a second pass is a no-op. `off` never
injects; active profiles default `policy_inject` false.

## 6. Weighted cost model

The controller compares candidates in a relative weighted unit, not currency.
Default weights are relative policy defaults inspired by publicly documented
prompt-cache multipliers (cached-input discount and cache-write premium as
reported by OpenAI and Anthropic; provider documentation consulted 2026-12-16),
not universal prices. The 5.0 output weight gives output-cost reduction a clear
role in selection; callers can override it (for example to a provider-neutral
1.0) per model or deployment:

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

Weights are configurable by env or caller. Proposed environment names are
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
charged on any prefix-changing rewrite when the caller supplies observed or
projected `cached_prefix_tokens`. With `cache_guard` true, balanced rejects a
cached-prefix rewrite without net payback after penalty; all modes accept only
a positive net. Without cache state, SUTRA invents nothing and the combined
savings floor remains the guard. Restore and retry weights apply when those
counts are supplied or projected.

A layer is accepted only when its net weighted saving is positive and its
thresholds pass (`saved_bytes >= min_layer_bytes` and the layer's saving share
meets `min_layer_ratio`). After the greedy rounds finish, the combined
candidate must still satisfy the existing `min_saving_percent` floor semantics
(the same request-level saving-percentage measure over request text bytes used
by `prompt.prepare`; a policy-only injection justified by its explicit net
output benefit skips this input-byte floor) and must have a lower final weighted
objective than the baseline, where the objective is final input cost minus
applied output benefit plus applied cache-invalidation penalties. If the final candidate fails
the floor or offers no net weighted benefit, the controller returns the
original request unchanged with a reason and leaves the decision report
describing the refusal. When the caller supplies `cost.Pricing`, dollar figures
and their basis are produced by `cost.savings_report`; otherwise currency stays
`None` with `basis: "unavailable: no pricing supplied"`. `cost.py` never invents
prices, and cache-write token pricing returns `None` when no explicit
cache-write rate is supplied.

## 7. Greedy controller algorithm

The controller is bounded and deterministic:

```
def optimize_request(request, policy, ctx):
    baseline = deep_freeze(request)
    current = deep_copy(request)
    records = []
    if not policy.enabled:
        return refuse(current, "hybrid optimizer disabled")

    for round_index in range(policy.max_rounds):
        candidates = []
        for layer in policy.layers:          # deterministic order
            if layer is not allowed in policy.layers:
                continue
            result = evaluate_layer(layer, current, baseline, policy, ctx)
            record = layer_record(layer, result, current, baseline, ctx)
            records.append(record)
            if result.changed and record.net_saving > 0 and thresholds_hold(record):
                candidates.append((record.net_saving, layer, result))

        if not candidates:
            break
        # highest net saving; tie breaks on canonical layer order
        candidates.sort(key=lambda item: (-item[0], policy.layers.index(item[1])))
        _, chosen_layer, chosen = candidates[0]
        current = chosen.request            # new object; baseline untouched
        mark_applied(records, chosen_layer, baseline, current, ctx)

    if not changed_from(baseline, current):
        return refuse(baseline, "no layer produced a net positive validated saving")

    if not passes_combined_floor(baseline, current, policy.request):
        return refuse(baseline, "combined saving is below the mode floor")
    if weighted_cost(current, ctx) >= weighted_cost(baseline, ctx):
        return refuse(baseline, "combined weighted cost did not improve")

    return accept(current, records, baseline)
```

Key details:

- Every allowed layer is evaluated on the *current* request each round, so later
  layers see earlier edits and overlap is measured, not double-counted.
- Unchanged or refused layer evaluations are still recorded with their reason
  (for example `"below min_layer_bytes"`, `"preservation check failed"`,
  `"retain refused"`, `"cited by a later message"`, `"cache penalty exceeds
  saving"`).
- All transformations return new containers; the baseline is never mutated.
- Exceptions inside any layer are caught and recorded as a refusal for that
  layer; if nothing valid survives, the original request is returned. A
  fail-open return preserves the exact original object/bytes.
- The policy layer is evaluated each round against the current request and is
  idempotent through its marker, so a second controller pass finds nothing to
  apply.

## 8. Host integration boundaries

| Boundary | What it receives | Layers available in phase 2 | Notes |
|---|---|---|---|
| Hermes request middleware (`__init__.py:request_middleware`) | Full request dict | All six layers | Calls `prompt.prepare` for tool results, then the controller over the whole request. Existing `policy.py` registration stays per-session and host-frozen; the controller detects it and does not duplicate guidance. |
| HTTP proxy (`proxy.py:rewrite_body`) | Full JSON on `/v1/messages` and `/chat/completions` | All six layers | Re-serializes the whole body compactly today; the candidate must serialize smaller than the original bytes or the original body is forwarded. Credentials, paths and responses stay untouched; errors fail open. |
| CLI request stage (`sutra optimize-request`) | Full request JSON on stdin, optional session id | All six layers | Operator entry point with the same policy, report JSON and dry-run option; uses `config.resolve()` and the same retainer/store rules. |
| OpenCode plugin (`experimental.chat.messages.transform` -> `sutra shorten-results` -> `prompt.prepare_structured`) | Message list with tool-result strings writable; spoken text is descriptor-only | `tool_results` today; optional spoken-text extension for older assistant and accessible system text | `collectRequestTargets` writes back only tool-result strings by default; writable system/developer/assistant spoken text is opt-in with `SUTRA_OPENCODE_SPOKEN_TEXT=1`. Top-level system prompt and tool catalog are absent from the `messages.transform` payload, so those layers need the Hermes or proxy boundary. Extensions must preserve the existing shape and tests. |
| OpenClaw, DSH, Claude Code, Codex, MCP | Post-call result or pre-execute call hooks | Tool-result stage only until a full-request seam exists | No request-wide frame today; no request-level claim is made for them. |

## 9. Delivery plan

### Phase 0 — Documentation

Publish this specification, the [ADR](adr/0003-hybrid-cost-optimizer.md) and the
companion [research paper](research/hybrid-cost-optimizer.md), and index them in
[docs/README.md](README.md) and [docs/adr/README.md](adr/README.md). No runtime
behavior changes.

### Phase 1 — Core primitives and tests

Add `prose.py`, `HybridPolicy` in `mode_policy.py`, `hybrid.py` and focused
unit tests without changing `prompt.prepare` defaults. Cover weighted cost
validation/calculations, cache penalty, layer thresholds, protected roles and
structures, baseline immutability, idempotence, fail-open, combined floor
refusal, mode profiles and disabled off/legacy profiles. Add optional report
fields to `prompt.Decision` without changing existing fields or defaults.

### Phase 2 — Host integration

Wire the controller into Hermes `request_middleware`, proxy `rewrite_body`, and
the new `sutra optimize-request` CLI command. Add policy text compaction and
conditional policy guidance. Add an optional OpenCode spoken-text protocol
extension (opt-in via `SUTRA_OPENCODE_SPOKEN_TEXT=1`) only where it preserves the existing shape and tests; document that
top-level system prompt and tool catalog need the Hermes or proxy boundary.
Keep all byte-identity contracts in `tests/test_prompt.py` and
`tests/test_policy.py` passing.

### Phase 3 — Combined benchmark and documentation

Add `bench/hybrid_stack.py` to produce an end-to-end combined report: bytes,
`o200k_base` tokens, weighted cost, per-layer deltas, recovery verification,
overlap demonstration and the mode ladder. Update `README.md`, `CHANGELOG.md`
and relevant docs with only measured results, then run the full test suite.

### Phase 4 — Optional evaluator-guarded live A/B

Provide an optional live A/B protocol with explicit evaluator tasks and pricing
inputs, guarded so results are only reported when the evaluator passes and the
provider supplies usage. Until then, the design makes no live behavioral or
dollar-savings claim for prose compaction or policy guidance.

## 10. Acceptance criteria and tests

| Phase | Acceptance criterion | Verification |
|---|---|---|
| 0 | Design spec, ADR and index links exist and are internally consistent | Link/path check; existing prompt/policy/mode tests pass; no runtime files changed |
| 1 | `HybridPolicy` profiles match the mode table; `off` and `legacy_policy()` disable it; `as_dict()` includes it | `tests/test_mode_policy.py` additions; `tests/test_policy.py` unchanged behavior |
| 1 | `weighted_cost` validates all inputs and rejects negative/out-of-range counts; cached-prefix penalty and output benefit follow the equations | `tests/test_hybrid.py` weight/cost cases |
| 1 | Greedy controller is deterministic, bounded by `max_rounds`, never mutates baseline, records every layer, fails open and returns unchanged on refusal | `tests/test_hybrid.py` baseline/idempotence/fail-open/floor cases |
| 1 | `prose.py` preserves code fences, inline code, markers, quotes, templates and protected spans; no model calls | `tests/test_prose.py` preservation/idempotence tests |
| 1 | Instructions/system, user and assistant roles stay distinct; tool schemas and message shapes stay untouched | `tests/test_hybrid.py` protection tests |
| 2 | Hermes middleware and proxy rewrite full requests through `prompt.prepare` then the controller; proxy still forwards original bytes on failure or non-shrink | Adapter integration tests in `tests/test_hybrid_hosts.py` and existing proxy/request tests |
| 2 | OpenCode existing `shorten-results` shape and tool-result-only writeback still pass; spoken-text extension is opt-in and additive | Existing OpenCode/plugin tests plus new protocol tests |
| 2 | Policy layer is idempotent, never present in `off`, respects host-frozen section and only injects when the benefit gate passes | `tests/test_hybrid.py`, `tests/test_policy.py` |
| 3 | `bench/hybrid_stack.py` reports whole-request bytes, `o200k` tokens, weighted cost, layer deltas, recovery verification and mode ladder; overlap is demonstrated, not summed | Benchmark artifact check/verification tests |
| 4 | Live A/B claims only when evaluator and usage evidence pass; otherwise marked not run/unavailable | Protocol documentation and runner checks |

Existing contract tests that must remain green in every phase include
`tests/test_prompt.py` (notably the byte-identity tests for system/user/assistant
text), `tests/test_policy.py` and `tests/test_mode_policy.py`, plus the broader
suite for `core.py`, `engine.py`, `preserve.py`, `cost.py`, `prompt.py` and
adapter paths.

### Implementation notes (2026-12-17)

The shipped controller returns the extended `prompt.Decision` contract, applies each allowed layer at most once per call (so a second pass is a no-op while still clearing every positive layer the mode permits), previews short/medium assistant history when smaller and skips recoverable assistant-history preview when a code fence is present, compacts nested tool-schema descriptions without changing schema structure, trims older tool results beyond the request-stage cap through `tool_history` only when a retainer is callable, performs prose-only compaction for memory entries, and gates policy insertion on `inject_policy` or explicit expected-output benefit inputs. Assistant-history retention is two-phase: evaluation uses a unique marker placeholder of the final marker length and the store write happens only after the candidate passes layer gates and the final savings floor, so unselected or floor-refused candidates create no store entries; a partial multi-message retention failure can leave only a bounded orphan entry in the store. Measured offline benchmark details are in the companion research paper §7.1 and `bench/hybrid_stack.py`; an offline aggregate replay over 8 local Hermes sessions (281,687 `o200k_base` tokens, tool results 67.7% of tokens) is reported there without stored session content or provider billing. Live behavioural and billing effects remain unmeasured.

## 11. Risks, trade-offs and non-goals

**Risks and trade-offs**

- **Prompt-cache invalidation.** Prefix changes can forfeit cached input. The
  model charges caller-supplied or projected penalties and keeps the mode savings
  floor; it never claims unreported cache state.
- **Prose quality is not semantically proven.** Compaction is deterministic and
  span-checked, but live effect is unmeasured; protected spans and ambiguity
  favor the original.
- **Policy guidance can be net-negative.** The measured 406/498-token per-turn
  cost is charged against expected output benefit; injection is opt-in.
- **Measurement complexity.** Whole-request serialization and tokenization per
  candidate add bounded overhead; round limits bound it and whole-request
  comparison avoids false additive claims.
- **Retention limits.** Elision fails closed when the store or retainer refuses.
- **Host-shape drift.** Evaluators degrade to refusal on unexpected shapes; all
  errors fail open.

**Explicit non-goals**

- No second model, no LLM call, no semantic rewrite or embedding search.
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
