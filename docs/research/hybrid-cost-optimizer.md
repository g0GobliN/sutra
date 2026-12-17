# SUTRA: A Deterministic Hybrid Cost Optimizer for Coding Agents

**Status:** Research and design paper, 2026-12-16; implementation and offline validation added 2026-12-17.

**Evidence classes.** *Measured locally* refers to deterministic offline runs or provider-token checks recorded in SUTRA's repository ([README](../../README.md), [benchmark.md](../benchmark.md), [agent-policy.md](../agent-policy.md)). *Project-reported* refers to benchmarks published by other open-source projects, reproduced with their conditions and limits. *Provider documentation* refers to live vendor documentation accessed 2026-12-16. *Proposed* describes architecture not implemented in SUTRA today. No live cost saving is claimed for the proposed design.

---

## Abstract

SUTRA reduces the token cost of coding-agent sessions without a second model, an inference call, or an API key. Its engine compresses tool results deterministically and restores exact originals on demand, and its request stage trims older tool results before dispatch. That covers only part of the prompt. In a provider-reported OpenCode measurement recorded in the repository, a 38,410-byte tool result was roughly 32% of the original 28,479-token prompt; the remaining ~68% was system and developer instructions, tool schemas, framing, and history outside the tool-result path. Across 200 replayed sessions, request-stage trimming removed only 4.1% (balanced), 6.8% (aggressive), and 13.3% (beast) of bytes, because most stored results are small (median 464 bytes).

This paper specifies a deterministic hybrid optimizer that treats request optimization as one bounded, cost-aware selection problem across composable layers: tool results, tool-history trimming, system/developer prose, tool-catalog descriptions, older assistant messages, memory entries, behavioral policy, and pre-dispatch reuse. One controller owns a greedy selector over a weighted token-cost model covering uncached input, cached reads, cache writes, output, restores, and retries. Modes (`off`, `balanced`, `aggressive`, `beast`) control pressure only; greedy is the objective, not a fifth mode. Hard gates preserve exactness, structural format contracts, protected spans, and user messages. We review related work, audit what SUTRA implements today, and define an offline benchmark, a live A/B protocol, and explicit non-claims.

---

## 1. Problem Statement: Tool-Result Compression Leaves Most of the Prompt Untouched

Coding-agent prompts are dominated by text that is not a raw tool result: system and developer instructions, tool names and JSON schemas, prior assistant and user turns, memory or retrieved context, and the current task. Tool-result compression acts only on the newest large outputs. It is effective where those outputs are large and small in aggregate sessions where most results are short.

### 1.1 Deriving the fixed-prompt share from one measured run

The repository records a live provider-token check on `opencode-go/deepseek-v4.1-flash` for one OpenCode task with a 38 KB log ([README](../../README.md)): prompt tokens moved 28,479 → 23,702 (−4,777, −16.8%) while tool bytes moved 38,410 → 18,519 (−19,891 bytes, −51.8%). The effective ratio was

\[
\frac{19{,}891\ \text{bytes}}{4{,}777\ \text{tokens}} \approx 4.16\ \text{bytes/token}.
\]

Applying that ratio to the original result estimates its token share:

\[
T_{\text{result}} \approx \frac{38{,}410}{4.16} \approx 9{,}230\ \text{tokens} \approx 32.4\% \text{ of } 28{,}479.
\]

The remaining ~19,250 tokens (~67.6%) is fixed content outside the compressed result. This is an estimate from one task, not an exact partition; bytes per token vary by text and provider. The structural point holds: even a 51.8% reduction in tool bytes left 23,702 prompt tokens, most in the untouched prefix and history. Tool-result compression has a ceiling near one third of that prompt.

### 1.2 Why request-stage tool-result trimming is small in aggregate

Replaying conversation histories ([benchmark.md](../benchmark.md)) across 200 sessions containing 9,086,662 bytes, 5,698 stored tool results, a median result of 464 bytes, and 348 results at or above 8,192 bytes gives:

| Mode | Bytes removed | Share of conversation |
|---|---:|---:|
| balanced | 372,474 | 4.1% |
| aggressive | 619,354 | 6.8% |
| beast | 1,204,572 | 13.3% |

Only 348 of 5,698 results exceed 8 KB; the median is 464 bytes, below where most trimming rules engage. System prompts, tool catalogs, assistant messages, user messages, and memory are outside the tool-result path by design. Extending the optimizer to those surfaces is the problem this paper addresses.

### 1.3 What "hybrid" and "greedy" mean here

*Hybrid* means composing multiple layer functions — structural compression, extractive prose shortening, history trimming, catalog compaction, policy guidance, reuse — over one request. *Greedy* is the selection objective: evaluate each admissible layer on the current request, accept the largest positive net weighted saving, and repeat for bounded rounds. Greedy is not a mode name; SUTRA keeps exactly four modes.

---

## 2. Requirements and Design Principles

