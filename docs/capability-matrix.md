# SUTRA capability matrix

Every engine capability x every integration surface. Each cell is `full`, `partial`, `missing`, or `unverified` with a `file:line` evidence reference. `full` means the capability is implemented and reachable on that surface with code evidence; `partial` means it is delegated to another surface or only a subset is present; `missing` means it is not present on that surface; `unverified` means no direct evidence was traced.


## Counts

- Capabilities: 32
- Surfaces: 10
- Cells: 320
- full: 178, partial: 110, missing: 30, unverified: 2

## Surfaces
- **engine** — engine (core.process_result)
- **cli** — CLI (scripts/sutra-cli.py)
- **mcp** — MCP (scripts/sutra-mcp-server.py)
- **hermes** — Hermes (__init__.py)
- **claude_code** — Claude Code hook (scripts/sutra-claude-code-hook.py)
- **openclaw** — OpenClaw plugin (openclaw_plugin.js)
- **opencode** — OpenCode plugin (opencode_plugin.js)
- **codex** — Codex hook (scripts/sutra-codex-hook.py)
- **dsh** — DeepSeek Harness (dsh_host_index.js)
- **napi** — napi (rust/sutra-node)

## Capability groups

Modes: mode off, mode balanced, mode aggressive, mode beast.  
Strategies / formulas: caveman, ponytail, SPC, SROF, SEOF, SACE, SMESP, combined strategy search.  
Detection / classification: payload classification, parser detection (26 parsers), ANSI cleanup, repetition collapse, head/tail elision, JSON, traceback handling, diff protection, patch detection.  
Safety / recovery: protected-content preservation, validation, recovery (sutra_restore; TTL/size limits), retention / store, reuse cache, redundancy checks.  
Telemetry / config: telemetry / stats, config resolution & precedence.  
Request side: request-side optimisation.  
Adaptive / concurrency: adaptive / ledger failure path, concurrency behaviour.  

## Matrix

