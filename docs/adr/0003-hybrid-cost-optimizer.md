# ADR 0003: Hybrid request-wide cost optimizer

- **Status:** implemented and deterministic-validated (2026-12-17); live behavioural effect unmeasured
- **Date:** 2026-12-16

## Context

SUTRA optimizes tool results and outbound requests through separate paths. The
tool-result path in `core.py`, `engine.py`, `orchestrator.py` and
`optimize.py` applies deterministic formatting, wording, JSON/parser handling
and preservation checks. The request path in `prompt.py` trims older recoverable
tool results through Hermes, the HTTP proxy and the OpenCode `shorten-results`
seam while leaving system, user and assistant text untouched.

Several request-wide opportunities exist but are not evaluated together:
tool-catalog descriptions, system/instructions prose, older assistant history,
memory entries and conditional policy guidance. `language.py` already has a
deterministic `compress_tool_description` helper with no caller, and `context.py`
and `cache.py` provide selection and cache economics only as libraries/CLIs.
Measuring each surface in isolation can double-count overlapping savings and
ignores prompt-cache invalidation: a small rewrite that moves a cached prefix
can cost more than it removes. The request-stage savings floors (25% balanced,
10% aggressive, 0% beast) exist for that reason, and provider-reported tokens
can fall much less than tool bytes (for example, one live OpenCode task showed
-16.8% prompt tokens against -51.8% tool bytes).

`mode_policy.py` is the single `ModePolicy` seam under
[ADR 0001](0001-mode-policy-seam.md), and the existing prompt tests pin
byte-identical system, user and assistant text. Any new optimization surface
must fit that seam and preserve those contracts.

## Decision

Add a request-wide hybrid controller as a separate stage after existing
`prompt.prepare` behavior, with no change to `prompt.prepare` defaults:

- **`hybrid.py`** evaluates allowed layers against one immutable baseline:
  1. `tool_results` through existing `prompt.prepare`;
  2. `instructions` (top-level system/instructions and system/developer
     messages, including nested text blocks);
  3. `tool_catalog` (top-level tool descriptions and nested schema
     `description` strings only; `$schema` annotations stripped recursively and
     descriptions compacted/capped, while names, schema structure, `$id`,
     `title`, enums, defaults, required fields and key order remain unchanged);
  4. `assistant_history` (older assistant messages outside `keep_last`, without
     tool calls, with dependency/citation protection, fenced-code safety and
     recoverable previews that shrink to fit small/medium replies);
  5. `tool_history` (older tool results beyond the request-stage cap through
     `prompt.prepare` with profile thresholds, no-op without a retainer);
  6. `memory` (bounded memory entries);
  7. `policy` (conditional, idempotent `"SUTRA cost policy"` guidance).
  A bounded greedy loop evaluates all allowed layers on the current request,
  accepts the highest positive net weighted saving that meets layer thresholds,
  records every layer result, and applies the existing combined
  `min_saving_percent` floor before returning. Every error returns the original
  request unchanged.
- **`prose.py`** provides deterministic terse-prose compaction by reusing
  `language.py`, protecting code fences, inline code, markers, quotes and
  templates, and requiring `preserve.preservation_ok`. It runs deterministically in-process.
- **`HybridPolicy`** is a frozen dataclass nested in `ModePolicy` and reported
  by `as_dict()`. It is disabled in `off` and in `legacy_policy()`, and defines
  balanced/aggressive/beast layer thresholds, round limits (6 in every active
  mode so all six layers fit within the configured bound), history bounds,
  preview sizes, extra-tool thresholds, cache guard and conditional policy
  injection. Cost weights
  are relative policy defaults (`uncached_input=1.0`, `cached_input=0.1`,
  `cache_write=1.25`, `output=5.0`, `restore=1.0`, `retry=1.0`), configurable by
  env or caller, never currency prices; dollar output still requires
  caller-supplied `cost.Pricing`.
- **Host integration**: Hermes `llm_request` middleware and the proxy
  `/v1/messages` and `/chat/completions` body expose all layers; the CLI has an
  explicit `optimize-request` stage; OpenCode's `messages.transform` keeps its
  tool-result protocol and adds an opt-in spoken-text extension
  (`SUTRA_OPENCODE_SPOKEN_TEXT=1`, off by default) for older
  system/developer/assistant text, while its top-level system prompt and tool
  catalog remain outside that payload. Existing adapter shapes, tests and
  recovery contracts stay intact.
- **Verification** includes unit and host-seam tests for cost validation,
  layer protection, tool-schema contract preservation, deterministic greedy
  behavior, idempotence and fail-open refusal, plus the deterministic combined
  benchmark `bench/hybrid_stack.py` reporting whole-request bytes, `o200k`
  tokens, weighted cost, per-layer deltas, recovery verification and the mode
  ladder. Live behavioral and billing claims require a guarded A/B protocol and
  remain unmeasured.

Implementation note: the controller returns the extended `prompt.Decision` contract, applies each layer at most once per call for idempotence, and reports combined savings as the actual baseline-to-final delta. Deterministic validation is summarized in the [design specification](../architecture/hybrid-optimizer-design.md); live provider billing remains unmeasured.

Full design: [hybrid-optimizer-design.md](../architecture/hybrid-optimizer-design.md).

## Alternatives considered

- **Extend `prompt.prepare` in place for every layer.** Rejected: it would
  change existing request-stage defaults and break byte-identity contracts for
  system, user and assistant text. A separate controller stage preserves those
  guarantees.
- **Optimize each surface independently and add the savings.** Rejected:
  overlapping layers are not additive, and isolated percentages can overstate
  request-level savings while hiding cache-invalidation costs.
- **Add a new `greedy` mode.** Rejected: [ADR 0001](0001-mode-policy-seam.md)
  requires one mode table and four modes; the hybrid controller is a feature
  level inside the existing balanced/aggressive/beast profiles.
- **Force a policy section into every request.** Rejected: the measured policy
  section costs 406 tokens in balanced and 498 in aggressive per turn and its
  live behavioral effect is unmeasured. Injection is conditional, opt-in and
  skipped when a frozen host section exists.
- **Use provider price tables or model-based compression.** Rejected: prices are
  account-specific and `cost.py` never invents them; model-driven rewriting
  would add cost, nondeterminism and a new failure surface.

## Consequences

- Request-level decisions compare the whole baseline and final request, with
  per-layer diagnostics rather than additive savings claims.
- Existing `prompt.prepare` callers and tests keep their current defaults;
  active-mode request seams run the hybrid stage, while `off` and legacy
  installs remain byte-identical.
- Policy, assistant-history and memory layers become configurable through one
  `ModePolicy` table and `sutra config --json`, while structural protections
  (patches, JSON validity, tool schemas, roles and markers) remain mandatory.
- Additional host integration is required for layers that live outside a
  host's current payload; the design states which layers each seam can reach
  instead of claiming uniform support.
- Cache accounting stays honest: penalties use caller-supplied or projected
  cache state, and currency is reported only with explicit `Pricing`.