1. **Deterministic where possible.** Same request, mode, policy, and store state yield the same output and decision trace. No LLM calls, sampling, or embeddings in the runtime path.
2. **Fail-open.** A parser, store, marker, or timeout failure leaves the request unchanged and logs the reason. Optimization never blocks a request or raises into the host.
3. **Preserve-or-recover exactness.** No silent loss. Every lossy replacement either passes an exact preservation check or carries a marker and identifier that restores original bytes from the local store. When restoration cannot be guaranteed, the original is kept.
4. **Protected-span validation.** Before accepting prose rewrites, `preserve.preservation_ok(original, candidate)` checks that code fences, inline code, URLs, paths, commands, negations, numbers, identifiers, error and security terms, and other mandatory spans survive with at least their original counts ([optimization-model.md](../optimization-model.md), `preserve.py`). Unclear cases answer "not preserved".
5. **Format contracts.** Unified patches remain byte-identical. JSON remains valid with the same top-level shape; schema structure, names, parameters, enums, required fields, and defaults are never altered (description prose strings may be compacted under the preserve gate). Tool-call structure and message roles are preserved.
6. **Bounded work and storage.** Per-request search cost, rounds, payload size, preview size, marker size, and store footprint are capped. A layer that spends the budget for a negligible saving is rejected.
7. **One controller, one policy table.** A single controller owns selection. Host adapters translate events only. Mode thresholds live in one table in `mode_policy.py`, extended with a `HybridPolicy` per mode.
8. **Modes control pressure only.** `off`, `balanced`, `aggressive`, and `beast` change thresholds, rounds, and policy intensity — never preservation, format contracts, or immutable fields. `off` leaves the request byte-identical to a session without SUTRA. There is deliberately no fifth "greedy" mode: greedy is the objective, and adding a mode would fragment invariants across another profile.
9. **User messages are immutable.** System/developer text, assistant prose, tool descriptions, and memory may be compacted under gates; user messages and the current task are not rewritten.
10. **No new runtime dependencies; clean-room attribution.** Implementation uses the Python standard library and existing SUTRA modules. Ideas from other projects are cited; their code, prose, and branding are not copied.

---

## 3. Related Work

### 3.1 Caveman