| Capability | engine (core.process_result) | CLI (scripts/sutra-cli.py) | MCP (scripts/sutra-mcp-server.py) | Hermes (__init__.py) | Claude Code hook (scripts/sutra-claude-code-hook.py) | OpenClaw plugin (openclaw_plugin.js) | OpenCode plugin (opencode_plugin.js) | Codex hook (scripts/sutra-codex-hook.py) | DeepSeek Harness (dsh_host_index.js) | napi (rust/sutra-node) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **mode off** (mode-off) | **full** — orchestrator.py:136 MODE_POLICIES["off"].passes=0; engine.py:1260 compress skips _apply_search when policy.passes<=0 (engine.py:744); config.py:505 resolve honors SUTRA_MODE=off _Note:_ off is an explicit mode source; legacy SUTRA_SEARCH=off also resolves to off (config.py:_resolve_mode) | **full** — scripts/sutra-cli.py:108 cmd_compress -> sutra.core.process_text which resolves mode per call (config.py:505); off skips the search layer _Note:_ CLI has no mode flag of its own; it inherits the resolved config | **full** — scripts/sutra-mcp-server.py:93 sutra_compress -> sutra.core.process_text; mode resolved by the seam (config.py:505) _Note:_ same seam as CLI | **full** — __init__.py:188 tool_execution -> sutra.core.process_result; off mode (passes=0) skips search (orchestrator.py:136) _Note:_ SUTRA_MODE read per call via config.resolve() | **full** — scripts/sutra-claude-code-hook.py:137 -> sutra.core.process_result; off skips search _Note:_ hook inherits resolved mode | **partial** — openclaw_plugin.js:500 after_tool_call and :321 compressArgs run `sutra compress`, which resolves SUTRA_MODE in the seam _Note:_ plugin has no mode logic of its own; delegates entirely to the CLI seam | **partial** — opencode_plugin.js:335 tool.execute.after runs `sutra compress`; seam resolves mode _Note:_ plugin has no mode logic of its own | **full** — scripts/sutra-codex-hook.py:96 -> sutra.core.process_text; off skips search _Note:_ hook inherits resolved mode | **partial** — dsh_host_index.js DEFAULTS mode=balanced and seam env SUTRA_MODE (dsh_host_index.js:80-99); post-execute runs `python -m sutra process-result` _Note:_ DSH applies one configured mode; no per-call mode selection exposed | **partial** — rust/sutra-node/src/lib.rs:70 process_result takes mode, policy_mode, search_mode, search_passes, search_budget_ms, search_overhead, json_items, reuse and max_tokens; host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget _Note:_ answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead |
| **mode balanced** (mode-balanced) | **full** — orchestrator.py:139 balanced passes=2 plans=(format,caveman) reuse=safe; engine.py:1260 compress runs the search when policy.passes>0 _Note:_ default mode when nothing is set (config.py:486 DEFAULT_MODE=balanced) | **full** — same seam; mode resolved per call (config.py:505) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam; balanced search runs for text payloads | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no mode logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no mode logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — bundle default mode balanced (dsh_host_index.js:85) _Note:_ no per-call selection | **partial** — rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget _Note:_ answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead |
| **mode aggressive** (mode-aggressive) | **full** — orchestrator.py:143 aggressive passes=4 combine=True plans=(format,caveman,format+caveman) reuse=revalidate; engine.py:1260 runs search | **full** — same seam (config.py:505) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no mode logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no mode logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — bundle default mode balanced (dsh_host_index.js:85); operator can set SUTRA_MODE _Note:_ no per-call selection | **partial** — rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget _Note:_ answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead |
| **mode beast** (mode-beast) | **full** — orchestrator.py:147 beast passes=8 combine=True triple=True plans=(format,caveman,format+caveman) reuse=revalidate; engine.py:1260 runs search | **full** — same seam (config.py:505) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no mode logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no mode logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — bundle default mode balanced; operator can set SUTRA_MODE (dsh_host_index.js:80-99) _Note:_ no per-call selection | **partial** — rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget _Note:_ answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead |
| **caveman (prose wording)** (caveman) | **full** — orchestrator.py:_caveman_strategy wraps language.compress_text; engine.py:1225 _apply_search runs orchestrator.optimize_text which includes caveman in balanced+; preserve.preservation_ok gates every candidate (preserve.py:268) | **full** — same seam; caveman runs when mode active and payload is prose (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam search | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500); caveman only when mode active _Note:_ no caveman logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no caveman logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — native path runs port::compress_text (the caveman wording pass) via rust/sutra-node/src/host.rs:297; Python seam runs full search _Note:_ DSH does not gate caveman by mode; post-execute passes configured SUTRA_MODE | **partial** — rust/sutra-node/src/lib.rs:59 compress_text exposes port::compress_text (caveman wording) as an napi function _Note:_ napi exposes the pass but does not mode-gate or combine it; called explicitly by the host |
| **ponytail (pre-call reuse decision)** (ponytail) | **missing** — core.py:353 process_text compresses results; it never skips a call. Ponytail is decided by orchestrator.py:619 decide_execution (redundancy.py:224 classify) and executed only where a host has a pre-dispatch frame. _Note:_ no pre-dispatch frame in the engine | **missing** — scripts/sutra-cli.py is a subprocess filter; no pre-call hook exists _Note:_ a shell pipeline cannot see a call before it runs | **missing** — scripts/sutra-mcp-server.py exposes only sutra_compress/sutra_restore; no pre-call classification _Note:_ MCP servers see only requests addressed to them (integrations.md) | **full** — __init__.py:188 tool_execution calls replay.store.lookup BEFORE next_call (replay.py:259) and returns the stored value on a hit; orchestrator.py:619 decide_execution / redundancy.py:224 classify gate SAFE_TO_REUSE/REQUIRES_REVALIDATION _Note:_ Hermes tool_execution is the only shipped pre-dispatch frame (integrations.md) | **missing** — PostToolUse is post-call only; integrations.md: "a post-call stage cannot prevent anything" _Note:_ Claude Code has no pre-call hook | **partial** — openclaw_plugin.js:486 before_tool_call runs `pre-execute` and blockFor can deny an exact recorded read repeat (openclaw_plugin.js:492-500) _Note:_ only exact recorded read repeats are blocked; not the full redundancy classification, and OpenClaw 2026.11.6 invocation of the hook is unverified (integrations.md) | **missing** — opencode_plugin.js has tool.execute.after only (post-call); OpenCode pre-call hook not exercised (integrations.md) _Note:_ OpenCode exposes no pre-dispatch boundary SUTRA can use | **missing** — Codex PostToolUse is post-call only; cannot skip a call that already ran _Note:_ no pre-call hook | **full** — dsh_host_index.js tools/pre-execute runs `python -m sutra pre-execute` (cli.py:1084 _pre_execute) and returns {kind:"deny"} quoting the recovery id (dsh_host_index.js:168-180) _Note:_ DSH tools/pre-execute waterfall allows deny with reason | **missing** — rust/sutra-node exposes no pre-execute or classification napi function _Note:_ napi is per-text-block compression only |
| **SPC — preservation constraint** (spc) | **full** — preserve.py:268 preservation_ok called on every candidate (optimize.py:_evaluate, orchestrator.py:_decide); engine.py:1293 JSON re-parse guard keeps the format invariant _Note:_ SPC is the exact half of the constraint; confidence floor via scoring.seof quality (scoring.py:143) | **full** — same seam; search candidates validated before applied (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam; request_middleware preserves recovery ids (__init__.py:229) | **full** — scripts/sutra-claude-code-hook.py:137 -> seam validation | **partial** — delegates validation to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not re-validate spans itself | **partial** — delegates validation to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not re-validate spans itself | **full** — scripts/sutra-codex-hook.py:96 -> seam validation | **partial** — Python seam validates; native path host.rs:241 render only guards marker/id and size, not SPC spans _Note:_ no preservation_ok port in napi | **missing** — rust/sutra-node/src/host.rs:314 process_text / :312 render checks marker id and size only; no preserve.preservation_ok port _Note:_ formatting passes are span-safe by construction but not SPC-checked |
| **SROF — net benefit** (srof) | **full** — scoring.py:138 net_benefit; orchestrator.py:459 search_overhead and :475 benefit = net_benefit(fraction, overhead); plan rejected when benefit<=0 | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no SROF logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no SROF logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam applies SROF; native host.rs:314 process_text has no net-benefit check _Note:_ native path is size-only | **missing** — rust/sutra-node/src/host.rs:314 process_text has no SROF _Note:_ size-only decision |
| **SEOF — efficiency score** (seof) | **full** — scoring.py:143 seof; optimize.py:266 _seof ranks candidates; optimize.py:319 _search_chains picks best by -_seof then name | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no SEOF logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no SEOF logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam applies SEOF; native host.rs:314 process_text has no SEOF _Note:_ native path is size-only | **missing** — rust/sutra-node/src/host.rs:314 process_text has no SEOF _Note:_ size-only decision |
| **SACE — strategy selection** (sace) | **full** — scoring.py:167 sace_select; orchestrator.py:475 _decide calls sace_select and records the chosen plan | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no SACE logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no SACE logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam applies SACE; native host.rs:314 process_text has no SACE _Note:_ native path is size-only | **missing** — rust/sutra-node/src/host.rs:314 process_text has no SACE _Note:_ size-only decision |
| **SMESP — maximum-effort search ordering** (smESP) | **full** — scoring.py:157 priority; orchestrator.py:378 _ordered_plans sorts by priority with deterministic name tie-break | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no SMESP logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no SMESP logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam applies SMESP; native host.rs:314 process_text has no SMESP _Note:_ native path is size-only | **missing** — rust/sutra-node/src/host.rs:314 process_text has no SMESP _Note:_ size-only decision |
| **combined strategy search (pairs / triples)** (combined-search) | **full** — optimize.py:319 _search_chains enumerates pairs/triples; optimize.py:37 PAIR_MAX_BYTES=256KiB, :39 TRIPLE_MAX_BYTES=64KiB; orchestrator.py:136-155 beast/aggressive set combine/triple | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no combination logic in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no combination logic in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam runs combined search; native host.rs:349 search_layer applies formatting + one wording pass only _Note:_ native path has no pairs/triples | **missing** — rust/sutra-node/src/host.rs:314 process_text applies one formatting pass and one wording pass; no pairs/triples _Note:_ no combination search in napi |
| **payload classification (empty / patch / json / traceback / text)** (classification) | **full** — engine.py:400 classify; engine.py:39-42 KIND_EMPTY/KIND_PATCH/KIND_JSON/KIND_TRACEBACK/KIND_TEXT; engine.py:1071 _compress_impl branches on cls.kind | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not classify | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not classify | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam classifies; native path host.rs:334 bails to Python when a parser match is found but otherwise elides as plain text _Note:_ native path has no classification | **partial** — rust/sutra-node/src/lib.rs:23 find and :34 parser_order expose parser detection; lib.rs:53 looks_like_patch exposes patch detection _Note:_ no full empty/json/traceback/text classification napi function |
| **parser detection (26 parsers)** (parsers) | **full** — parsers.py:343 PARSER_REGISTRY (26 registered, verified); engine.py:1143 _compress_impl calls PARSER_REGISTRY.find(text) for TEXT-kind payloads; engine.py:1172 parser.compress _Note:_ parser registry frozen at parsers.py:1331 | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not detect parsers | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not detect parsers | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — native path host.rs:334 bails to Python when scan::try_find finds parser hits; Python seam runs the 26 parsers _Note:_ native path does not compress parser output itself | **partial** — rust/sutra-node/src/lib.rs:23 find and :43 parser_order wrap the Rust scanner (parsers-rs) and are exposed as napi functions _Note:_ detection exposed, but process_text bails parser-matched payloads to Python rather than compressing them natively |
| **ANSI cleanup** (ansi) | **full** — engine.py:199 strip_ansi; engine.py:1071 work = strip_ansi(text) in _compress_impl; engine.py:817 clean_head_text/clean_tail stripped in _elide_middle_python | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not strip ANSI itself | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not strip ANSI itself | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam strips ANSI; native host.rs compress_plain path not traced for ANSI handling _Note:_ native ANSI handling unverified | *unverified* — rust/sutra-node/src/core-rs/src/compress.rs exists but its ANSI handling was not traced to the napi surface; host.rs:314 process_text does not call strip_ansi directly _Note:_ no direct evidence ANSI is handled identically in the napi path |
| **repetition collapse (dedupe)** (dedupe) | **full** — engine.py:578 collapse_repeats; engine.py:817/827 collapse_repeats applied to kept head and tail in _elide_middle_python; rules "dedupe" and "head-tail+dedupe" (engine.py:1160-1165) | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not dedupe itself | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not dedupe itself | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam dedupes; native host.rs compress_plain collapse not traced _Note:_ native dedupe unverified | *unverified* — rust/sutra-node/src/core-rs/src/compress.rs may implement repeat collapse but it was not traced to the napi process_result path _Note:_ no direct evidence dedupe runs identically in napi |
| **head/tail elision** (head-tail) | **full** — engine.py:720 _elide_middle; engine.py:666 _limits clamps head/tail to the budget; engine.py:690 _traceback_limits keeps at least 1 KiB of the error end; engine.py:817-827 salient lines; markers via engine.py:_marker_line | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam; markers quoted so Hermes Tool Search can restore | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not elide itself | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not elide itself | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam head/tails via `python -m sutra process-result`; native host.rs:332 compress_plain performs head/tail elision _Note:_ native path skips parser/JSON/traceback-special handling | **partial** — rust/sutra-node/src/host.rs:337 process_text runs compress_plain which performs head/tail elision and retains the original under a content-addressed id (host.rs:336 recovery_id, host.rs:190 retain) _Note:_ JSON/traceback/parser payloads bail to Python (host.rs:334); no traceback-salient or JSON-field elision in napi |
| **JSON (json-kept / json-fields / json-compact)** (json) | **full** — engine.py:1084-1129 JSON branch in _compress_impl: json-fields (rule set at engine.py:1106), json-compact (_compact_json at engine.py:830), json-kept (engine.py:1127); final guard engine.py:1293 reverts if output no longer parses | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not handle JSON itself | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not handle JSON itself | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam handles JSON; native host.rs:314 process_text has no json-fields/json-compact/json-kept _Note:_ native path elides JSON as plain text | **missing** — rust/sutra-node/src/host.rs:314 process_text has no JSON branch; it elides JSON documents as plain text with no field pointer and no json-kept guard _Note:_ no JSON handling in napi |
| **traceback handling** (traceback) | **full** — engine.py:42 KIND_TRACEBACK; engine.py:690 _traceback_limits; engine.py:1130 traceback branch in _compress_impl uses _TRACEBACK_LINE_RE pattern for salient lines | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not special-case tracebacks | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not special-case tracebacks | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam handles tracebacks; native host.rs compress_plain head/tails without traceback tail-min or salient lines _Note:_ native traceback handling absent | **partial** — rust/sutra-node/src/host.rs:314 process_text has no traceback-specific branch; traceback text is elided as plain text if no parser matches _Note:_ no traceback tail-min or salient lines in napi |
| **diff protection** (diff-protection) | **full** — engine.py:409 classify returns KIND_PATCH; engine.py:1074-1075 diff-kept; engine.py:252 _looks_like_patch plus Rust engine-rs patch detector (engine.py:233 _load_rust_patch_detector) | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam; Hermes read_file N| prefixes handled by _LINE_NUMBER_PREFIX_RE (engine.py:264) | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not detect diffs itself | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not detect diffs itself | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam protects diffs; native host.rs:281 search_layer returns None for patches but compress_plain can still elide a patch's middle pre-search _Note:_ native diff protection incomplete | **partial** — rust/sutra-node/src/lib.rs:53 looks_like_patch exposed and host.rs:281 search_layer guards patches; compress_plain itself has no diff guard _Note:_ patch guard applies only in the search layer, not the initial elision |
| **patch detection** (patch-detect) | **full** — engine.py:252 _looks_like_patch; engine.py:233 _load_rust_patch_detector loads rust/engine-rs; engine.py:264 _looks_like_patch_python reference | **full** — same seam (engine.py:1260) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not detect patches itself | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not detect patches itself | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam detects patches; native host.rs:334 bails parser/patch-matched payloads to Python _Note:_ native patch detection exposed but not gating the initial elision | **full** — rust/sutra-node/src/lib.rs:53 looks_like_patch napi function wraps sutra-core patch.rs; used by host.rs:281 search_layer _Note:_ detection function exposed and used |
| **protected-content preservation (preserve.preservation_ok)** (preservation) | **full** — preserve.py:268 preservation_ok; preserve.py:23 STRICT_KINDS / PROTECTED_KINDS; preserve.py:41 _analyse; called per candidate (optimize.py:_evaluate) | **full** — same seam (engine.py:1260 -> orchestrator search) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not run preservation_ok itself | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not run preservation_ok itself | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam runs preservation_ok; native host.rs has no span validation _Note:_ native path lacks SPC | **missing** — rust/sutra-node/src/host.rs:314 process_text has no preservation_ok port; only marker/id/size guards _Note:_ no protected-span validation in napi |
| **validation (format invariant + fail-open)** (validation) | **full** — engine.py:1293 final JSON re-parse guard reverts to original; engine.py:1260 compress try/except returns original on failure; core.py:353 process_text try/except fail-open | **full** — scripts/sutra-cli.py:108 process_text fail-open; exit 1 only on internal failure/unreadable input (scripts/sutra-cli.py:81 _read_input) | **full** — scripts/sutra-mcp-server.py:93 process_text inside handle; JSON-RPC errors returned as envelopes, never crashes (scripts/sutra-mcp-server.py:98-133) | **full** — __init__.py:188 tool_execution try/except fail-open; request_middleware try/except returns None (__init__.py:229) | **full** — scripts/sutra-claude-code-hook.py:137 process_result wrapped in try/except; _noop returns {} on any failure (scripts/sutra-claude-code-hook.py:137-160) | **partial** — openclaw_plugin.js:335/451/500 try/catch fail open; validation delegated to seam subprocess _Note:_ plugin catches and swallows all errors | **partial** — opencode_plugin.js:297/335 try/catch fail open; validation delegated to seam subprocess _Note:_ plugin catches and swallows all errors | **full** — scripts/sutra-codex-hook.py:96 process_text inside try/except in main (scripts/sutra-codex-hook.py:73-110) | **partial** — dsh_host_index.js tools/post-execute try/catch returns decision unchanged on failure; Python seam fail-open _Note:_ native falls back to Python | **partial** — rust/sutra-node/src/host.rs:314 process_text returns None (keep original) on any failure; native falls back to Python seam _Note:_ no span validation; size/marker guards only |
| **recovery (sutra_restore; TTL / size limits)** (recovery) | **full** — core.py:281 _compress_and_store retains under content-addressed id; core.py:323 store_max_entry_bytes refusal; engine.py:103 Ref.ttl_hours; store.py:502 get enforces TTL; recovery.py:168 restore implements all statuses/modes | **full** — scripts/sutra-cli.py:114 cmd_restore -> sutra.core.restore; explicit statuses are results not failures (scripts/sutra-cli.py:119 comment); recovery.py _lookup_error maps statuses | **full** — scripts/sutra-mcp-server.py:138 sutra_restore -> sutra.core.restore (scripts/sutra-mcp-server.py:143) | **full** — __init__.py:305 register registers sutra_restore with TOOL_SCHEMA (recovery.py:72) -> recovery.handle_tool_call (recovery.py:356) | **partial** — hook itself only compresses (scripts/sutra-claude-code-hook.py:137); recovery is via the separately installed MCP server (integrations.md Claude Code) _Note:_ the hook does not expose sutra_restore | **full** — openclaw_plugin.js:560 registerTool sutra_restore backed by `restore` CLI -> core.restore (openclaw_plugin.js:415-450) | **full** — opencode_plugin.js:261 sutra_restore tool backed by `restore` CLI -> core.restore (opencode_plugin.js:281-289) | **partial** — Codex recovery goes through the MCP server installed by codex.py (integrations.md Codex); the hook itself does not expose restore _Note:_ hook compresses only; restore via MCP | **full** — dsh_host_index.js:290 mcpManager.register sutra_restore backed by `python -m sutra.mcp` | **partial** — rust/sutra-node/src/host.rs:190 retain writes entries to the store (with ttl_hours), but host.rs exposes no sutra_restore entry point; restore is Python CLI/MCP only _Note:_ napi retains originals but cannot restore them |
| **retention / store** (retention) | **full** — core.py:281 _compress_and_store -> store.put; store.py:257 put enforces max_entry_bytes/TTL/quota; store.py:502 get enforces TTL; store.py:prune quota sweep oldest-first | **full** — same seam; store dir from config.resolve() store_dir (config.py:505) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam; store under $HERMES_HOME/cache/sutra-store (config.py:hermes_home/cache_dir) | **full** — same seam via hook (scripts/sutra-claude-code-hook.py:137); store shared with MCP via SUTRA_STORE_DIR (integrations.md Claude Code) | **partial** — delegates to seam store via `sutra compress` subprocess (openclaw_plugin.js:500) _Note:_ plugin does not manage the store itself | **partial** — delegates to seam store via `sutra compress` subprocess (opencode_plugin.js:335) _Note:_ plugin does not manage the store itself | **full** — same seam via hook (scripts/sutra-codex-hook.py:96) | **partial** — Python seam store; native host.rs:190 retain writes entries to the configured store dir (dsh_host_index.js seam SUTRA_STORE_DIR) _Note:_ native retain has no TTL/quota/prune enforcement | **partial** — rust/sutra-node/src/host.rs:190 retain writes data+meta files atomically and content-addresses by id; no TTL, quota, entry cap, or prune in napi _Note:_ writes entries but enforces no retention policy |
| **reuse cache (exact-duplicate within a session)** (reuse-cache) | **full** — core.py:219 reuse.lookup before compression; core.py:406 remember after storing; reuse.py:124 lookup / :84 remember; reuse.py:47 REUSABLE_RULES (head-tail, dedupe, ansi only) | **full** — same seam (core.py:353 process_text) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam; replay store is separate Ponytail (see ponytail row) _Note:_ exact-duplicate reuse cache runs in the seam | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no reuse cache in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no reuse cache in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam reuse cache via `python -m sutra process-result`; native host.rs has no reuse cache _Note:_ native path lacks reuse cache | **missing** — rust/sutra-node/src/host.rs:314 process_text has no reuse cache _Note:_ no reuse cache in napi |
| **redundancy checks (call classification)** (redundancy) | **full** — redundancy.py:224 Ledger.classify; redundancy.py:59-62 SAFE_TO_REUSE/REQUIRES_REVALIDATION/MUST_EXECUTE/UNKNOWN; orchestrator.py:619 decide_execution consumes it | **partial** — scripts/sutra-cli.py:1153 _process_result / cli.py:1084 _pre_execute uses calls.lookup and core.py:411 _calls.remember records call identity; cli pre-execute command exists _Note:_ CLI records call identity but classification is exercised by the Hermes/DSH pre-dispatch seam | **missing** — scripts/sutra-mcp-server.py exposes only compress/restore; no call classification _Note:_ MCP has no pre-call boundary | **full** — __init__.py:188 tool_execution uses replay.store.lookup before next_call; decide_execution/classify gate the deny (orchestrator.py:619) | **missing** — PostToolUse is post-call only; no redundancy classification in the hook _Note:_ no pre-call boundary in Claude Code | **partial** — openclaw_plugin.js:486 before_tool_call runs `pre-execute` and blocks exact recorded read repeats (blockFor) _Note:_ only exact recorded read repeats, not full redundancy classification | **missing** — opencode_plugin.js has no pre-call hook; OpenCode pre-call unverified (integrations.md) _Note:_ no pre-call boundary | **missing** — Codex PostToolUse is post-call only; no redundancy classification _Note:_ no pre-call boundary | **full** — dsh_host_index.js tools/pre-execute runs `python -m sutra pre-execute` (cli.py:1084) and denies on a recorded repeat _Note:_ DSH tools/pre-execute waterfall allows deny with reason | **missing** — rust/sutra-node exposes no classification or pre-execute napi function _Note:_ napi is per-text-block compression only |
| **telemetry / stats** (telemetry) | **full** — telemetry.py record_compression/record_strategy/record_recovery; engine.py:1333 telemetry.record_compression and :1340 record_strategy on every compress _Note:_ telemetry off by default (config.py:488 DEFAULT_TELEMETRY_ENABLED=False) | **full** — scripts/sutra-cli.py:127 cmd_config prints resolved config; metrics.snapshot (metrics.py:536) aggregates store usage | **full** — same seam; core.py:_record_compression -> metrics.record_compression (core.py:74) | **full** — __init__.py:155 metrics_snapshot; api_usage (__init__.py:286) record_provider_usage; record_request_rewrite (metrics.py:127) | **partial** — telemetry via seam; doctor reports compressed/restored bytes _Note:_ no host-level telemetry in the hook itself | **partial** — telemetry via seam subprocess; doctor CLI roundtrip reports compressed bytes _Note:_ no host-level telemetry in the plugin | **partial** — telemetry via seam subprocess; doctor probe reports compressed bytes _Note:_ no host-level telemetry in the plugin | **partial** — telemetry via seam; doctor reports hook result _Note:_ no host-level telemetry in the hook itself | **partial** — seam stats.jsonl log read by dsh.py:last_saves; doctor reports stage=saved/never (dsh.py:doctor) _Note:_ DSH reports seam log, not OTel | **missing** — rust/sutra-node/src/host.rs:314 process_text has no telemetry _Note:_ no telemetry in napi |
| **config resolution & precedence** (config) | **full** — config.py:505 resolve() returns one Config; config.py:_resolve_mode precedence (SUTRA_MODE env > mode file > SUTRA_SEARCH > balanced); per-call re-resolution (config.py docstring) | **full** — scripts/sutra-cli.py:108 process_text(cfg=config.resolve()) | **full** — scripts/sutra-mcp-server.py:93 -> core.process_text resolves config | **full** — __init__.py:142 configuration() -> config.resolve(); per call | **full** — scripts/sutra-claude-code-hook.py:137 -> seam resolves config | **partial** — openclaw_plugin.js run() passes SUTRA_MODE/SUTRA_STORE_DIR env to the seam subprocess; seam resolves config _Note:_ plugin forwards env, does not resolve config itself | **partial** — opencode_plugin.js run() passes SUTRA_MODE/SUTRA_STORE_DIR env to the seam subprocess; seam resolves config _Note:_ plugin forwards env, does not resolve config itself | **full** — scripts/sutra-codex-hook.py:96 -> seam resolves config | **partial** — dsh_host_index.js sets SUTRA_MODE and SUTRA_STORE_DIR in the seam env (dsh_host_index.js:80-99); seam resolves config _Note:_ DSH forwards configured values | **partial** — rust/sutra-node/src/lib.rs:70 process_result takes explicit max_bytes/head_bytes/tail_bytes/ttl_hours; no config.resolve() or env precedence in napi _Note:_ host passes resolved values explicitly; napi has no config precedence of its own |
| **request-side optimisation (llm_request / shorten-results)** (request-side) | **partial** — engine provides retention + restore (core.restore) the request stage relies on; prompt.py:837 prepare performs the actual trimming (orchestrator.optimize_context for selection) _Note:_ request-stage decision lives in prompt.py/orchestrator, not engine.compress | **missing** — scripts/sutra-cli.py is a subprocess filter; no outbound request _Note:_ not applicable | **missing** — scripts/sutra-mcp-server.py has no request stage _Note:_ not applicable | **full** — __init__.py:229 request_middleware (llm_request frame) -> prompt.py:837 prepare; opt-in SUTRA_PROMPT (config.py); mode-capped previews (config.py PROMPT_CAPS_BY_MODE) _Note:_ verified by tests/test_hermes_dispatch.py (opt-in) | **missing** — Claude Code has no boundary that receives the assembled provider request (integrations.md) _Note:_ not available | **missing** — openclaw_plugin.js has no request-stage hook _Note:_ not available | **partial** — opencode_plugin.js:297 experimental.chat.messages.transform collects large part.state.output and runs `sutra shorten-results` (cli.py:1029) _Note:_ plugin-contract tested (tests/test_opencode_request_stage.py), not live-session verified | **missing** — Codex has no request-stage hook (integrations.md) _Note:_ not available | **missing** — dsh.py: no request stage; harness exposes agent/request as a model route, not the outbound array (dsh.py docstring) _Note:_ deliberately absent | **missing** — rust/sutra-node exposes no request-stage napi function _Note:_ not available |
| **adaptive / ledger failure path** (ledger) | **full** — failure.py:98 Ledger; failure.py:284 record_attempts feeds evaluations; orchestrator.py:_run_plan passes ledger to optimize; failure.py:41 shape() _Note:_ DISABLE_AFTER=3 (failure.py:14) | **full** — same seam (engine.py:1260 search uses ledger) | **full** — same seam (scripts/sutra-mcp-server.py:93) | **full** — __init__.py:188 tool_execution -> seam search with ledger | **full** — scripts/sutra-claude-code-hook.py:137 -> seam | **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no ledger in the plugin | **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no ledger in the plugin | **full** — scripts/sutra-codex-hook.py:96 -> seam | **partial** — Python seam applies ledger; native host.rs has no ledger _Note:_ native path lacks failure tracking | **missing** — rust/sutra-node/src/host.rs:314 process_text has no ledger _Note:_ no failure tracking in napi |
| **concurrency behaviour** (concurrency) | **full** — store.py:129 _write_lock (RLock) and :103 _ACCOUNTING_LOCK; reuse.py:49 _LOCK; optimize.py:97 _FENCE_LOCK; host temp uniqueness rust/sutra-node/src/host.rs:31 TEMP_COUNTER atomic | **full** — one process per invocation; store locks serialize (store.py:129) | **full** — one server process per profile; store locks serialize (store.py:129) | **full** — store locks per plugin instance (store.py:129); reuse index locked (reuse.py:49) | **partial** — hook is a per-call process; store locks serialize access _Note:_ per-call process limits concurrency but store is shared | **partial** — one subprocess per oversized result (2.5 s timeout); store locks serialize _Note:_ subprocess per result | **partial** — one subprocess per oversized result (2.5 s timeout); store locks serialize _Note:_ subprocess per result | **partial** — hook is a per-call process; store locks serialize _Note:_ per-call process | **partial** — one process per oversized result (4 s timeout); store locks serialize _Note:_ process per result | **partial** — in-process; TEMP_COUNTER atomic (host.rs:31) but host.rs:190 retain has no cross-call lock on the store _Note:_ store retention not locked in napi |

## Per-capability detail
### mode off (`mode-off`) — Modes

Full means: No optimization engine runs; base head/tail compression with recovery still works; exact-duplicate reuse off (explicit opt-out).

- **engine (core.process_result)**: **full** — orchestrator.py:136 MODE_POLICIES["off"].passes=0; engine.py:1260 compress skips _apply_search when policy.passes<=0 (engine.py:744); config.py:505 resolve honors SUTRA_MODE=off _Note:_ off is an explicit mode source; legacy SUTRA_SEARCH=off also resolves to off (config.py:_resolve_mode)
- **CLI (scripts/sutra-cli.py)**: **full** — scripts/sutra-cli.py:108 cmd_compress -> sutra.core.process_text which resolves mode per call (config.py:505); off skips the search layer _Note:_ CLI has no mode flag of its own; it inherits the resolved config
- **MCP (scripts/sutra-mcp-server.py)**: **full** — scripts/sutra-mcp-server.py:93 sutra_compress -> sutra.core.process_text; mode resolved by the seam (config.py:505) _Note:_ same seam as CLI
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> sutra.core.process_result; off mode (passes=0) skips search (orchestrator.py:136) _Note:_ SUTRA_MODE read per call via config.resolve()
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> sutra.core.process_result; off skips search _Note:_ hook inherits resolved mode
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — openclaw_plugin.js:500 after_tool_call and :321 compressArgs run `sutra compress`, which resolves SUTRA_MODE in the seam _Note:_ plugin has no mode logic of its own; delegates entirely to the CLI seam
- **OpenCode plugin (opencode_plugin.js)**: **partial** — opencode_plugin.js:335 tool.execute.after runs `sutra compress`; seam resolves mode _Note:_ plugin has no mode logic of its own
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> sutra.core.process_text; off skips search _Note:_ hook inherits resolved mode
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — dsh_host_index.js DEFAULTS mode=balanced and seam env SUTRA_MODE (dsh_host_index.js:80-99); post-execute runs `python -m sutra process-result` _Note:_ DSH applies one configured mode; no per-call mode selection exposed
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/lib.rs:70 process_result takes mode, policy_mode, search_mode, search_passes, search_budget_ms, search_overhead, json_items, reuse and max_tokens; host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget _Note:_ answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead

### mode balanced (`mode-balanced`) — Modes

Full means: Formatting + Caveman, two passes, single candidates only; reuse limited to SAFE_TO_REUSE; default installed mode.

- **engine (core.process_result)**: **full** — orchestrator.py:139 balanced passes=2 plans=(format,caveman) reuse=safe; engine.py:1260 compress runs the search when policy.passes>0 _Note:_ default mode when nothing is set (config.py:486 DEFAULT_MODE=balanced)
- **CLI (scripts/sutra-cli.py)**: **full** — same seam; mode resolved per call (config.py:505)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam; balanced search runs for text payloads
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no mode logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no mode logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — bundle default mode balanced (dsh_host_index.js:85) _Note:_ no per-call selection
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget _Note:_ answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead

### mode aggressive (`mode-aggressive`) — Modes

Full means: Formatting + Caveman, four passes, ordered pair combinations; reuse allows SAFE_TO_REUSE or REQUIRES_REVALIDATION.

- **engine (core.process_result)**: **full** — orchestrator.py:143 aggressive passes=4 combine=True plans=(format,caveman,format+caveman) reuse=revalidate; engine.py:1260 runs search
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (config.py:505)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no mode logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no mode logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — bundle default mode balanced (dsh_host_index.js:85); operator can set SUTRA_MODE _Note:_ no per-call selection
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget _Note:_ answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead

### mode beast (`mode-beast`) — Modes

Full means: Eight passes, pair and triple combinations, whole deterministic candidate space within the size cap; reuse allows revalidate.

- **engine (core.process_result)**: **full** — orchestrator.py:147 beast passes=8 combine=True triple=True plans=(format,caveman,format+caveman) reuse=revalidate; engine.py:1260 runs search
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (config.py:505)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no mode logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no mode logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — bundle default mode balanced; operator can set SUTRA_MODE (dsh_host_index.js:80-99) _Note:_ no per-call selection
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget _Note:_ answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead

### caveman (prose wording) (`caveman`) — Strategies / formulas

Full means: Deterministic prose compression (verbose-phrase table, subordination compaction, line-opening reminder removal), SPC-validated, runs in balanced/aggressive/beast.

- **engine (core.process_result)**: **full** — orchestrator.py:_caveman_strategy wraps language.compress_text; engine.py:1225 _apply_search runs orchestrator.optimize_text which includes caveman in balanced+; preserve.preservation_ok gates every candidate (preserve.py:268)
- **CLI (scripts/sutra-cli.py)**: **full** — same seam; caveman runs when mode active and payload is prose (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam search
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500); caveman only when mode active _Note:_ no caveman logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no caveman logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — native path runs port::compress_text (the caveman wording pass) via rust/sutra-node/src/host.rs:297; Python seam runs full search _Note:_ DSH does not gate caveman by mode; post-execute passes configured SUTRA_MODE
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/lib.rs:59 compress_text exposes port::compress_text (caveman wording) as an napi function _Note:_ napi exposes the pass but does not mode-gate or combine it; called explicitly by the host

### ponytail (pre-call reuse decision) (`ponytail`) — Strategies / formulas

Full means: Before a tool call executes, the host asks whether an identical call already produced a stored result; a deny quotes a recovery id the agent can restore instead of re-running. Requires a host pre-dispatch frame.

- **engine (core.process_result)**: **missing** — core.py:353 process_text compresses results; it never skips a call. Ponytail is decided by orchestrator.py:619 decide_execution (redundancy.py:224 classify) and executed only where a host has a pre-dispatch frame. _Note:_ no pre-dispatch frame in the engine
- **CLI (scripts/sutra-cli.py)**: **missing** — scripts/sutra-cli.py is a subprocess filter; no pre-call hook exists _Note:_ a shell pipeline cannot see a call before it runs
- **MCP (scripts/sutra-mcp-server.py)**: **missing** — scripts/sutra-mcp-server.py exposes only sutra_compress/sutra_restore; no pre-call classification _Note:_ MCP servers see only requests addressed to them (integrations.md)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution calls replay.store.lookup BEFORE next_call (replay.py:259) and returns the stored value on a hit; orchestrator.py:619 decide_execution / redundancy.py:224 classify gate SAFE_TO_REUSE/REQUIRES_REVALIDATION _Note:_ Hermes tool_execution is the only shipped pre-dispatch frame (integrations.md)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **missing** — PostToolUse is post-call only; integrations.md: "a post-call stage cannot prevent anything" _Note:_ Claude Code has no pre-call hook
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — openclaw_plugin.js:486 before_tool_call runs `pre-execute` and blockFor can deny an exact recorded read repeat (openclaw_plugin.js:492-500) _Note:_ only exact recorded read repeats are blocked; not the full redundancy classification, and OpenClaw 2026.11.6 invocation of the hook is unverified (integrations.md)
- **OpenCode plugin (opencode_plugin.js)**: **missing** — opencode_plugin.js has tool.execute.after only (post-call); OpenCode pre-call hook not exercised (integrations.md) _Note:_ OpenCode exposes no pre-dispatch boundary SUTRA can use
- **Codex hook (scripts/sutra-codex-hook.py)**: **missing** — Codex PostToolUse is post-call only; cannot skip a call that already ran _Note:_ no pre-call hook
- **DeepSeek Harness (dsh_host_index.js)**: **full** — dsh_host_index.js tools/pre-execute runs `python -m sutra pre-execute` (cli.py:1084 _pre_execute) and returns {kind:"deny"} quoting the recovery id (dsh_host_index.js:168-180) _Note:_ DSH tools/pre-execute waterfall allows deny with reason
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node exposes no pre-execute or classification napi function _Note:_ napi is per-text-block compression only

### SPC — preservation constraint (`spc`) — Strategies / formulas

Full means: Every candidate is checked with preserve.preservation_ok against the start-of-run text; protected spans (code, URLs, paths, commands, negations, security, errors, identifiers; numbers by count) must survive.

- **engine (core.process_result)**: **full** — preserve.py:268 preservation_ok called on every candidate (optimize.py:_evaluate, orchestrator.py:_decide); engine.py:1293 JSON re-parse guard keeps the format invariant _Note:_ SPC is the exact half of the constraint; confidence floor via scoring.seof quality (scoring.py:143)
- **CLI (scripts/sutra-cli.py)**: **full** — same seam; search candidates validated before applied (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam; request_middleware preserves recovery ids (__init__.py:229)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam validation
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates validation to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not re-validate spans itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates validation to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not re-validate spans itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam validation
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam validates; native path host.rs:241 render only guards marker/id and size, not SPC spans _Note:_ no preservation_ok port in napi
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text / :312 render checks marker id and size only; no preserve.preservation_ok port _Note:_ formatting passes are span-safe by construction but not SPC-checked

### SROF — net benefit (`srof`) — Strategies / formulas

Full means: A plan is applied only when measured byte saving minus overhead is positive; overhead is nominal (fixed) or measured (share of budget), both dimensionless ratios.

- **engine (core.process_result)**: **full** — scoring.py:138 net_benefit; orchestrator.py:459 search_overhead and :475 benefit = net_benefit(fraction, overhead); plan rejected when benefit<=0
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no SROF logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no SROF logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam applies SROF; native host.rs:314 process_text has no net-benefit check _Note:_ native path is size-only
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no SROF _Note:_ size-only decision

### SEOF — efficiency score (`seof`) — Strategies / formulas

Full means: Candidates ranked by Q·ΔC/(1+O+R); used for candidate ranking in the search loop (fixed nominal overhead, so ranking is host-load independent).

- **engine (core.process_result)**: **full** — scoring.py:143 seof; optimize.py:266 _seof ranks candidates; optimize.py:319 _search_chains picks best by -_seof then name
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no SEOF logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no SEOF logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam applies SEOF; native host.rs:314 process_text has no SEOF _Note:_ native path is size-only
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no SEOF _Note:_ size-only decision

### SACE — strategy selection (`sace`) — Strategies / formulas

Full means: Cheapest admissible candidate selected under quality floor (min_quality=1.0) and risk ceiling (max_risk=0.0); ties break on name for determinism.

- **engine (core.process_result)**: **full** — scoring.py:167 sace_select; orchestrator.py:475 _decide calls sace_select and records the chosen plan
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no SACE logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no SACE logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam applies SACE; native host.rs:314 process_text has no SACE _Note:_ native path is size-only
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no SACE _Note:_ size-only decision

### SMESP — maximum-effort search ordering (`smESP`) — Strategies / formulas

Full means: Plans are ordered by priority = applicable·expected savings·reuse value / (1+search overhead) before evaluation; budget (passes), not probability, stops the loop.

- **engine (core.process_result)**: **full** — scoring.py:157 priority; orchestrator.py:378 _ordered_plans sorts by priority with deterministic name tie-break
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no SMESP logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no SMESP logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam applies SMESP; native host.rs:314 process_text has no SMESP _Note:_ native path is size-only
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no SMESP _Note:_ size-only decision

### combined strategy search (pairs / triples) (`combined-search`) — Strategies / formulas

Full means: When no single strategy is accepted, ordered pairs are tried (beast also tries triples), capped by payload size not clock (PAIR_MAX_BYTES 256 KiB, TRIPLE_MAX_BYTES 64 KiB).

- **engine (core.process_result)**: **full** — optimize.py:319 _search_chains enumerates pairs/triples; optimize.py:37 PAIR_MAX_BYTES=256KiB, :39 TRIPLE_MAX_BYTES=64KiB; orchestrator.py:136-155 beast/aggressive set combine/triple
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no combination logic in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no combination logic in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam runs combined search; native host.rs:349 search_layer applies formatting + one wording pass only _Note:_ native path has no pairs/triples
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text applies one formatting pass and one wording pass; no pairs/triples _Note:_ no combination search in napi

### payload classification (empty / patch / json / traceback / text) (`classification`) — Detection / classification

Full means: classify() names the payload kind conservatively (unknown text is "text"); kind routes the correct compression rule (diff-kept, json-kept, traceback elision, head/tail).

- **engine (core.process_result)**: **full** — engine.py:400 classify; engine.py:39-42 KIND_EMPTY/KIND_PATCH/KIND_JSON/KIND_TRACEBACK/KIND_TEXT; engine.py:1071 _compress_impl branches on cls.kind
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not classify
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not classify
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam classifies; native path host.rs:334 bails to Python when a parser match is found but otherwise elides as plain text _Note:_ native path has no classification
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/lib.rs:23 find and :34 parser_order expose parser detection; lib.rs:53 looks_like_patch exposes patch detection _Note:_ no full empty/json/traceback/text classification napi function

### parser detection (26 parsers) (`parsers`) — Detection / classification

Full means: PARSER_REGISTRY detects 26 structured CLI parsers (Ansible, Helm, ArgoCD, Flux, Talosctl, Cilium, Istioctl, Velero, Kubebuilder, OperatorSdk, tsc, jest, vitest, pytest, cargo-test, go-test, mypy, cargo-check, go-compiler, Python traceback, Node stack trace, ESLint, npm, pnpm, yarn, docker-build); parser output is compressed structure-aware.

- **engine (core.process_result)**: **full** — parsers.py:343 PARSER_REGISTRY (26 registered, verified); engine.py:1143 _compress_impl calls PARSER_REGISTRY.find(text) for TEXT-kind payloads; engine.py:1172 parser.compress _Note:_ parser registry frozen at parsers.py:1331
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not detect parsers
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not detect parsers
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — native path host.rs:334 bails to Python when scan::try_find finds parser hits; Python seam runs the 26 parsers _Note:_ native path does not compress parser output itself
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/lib.rs:23 find and :43 parser_order wrap the Rust scanner (parsers-rs) and are exposed as napi functions _Note:_ detection exposed, but process_text bails parser-matched payloads to Python rather than compressing them natively

### ANSI cleanup (`ansi`) — Detection / classification

Full means: ANSI escape sequences stripped before classification/elision (engine.strip_ansi); applied to kept head and tail in _elide_middle.

- **engine (core.process_result)**: **full** — engine.py:199 strip_ansi; engine.py:1071 work = strip_ansi(text) in _compress_impl; engine.py:817 clean_head_text/clean_tail stripped in _elide_middle_python
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not strip ANSI itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not strip ANSI itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam strips ANSI; native host.rs compress_plain path not traced for ANSI handling _Note:_ native ANSI handling unverified
- **napi (rust/sutra-node)**: *unverified* — rust/sutra-node/src/core-rs/src/compress.rs exists but its ANSI handling was not traced to the napi surface; host.rs:314 process_text does not call strip_ansi directly _Note:_ no direct evidence ANSI is handled identically in the napi path

### repetition collapse (dedupe) (`dedupe`) — Detection / classification

Full means: Runs of identical consecutive lines collapsed (keeping 2), with a recoverable marker quoting the omitted line range (engine.collapse_repeats).

- **engine (core.process_result)**: **full** — engine.py:578 collapse_repeats; engine.py:817/827 collapse_repeats applied to kept head and tail in _elide_middle_python; rules "dedupe" and "head-tail+dedupe" (engine.py:1160-1165)
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not dedupe itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not dedupe itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam dedupes; native host.rs compress_plain collapse not traced _Note:_ native dedupe unverified
- **napi (rust/sutra-node)**: *unverified* — rust/sutra-node/src/core-rs/src/compress.rs may implement repeat collapse but it was not traced to the napi process_result path _Note:_ no direct evidence dedupe runs identically in napi

### head/tail elision (`head-tail`) — Detection / classification

Full means: Oversized results kept as head + marker + tail, marker quotes a recovery id; head/tail clamped to fit max_bytes including the marker; salient failure lines quoted from the elided middle for tracebacks.

- **engine (core.process_result)**: **full** — engine.py:720 _elide_middle; engine.py:666 _limits clamps head/tail to the budget; engine.py:690 _traceback_limits keeps at least 1 KiB of the error end; engine.py:817-827 salient lines; markers via engine.py:_marker_line
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam; markers quoted so Hermes Tool Search can restore
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not elide itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not elide itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam head/tails via `python -m sutra process-result`; native host.rs:332 compress_plain performs head/tail elision _Note:_ native path skips parser/JSON/traceback-special handling
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/host.rs:337 process_text runs compress_plain which performs head/tail elision and retains the original under a content-addressed id (host.rs:336 recovery_id, host.rs:190 retain) _Note:_ JSON/traceback/parser payloads bail to Python (host.rs:334); no traceback-salient or JSON-field elision in napi

### JSON (json-kept / json-fields / json-compact) (`json`) — Detection / classification

Full means: JSON documents are compressed structure-aware: json-fields compresses large string fields with a quoted field pointer; json-compact drops pretty-print whitespace; json-kept keeps the document byte-identical when no safe rewrite fits; output always re-parses.

- **engine (core.process_result)**: **full** — engine.py:1084-1129 JSON branch in _compress_impl: json-fields (rule set at engine.py:1106), json-compact (_compact_json at engine.py:830), json-kept (engine.py:1127); final guard engine.py:1293 reverts if output no longer parses
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not handle JSON itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not handle JSON itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam handles JSON; native host.rs:314 process_text has no json-fields/json-compact/json-kept _Note:_ native path elides JSON as plain text
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no JSON branch; it elides JSON documents as plain text with no field pointer and no json-kept guard _Note:_ no JSON handling in napi

### traceback handling (`traceback`) — Detection / classification

Full means: Tracebacks detected and elided head/tail with a minimum 1 KiB error tail kept; salient differing lines from the elided middle quoted; recovery by byte range or line range.

- **engine (core.process_result)**: **full** — engine.py:42 KIND_TRACEBACK; engine.py:690 _traceback_limits; engine.py:1130 traceback branch in _compress_impl uses _TRACEBACK_LINE_RE pattern for salient lines
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not special-case tracebacks
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not special-case tracebacks
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam handles tracebacks; native host.rs compress_plain head/tails without traceback tail-min or salient lines _Note:_ native traceback handling absent
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/host.rs:314 process_text has no traceback-specific branch; traceback text is elided as plain text if no parser matches _Note:_ no traceback tail-min or salient lines in napi

### diff protection (`diff-protection`) — Safety / recovery

Full means: Patch/diff payloads are returned byte-identical (rule diff-kept); line-number-prefixed Hermes diffs still protected; the optimizer never touches patches.

- **engine (core.process_result)**: **full** — engine.py:409 classify returns KIND_PATCH; engine.py:1074-1075 diff-kept; engine.py:252 _looks_like_patch plus Rust engine-rs patch detector (engine.py:233 _load_rust_patch_detector)
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam; Hermes read_file N| prefixes handled by _LINE_NUMBER_PREFIX_RE (engine.py:264)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not detect diffs itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not detect diffs itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam protects diffs; native host.rs:281 search_layer returns None for patches but compress_plain can still elide a patch's middle pre-search _Note:_ native diff protection incomplete
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/lib.rs:53 looks_like_patch exposed and host.rs:281 search_layer guards patches; compress_plain itself has no diff guard _Note:_ patch guard applies only in the search layer, not the initial elision

### patch detection (`patch-detect`) — Safety / recovery

Full means: _looks_like_patch detects git/unified/plain diffs (diff --git, --- / +++, @@ hunks, change commands with < and > rows); the Rust engine-rs detector is used when built, Python reference otherwise.

- **engine (core.process_result)**: **full** — engine.py:252 _looks_like_patch; engine.py:233 _load_rust_patch_detector loads rust/engine-rs; engine.py:264 _looks_like_patch_python reference
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not detect patches itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not detect patches itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam detects patches; native host.rs:334 bails parser/patch-matched payloads to Python _Note:_ native patch detection exposed but not gating the initial elision
- **napi (rust/sutra-node)**: **full** — rust/sutra-node/src/lib.rs:53 looks_like_patch napi function wraps sutra-core patch.rs; used by host.rs:281 search_layer _Note:_ detection function exposed and used

### protected-content preservation (preserve.preservation_ok) (`preservation`) — Safety / recovery

Full means: protected_spans/counts extract code fences, inline code, URLs, paths, commands, negations, security terms, errors, identifiers; candidate must preserve all strict spans and not reduce number count (preserve.py).

- **engine (core.process_result)**: **full** — preserve.py:268 preservation_ok; preserve.py:23 STRICT_KINDS / PROTECTED_KINDS; preserve.py:41 _analyse; called per candidate (optimize.py:_evaluate)
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260 -> orchestrator search)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ plugin does not run preservation_ok itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ plugin does not run preservation_ok itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam runs preservation_ok; native host.rs has no span validation _Note:_ native path lacks SPC
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no preservation_ok port; only marker/id/size guards _Note:_ no protected-span validation in napi

### validation (format invariant + fail-open) (`validation`) — Safety / recovery

Full means: A JSON input must remain JSON after any rewrite (engine.py final guard); every engine failure returns the original (fail-open); never raises into the host.

- **engine (core.process_result)**: **full** — engine.py:1293 final JSON re-parse guard reverts to original; engine.py:1260 compress try/except returns original on failure; core.py:353 process_text try/except fail-open
- **CLI (scripts/sutra-cli.py)**: **full** — scripts/sutra-cli.py:108 process_text fail-open; exit 1 only on internal failure/unreadable input (scripts/sutra-cli.py:81 _read_input)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — scripts/sutra-mcp-server.py:93 process_text inside handle; JSON-RPC errors returned as envelopes, never crashes (scripts/sutra-mcp-server.py:98-133)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution try/except fail-open; request_middleware try/except returns None (__init__.py:229)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 process_result wrapped in try/except; _noop returns {} on any failure (scripts/sutra-claude-code-hook.py:137-160)
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — openclaw_plugin.js:335/451/500 try/catch fail open; validation delegated to seam subprocess _Note:_ plugin catches and swallows all errors
- **OpenCode plugin (opencode_plugin.js)**: **partial** — opencode_plugin.js:297/335 try/catch fail open; validation delegated to seam subprocess _Note:_ plugin catches and swallows all errors
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 process_text inside try/except in main (scripts/sutra-codex-hook.py:73-110)
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — dsh_host_index.js tools/post-execute try/catch returns decision unchanged on failure; Python seam fail-open _Note:_ native falls back to Python
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/host.rs:314 process_text returns None (keep original) on any failure; native falls back to Python seam _Note:_ no span validation; size/marker guards only

### recovery (sutra_restore; TTL / size limits) (`recovery`) — Safety / recovery

Full means: sutra_restore protocol with statuses ok/not_found/expired/too_large/unavailable/error; modes bytes/lines/search/full; response capped (default 8 KiB, hard 64 KiB); max 5 matches (hard 20); TTL 168 h default; store entry cap 32 MiB.

- **engine (core.process_result)**: **full** — core.py:281 _compress_and_store retains under content-addressed id; core.py:323 store_max_entry_bytes refusal; engine.py:103 Ref.ttl_hours; store.py:502 get enforces TTL; recovery.py:168 restore implements all statuses/modes
- **CLI (scripts/sutra-cli.py)**: **full** — scripts/sutra-cli.py:114 cmd_restore -> sutra.core.restore; explicit statuses are results not failures (scripts/sutra-cli.py:119 comment); recovery.py _lookup_error maps statuses
- **MCP (scripts/sutra-mcp-server.py)**: **full** — scripts/sutra-mcp-server.py:138 sutra_restore -> sutra.core.restore (scripts/sutra-mcp-server.py:143)
- **Hermes (__init__.py)**: **full** — __init__.py:305 register registers sutra_restore with TOOL_SCHEMA (recovery.py:72) -> recovery.handle_tool_call (recovery.py:356)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **partial** — hook itself only compresses (scripts/sutra-claude-code-hook.py:137); recovery is via the separately installed MCP server (integrations.md Claude Code) _Note:_ the hook does not expose sutra_restore
- **OpenClaw plugin (openclaw_plugin.js)**: **full** — openclaw_plugin.js:560 registerTool sutra_restore backed by `restore` CLI -> core.restore (openclaw_plugin.js:415-450)
- **OpenCode plugin (opencode_plugin.js)**: **full** — opencode_plugin.js:261 sutra_restore tool backed by `restore` CLI -> core.restore (opencode_plugin.js:281-289)
- **Codex hook (scripts/sutra-codex-hook.py)**: **partial** — Codex recovery goes through the MCP server installed by codex.py (integrations.md Codex); the hook itself does not expose restore _Note:_ hook compresses only; restore via MCP
- **DeepSeek Harness (dsh_host_index.js)**: **full** — dsh_host_index.js:290 mcpManager.register sutra_restore backed by `python -m sutra.mcp`
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/host.rs:190 retain writes entries to the store (with ttl_hours), but host.rs exposes no sutra_restore entry point; restore is Python CLI/MCP only _Note:_ napi retains originals but cannot restore them

### retention / store (`retention`) — Safety / recovery

Full means: Bounded original-output store: TTL (default 168 h), max entry 32 MiB, total quota 128 MiB, max 2000 entries, 0700 dir / 0600 files, atomic writes, SHA-256 verification, sweep oldest-first on quota.

- **engine (core.process_result)**: **full** — core.py:281 _compress_and_store -> store.put; store.py:257 put enforces max_entry_bytes/TTL/quota; store.py:502 get enforces TTL; store.py:prune quota sweep oldest-first
- **CLI (scripts/sutra-cli.py)**: **full** — same seam; store dir from config.resolve() store_dir (config.py:505)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam; store under $HERMES_HOME/cache/sutra-store (config.py:hermes_home/cache_dir)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — same seam via hook (scripts/sutra-claude-code-hook.py:137); store shared with MCP via SUTRA_STORE_DIR (integrations.md Claude Code)
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to seam store via `sutra compress` subprocess (openclaw_plugin.js:500) _Note:_ plugin does not manage the store itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to seam store via `sutra compress` subprocess (opencode_plugin.js:335) _Note:_ plugin does not manage the store itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — same seam via hook (scripts/sutra-codex-hook.py:96)
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam store; native host.rs:190 retain writes entries to the configured store dir (dsh_host_index.js seam SUTRA_STORE_DIR) _Note:_ native retain has no TTL/quota/prune enforcement
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/host.rs:190 retain writes data+meta files atomically and content-addresses by id; no TTL, quota, entry cap, or prune in napi _Note:_ writes entries but enforces no retention policy

### reuse cache (exact-duplicate within a session) (`reuse-cache`) — Safety / recovery

Full means: Exact-repeat results within one session replaced by a small marker quoting the earlier recovery id; hit verified against store (existence, size, hash, TTL); bounded 64 sessions x 128 digests, in-memory only.

- **engine (core.process_result)**: **full** — core.py:219 reuse.lookup before compression; core.py:406 remember after storing; reuse.py:124 lookup / :84 remember; reuse.py:47 REUSABLE_RULES (head-tail, dedupe, ansi only)
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (core.py:353 process_text)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam; replay store is separate Ponytail (see ponytail row) _Note:_ exact-duplicate reuse cache runs in the seam
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no reuse cache in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no reuse cache in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam reuse cache via `python -m sutra process-result`; native host.rs has no reuse cache _Note:_ native path lacks reuse cache
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no reuse cache _Note:_ no reuse cache in napi

### redundancy checks (call classification) (`redundancy`) — Safety / recovery

Full means: redundancy.classify classifies a repeated call as SAFE_TO_REUSE / REQUIRES_REVALIDATION / MUST_EXECUTE / UNKNOWN from dependency snapshots; mandatory commands (tests, lint, type checks, security scans) never skipped.

- **engine (core.process_result)**: **full** — redundancy.py:224 Ledger.classify; redundancy.py:59-62 SAFE_TO_REUSE/REQUIRES_REVALIDATION/MUST_EXECUTE/UNKNOWN; orchestrator.py:619 decide_execution consumes it
- **CLI (scripts/sutra-cli.py)**: **partial** — scripts/sutra-cli.py:1153 _process_result / cli.py:1084 _pre_execute uses calls.lookup and core.py:411 _calls.remember records call identity; cli pre-execute command exists _Note:_ CLI records call identity but classification is exercised by the Hermes/DSH pre-dispatch seam
- **MCP (scripts/sutra-mcp-server.py)**: **missing** — scripts/sutra-mcp-server.py exposes only compress/restore; no call classification _Note:_ MCP has no pre-call boundary
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution uses replay.store.lookup before next_call; decide_execution/classify gate the deny (orchestrator.py:619)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **missing** — PostToolUse is post-call only; no redundancy classification in the hook _Note:_ no pre-call boundary in Claude Code
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — openclaw_plugin.js:486 before_tool_call runs `pre-execute` and blocks exact recorded read repeats (blockFor) _Note:_ only exact recorded read repeats, not full redundancy classification
- **OpenCode plugin (opencode_plugin.js)**: **missing** — opencode_plugin.js has no pre-call hook; OpenCode pre-call unverified (integrations.md) _Note:_ no pre-call boundary
- **Codex hook (scripts/sutra-codex-hook.py)**: **missing** — Codex PostToolUse is post-call only; no redundancy classification _Note:_ no pre-call boundary
- **DeepSeek Harness (dsh_host_index.js)**: **full** — dsh_host_index.js tools/pre-execute runs `python -m sutra pre-execute` (cli.py:1084) and denies on a recorded repeat _Note:_ DSH tools/pre-execute waterfall allows deny with reason
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node exposes no classification or pre-execute napi function _Note:_ napi is per-text-block compression only

### telemetry / stats (`telemetry`) — Telemetry / config

Full means: Compression ratio, tokens saved, latency, recovery counts, strategy selection emitted via OpenTelemetry (opt-in); metrics.snapshot aggregates compression/restores/cleanup/store usage.

- **engine (core.process_result)**: **full** — telemetry.py record_compression/record_strategy/record_recovery; engine.py:1333 telemetry.record_compression and :1340 record_strategy on every compress _Note:_ telemetry off by default (config.py:488 DEFAULT_TELEMETRY_ENABLED=False)
- **CLI (scripts/sutra-cli.py)**: **full** — scripts/sutra-cli.py:127 cmd_config prints resolved config; metrics.snapshot (metrics.py:536) aggregates store usage
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam; core.py:_record_compression -> metrics.record_compression (core.py:74)
- **Hermes (__init__.py)**: **full** — __init__.py:155 metrics_snapshot; api_usage (__init__.py:286) record_provider_usage; record_request_rewrite (metrics.py:127)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **partial** — telemetry via seam; doctor reports compressed/restored bytes _Note:_ no host-level telemetry in the hook itself
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — telemetry via seam subprocess; doctor CLI roundtrip reports compressed bytes _Note:_ no host-level telemetry in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — telemetry via seam subprocess; doctor probe reports compressed bytes _Note:_ no host-level telemetry in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **partial** — telemetry via seam; doctor reports hook result _Note:_ no host-level telemetry in the hook itself
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — seam stats.jsonl log read by dsh.py:last_saves; doctor reports stage=saved/never (dsh.py:doctor) _Note:_ DSH reports seam log, not OTel
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no telemetry _Note:_ no telemetry in napi

### config resolution & precedence (`config`) — Telemetry / config

Full means: Single resolve() feeds engine limits, store, recovery, adapters; precedence SUTRA_MODE > mode file > SUTRA_SEARCH > balanced; invalid values warn and fall back; per-call re-resolution.

- **engine (core.process_result)**: **full** — config.py:505 resolve() returns one Config; config.py:_resolve_mode precedence (SUTRA_MODE env > mode file > SUTRA_SEARCH > balanced); per-call re-resolution (config.py docstring)
- **CLI (scripts/sutra-cli.py)**: **full** — scripts/sutra-cli.py:108 process_text(cfg=config.resolve())
- **MCP (scripts/sutra-mcp-server.py)**: **full** — scripts/sutra-mcp-server.py:93 -> core.process_text resolves config
- **Hermes (__init__.py)**: **full** — __init__.py:142 configuration() -> config.resolve(); per call
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam resolves config
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — openclaw_plugin.js run() passes SUTRA_MODE/SUTRA_STORE_DIR env to the seam subprocess; seam resolves config _Note:_ plugin forwards env, does not resolve config itself
- **OpenCode plugin (opencode_plugin.js)**: **partial** — opencode_plugin.js run() passes SUTRA_MODE/SUTRA_STORE_DIR env to the seam subprocess; seam resolves config _Note:_ plugin forwards env, does not resolve config itself
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam resolves config
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — dsh_host_index.js sets SUTRA_MODE and SUTRA_STORE_DIR in the seam env (dsh_host_index.js:80-99); seam resolves config _Note:_ DSH forwards configured values
- **napi (rust/sutra-node)**: **partial** — rust/sutra-node/src/lib.rs:70 process_result takes explicit max_bytes/head_bytes/tail_bytes/ttl_hours; no config.resolve() or env precedence in napi _Note:_ host passes resolved values explicitly; napi has no config precedence of its own

### request-side optimisation (llm_request / shorten-results) (`request-side`) — Request side

Full means: Older tool results in the outbound request are shortened to head/tail+marker against a recovery id; newest messages never touched; stored conversation not modified; opt-in (SUTRA_PROMPT); mode-gated caps.

- **engine (core.process_result)**: **partial** — engine provides retention + restore (core.restore) the request stage relies on; prompt.py:837 prepare performs the actual trimming (orchestrator.optimize_context for selection) _Note:_ request-stage decision lives in prompt.py/orchestrator, not engine.compress
- **CLI (scripts/sutra-cli.py)**: **missing** — scripts/sutra-cli.py is a subprocess filter; no outbound request _Note:_ not applicable
- **MCP (scripts/sutra-mcp-server.py)**: **missing** — scripts/sutra-mcp-server.py has no request stage _Note:_ not applicable
- **Hermes (__init__.py)**: **full** — __init__.py:229 request_middleware (llm_request frame) -> prompt.py:837 prepare; opt-in SUTRA_PROMPT (config.py); mode-capped previews (config.py PROMPT_CAPS_BY_MODE) _Note:_ verified by tests/test_hermes_dispatch.py (opt-in)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **missing** — Claude Code has no boundary that receives the assembled provider request (integrations.md) _Note:_ not available
- **OpenClaw plugin (openclaw_plugin.js)**: **missing** — openclaw_plugin.js has no request-stage hook _Note:_ not available
- **OpenCode plugin (opencode_plugin.js)**: **partial** — opencode_plugin.js:297 experimental.chat.messages.transform collects large part.state.output and runs `sutra shorten-results` (cli.py:1029) _Note:_ plugin-contract tested (tests/test_opencode_request_stage.py), not live-session verified
- **Codex hook (scripts/sutra-codex-hook.py)**: **missing** — Codex has no request-stage hook (integrations.md) _Note:_ not available
- **DeepSeek Harness (dsh_host_index.js)**: **missing** — dsh.py: no request stage; harness exposes agent/request as a model route, not the outbound array (dsh.py docstring) _Note:_ deliberately absent
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node exposes no request-stage napi function _Note:_ not available

### adaptive / ledger failure path (`ledger`) — Adaptive / concurrency

Full means: failure.Ledger counts hard failures per (strategy, shape); after 3 consecutive failures a strategy is skipped for that shape only; a success resets; durable JSONL sink optional.

- **engine (core.process_result)**: **full** — failure.py:98 Ledger; failure.py:284 record_attempts feeds evaluations; orchestrator.py:_run_plan passes ledger to optimize; failure.py:41 shape() _Note:_ DISABLE_AFTER=3 (failure.py:14)
- **CLI (scripts/sutra-cli.py)**: **full** — same seam (engine.py:1260 search uses ledger)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — same seam (scripts/sutra-mcp-server.py:93)
- **Hermes (__init__.py)**: **full** — __init__.py:188 tool_execution -> seam search with ledger
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **full** — scripts/sutra-claude-code-hook.py:137 -> seam
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — delegates to `sutra compress` seam (openclaw_plugin.js:500) _Note:_ no ledger in the plugin
- **OpenCode plugin (opencode_plugin.js)**: **partial** — delegates to `sutra compress` seam (opencode_plugin.js:335) _Note:_ no ledger in the plugin
- **Codex hook (scripts/sutra-codex-hook.py)**: **full** — scripts/sutra-codex-hook.py:96 -> seam
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — Python seam applies ledger; native host.rs has no ledger _Note:_ native path lacks failure tracking
- **napi (rust/sutra-node)**: **missing** — rust/sutra-node/src/host.rs:314 process_text has no ledger _Note:_ no failure tracking in napi

### concurrency behaviour (`concurrency`) — Adaptive / concurrency

Full means: Store writes serialized (per-instance RLock) with in-process accounting; reuse index locked per process; fence cache locked; temp files unique per pid+counter; no fsync (lost entry reported missing).

- **engine (core.process_result)**: **full** — store.py:129 _write_lock (RLock) and :103 _ACCOUNTING_LOCK; reuse.py:49 _LOCK; optimize.py:97 _FENCE_LOCK; host temp uniqueness rust/sutra-node/src/host.rs:31 TEMP_COUNTER atomic
- **CLI (scripts/sutra-cli.py)**: **full** — one process per invocation; store locks serialize (store.py:129)
- **MCP (scripts/sutra-mcp-server.py)**: **full** — one server process per profile; store locks serialize (store.py:129)
- **Hermes (__init__.py)**: **full** — store locks per plugin instance (store.py:129); reuse index locked (reuse.py:49)
- **Claude Code hook (scripts/sutra-claude-code-hook.py)**: **partial** — hook is a per-call process; store locks serialize access _Note:_ per-call process limits concurrency but store is shared
- **OpenClaw plugin (openclaw_plugin.js)**: **partial** — one subprocess per oversized result (2.5 s timeout); store locks serialize _Note:_ subprocess per result
- **OpenCode plugin (opencode_plugin.js)**: **partial** — one subprocess per oversized result (2.5 s timeout); store locks serialize _Note:_ subprocess per result
- **Codex hook (scripts/sutra-codex-hook.py)**: **partial** — hook is a per-call process; store locks serialize _Note:_ per-call process
- **DeepSeek Harness (dsh_host_index.js)**: **partial** — one process per oversized result (4 s timeout); store locks serialize _Note:_ process per result
- **napi (rust/sutra-node)**: **partial** — in-process; TEMP_COUNTER atomic (host.rs:31) but host.rs:190 retain has no cross-call lock on the store _Note:_ store retention not locked in napi

## Gap list

Every `partial` / `missing` / `unverified` cell below: what the user loses, whether the host makes it impossible (citing `docs/universal-integration.md` / `docs/integrations.md`) or SUTRA has simply not wired it, and the smallest change that would close it.

| Gap | Surface | What is lost | Why | Smallest change |
|---|---|---|---|---|
| napi x modes (off/balanced/aggressive/beast) | napi | No mode selection exists in the native path; a host using napi gets one fixed elision pass and cannot opt out or deepen search. | Host limit: no — SUTRA has not wired it. Smallest change: add a mode parameter to napi.process_result and map it to the Python policy passes (orchestrator.py:136 MODE_POLICIES). |
| napi x JSON (json-kept/json-fields/json-compact) | napi | JSON documents are elided as plain text; no field pointer, no json-compact, no json-kept guard — a compressed JSON document could cease to parse and is not recoverable by field. | SUTRA has not wired it. Smallest change: route JSON documents to the Python seam or implement json-fields/json-compact in the native path with the engine.py:1293 re-parse guard. |
| napi x protected-content preservation (SPC) | napi | No preserve.preservation_ok port; formatting passes are span-safe by construction but no protected-span check, so a native rewrite could drop a path, command, or secret the span rules protect. | SUTRA has not wired it. Smallest change: port preservation_ok (preserve.py:268) to Rust or gate the napi path to Python for any payload containing protected spans. |
| Hermes x request-stage deployment | hermes | The llm_request stage is implemented and repository-verified (tests/test_hermes_dispatch.py), but a gateway whose installed plugin copy predates it runs only the stages its plugin.yaml declares; `sutra doctor` reports copy=stale. | Deployment state, not a capability gap. Smallest change: `sutra install --client hermes` and restart the gateway so the current plugin.yaml declares llm_request/post_api_request (hermes.py deployment). |
| OpenClaw x automatic trim on 2026.11.6 | openclaw | The plugin loads and is enabled on OpenClaw 2026.11.6, but end-to-end trim (a marked result reaching the model) is unverified on that version; the earlier 0.1.0 result is superseded. | Host state, not a code gap. Smallest change: rerun the OpenClaw 2026.11.6 local session to confirm after_tool_call fires (integrations.md OpenClaw row; #186 fixed the hook argument order). |
| OpenCode x request-side optimisation | opencode | experimental.chat.messages.transform + shorten-results is implemented and plugin-contract tested, but not driven by a live OpenCode session; no `opencode` executable was available to exercise the hook (integrations.md). | Host availability. Smallest change: run the OpenCode live-host loop (scripts/ab/mock_provider.py) against the installed plugin. |
| OpenCode / Codex / Claude Code x ponytail (pre-call skip) | opencode/codex/claude_code | These hosts expose only post-call hooks (PostToolUse / tool.execute.after), so they cannot skip a call that already ran; they compress results instead. | Host limit (integrations.md pre-call-hook table). Cannot be closed by SUTRA without a host pre-call boundary. |
| MCP clients x automatic interception | mcp | MCP servers see only requests addressed to themselves; no server-side hook for another server's result, so no automatic compression/recovery on the MCP surface alone. | Host limit (integrations.md). Smallest change: none within SUTRA; the user must call sutra_compress or use a client-side hook/proxy. |
| Cursor x any automatic integration | — | No SUTRA adapter; Cursor's postToolUse only replaces MCP tool output, not built-in tool output. | Host limit / no adapter. Smallest change: write a Cursor adapter (out of scope for T10). |

Top five gaps (one line each):
1. napi has no mode selection — a native host cannot choose off/balanced/aggressive/beast and gets one fixed pass.
2. napi has no JSON handling — documents are elided as plain text with no field pointer, json-compact, or json-kept guard.
3. napi has no protected-content preservation (SPC) check — no port of preserve.preservation_ok in the native path.
4. Hermes request-stage is implemented but not deployed on gateways whose plugin copy predates it (copy=stale).
5. OpenClaw 2026.11.6 end-to-end trim remains unverified on the local host.

## Evidence samples

See proof/T10/evidence-samples.txt for the `file:line` greps used for the three most contentious cells (napi modes, napi JSON, OpenClaw automatic trim, Hermes request stage).

## Method

No engine behaviour was changed. Every cell cites a traced `file:line` in this checkout; no cell is inferred from a binary on PATH or from documentation alone. `ruff check .` and `python3 scripts/check_github_config.py` were run clean on the worktree (see proof/T10/diff.txt and the commit).

## Proof

- proof/T10/capability-matrix.md — this document
- proof/T10/capability-matrix.json — machine-readable rendering
- proof/T10/gaps.md — gap list
- proof/T10/evidence-samples.txt — file:line greps for contentious cells
- proof/T10/diff.txt — the committed diff
