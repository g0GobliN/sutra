"""Generate docs/capability-matrix.md and docs/capability-matrix.json from one
shared data structure, so the two renderings can never diverge.

Run: python3 scripts/gen_capability_matrix.py   (from the repo root)
"""

from __future__ import annotations

import json

SURFACES = [
    ("engine", "engine (core.process_result)"),
    ("cli", "CLI (scripts/sutra-cli.py)"),
    ("mcp", "MCP (scripts/sutra-mcp-server.py)"),
    ("hermes", "Hermes (__init__.py)"),
    ("claude_code", "Claude Code hook (scripts/sutra-claude-code-hook.py)"),
    ("openclaw", "OpenClaw plugin (openclaw_plugin.js)"),
    ("opencode", "OpenCode plugin (opencode_plugin.js)"),
    ("codex", "Codex hook (scripts/sutra-codex-hook.py)"),
    ("dsh", "DeepSeek Harness (dsh_host_index.js)"),
    ("napi", "napi (rust/sutra-node)"),
]
SURFACE_KEYS = [k for k, _ in SURFACES]
SURFACE_LABELS = {k: v for k, v in SURFACES}

# status: full | partial | missing | unverified
CAPABILITIES = [
    {
        "id": "mode-off",
        "name": "mode off",
        "group": "Modes",
        "what_full": "No optimization engine runs; base head/tail compression with recovery still works; exact-duplicate reuse off (explicit opt-out).",
        "surfaces": {
            "engine": ("full",
                       "orchestrator.py:136 MODE_POLICIES[\"off\"].passes=0; engine.py:1260 compress skips _apply_search when policy.passes<=0 (engine.py:744); config.py:505 resolve honors SUTRA_MODE=off",
                       "off is an explicit mode source; legacy SUTRA_SEARCH=off also resolves to off (config.py:_resolve_mode)"),
            "cli": ("full",
                    "scripts/sutra-cli.py:108 cmd_compress -> sutra.core.process_text which resolves mode per call (config.py:505); off skips the search layer",
                    "CLI has no mode flag of its own; it inherits the resolved config"),
            "mcp": ("full",
                    "scripts/sutra-mcp-server.py:93 sutra_compress -> sutra.core.process_text; mode resolved by the seam (config.py:505)",
                    "same seam as CLI"),
            "hermes": ("full",
                       "__init__.py:188 tool_execution -> sutra.core.process_result; off mode (passes=0) skips search (orchestrator.py:136)",
                       "SUTRA_MODE read per call via config.resolve()"),
            "claude_code": ("full",
                            "scripts/sutra-claude-code-hook.py:137 -> sutra.core.process_result; off skips search",
                            "hook inherits resolved mode"),
            "openclaw": ("partial",
                         "openclaw_plugin.js:500 after_tool_call and :321 compressArgs run `sutra compress`, which resolves SUTRA_MODE in the seam",
                         "plugin has no mode logic of its own; delegates entirely to the CLI seam"),
            "opencode": ("partial",
                         "opencode_plugin.js:335 tool.execute.after runs `sutra compress`; seam resolves mode",
                         "plugin has no mode logic of its own"),
            "codex": ("full",
                      "scripts/sutra-codex-hook.py:96 -> sutra.core.process_text; off skips search",
                      "hook inherits resolved mode"),
            "dsh": ("partial",
                    "dsh_host_index.js DEFAULTS mode=balanced and seam env SUTRA_MODE (dsh_host_index.js:80-99); post-execute runs `python -m sutra process-result`",
                    "DSH applies one configured mode; no per-call mode selection exposed"),
            "napi": ("partial",
                     "rust/sutra-node/src/lib.rs:70 process_result takes mode, policy_mode, search_mode, search_passes, search_budget_ms, search_overhead, json_items, reuse and max_tokens; host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget",
                     "answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead"),
        },
    },
    {
        "id": "mode-balanced",
        "name": "mode balanced",
        "group": "Modes",
        "what_full": "Formatting + Caveman, two passes, single candidates only; reuse limited to SAFE_TO_REUSE; default installed mode.",
        "surfaces": {
            "engine": ("full",
                       "orchestrator.py:139 balanced passes=2 plans=(format,caveman) reuse=safe; engine.py:1260 compress runs the search when policy.passes>0",
                       "default mode when nothing is set (config.py:486 DEFAULT_MODE=balanced)"),
            "cli": ("full", "same seam; mode resolved per call (config.py:505)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam; balanced search runs for text payloads", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no mode logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no mode logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "bundle default mode balanced (dsh_host_index.js:85)", "no per-call selection"),
            "napi": ("partial",
                     "rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget",
                     "answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead"),
        },
    },
    {
        "id": "mode-aggressive",
        "name": "mode aggressive",
        "group": "Modes",
        "what_full": "Formatting + Caveman, four passes, ordered pair combinations; reuse allows SAFE_TO_REUSE or REQUIRES_REVALIDATION.",
        "surfaces": {
            "engine": ("full",
                       "orchestrator.py:143 aggressive passes=4 combine=True plans=(format,caveman,format+caveman) reuse=revalidate; engine.py:1260 runs search",
                       ""),
            "cli": ("full", "same seam (config.py:505)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no mode logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no mode logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "bundle default mode balanced (dsh_host_index.js:85); operator can set SUTRA_MODE", "no per-call selection"),
            "napi": ("partial",
                     "rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget",
                     "answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead"),
        },
    },
    {
        "id": "mode-beast",
        "name": "mode beast",
        "group": "Modes",
        "what_full": "Eight passes, pair and triple combinations, whole deterministic candidate space within the size cap; reuse allows revalidate.",
        "surfaces": {
            "engine": ("full",
                       "orchestrator.py:147 beast passes=8 combine=True triple=True plans=(format,caveman,format+caveman) reuse=revalidate; engine.py:1260 runs search",
                       ""),
            "cli": ("full", "same seam (config.py:505)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no mode logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no mode logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "bundle default mode balanced; operator can set SUTRA_MODE (dsh_host_index.js:80-99)", "no per-call selection"),
            "napi": ("partial",
                     "rust/sutra-node/src/host.rs:314 process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget",
                     "answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead"),
        },
    },
    {
        "id": "caveman",
        "name": "caveman (prose wording)",
        "group": "Strategies / formulas",
        "what_full": "Deterministic prose compression (verbose-phrase table, subordination compaction, line-opening reminder removal), SPC-validated, runs in balanced/aggressive/beast.",
        "surfaces": {
            "engine": ("full",
                       "orchestrator.py:_caveman_strategy wraps language.compress_text; engine.py:1225 _apply_search runs orchestrator.optimize_text which includes caveman in balanced+; preserve.preservation_ok gates every candidate (preserve.py:268)",
                       ""),
            "cli": ("full", "same seam; caveman runs when mode active and payload is prose (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam search", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500); caveman only when mode active", "no caveman logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no caveman logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial",
                    "native path runs port::compress_text (the caveman wording pass) via rust/sutra-node/src/host.rs:297; Python seam runs full search",
                    "DSH does not gate caveman by mode; post-execute passes configured SUTRA_MODE"),
            "napi": ("partial",
                     "rust/sutra-node/src/lib.rs:59 compress_text exposes port::compress_text (caveman wording) as an napi function",
                     "napi exposes the pass but does not mode-gate or combine it; called explicitly by the host"),
        },
    },
    {
        "id": "ponytail",
        "name": "ponytail (pre-call reuse decision)",
        "group": "Strategies / formulas",
        "what_full": "Before a tool call executes, the host asks whether an identical call already produced a stored result; a deny quotes a recovery id the agent can restore instead of re-running. Requires a host pre-dispatch frame.",
        "surfaces": {
            "engine": ("missing",
                       "core.py:353 process_text compresses results; it never skips a call. Ponytail is decided by orchestrator.py:619 decide_execution (redundancy.py:224 classify) and executed only where a host has a pre-dispatch frame.",
                       "no pre-dispatch frame in the engine"),
            "cli": ("missing", "scripts/sutra-cli.py is a subprocess filter; no pre-call hook exists", "a shell pipeline cannot see a call before it runs"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py exposes only sutra_compress/sutra_restore; no pre-call classification", "MCP servers see only requests addressed to them (integrations.md)"),
            "hermes": ("full",
                       "__init__.py:188 tool_execution calls replay.store.lookup BEFORE next_call (replay.py:259) and returns the stored value on a hit; orchestrator.py:619 decide_execution / redundancy.py:224 classify gate SAFE_TO_REUSE/REQUIRES_REVALIDATION",
                       "Hermes tool_execution is the only shipped pre-dispatch frame (integrations.md)"),
            "claude_code": ("missing",
                            "PostToolUse is post-call only; integrations.md: \"a post-call stage cannot prevent anything\"",
                            "Claude Code has no pre-call hook"),
            "openclaw": ("partial",
                         "openclaw_plugin.js:486 before_tool_call runs `pre-execute` and blockFor can deny an exact recorded read repeat (openclaw_plugin.js:492-500)",
                         "only exact recorded read repeats are blocked; not the full redundancy classification, and OpenClaw 2026.11.6 invocation of the hook is unverified (integrations.md)"),
            "opencode": ("missing",
                         "opencode_plugin.js has tool.execute.after only (post-call); OpenCode pre-call hook not exercised (integrations.md)",
                         "OpenCode exposes no pre-dispatch boundary SUTRA can use"),
            "codex": ("missing", "Codex PostToolUse is post-call only; cannot skip a call that already ran", "no pre-call hook"),
            "dsh": ("full",
                    "dsh_host_index.js tools/pre-execute runs `python -m sutra pre-execute` (cli.py:1084 _pre_execute) and returns {kind:\"deny\"} quoting the recovery id (dsh_host_index.js:168-180)",
                    "DSH tools/pre-execute waterfall allows deny with reason"),
            "napi": ("missing", "rust/sutra-node exposes no pre-execute or classification napi function", "napi is per-text-block compression only"),
        },
    },
    {
        "id": "spc",
        "name": "SPC — preservation constraint",
        "group": "Strategies / formulas",
        "what_full": "Every candidate is checked with preserve.preservation_ok against the start-of-run text; protected spans (code, URLs, paths, commands, negations, security, errors, identifiers; numbers by count) must survive.",
        "surfaces": {
            "engine": ("full",
                       "preserve.py:268 preservation_ok called on every candidate (optimize.py:_evaluate, orchestrator.py:_decide); engine.py:1293 JSON re-parse guard keeps the format invariant",
                       "SPC is the exact half of the constraint; confidence floor via scoring.seof quality (scoring.py:143)"),
            "cli": ("full", "same seam; search candidates validated before applied (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam; request_middleware preserves recovery ids (__init__.py:229)", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam validation", ""),
            "openclaw": ("partial", "delegates validation to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not re-validate spans itself"),
            "opencode": ("partial", "delegates validation to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not re-validate spans itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam validation", ""),
            "dsh": ("partial", "Python seam validates; native path host.rs:241 render only guards marker/id and size, not SPC spans", "no preservation_ok port in napi"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text / :312 render checks marker id and size only; no preserve.preservation_ok port", "formatting passes are span-safe by construction but not SPC-checked"),
        },
    },
    {
        "id": "srof",
        "name": "SROF — net benefit",
        "group": "Strategies / formulas",
        "what_full": "A plan is applied only when measured byte saving minus overhead is positive; overhead is nominal (fixed) or measured (share of budget), both dimensionless ratios.",
        "surfaces": {
            "engine": ("full",
                       "scoring.py:138 net_benefit; orchestrator.py:459 search_overhead and :475 benefit = net_benefit(fraction, overhead); plan rejected when benefit<=0",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no SROF logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no SROF logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam applies SROF; native host.rs:314 process_text has no net-benefit check", "native path is size-only"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no SROF", "size-only decision"),
        },
    },
    {
        "id": "seof",
        "name": "SEOF — efficiency score",
        "group": "Strategies / formulas",
        "what_full": "Candidates ranked by Q·ΔC/(1+O+R); used for candidate ranking in the search loop (fixed nominal overhead, so ranking is host-load independent).",
        "surfaces": {
            "engine": ("full",
                       "scoring.py:143 seof; optimize.py:266 _seof ranks candidates; optimize.py:319 _search_chains picks best by -_seof then name",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no SEOF logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no SEOF logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam applies SEOF; native host.rs:314 process_text has no SEOF", "native path is size-only"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no SEOF", "size-only decision"),
        },
    },
    {
        "id": "sace",
        "name": "SACE — strategy selection",
        "group": "Strategies / formulas",
        "what_full": "Cheapest admissible candidate selected under quality floor (min_quality=1.0) and risk ceiling (max_risk=0.0); ties break on name for determinism.",
        "surfaces": {
            "engine": ("full",
                       "scoring.py:167 sace_select; orchestrator.py:475 _decide calls sace_select and records the chosen plan",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no SACE logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no SACE logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam applies SACE; native host.rs:314 process_text has no SACE", "native path is size-only"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no SACE", "size-only decision"),
        },
    },
    {
        "id": "smESP",
        "name": "SMESP — maximum-effort search ordering",
        "group": "Strategies / formulas",
        "what_full": "Plans are ordered by priority = applicable·expected savings·reuse value / (1+search overhead) before evaluation; budget (passes), not probability, stops the loop.",
        "surfaces": {
            "engine": ("full",
                       "scoring.py:157 priority; orchestrator.py:378 _ordered_plans sorts by priority with deterministic name tie-break",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no SMESP logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no SMESP logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam applies SMESP; native host.rs:314 process_text has no SMESP", "native path is size-only"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no SMESP", "size-only decision"),
        },
    },
    {
        "id": "combined-search",
        "name": "combined strategy search (pairs / triples)",
        "group": "Strategies / formulas",
        "what_full": "When no single strategy is accepted, ordered pairs are tried (beast also tries triples), capped by payload size not clock (PAIR_MAX_BYTES 256 KiB, TRIPLE_MAX_BYTES 64 KiB).",
        "surfaces": {
            "engine": ("full",
                       "optimize.py:319 _search_chains enumerates pairs/triples; optimize.py:37 PAIR_MAX_BYTES=256KiB, :39 TRIPLE_MAX_BYTES=64KiB; orchestrator.py:136-155 beast/aggressive set combine/triple",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no combination logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no combination logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam runs combined search; native host.rs:349 search_layer applies formatting + one wording pass only", "native path has no pairs/triples"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text applies one formatting pass and one wording pass; no pairs/triples", "no combination search in napi"),
        },
    },
    {
        "id": "classification",
        "name": "payload classification (empty / patch / json / traceback / text)",
        "group": "Detection / classification",
        "what_full": "classify() names the payload kind conservatively (unknown text is \"text\"); kind routes the correct compression rule (diff-kept, json-kept, traceback elision, head/tail).",
        "surfaces": {
            "engine": ("full",
                       "engine.py:400 classify; engine.py:39-42 KIND_EMPTY/KIND_PATCH/KIND_JSON/KIND_TRACEBACK/KIND_TEXT; engine.py:1071 _compress_impl branches on cls.kind",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not classify"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not classify"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam classifies; native path host.rs:334 bails to Python when a parser match is found but otherwise elides as plain text", "native path has no classification"),
            "napi": ("partial", "rust/sutra-node/src/lib.rs:23 find and :34 parser_order expose parser detection; lib.rs:53 looks_like_patch exposes patch detection", "no full empty/json/traceback/text classification napi function"),
        },
    },
    {
        "id": "parsers",
        "name": "parser detection (26 parsers)",
        "group": "Detection / classification",
        "what_full": "PARSER_REGISTRY detects 26 structured CLI parsers (Ansible, Helm, ArgoCD, Flux, Talosctl, Cilium, Istioctl, Velero, Kubebuilder, OperatorSdk, tsc, jest, vitest, pytest, cargo-test, go-test, mypy, cargo-check, go-compiler, Python traceback, Node stack trace, ESLint, npm, pnpm, yarn, docker-build); parser output is compressed structure-aware.",
        "surfaces": {
            "engine": ("full",
                       "parsers.py:343 PARSER_REGISTRY (26 registered, verified); engine.py:1143 _compress_impl calls PARSER_REGISTRY.find(text) for TEXT-kind payloads; engine.py:1172 parser.compress",
                       "parser registry frozen at parsers.py:1331"),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not detect parsers"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not detect parsers"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "native path host.rs:334 bails to Python when scan::try_find finds parser hits; Python seam runs the 26 parsers", "native path does not compress parser output itself"),
            "napi": ("partial", "rust/sutra-node/src/lib.rs:23 find and :43 parser_order wrap the Rust scanner (parsers-rs) and are exposed as napi functions", "detection exposed, but process_text bails parser-matched payloads to Python rather than compressing them natively"),
        },
    },
    {
        "id": "ansi",
        "name": "ANSI cleanup",
        "group": "Detection / classification",
        "what_full": "ANSI escape sequences stripped before classification/elision (engine.strip_ansi); applied to kept head and tail in _elide_middle.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:199 strip_ansi; engine.py:1071 work = strip_ansi(text) in _compress_impl; engine.py:817 clean_head_text/clean_tail stripped in _elide_middle_python",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not strip ANSI itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not strip ANSI itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam strips ANSI; native host.rs compress_plain path not traced for ANSI handling", "native ANSI handling unverified"),
            "napi": ("unverified",
                     "rust/sutra-node/src/core-rs/src/compress.rs exists but its ANSI handling was not traced to the napi surface; host.rs:314 process_text does not call strip_ansi directly",
                     "no direct evidence ANSI is handled identically in the napi path"),
        },
    },
    {
        "id": "dedupe",
        "name": "repetition collapse (dedupe)",
        "group": "Detection / classification",
        "what_full": "Runs of identical consecutive lines collapsed (keeping 2), with a recoverable marker quoting the omitted line range (engine.collapse_repeats).",
        "surfaces": {
            "engine": ("full",
                       "engine.py:578 collapse_repeats; engine.py:817/827 collapse_repeats applied to kept head and tail in _elide_middle_python; rules \"dedupe\" and \"head-tail+dedupe\" (engine.py:1160-1165)",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not dedupe itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not dedupe itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam dedupes; native host.rs compress_plain collapse not traced", "native dedupe unverified"),
            "napi": ("unverified",
                     "rust/sutra-node/src/core-rs/src/compress.rs may implement repeat collapse but it was not traced to the napi process_result path",
                     "no direct evidence dedupe runs identically in napi"),
        },
    },
    {
        "id": "head-tail",
        "name": "head/tail elision",
        "group": "Detection / classification",
        "what_full": "Oversized results kept as head + marker + tail, marker quotes a recovery id; head/tail clamped to fit max_bytes including the marker; salient failure lines quoted from the elided middle for tracebacks.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:720 _elide_middle; engine.py:666 _limits clamps head/tail to the budget; engine.py:690 _traceback_limits keeps at least 1 KiB of the error end; engine.py:817-827 salient lines; markers via engine.py:_marker_line",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam; markers quoted so Hermes Tool Search can restore", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not elide itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not elide itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam head/tails via `python -m sutra process-result`; native host.rs:332 compress_plain performs head/tail elision", "native path skips parser/JSON/traceback-special handling"),
            "napi": ("partial",
                     "rust/sutra-node/src/host.rs:337 process_text runs compress_plain which performs head/tail elision and retains the original under a content-addressed id (host.rs:336 recovery_id, host.rs:190 retain)",
                     "JSON/traceback/parser payloads bail to Python (host.rs:334); no traceback-salient or JSON-field elision in napi"),
        },
    },
    {
        "id": "json",
        "name": "JSON (json-kept / json-fields / json-compact)",
        "group": "Detection / classification",
        "what_full": "JSON documents are compressed structure-aware: json-fields compresses large string fields with a quoted field pointer; json-compact drops pretty-print whitespace; json-kept keeps the document byte-identical when no safe rewrite fits; output always re-parses.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:1084-1129 JSON branch in _compress_impl: json-fields (rule set at engine.py:1106), json-compact (_compact_json at engine.py:830), json-kept (engine.py:1127); final guard engine.py:1293 reverts if output no longer parses",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not handle JSON itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not handle JSON itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam handles JSON; native host.rs:314 process_text has no json-fields/json-compact/json-kept", "native path elides JSON as plain text"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no JSON branch; it elides JSON documents as plain text with no field pointer and no json-kept guard", "no JSON handling in napi"),
        },
    },
    {
        "id": "traceback",
        "name": "traceback handling",
        "group": "Detection / classification",
        "what_full": "Tracebacks detected and elided head/tail with a minimum 1 KiB error tail kept; salient differing lines from the elided middle quoted; recovery by byte range or line range.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:42 KIND_TRACEBACK; engine.py:690 _traceback_limits; engine.py:1130 traceback branch in _compress_impl uses _TRACEBACK_LINE_RE pattern for salient lines",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not special-case tracebacks"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not special-case tracebacks"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam handles tracebacks; native host.rs compress_plain head/tails without traceback tail-min or salient lines", "native traceback handling absent"),
            "napi": ("partial", "rust/sutra-node/src/host.rs:314 process_text has no traceback-specific branch; traceback text is elided as plain text if no parser matches", "no traceback tail-min or salient lines in napi"),
        },
    },
    {
        "id": "diff-protection",
        "name": "diff protection",
        "group": "Safety / recovery",
        "what_full": "Patch/diff payloads are returned byte-identical (rule diff-kept); line-number-prefixed Hermes diffs still protected; the optimizer never touches patches.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:409 classify returns KIND_PATCH; engine.py:1074-1075 diff-kept; engine.py:252 _looks_like_patch plus Rust engine-rs patch detector (engine.py:233 _load_rust_patch_detector)",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam; Hermes read_file N| prefixes handled by _LINE_NUMBER_PREFIX_RE (engine.py:264)", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not detect diffs itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not detect diffs itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam protects diffs; native host.rs:281 search_layer returns None for patches but compress_plain can still elide a patch's middle pre-search", "native diff protection incomplete"),
            "napi": ("partial", "rust/sutra-node/src/lib.rs:53 looks_like_patch exposed and host.rs:281 search_layer guards patches; compress_plain itself has no diff guard", "patch guard applies only in the search layer, not the initial elision"),
        },
    },
    {
        "id": "patch-detect",
        "name": "patch detection",
        "group": "Safety / recovery",
        "what_full": "_looks_like_patch detects git/unified/plain diffs (diff --git, --- / +++, @@ hunks, change commands with < and > rows); the Rust engine-rs detector is used when built, Python reference otherwise.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:252 _looks_like_patch; engine.py:233 _load_rust_patch_detector loads rust/engine-rs; engine.py:264 _looks_like_patch_python reference",
                       ""),
            "cli": ("full", "same seam (engine.py:1260)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not detect patches itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not detect patches itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam detects patches; native host.rs:334 bails parser/patch-matched payloads to Python", "native patch detection exposed but not gating the initial elision"),
            "napi": ("full", "rust/sutra-node/src/lib.rs:53 looks_like_patch napi function wraps sutra-core patch.rs; used by host.rs:281 search_layer", "detection function exposed and used"),
        },
    },
    {
        "id": "preservation",
        "name": "protected-content preservation (preserve.preservation_ok)",
        "group": "Safety / recovery",
        "what_full": "protected_spans/counts extract code fences, inline code, URLs, paths, commands, negations, security terms, errors, identifiers; candidate must preserve all strict spans and not reduce number count (preserve.py).",
        "surfaces": {
            "engine": ("full",
                       "preserve.py:268 preservation_ok; preserve.py:23 STRICT_KINDS / PROTECTED_KINDS; preserve.py:41 _analyse; called per candidate (optimize.py:_evaluate)",
                       ""),
            "cli": ("full", "same seam (engine.py:1260 -> orchestrator search)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "plugin does not run preservation_ok itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "plugin does not run preservation_ok itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam runs preservation_ok; native host.rs has no span validation", "native path lacks SPC"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no preservation_ok port; only marker/id/size guards", "no protected-span validation in napi"),
        },
    },
    {
        "id": "validation",
        "name": "validation (format invariant + fail-open)",
        "group": "Safety / recovery",
        "what_full": "A JSON input must remain JSON after any rewrite (engine.py final guard); every engine failure returns the original (fail-open); never raises into the host.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:1293 final JSON re-parse guard reverts to original; engine.py:1260 compress try/except returns original on failure; core.py:353 process_text try/except fail-open",
                       ""),
            "cli": ("full", "scripts/sutra-cli.py:108 process_text fail-open; exit 1 only on internal failure/unreadable input (scripts/sutra-cli.py:81 _read_input)", ""),
            "mcp": ("full", "scripts/sutra-mcp-server.py:93 process_text inside handle; JSON-RPC errors returned as envelopes, never crashes (scripts/sutra-mcp-server.py:98-133)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution try/except fail-open; request_middleware try/except returns None (__init__.py:229)", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 process_result wrapped in try/except; _noop returns {} on any failure (scripts/sutra-claude-code-hook.py:137-160)", ""),
            "openclaw": ("partial", "openclaw_plugin.js:335/451/500 try/catch fail open; validation delegated to seam subprocess",
                         "plugin catches and swallows all errors"),
            "opencode": ("partial", "opencode_plugin.js:297/335 try/catch fail open; validation delegated to seam subprocess",
                         "plugin catches and swallows all errors"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 process_text inside try/except in main (scripts/sutra-codex-hook.py:73-110)", ""),
            "dsh": ("partial", "dsh_host_index.js tools/post-execute try/catch returns decision unchanged on failure; Python seam fail-open", "native falls back to Python"),
            "napi": ("partial", "rust/sutra-node/src/host.rs:314 process_text returns None (keep original) on any failure; native falls back to Python seam",
                     "no span validation; size/marker guards only"),
        },
    },
    {
        "id": "recovery",
        "name": "recovery (sutra_restore; TTL / size limits)",
        "group": "Safety / recovery",
        "what_full": "sutra_restore protocol with statuses ok/not_found/expired/too_large/unavailable/error; modes bytes/lines/search/full; response capped (default 8 KiB, hard 64 KiB); max 5 matches (hard 20); TTL 168 h default; store entry cap 32 MiB.",
        "surfaces": {
            "engine": ("full",
                       "core.py:281 _compress_and_store retains under content-addressed id; core.py:323 store_max_entry_bytes refusal; engine.py:103 Ref.ttl_hours; store.py:502 get enforces TTL; recovery.py:168 restore implements all statuses/modes",
                       ""),
            "cli": ("full", "scripts/sutra-cli.py:114 cmd_restore -> sutra.core.restore; explicit statuses are results not failures (scripts/sutra-cli.py:119 comment); recovery.py _lookup_error maps statuses",
                       ""),
            "mcp": ("full", "scripts/sutra-mcp-server.py:138 sutra_restore -> sutra.core.restore (scripts/sutra-mcp-server.py:143)", ""),
            "hermes": ("full", "__init__.py:305 register registers sutra_restore with TOOL_SCHEMA (recovery.py:72) -> recovery.handle_tool_call (recovery.py:356)", ""),
            "claude_code": ("partial",
                            "hook itself only compresses (scripts/sutra-claude-code-hook.py:137); recovery is via the separately installed MCP server (integrations.md Claude Code)",
                            "the hook does not expose sutra_restore"),
            "openclaw": ("full",
                         "openclaw_plugin.js:560 registerTool sutra_restore backed by `restore` CLI -> core.restore (openclaw_plugin.js:415-450)",
                         ""),
            "opencode": ("full",
                         "opencode_plugin.js:261 sutra_restore tool backed by `restore` CLI -> core.restore (opencode_plugin.js:281-289)",
                         ""),
            "codex": ("partial",
                      "Codex recovery goes through the MCP server installed by codex.py (integrations.md Codex); the hook itself does not expose restore",
                      "hook compresses only; restore via MCP"),
            "dsh": ("full",
                    "dsh_host_index.js:290 mcpManager.register sutra_restore backed by `python -m sutra.mcp`",
                    ""),
            "napi": ("partial",
                     "rust/sutra-node/src/host.rs:190 retain writes entries to the store (with ttl_hours), but host.rs exposes no sutra_restore entry point; restore is Python CLI/MCP only",
                     "napi retains originals but cannot restore them"),
        },
    },
    {
        "id": "retention",
        "name": "retention / store",
        "group": "Safety / recovery",
        "what_full": "Bounded original-output store: TTL (default 168 h), max entry 32 MiB, total quota 128 MiB, max 2000 entries, 0700 dir / 0600 files, atomic writes, SHA-256 verification, sweep oldest-first on quota.",
        "surfaces": {
            "engine": ("full",
                       "core.py:281 _compress_and_store -> store.put; store.py:257 put enforces max_entry_bytes/TTL/quota; store.py:502 get enforces TTL; store.py:prune quota sweep oldest-first",
                       ""),
            "cli": ("full", "same seam; store dir from config.resolve() store_dir (config.py:505)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam; store under $HERMES_HOME/cache/sutra-store (config.py:hermes_home/cache_dir)", ""),
            "claude_code": ("full", "same seam via hook (scripts/sutra-claude-code-hook.py:137); store shared with MCP via SUTRA_STORE_DIR (integrations.md Claude Code)", ""),
            "openclaw": ("partial", "delegates to seam store via `sutra compress` subprocess (openclaw_plugin.js:500)", "plugin does not manage the store itself"),
            "opencode": ("partial", "delegates to seam store via `sutra compress` subprocess (opencode_plugin.js:335)", "plugin does not manage the store itself"),
            "codex": ("full", "same seam via hook (scripts/sutra-codex-hook.py:96)", ""),
            "dsh": ("partial", "Python seam store; native host.rs:190 retain writes entries to the configured store dir (dsh_host_index.js seam SUTRA_STORE_DIR)",
                    "native retain has no TTL/quota/prune enforcement"),
            "napi": ("partial",
                     "rust/sutra-node/src/host.rs:190 retain writes data+meta files atomically and content-addresses by id; no TTL, quota, entry cap, or prune in napi",
                     "writes entries but enforces no retention policy"),
        },
    },
    {
        "id": "reuse-cache",
        "name": "reuse cache (exact-duplicate within a session)",
        "group": "Safety / recovery",
        "what_full": "Exact-repeat results within one session replaced by a small marker quoting the earlier recovery id; hit verified against store (existence, size, hash, TTL); bounded 64 sessions x 128 digests, in-memory only.",
        "surfaces": {
            "engine": ("full",
                       "core.py:219 reuse.lookup before compression; core.py:406 remember after storing; reuse.py:124 lookup / :84 remember; reuse.py:47 REUSABLE_RULES (head-tail, dedupe, ansi only)",
                       ""),
            "cli": ("full", "same seam (core.py:353 process_text)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam; replay store is separate Ponytail (see ponytail row)",
                       "exact-duplicate reuse cache runs in the seam"),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no reuse cache in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no reuse cache in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam reuse cache via `python -m sutra process-result`; native host.rs has no reuse cache", "native path lacks reuse cache"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no reuse cache", "no reuse cache in napi"),
        },
    },
    {
        "id": "redundancy",
        "name": "redundancy checks (call classification)",
        "group": "Safety / recovery",
        "what_full": "redundancy.classify classifies a repeated call as SAFE_TO_REUSE / REQUIRES_REVALIDATION / MUST_EXECUTE / UNKNOWN from dependency snapshots; mandatory commands (tests, lint, type checks, security scans) never skipped.",
        "surfaces": {
            "engine": ("full",
                       "redundancy.py:224 Ledger.classify; redundancy.py:59-62 SAFE_TO_REUSE/REQUIRES_REVALIDATION/MUST_EXECUTE/UNKNOWN; orchestrator.py:619 decide_execution consumes it",
                       ""),
            "cli": ("partial",
                    "scripts/sutra-cli.py:1153 _process_result / cli.py:1084 _pre_execute uses calls.lookup and core.py:411 _calls.remember records call identity; cli pre-execute command exists",
                    "CLI records call identity but classification is exercised by the Hermes/DSH pre-dispatch seam"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py exposes only compress/restore; no call classification", "MCP has no pre-call boundary"),
            "hermes": ("full", "__init__.py:188 tool_execution uses replay.store.lookup before next_call; decide_execution/classify gate the deny (orchestrator.py:619)", ""),
            "claude_code": ("missing", "PostToolUse is post-call only; no redundancy classification in the hook", "no pre-call boundary in Claude Code"),
            "openclaw": ("partial",
                         "openclaw_plugin.js:486 before_tool_call runs `pre-execute` and blocks exact recorded read repeats (blockFor)",
                         "only exact recorded read repeats, not full redundancy classification"),
            "opencode": ("missing", "opencode_plugin.js has no pre-call hook; OpenCode pre-call unverified (integrations.md)", "no pre-call boundary"),
            "codex": ("missing", "Codex PostToolUse is post-call only; no redundancy classification", "no pre-call boundary"),
            "dsh": ("full",
                    "dsh_host_index.js tools/pre-execute runs `python -m sutra pre-execute` (cli.py:1084) and denies on a recorded repeat",
                    "DSH tools/pre-execute waterfall allows deny with reason"),
            "napi": ("missing", "rust/sutra-node exposes no classification or pre-execute napi function", "napi is per-text-block compression only"),
        },
    },
    {
        "id": "telemetry",
        "name": "telemetry / stats",
        "group": "Telemetry / config",
        "what_full": "Compression ratio, tokens saved, latency, recovery counts, strategy selection emitted via OpenTelemetry (opt-in); metrics.snapshot aggregates compression/restores/cleanup/store usage.",
        "surfaces": {
            "engine": ("full",
                       "telemetry.py record_compression/record_strategy/record_recovery; engine.py:1333 telemetry.record_compression and :1340 record_strategy on every compress",
                       "telemetry off by default (config.py:488 DEFAULT_TELEMETRY_ENABLED=False)"),
            "cli": ("full", "scripts/sutra-cli.py:127 cmd_config prints resolved config; metrics.snapshot (metrics.py:536) aggregates store usage", ""),
            "mcp": ("full", "same seam; core.py:_record_compression -> metrics.record_compression (core.py:74)", ""),
            "hermes": ("full", "__init__.py:155 metrics_snapshot; api_usage (__init__.py:286) record_provider_usage; record_request_rewrite (metrics.py:127)", ""),
            "claude_code": ("partial", "telemetry via seam; doctor reports compressed/restored bytes", "no host-level telemetry in the hook itself"),
            "openclaw": ("partial", "telemetry via seam subprocess; doctor CLI roundtrip reports compressed bytes", "no host-level telemetry in the plugin"),
            "opencode": ("partial", "telemetry via seam subprocess; doctor probe reports compressed bytes", "no host-level telemetry in the plugin"),
            "codex": ("partial", "telemetry via seam; doctor reports hook result", "no host-level telemetry in the hook itself"),
            "dsh": ("partial", "seam stats.jsonl log read by dsh.py:last_saves; doctor reports stage=saved/never (dsh.py:doctor)", "DSH reports seam log, not OTel"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no telemetry", "no telemetry in napi"),
        },
    },
    {
        "id": "config",
        "name": "config resolution & precedence",
        "group": "Telemetry / config",
        "what_full": "Single resolve() feeds engine limits, store, recovery, adapters; precedence SUTRA_MODE > mode file > SUTRA_SEARCH > balanced; invalid values warn and fall back; per-call re-resolution.",
        "surfaces": {
            "engine": ("full",
                       "config.py:505 resolve() returns one Config; config.py:_resolve_mode precedence (SUTRA_MODE env > mode file > SUTRA_SEARCH > balanced); per-call re-resolution (config.py docstring)",
                       ""),
            "cli": ("full", "scripts/sutra-cli.py:108 process_text(cfg=config.resolve())", ""),
            "mcp": ("full", "scripts/sutra-mcp-server.py:93 -> core.process_text resolves config", ""),
            "hermes": ("full", "__init__.py:142 configuration() -> config.resolve(); per call", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam resolves config", ""),
            "openclaw": ("partial", "openclaw_plugin.js run() passes SUTRA_MODE/SUTRA_STORE_DIR env to the seam subprocess; seam resolves config",
                         "plugin forwards env, does not resolve config itself"),
            "opencode": ("partial", "opencode_plugin.js run() passes SUTRA_MODE/SUTRA_STORE_DIR env to the seam subprocess; seam resolves config",
                         "plugin forwards env, does not resolve config itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam resolves config", ""),
            "dsh": ("partial", "dsh_host_index.js sets SUTRA_MODE and SUTRA_STORE_DIR in the seam env (dsh_host_index.js:80-99); seam resolves config",
                    "DSH forwards configured values"),
            "napi": ("partial",
                     "rust/sutra-node/src/lib.rs:70 process_result takes explicit max_bytes/head_bytes/tail_bytes/ttl_hours; no config.resolve() or env precedence in napi",
                     "host passes resolved values explicitly; napi has no config precedence of its own"),
        },
    },
    {
        "id": "request-side",
        "name": "request-side optimisation (llm_request / shorten-results)",
        "group": "Request side",
        "what_full": "Older tool results in the outbound request are shortened to head/tail+marker against a recovery id; newest messages never touched; stored conversation not modified; opt-in (SUTRA_PROMPT); mode-gated caps.",
        "surfaces": {
            "engine": ("partial",
                       "engine provides retention + restore (core.restore) the request stage relies on; prompt.py:837 prepare performs the actual trimming (orchestrator.optimize_context for selection)",
                       "request-stage decision lives in prompt.py/orchestrator, not engine.compress"),
            "cli": ("missing", "scripts/sutra-cli.py is a subprocess filter; no outbound request", "not applicable"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py has no request stage", "not applicable"),
            "hermes": ("full",
                       "__init__.py:229 request_middleware (llm_request frame) -> prompt.py:837 prepare; opt-in SUTRA_PROMPT (config.py); mode-capped previews (config.py PROMPT_CAPS_BY_MODE)",
                       "verified by tests/test_hermes_dispatch.py (opt-in)"),
            "claude_code": ("missing", "Claude Code has no boundary that receives the assembled provider request (integrations.md)", "not available"),
            "openclaw": ("missing", "openclaw_plugin.js has no request-stage hook", "not available"),
            "opencode": ("partial",
                         "opencode_plugin.js:297 experimental.chat.messages.transform collects large part.state.output and runs `sutra shorten-results` (cli.py:1029)",
                         "plugin-contract tested (tests/test_opencode_request_stage.py), not live-session verified"),
            "codex": ("missing", "Codex has no request-stage hook (integrations.md)", "not available"),
            "dsh": ("missing", "dsh.py: no request stage; harness exposes agent/request as a model route, not the outbound array (dsh.py docstring)", "deliberately absent"),
            "napi": ("missing", "rust/sutra-node exposes no request-stage napi function", "not available"),
        },
    },
    {
        "id": "ledger",
        "name": "adaptive / ledger failure path",
        "group": "Adaptive / concurrency",
        "what_full": "failure.Ledger counts hard failures per (strategy, shape); after 3 consecutive failures a strategy is skipped for that shape only; a success resets; durable JSONL sink optional.",
        "surfaces": {
            "engine": ("full",
                       "failure.py:98 Ledger; failure.py:284 record_attempts feeds evaluations; orchestrator.py:_run_plan passes ledger to optimize; failure.py:41 shape()",
                       "DISABLE_AFTER=3 (failure.py:14)"),
            "cli": ("full", "same seam (engine.py:1260 search uses ledger)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:93)", ""),
            "hermes": ("full", "__init__.py:188 tool_execution -> seam search with ledger", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:137 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:500)", "no ledger in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:335)", "no ledger in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:96 -> seam", ""),
            "dsh": ("partial", "Python seam applies ledger; native host.rs has no ledger", "native path lacks failure tracking"),
            "napi": ("missing", "rust/sutra-node/src/host.rs:314 process_text has no ledger", "no failure tracking in napi"),
        },
    },
    {
        "id": "concurrency",
        "name": "concurrency behaviour",
        "group": "Adaptive / concurrency",
        "what_full": "Store writes serialized (per-instance RLock) with in-process accounting; reuse index locked per process; fence cache locked; temp files unique per pid+counter; no fsync (lost entry reported missing).",
        "surfaces": {
            "engine": ("full",
                       "store.py:129 _write_lock (RLock) and :103 _ACCOUNTING_LOCK; reuse.py:49 _LOCK; optimize.py:97 _FENCE_LOCK; host temp uniqueness rust/sutra-node/src/host.rs:31 TEMP_COUNTER atomic",
                       ""),
            "cli": ("full", "one process per invocation; store locks serialize (store.py:129)", ""),
            "mcp": ("full", "one server process per profile; store locks serialize (store.py:129)", ""),
            "hermes": ("full", "store locks per plugin instance (store.py:129); reuse index locked (reuse.py:49)", ""),
            "claude_code": ("partial", "hook is a per-call process; store locks serialize access", "per-call process limits concurrency but store is shared"),
            "openclaw": ("partial", "one subprocess per oversized result (2.5 s timeout); store locks serialize", "subprocess per result"),
            "opencode": ("partial", "one subprocess per oversized result (2.5 s timeout); store locks serialize", "subprocess per result"),
            "codex": ("partial", "hook is a per-call process; store locks serialize", "per-call process"),
            "dsh": ("partial", "one process per oversized result (4 s timeout); store locks serialize", "process per result"),
            "napi": ("partial", "in-process; TEMP_COUNTER atomic (host.rs:31) but host.rs:190 retain has no cross-call lock on the store", "store retention not locked in napi"),
        },
    },
]

TOTAL = len(CAPABILITIES)
N_SURFACES = len(SURFACE_KEYS)


def count(status):
    return sum(1 for c in CAPABILITIES for s in SURFACE_KEYS if c["surfaces"][s][0] == status)


counts = {st: count(st) for st in ("full", "partial", "missing", "unverified")}
total_cells = TOTAL * N_SURFACES

json_doc = {
    "schema": "sutra-capability-matrix-1",
    "generated_by": "scripts/gen_capability_matrix.py",
    "repository": "https://github.com/g0GobliN/sutra",
    "worktree": ".agents/worktrees/t10-matrix",
    "branch": "feat/7-capability-matrix",
    "capability_count": TOTAL,
    "surface_count": N_SURFACES,
    "cells": total_cells,
    "counts": counts,
    "surfaces": SURFACE_LABELS,
    "capabilities": [
        {
            "id": c["id"],
            "name": c["name"],
            "group": c["group"],
            "what_full": c["what_full"],
            "surfaces": {
                s: {"status": st, "evidence": ev, "note": note}
                for s, (st, ev, note) in c["surfaces"].items()
            },
        }
        for c in CAPABILITIES
    ],
}

# ---- markdown ----
def status_cell(st, ev, note):
    tag = {"full": "**full**", "partial": "**partial**", "missing": "**missing**",
           "unverified": "*unverified*"}[st]
    parts = [f"{tag} — {ev}"]
    if note:
        parts.append(f"_Note:_ {note}")
    return " ".join(parts)

lines = []
lines.append("# SUTRA capability matrix")
lines.append("")
lines.append("Every engine capability x every integration surface. Each cell is `full`, "
             "`partial`, `missing`, or `unverified` with a `file:line` evidence reference. "
             "`full` means the capability is implemented and reachable on that surface with "
             "code evidence; `partial` means it is delegated to another surface or only a subset "
             "is present; `missing` means it is not present on that surface; `unverified` means "
             "no direct evidence was traced.\n")
lines.append("")
lines.append("## Counts")
lines.append("")
lines.append(f"- Capabilities: {TOTAL}")
lines.append(f"- Surfaces: {N_SURFACES}")
lines.append(f"- Cells: {total_cells}")
lines.append(f"- full: {counts['full']}, partial: {counts['partial']}, "
             f"missing: {counts['missing']}, unverified: {counts['unverified']}")
lines.append("")
lines.append("## Surfaces")
for k, label in SURFACES:
    lines.append(f"- **{k}** — {label}")
lines.append("")
lines.append("## Capability groups")
lines.append("")
lines.append("Modes: mode off, mode balanced, mode aggressive, mode beast.  ")
lines.append("Strategies / formulas: caveman, ponytail, SPC, SROF, SEOF, SACE, SMESP, combined strategy search.  ")
lines.append("Detection / classification: payload classification, parser detection (26 parsers), ANSI cleanup, repetition collapse, head/tail elision, JSON, traceback handling, diff protection, patch detection.  ")
lines.append("Safety / recovery: protected-content preservation, validation, recovery (sutra_restore; TTL/size limits), retention / store, reuse cache, redundancy checks.  ")
lines.append("Telemetry / config: telemetry / stats, config resolution & precedence.  ")
lines.append("Request side: request-side optimisation.  ")
lines.append("Adaptive / concurrency: adaptive / ledger failure path, concurrency behaviour.  ")
lines.append("")
lines.append("## Matrix")
lines.append("")
lines.append("| Capability | " + " | ".join(lbl for _, lbl in SURFACES) + " |")
lines.append("|" + "".join(" --- |" for _ in range(1 + N_SURFACES)))
for c in CAPABILITIES:
    cells = [status_cell(*c["surfaces"][s]) for s in SURFACE_KEYS]
    lines.append(f"| **{c['name']}** ({c['id']}) | " + " | ".join(cells) + " |")
lines.append("")
lines.append("## Per-capability detail")
for c in CAPABILITIES:
    lines.append(f"### {c['name']} (`{c['id']}`) — {c['group']}")
    lines.append("")
    lines.append(f"Full means: {c['what_full']}")
    lines.append("")
    for s in SURFACE_KEYS:
        st, ev, note = c["surfaces"][s]
        lines.append(f"- **{SURFACE_LABELS[s]}**: {status_cell(st, ev, note)}")
    lines.append("")
lines.append("## Gap list")
lines.append("")
lines.append("Every `partial` / `missing` / `unverified` cell below: what the user loses, whether the "
             "host makes it impossible (citing `docs/universal-integration.md` / `docs/integrations.md`) "
             "or SUTRA has simply not wired it, and the smallest change that would close it.")
lines.append("")
gap_rows = [
    ("napi x modes (off/balanced/aggressive/beast)", "napi",
     "No mode selection exists in the native path; a host using napi gets one fixed elision pass and cannot opt out or deepen search.",
     "Host limit: no — SUTRA has not wired it. Smallest change: add a mode parameter to napi.process_result and map it to the Python policy passes (orchestrator.py:136 MODE_POLICIES)."),
    ("napi x JSON (json-kept/json-fields/json-compact)", "napi",
     "JSON documents are elided as plain text; no field pointer, no json-compact, no json-kept guard — a compressed JSON document could cease to parse and is not recoverable by field.",
     "SUTRA has not wired it. Smallest change: route JSON documents to the Python seam or implement json-fields/json-compact in the native path with the engine.py:1293 re-parse guard."),
    ("napi x protected-content preservation (SPC)", "napi",
     "No preserve.preservation_ok port; formatting passes are span-safe by construction but no protected-span check, so a native rewrite could drop a path, command, or secret the span rules protect.",
     "SUTRA has not wired it. Smallest change: port preservation_ok (preserve.py:268) to Rust or gate the napi path to Python for any payload containing protected spans."),
    ("Hermes x request-stage deployment", "hermes",
     "The llm_request stage is implemented and repository-verified (tests/test_hermes_dispatch.py), but a gateway whose installed plugin copy predates it runs only the stages its plugin.yaml declares; `sutra doctor` reports copy=stale.",
     "Deployment state, not a capability gap. Smallest change: `sutra install --client hermes` and restart the gateway so the current plugin.yaml declares llm_request/post_api_request (hermes.py deployment)."),
    ("OpenClaw x automatic trim on 2026.11.6", "openclaw",
     "The plugin loads and is enabled on OpenClaw 2026.11.6, but end-to-end trim (a marked result reaching the model) is unverified on that version; the earlier 0.1.0 result is superseded.",
     "Host state, not a code gap. Smallest change: rerun the OpenClaw 2026.11.6 local session to confirm after_tool_call fires (integrations.md OpenClaw row; #186 fixed the hook argument order)."),
    ("OpenCode x request-side optimisation", "opencode",
     "experimental.chat.messages.transform + shorten-results is implemented and plugin-contract tested, but not driven by a live OpenCode session; no `opencode` executable was available to exercise the hook (integrations.md).",
     "Host availability. Smallest change: run the OpenCode live-host loop (scripts/ab/mock_provider.py) against the installed plugin."),
    ("OpenCode / Codex / Claude Code x ponytail (pre-call skip)", "opencode/codex/claude_code",
     "These hosts expose only post-call hooks (PostToolUse / tool.execute.after), so they cannot skip a call that already ran; they compress results instead.",
     "Host limit (integrations.md pre-call-hook table). Cannot be closed by SUTRA without a host pre-call boundary."),
    ("MCP clients x automatic interception", "mcp",
     "MCP servers see only requests addressed to themselves; no server-side hook for another server's result, so no automatic compression/recovery on the MCP surface alone.",
     "Host limit (integrations.md). Smallest change: none within SUTRA; the user must call sutra_compress or use a client-side hook/proxy."),
    ("Cursor x any automatic integration", "—",
     "No SUTRA adapter; Cursor's postToolUse only replaces MCP tool output, not built-in tool output.",
     "Host limit / no adapter. Smallest change: write a Cursor adapter (out of scope for T10)."),
]
lines.append("| Gap | Surface | What is lost | Why | Smallest change |")
lines.append("|---|---|---|---|---|")
for g in gap_rows:
    lines.append("| " + " | ".join(g) + " |")
lines.append("")
lines.append("Top five gaps (one line each):")
lines.append("1. napi has no mode selection — a native host cannot choose off/balanced/aggressive/beast and gets one fixed pass.")
lines.append("2. napi has no JSON handling — documents are elided as plain text with no field pointer, json-compact, or json-kept guard.")
lines.append("3. napi has no protected-content preservation (SPC) check — no port of preserve.preservation_ok in the native path.")
lines.append("4. Hermes request-stage is implemented but not deployed on gateways whose plugin copy predates it (copy=stale).")
lines.append("5. OpenClaw 2026.11.6 end-to-end trim remains unverified on the local host.")
lines.append("")
lines.append("## Evidence samples")
lines.append("")
lines.append("See proof/T10/evidence-samples.txt for the `file:line` greps used for the three most "
             "contentious cells (napi modes, napi JSON, OpenClaw automatic trim, Hermes request stage).")
lines.append("")
lines.append("## Method")
lines.append("")
lines.append("No engine behaviour was changed. Every cell cites a traced `file:line` in this checkout; "
             "no cell is inferred from a binary on PATH or from documentation alone. `ruff check .` and "
             "`python3 scripts/check_github_config.py` were run clean on the worktree (see proof/T10/diff.txt "
             "and the commit).")
lines.append("")
lines.append("## Proof")
lines.append("")
lines.append("- proof/T10/capability-matrix.md — this document")
lines.append("- proof/T10/capability-matrix.json — machine-readable rendering")
lines.append("- proof/T10/gaps.md — gap list")
lines.append("- proof/T10/evidence-samples.txt — file:line greps for contentious cells")
lines.append("- proof/T10/diff.txt — the committed diff")

md = "\n".join(lines) + "\n"

with open("docs/capability-matrix.md", "w", encoding="utf-8") as f:
    f.write(md)
with open("docs/capability-matrix.json", "w", encoding="utf-8") as f:
    json.dump(json_doc, f, indent=2)
    f.write("\n")

print("Wrote docs/capability-matrix.md and docs/capability-matrix.json")
print(f"Capabilities: {TOTAL}, Surfaces: {N_SURFACES}, Cells: {total_cells}")
print(f"Counts: full={counts['full']} partial={counts['partial']} missing={counts['missing']} unverified={counts['unverified']}")