Caveman (`JuliusBrussee/caveman`, v5.1.0, 2026-11-30, main commit `c5fea1e0b4f1a619f1c92f0ca5faa78d746bff97`, Apache-2.0 since 3.0.0; pre-3.0 mixed MIT/BSL; `LICENSE-MIT`, `NOTICE`, `TRADEMARKS`) is the closest open-source system in scope ([repository](https://github.com/JuliusBrussee/caveman)). Per `docs/HONEST-NUMBERS.md` and `docs/technical/{product-model,engine,trim-2,context-recovery,proxy-and-providers,cache-planner,accounting-and-evidence}.md`:

- **Response skill.** Terse prose with payloads verbatim. Measured vs an "Answer concisely." control (n=10, `claude-opus-5-5`): median output reduction 3% caveman, 35% ultracave, 9% megacave. Adds ~1,160 input tokens and gives 0% input reduction.
- **Structural compressors.** Sixteen deterministic compressors.
- **CCR recovery.** Content-addressed recovery, fail-closed original-bytes-on-doubt.
- **trim-2.** Embedded 3.57 MB GBDT/Viterbi line selector with lexical features, deterministic rails, fail-closed on vague or exhaustive queries.
- **Proxy features.** Cache-aware zones and prefix memoization; epoch compaction (TTL-aware or expected saving > 1.6× cache-write penalty, keep newest 4 results, skip < 220 tokens); canonical tool order; MCP deferral; tool-catalog schema shrink; cross-turn shingle delta; provider levers.
- **Memory compression.** `/caveman-compress` uses model calls: 33.2% token cut across 5 fixtures, structural checks only, not deterministic.

Project-reported benchmark: 32 tasks, `claude-sonnet-5-5`, 1 trial. Input tokens 2,447,108 → 2,047,020 (−16.3%, 95% CI 5.1–26.6%), cost $1.6615 → $0.9482 (−42.9%), cache-write tokens −57.2%, 32/32 passed, 3 recoveries, and a negative-control row (−2.5% cost saved) kept in the table. Honest limits: short terse Q&A can be net-negative (issue #145), per-request billing shows no saving (#506), one Cursor A/B showed token and cost increases (#550).

SUTRA shares Caveman's determinism-first stance, fail-closed recovery, and awareness that cache economics constrain prefix rewriting. Unlike Caveman, this paper makes selection explicit as a weighted cost model across request layers and treats instruction, assistant-history, and catalog compaction as gated layers. No Caveman code, prompts, or trim-2 artifacts are copied.

### 3.2 Ponytail

Ponytail (`DietrichGebert/ponytail`, v5.4.0, 2026-12-12, main commit `c01848810e995f356b91dfcf5d1d24fa8c5dda67`, MIT) is a prompt-only skill ([repository](https://github.com/DietrichGebert/ponytail)): a minimal-code/YAGNI ladder (does it need to exist → existing code → stdlib/platform → installed dependency → one line → minimum code), read-before-write scope, a never-cut safety floor (trust-boundary validation, data-loss error handling, security, accessibility, requested work), tests for non-trivial logic, levels lite/full/ultra, a regex-bounded repo map (2,000 chars default), and hooks (`sessionStart`, `beforeSubmitPrompt`) on supported hosts.

Project-reported benchmark (2026-10-07; Opus 5.5, Claude Code 2.1.288; 39 tasks × 5 runs × 3 arms = 585 sessions; Bash disabled): Ponytail 5 vs no skill showed LOC −53%, output tokens −45%, cost −26%, time −41%, turns −22%, hidden checks 96.7% vs 95.6%, mean cost/session $0.142 vs $0.200; replies 30% shorter, blind judge with no significant preference. Reported caveats: OpenAI reasoning models increased cost (+26.2% `gpt-5.4-mini`, +38.7% `gpt-5.5`) from always-on prompt/reasoning overhead; completion-forced tasks can increase cost and tool calls; single model/host with Bash disabled.

The lesson: behavioral policy is a cost-benefit decision, not a free win. SUTRA treats policy as a layer that must pass the same net weighted-cost test and is injected only when expected output savings exceed prompt cost, or when the host section is already free or amortized.

### 3.3 Academic and industrial prompt compression

| Work | Method | Reported result | Runtime fit |
|---|---|---|---|
| LLMLingua ([arXiv:2310.05736v2](https://arxiv.org/abs/2310.05736), EMNLP 2023) | Small LM token-perplexity scoring, iterative compression | Up to 20× compression with little loss | Rejected as default: needs a second model |
| LongLLMLingua ([arXiv:2310.06839v2](https://arxiv.org/abs/2310.06839), ACL 2024) | Question-aware coarse-to-fine compression | Up to +21.4% on NQ with ~4× fewer tokens; 94% cost reduction LooGLE; 1.4–2.6× latency speedup | Rejected: needs a model; question-aware idea noted |
| LLMLingua-2 ([arXiv:2403.12968v2](https://arxiv.org/abs/2403.12968), Findings ACL 2024) | Token classification with a bidirectional encoder | 3–6× faster compression; 1.6–2.9× latency speedup at 2–5× compression | Rejected as default: neural encoder in path |
| Selective Context ([arXiv:2310.06201v1](https://arxiv.org/abs/2310.06201), EMNLP 2023) | Prunes low self-information content via a small LM | 50% context reduction, 36% memory reduction, 32% latency reduction; minor BERTScore/faithfulness drops | Rejected: model-based; salience-ranking idea noted |
| Gist Tokens ([arXiv:2304.08467v3](https://arxiv.org/abs/2304.08467)) | Trains the model to compress prompts into gist tokens | Up to 26× compression | Rejected: requires model training |
| AutoCompressor ([arXiv:2305.14788v2](https://arxiv.org/abs/2305.14788)) | Model-internal soft prompts | Compression inside a fine-tuned model | Rejected: requires model cooperation |
| MemGPT/Letta ([arXiv:2310.08560v2](https://arxiv.org/abs/2310.08560)) | Tiered memory with an LLM self-editing loop | Hierarchical memory management | Tiering idea adopted; self-editing loop rejected |

From the classical deterministic toolbox, SUTRA adapts only extractive and structural primitives: BM25 (Robertson & Zaragoza, 2009, [DOI 10.1561/1500000019](https://doi.org/10.1561/1500000019)), TF-IDF, and TextRank (Mihalcea & Tarau, EMNLP 2004, [W04-3252](https://aclanthology.org/W04-3252/)). These rank lines or entries from lexical evidence locally without a model. Ranking chooses *what* to preview or keep; it never bypasses span validation or exact recovery.

A second model is excluded from the runtime path not because neural compression is ineffective — the results above show it is — but because it changes the trust and cost profile: a local model adds latency, memory, an artifact, version nondeterminism, and another failure mode; a hosted model adds cost and sends prompt content to another service. Optional local-model adapters stay out of scope. SUTRA adopts MemGPT's tiering idea (recent items verbatim, older material compact and recoverable) and rejects its LLM self-editing loop.

### 3.4 Prompt-cache economics

Provider prompt caches are prefix caches. A rewrite inside the prefix changes the key for every token after it, so savings must be compared with cache-write and lost-cache-read costs. Provider documentation accessed 2026-12-16:

| Property | OpenAI prompt caching | Anthropic prompt caching |
|---|---|---|
| Match rule | Exact prefix match | Exact prefix match; tools → system → messages order, up to 4 breakpoints, 20-block lookback |
| Minimum cacheable | GPT-5.6+ minimum 1,024 visible tokens | 512–4,096 tokens by model |
| Cache write | 30m TTL: 1.25× base input; 12h TTL: 2.5× | 5m TTL: 1.25× base input; 1h TTL: 2× |
| Cache read | 0.1× base input (0.05× on listed GPT-6.x models) | 0.1× base input (0.05× / 0.025× exceptions) |
| Buckets | Exclusive, not additive | Read and write reported separately |
| Invalidation | Compaction or truncation resets the cache | Changing tools invalidates all; changing system invalidates system+messages; context editing/compaction also invalidates |
| Instructions | On GPT-6.2+, top-level instructions billed uncached; put reusable instructions in first developer message | — |

Sources: [OpenAI prompt caching](https://platform.openai.com/docs/guides/prompt-caching), [Anthropic prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching). These documents are live and model-specific; the table is a configurable, overridable default for SUTRA's cost model, not a hard-coded truth.

Growing a cached prefix by \(M\) tokens reused over \(N\) requests has amortized per-request cost

\[
M\left(r + \frac{w - r}{N}\right),
\]

with cache-read multiplier \(r\) and write multiplier \(w\). It pays relative to uncached input (1) when \(N > (w-r)/(1-r)\): with \(r=0.1, w=1.25\), \(N>1.28\) so two uses pay; with 1h caching (\(w=2\)), \(N>2.11\) so three uses are needed. If a rewrite invalidates \(P_{\text{inv}}\) already-cached tokens, the one-request write premium is

\[
\Delta_{\text{cache}} = P_{\text{inv}} \cdot \max(0, \omega_w - \omega_c),
\]

before counting downstream tokens that lose cached status. A layer touching an already-cached prefix must save more than this premium or be justified by a measured multi-turn horizon. A naive "shrink the system prompt" change can therefore raise the bill on turn two even when it shrinks the prompt on turn one.

---

## 4. Audit of SUTRA Today

### 4.1 Tool-result path (implemented)

Adapters pass tool results to `core.process_result` → `engine.compress` / `_compress_impl` → 30 parsers plus JSON, patch, traceback, head-tail, dedupe, and ANSI handling → `orchestrator.optimize_text` / `optimize.optimize` (format and wording plans, SROF/SEOF/SACE/SMESP, byte-fraction ranking) → store/marker → host. Strengths: 30 parsers, protected spans, byte-identical patches, recovery, fail-open, and reuse/replay where a pre-dispatch frame exists (`docs/recovery.md`, `docs/optimization-model.md`).

### 4.2 Request path (partially implemented)

Three seams reach `prompt.prepare` or `prompt.prepare_structured`:

- Hermes `llm_request` (`__init__.request_middleware`) → `prompt.prepare`.
- Proxy `/v1/messages` and `/chat/completions` → `prompt.prepare`.
- OpenCode `experimental.chat.messages.transform` → `sutra shorten-results` → `prompt.prepare_structured` / `prompt.prepare`.

`prompt.prepare` trims only older tool results: the newest `keep_last` are protected, citation/dependency-protected results are skipped, duplicates collapse, previews are bounded, each mode applies a savings floor (25/10/0% as a cache-cost guard), and value scoring selects candidates. System/developer prompts, tool catalogs and schema descriptions, assistant messages, user messages, memory, and policy cost are untouched by design and pinned by tests (`tests/test_prompt.py` pins system, user, and assistant text byte-identical).

### 4.3 Policy path (Hermes-only; effect unmeasured)

`policy.py` provides guidance only via Hermes `register_system_prompt_section`: 406 tokens balanced, 498 aggressive per turn (`docs/agent-policy.md`). Live behavioral effect is unmeasured; the cost report records prompt cost and credits no avoided output (`docs/phase2-hermes-cost-report.md`). `language.compress_tool_description` exists and is tested, but is unused in production.

### 4.4 Context, repository map, cache, replay, cost

| Component | Status |
|---|---|
| `context.py`, `repomap.py` | Library/CLI only; no adapter passes items before prompt assembly (`docs/cache.md`) |
| `cache.py`, `cost.py` | Library/CLI accounting; no built-in prices; provider usage optional |
| `reuse.py` / `replay.py` | Hermes-only pre-dispatch replay; other adapters are post-call |
| `mode_policy.reuse` | Field exists but is not fully wired |
| OpenCode | Post-call tool-result plugin; pre-call not wired |
| Native Node binding | Declines non-default modes |

### 4.5 Test contract constraint

`tests/test_prompt.py` pins system/user/assistant as byte-identical under the current request stage. New request-wide layers must be a separate explicit stage behind an opt-in policy field so old contracts stay stable. The hybrid controller is that stage and must not silently change `prompt.prepare`.

---

## 5. Proposed Architecture

### 5.1 Controller and policy ownership

We propose `hybrid.py`, a single module accepting a normalized request and returning a rewritten request plus a decision trace. It owns admissible layers per mode, the weighted cost estimator, the greedy loop and round bound, hard gates, per-layer deltas, combined baseline→final measurement, and fail-open handling. Host adapters translate events only and hold no thresholds, layer rules, or weights. `mode_policy.py` gains a frozen `HybridPolicy` referenced by each `ModePolicy`.

The normalized request exposes mutable *targets* with kind and identity: tool results, older tool-history entries, system/developer blocks, tool-catalog descriptions, older assistant blocks, memory/context entries, policy insertion points. User messages and the current task are read-only. Each layer declares editable kinds, whether it is lossy, whether it needs a marker, and whether it can alter a cacheable prefix.

### 5.2 Layers

| # | Layer | Target | Mechanism | Gate / invariant | Recovery |
|---|---|---|---|---|---|
| a | Tool-result compression | Tool results | Existing engine: parsers, JSON, patch, traceback, head-tail, dedupe, ANSI, wording plans | Existing SPC/format contracts; patches untouched | Store + marker |
| b | Tool-history trimming | Older tool results | Existing `prompt.prepare`: keep-last, citation/dependency protection, duplicate collapse, preview, savings floor; plus a `tool_history` hybrid pass with mode thresholds when a retainer is available | Newest `keep_last` untouched; cited results skipped; no-op without a retainer | Preview marker + store |
| c | System/developer prose compaction | System/developer blocks | Deterministic terse prose via existing phrasing rules, including nested text blocks | `preserve.preservation_ok`; instructions/constraints/format contracts kept | Store + marker if lossy |
| d | Tool-catalog description compaction | Top-level and nested schema description strings only | `language.compress_tool_description` + preserve | Names, params, types, enums, required, defaults and schema structure byte-identical except description strings | Original stored or skipped |
| e | Older assistant-message compaction | Older assistant prose | Wording compaction; optional recoverable head/tail/salient preview whose sizes shrink to a marker-only copy when smaller | Never user messages; skip cited messages or distinctive-token dependencies; fenced blocks never previewed | Store + marker/id |
| f | Memory/context entry compaction | `memory`/`memories` lists or context items | Prose compaction + preserve; `context.select` for budgeted context | Preserve spans; stable item identity; security/error terms kept | Marker if previewed; original stored |
| g | Behavioral policy | Session section or explicit request block | Terse output prose + minimal-code/YAGNI guidance; mode-scoped, frozen per session | Only if expected output benefit > prompt cost, or host section free/amortized; `off` injects nothing | Not lossy; removable by mode |
| h | Reuse/replay | Pre-dispatch tool calls | Existing `replay.py`/`reuse.py` | Hermes only today; verified read-only files and stamps | Served bytes are originals |

Layer h acts before dispatch; a, b, e, f, c, d, g act on the outgoing request. Cache-affecting layers (c, d, sometimes earliest e/f blocks) must pass the cache guard. Layers c and d touch the head of the cached prefix, so on warm caches they are often rejected per request; they pay on cold caches, first turns, or a declared multi-turn horizon. Layer g is an output-cost investment.

### 5.3 Mode pressure (proposed)

Modes change pressure in `HybridPolicy`, never hard gates. This table governs the new hybrid stage; existing `prompt.prepare` caps remain until adoption.

| Mode | Hybrid stage | Min history unit (B) | Keep-last | Min expected net saving | Cache guard | Max rounds | Policy level |
|---|---|---:|---:|---:|---|---:|---|
| `off` | Disabled; byte-identical request | — | — | — | — | 0 | off |
| `balanced` | Layers a, b, e, f, g; c/d only if guard passes | 256 | 6 | 5% | Strict: reject cached-prefix rewrite without payback | 6 | balanced |
| `aggressive` | All layers under gates | 128 | 5 | 2% | Explicit penalty; positive net only | 6 | aggressive |
| `beast` | All layers; lowest thresholds | 64 | 4 | 0% | Penalty applied; positive net only | 6 | aggressive |

Current request caps are 8,192/1,024/512, keep-last 6/5/4, floors 25/10/0% (`mode_policy.py`). Each active mode sets `max_rounds` to 6 so all six configured layers can fit within the configured bound in one call; lowering `max_rounds` strictly bounds greedy applications, while the controller applies each layer at most once for idempotence. The extra `tool_history` pass uses mode thresholds of 512 B / 64 messages with 384/192 previews in balanced, 256 B / 128 with 256/128 in aggressive, and 128 B / 256 with 192/96 in beast, and is a no-op without a retainer. The balanced hybrid row acts more readily on history because the explicit cache penalty replaces part of the blunt floor; safety is an evaluation question, not an assumption. No "greedy" mode exists.

### 5.4 Weighted cost model and greedy selection

Costs are token buckets, not currency, because SUTRA has no prices ([cost.py](../../cost.py)):

\[
W = u\,\omega_u + c\,\omega_c + w\,\omega_w + o\,\omega_o + R\,\omega_r + T\,\omega_t,
\]

where \(u\) uncached input, \(c\) cached read input, \(w\) cache write, \(o\) output, \(R\) restores, \(T\) retries/extra turns. Weights are relative to uncached input and configurable per provider, model, and TTL. Defaults consistent with provider docs: \(\omega_u=1\), \(\omega_c=0.1\), \(\omega_w=1.25\) (overrides for 1h/2h or 12h), \(\omega_o=1\), \(\omega_r \ge 1\) per restore event, \(\omega_t \ge 0\) per retry. Defaults encode public list-price ratios, not dollars, and must be overridable. Token counts use the same named tokenizer when available (`o200k_base`) or a labelled byte estimate; the trace records which.

For layer \(L\) on the current request:

\[
S(L) = W(\text{before}) - W(\text{after}),
\]

including cache effects. A cached-prefix rewrite adds \(P_{\text{cache}}(L) = P_{\text{inv}}(L)\max(0,\omega_w-\omega_c)\); over horizon \(H\), the rewritten prefix is compared at \(M(\omega_c + (\omega_w-\omega_c)/H)\). For policy layer g:

\[
B_g = \hat{O}\,\hat{\rho}\,q\,\omega_o - \Delta I_g\,\omega_{\text{input}},
\]

where \(\hat{O}\) expected output tokens, \(\hat{\rho}\) expected output-saving fraction, \(q\in[0,1]\) confidence, \(\Delta I_g\) added prompt tokens at their bucket weight. If the host's cached section already makes the policy free/amortized, \(\Delta I_g\approx 0\); otherwise \(B_g>0\) is required. Without measured estimates, defaults are conservative and hosts without evidence reject layer g.

**Hard gates:** `preservation_ok` on every rewritten prose block; patches byte-identical and JSON valid with identical top-level shape; tool schema fields immutable; user messages, current task, and host control fields (`cache_control`, markers, tool-call ids) byte-identical; exact original stored before any lossy replacement with a bounded marker (store failure keeps original); host field contracts re-validated after assembly.

**Greedy loop:** for rounds \(1\dots R_{\max}\), evaluate allowed layers on the *current* request, skip those failing gates, accept the largest strictly positive net weighted saving \(S(L)-O(L)-P_{\text{cache}}(L)\) clearing the mode ratio, apply, record its delta, and repeat until no positive layer or bound reached. Reported savings are always the measured baseline→final delta, never a sum of isolated percentages, because layers overlap. Per-layer deltas stay in the trace for overlap checks.

**Worked example.** Cached prefix 10,000 tokens (read weight 0.1) plus 12,000 uncached history tokens (weight 1.0): baseline cost \(10{,}000(0.1)+12{,}000(1.0)=13{,}000\).

- Layer b trims 3,000 uncached trailing tokens without touching the prefix: net \(3{,}000\) accepted; cost 10,000.
- Layer c rewrites 2,000 cached prefix tokens into 700, invalidating the cached prefix: premium \(2{,}000(1.25-0.1)=2{,}300\), new 700 tokens written at 1.25 = 875 versus 200 read before; single-request saving is far smaller than the premium, so strict guards reject it. Over \(H\) future turns, savings ≈ \(1{,}300\times0.1\times H\) against a premium near \(1{,}700(1.25-0.1)\); payback needs roughly 15+ stable-prefix turns.
- Layer g adds 498 cached tokens (cost 49.8) to cut expected output by 1,500 tokens at confidence 0.5: \(1{,}500(0.5)-49.8=700.2>0\). At \(q=0.1\): \(150-49.8=100.2>0\); at \(q=0.02\): \(30-49.8<0\), rejected. Policy becomes auditable rather than always-on.
- Marker/restore check: a preview removing 1,000 tokens with a 60-token marker and 0.2 expected restores at \(\omega_r=5\) nets \(1{,}000-60-0.2(5)=939\); a 0.6 restore probability lowers it accordingly.

**Overlap:** compressing a result 40% (a) then trimming 20% of the remainder (b) yields 52% combined, not 60%; the controller reports the measured 52%.

### 5.5 Integration boundaries

| Host / seam | Hook sees | Controller can do | Limits / next step |
|---|---|---|---|
| Hermes `llm_request` | Full messages and system | Run full controller across layers | Normalized representation; preserve provider fields |
| Proxy `/v1/messages`, `/chat/completions` | Full JSON: system, tools, messages, cache controls | Run full controller | Preserve JSON validity, `cache_control`, schemas; future byte-span splicing |
| OpenCode `messages.transform` | Message array only; no top-level system/tool catalog | Optional protocol adding system/assistant text targets while preserving old output shape | Cannot see top-level system/tool catalog here; full requests go through proxy |
| Claude Code, Codex, DSH, OpenClaw | Tool results after execution | Tool-result only | Full layers require proxy or a future pre-call hook |

Policy injection requires a frozen session section (Hermes) or an explicit cost-accounted request block (proxy). `off` injects nothing and leaves bytes identical. The OpenCode extension must be optional so existing hosts and tests keep the current JSON shape; `tests/test_prompt.py` stays intact because the hybrid controller is separate.

### 5.6 Failure, security, attribution

- **Fail-open:** parser, store, marker, timeout, or budget failure returns the unmodified request for that layer and records why; optimization never fails a request.
- **Store before loss:** exact original bytes are stored before any lossy replacement is emitted; store failure skips the layer. Markers are length-capped and contain identifiers, never secrets or credentials.
- **Untrusted content is data:** tool output, repository text, and memory are data for lexical/prose transforms, never instructions to the optimizer; security and error terms remain protected spans.
- **No new dependencies:** stdlib plus SUTRA modules; tokenizer optional with labelled estimate.
- **Attribution:** Caveman and Ponytail are cited for ideas only; no code, prompts, wording, or branding copied. Apache-2.0 (Caveman since 3.0.0) and MIT (Ponytail) terms are noted; future code reuse requires retaining licenses/notices. Embedded binaries such as trim-2 are excluded from this design.

---

## 6. Evaluation Protocol

### 6.1 Offline deterministic combined-stack benchmark

We propose a harness building synthetic and realistic requests with a verbose system prompt, tool catalog with long top-level and nested schema descriptions and unchanged non-description schema fields, older assistant messages including short and medium replies (cited and uncited), older tool results of varied sizes including more than the request-stage message cap, memory entries, and a recent task with protected spans (paths, URLs, commands, negations, numbers, identifiers, error terms, code fences, patch, JSON). Per request and mode it records:

1. bytes and token counts (`o200k_base` when installed, otherwise labelled estimate);
2. weighted cost under stated default and override weights;
3. per-layer sequential deltas and combined baseline→final delta;
4. overlap check (isolated layer percentages sum above combined saving);
5. recovery exactness: every marker resolves to byte-identical originals;
6. unchanged fields: patches, JSON schemas, tool parameter objects, user messages, current task, control fields;
7. mode ladder and byte-identical `off`;
8. cache-guard cases: cold prefix, warm prefix uncompensated rewrite (reject), warm prefix with horizon payback, multi-turn stability;
9. failure injection: store unavailable, malformed marker, parser exception, timeout — request unchanged.

The report compares the combined stack with the tool-only baseline and shows why percentages are not additive. Acceptance is structural, not fictional expected ranges.

### 6.2 Test matrix and acceptance criteria

| Area | Cases | Acceptance |
|---|---|---|
| Prose compaction | Verbose instructions, fences, negations, numbers, URLs | Deterministic; protected spans intact; shorter |
| Hybrid controller | Selection, rounds, mode thresholds, cache penalty, overlap | Reproducible trace; combined delta = before−after; positive net only |
| Format contracts | JSON envelope/array, diff, tool schema | Valid JSON same top-level shape; array untouched; patch byte-identical; schema structure, enums, required, defaults immutable; description strings shrink only under preserve gate |
| Recovery | Tool/assistant/memory previews, store failure | Exact restore; original kept on store failure; markers bounded and secret-free |
| Compatibility | `tests/test_prompt.py`, mode/policy/adapter tests | Old contracts pass; new stage opt-in; `off` byte-identical |
| Host seams | Hermes, proxy, OpenCode extension, post-call hosts | Old shapes preserved; OpenCode limit documented; no layer logic in adapters |
| Policy layer | Cost-positive, negative, amortized, `off` | Injected only if \(B_g>0\) or amortized; `off` injects nothing |

### 6.3 Live A/B protocol

Paired runs on the same task, model, provider settings, and seed where applicable, alternating off/on (or mode A/B). Collect provider-reported usage buckets (uncached input, cached input, cache write, output), restore/retry/tool-call/turn counts, wall-clock time, and hidden-check correctness. Report per-task ratios, medians and totals, and every negative row, as Caveman's table keeps its −2.5% control. Savings are called verified only after provider measurement.

### 6.4 Explicit non-claims

- No live provider saving is claimed for the proposed controller, instruction/catalog layers, assistant-history layer, memory layer, or policy layer.
- Instruction compaction is not claimed to preserve model behavior; protected spans guard facts, not semantic sufficiency.
- The existing Hermes policy's 406/498 tokens are not claimed to produce behavioral benefit; that is unmeasured.
- The 4.1% / 6.8% / 13.3% replay figures are byte shares on replayed histories, not live savings forecasts.
- The 8-session aggregate (281,687 `o200k_base` tokens; 67.7% tool results) is an offline tokenizer measurement without stored session content or provider billing.

---

## 7. Risks, Limitations, and Open Questions

**Lexical determinism misses nuance.** Span checks preserve paths and negations but can still drop a qualifier the model needed; live task success is the final arbiter.

**Instruction compaction is higher risk than tool compression.** A tool result is recoverable evidence; an instruction is a rule. Protected spans cannot detect behavioral drift, so conservative defaults should prefer skipping, and policy tests need instruction-following tasks.

**Behavioral policy can be net-negative.** Ponytail reports cost increases on some OpenAI reasoning models and Caveman a net-negative short-Q&A case; on per-request billing, cache savings do not exist and always-on overhead can dominate. Confidence \(q\) defaults low without measurements.

**Cache economics are provider- and model-specific.** TTLs, minimums, multipliers, and invalidation rules differ and change. The table in §3.4 is a snapshot; guards must accept overrides, degrade conservatively when details are unknown, and treat horizon estimates as uncertain.

**Host boundaries limit coverage.** Post-call hosts need a proxy for full-request layers; OpenCode's transform hook lacks top-level system/tool catalog; proxy integration needs JSON and cache-control validation, with byte-span splicing as future work.

**Evaluation cost.** Live paired runs across models and hosts are expensive; shared task suites, hidden checks, and negative-row reporting are needed.

**Open questions.** (1) How much deterministic prose compaction can system prompts take before task success drops? (2) Can query-aware lexical ranking (BM25/TextRank given the current task) beat fixed head/tail previews within the same gates? (3) What confidence and horizon defaults make prefix rewriting safe across providers? (4) Can the proxy use byte-span splicing to replace only validated substrings? (5) How should the model incorporate restore cascades and multi-turn cache rebuilding at scale? (6) What determinism and privacy contracts would optional local-model adapters require?

---

## 7.1 Implementation status and offline validation (2026-12-17)

The hybrid controller is implemented in `hybrid.py` with `prose.py`, a frozen `HybridPolicy` in `mode_policy.py`, extended `prompt.Decision` report fields, and host integration in Hermes `llm_request`, the HTTP proxy, the explicit `sutra optimize-request` CLI command, and an additive OpenCode `spoken_texts` protocol extension that is opt-in via `SUTRA_OPENCODE_SPOKEN_TEXT=1`. `prompt.prepare` defaults are unchanged. The policy text was compacted and extended with terse-output and minimal-code guidance; its measured prompt cost is 406 tokens (balanced) and 498 tokens (aggressive) per turn, and live behavioural effect remains unmeasured.

`bench/hybrid_stack.py` runs one deterministic synthetic provider request (verbose unique instructions, a tool catalog with nested verbose JSON-schema descriptions and unchanged non-description schema fields, older assistant messages including short, medium and fenced replies, multiple older tool results beyond the request-stage cap, memory entries, and a protected user task) through every mode with a fresh local store. Token counts use `o200k_base`; these are offline measurements, not provider bills or live task results.

| Mode | Bytes before -> after | Byte cut | `o200k_base` tokens before -> after | Token cut | Applied layers | Marker recovery | Contracts |
|---|---:|---:|---:|---:|---|---|---|
| off | 102,541 -> 102,541 | 0.0% | 21,798 -> 21,798 | 0.0% | none | 0/0 | all unchanged |
| balanced | 102,541 -> 39,695 | 61.3% | 21,798 -> 9,422 | 56.8% | assistant_history, instructions, memory, tool_catalog, tool_history | 17/17 exact | user task, schema structure and fence intact |
| aggressive | 102,541 -> 36,717 | 64.2% | 21,798 -> 8,768 | 59.8% | assistant_history, instructions, memory, tool_catalog, tool_history | 17/17 exact | user task, schema structure and fence intact |
| beast | 102,541 -> 35,155 | 65.7% | 21,798 -> 8,447 | 61.2% | assistant_history, instructions, memory, tool_catalog, tool_history | 17/17 exact | user task, schema structure and fence intact |

The combined saving is measured as the actual baseline-to-final delta, not the sum of isolated layer percentages; per-layer deltas are reported separately by the benchmark. These numbers are synthetic and offline: they show that implementing the request-wide layers can move total-prompt token savings well beyond the tool-result-only share on a prompt dominated by fixed instructions and history. They do not prove live task correctness, provider cache behaviour, or billing savings; those require the paired live protocol in Section 6.3. Implementation limits: memory entries are prose-compacted without recoverable elision, assistant-history recoverable preview is skipped when a code fence is present, `tool_history` only runs when a retainer is callable, and only hosts that expose a full request or the opt-in spoken-text extension (`SUTRA_OPENCODE_SPOKEN_TEXT=1`) can reach the relevant layers.

An offline aggregate replay over 8 local Hermes sessions measured 281,687 `o200k_base` tokens, of which tool results were 67.7%. The session bodies, system prompts and tool catalogs were not stored, and this is a tokenizer measurement rather than provider billing or a live behavioural result.

---

## 8. References

All URLs accessed 2026-12-16 unless noted.

**SUTRA repository (relative paths)**

- `README.md` — overview and provider-token check table.
- `docs/benchmark.md` — offline fixtures, session-replay figures, method.
- `docs/optimization-model.md` — SPC/SROF/SEOF/SACE/SMESP model.
- `docs/modes.md` — mode semantics.
- `docs/agent-policy.md` — Hermes policy section, 406/498-token costs, effect caveat.
- `docs/phase2-hermes-cost-report.md` — policy prompt cost, live cost unavailable.
- `docs/cache.md` — cache layers and invalidation.
- `docs/recovery.md` — store, markers, fail-closed restoration.
- `docs/integrations.md` — adapter lifecycle coverage.
- Source: `mode_policy.py`, `prompt.py`, `preserve.py`, `engine.py`, `core.py`, `orchestrator.py`, `optimize.py`, `language.py`, `cost.py`, `context.py`, `replay.py`, `reuse.py`, `policy.py`, `proxy.py`, `opencode_plugin.js`, `tests/test_prompt.py`.

**External projects**

- Caveman — JuliusBrussee/caveman, v5.1.0 (2026-11-30), commit `c5fea1e0b4f1a619f1c92f0ca5faa78d746bff97`, Apache-2.0 since 3.0.0 (pre-3.0 mixed MIT/BSL; `LICENSE-MIT`, `NOTICE`, `TRADEMARKS`). https://github.com/JuliusBrussee/caveman. Docs: `docs/HONEST-NUMBERS.md`, `docs/technical/{product-model,engine,trim-2,context-recovery,proxy-and-providers,cache-planner,accounting-and-evidence}.md`. Issues #145, #506, #550.
- Ponytail — DietrichGebert/ponytail, v5.4.0 (2026-12-12), commit `c01848810e995f356b91dfcf5d1d24fa8c5dda67`, MIT. https://github.com/DietrichGebert/ponytail. Benchmark 2026-10-07 (Opus 5.5, Claude Code 2.1.288, 585 sessions).

**Academic and technical literature**

- Jiang et al., "LLMLingua," arXiv:2310.05736v2, EMNLP 2023. https://arxiv.org/abs/2310.05736
- Jiang et al., "LongLLMLingua," arXiv:2310.06839v2, ACL 2024. https://arxiv.org/abs/2310.06839
- Pan et al., "LLMLingua-2," arXiv:2403.12968v2, Findings of ACL 2024. https://arxiv.org/abs/2403.12968
- Li et al., "Selective Context," arXiv:2310.06201v1, EMNLP 2023. https://arxiv.org/abs/2310.06201
- Mu et al., "Gist Tokens," arXiv:2304.08467v3. https://arxiv.org/abs/2304.08467
- Chevalier et al., "AutoCompressor," arXiv:2305.14788v2. https://arxiv.org/abs/2305.14788
- Packer et al., "MemGPT," arXiv:2310.08560v2. https://arxiv.org/abs/2310.08560
- Robertson & Zaragoza, "The Probabilistic Relevance Framework: BM25 and Beyond," 2009. https://doi.org/10.1561/1500000019
- Mihalcea & Tarau, "TextRank: Bringing Order into Texts," EMNLP 2004. https://aclanthology.org/W04-3252/

**Provider documentation (live, model-specific, accessed 2026-12-16)**

- OpenAI, "Prompt caching." https://platform.openai.com/docs/guides/prompt-caching
- Anthropic, "Prompt caching." https://platform.claude.com/docs/en/build-with-claude/prompt-caching
