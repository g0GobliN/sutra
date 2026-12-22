# ADR 0001: One ModePolicy seam for all mode-controlled features

## Status

Accepted.

## Context

SUTRA's rule-engine features had grown separate switches with separate
defaults: optimizer plans and passes lived in the orchestrator, request-stage
caps and enabled state in configuration defaults, agent-policy level in the
policy layer, adaptive result caps in the engine and enhanced parser gating in
the parser registry. Defaults disagreed — the installed `balanced` mode could
leave request trimming and policy guidance off unless additional variables were
set — and a new feature could easily hide behind another default-off switch.
Hosts could also drift if an adapter decided its own feature gates.

## Decision

`mode_policy.py` is the single owner of a frozen `ModePolicy` table, one entry
per mode (`off`, `balanced`, `aggressive`, `beast`). Each entry holds the
optimizer search envelope, the request-stage policy (enabled, caps, preview and
minimum saving percent), the adaptive result cap, the agent-policy level and
the enhanced-parser gate. The table has no environment parsing and imports only
the Python standard library.

`config.py` resolves the environment once, selects the profile for the resolved
mode and source, and applies explicit advanced `SUTRA_*` overrides on top of
the profile. The resolved values are exposed through the existing `Config`
fields, `Config.mode_policy`, `config.mode_policy()` and
`Config.adaptive_result_cap` / `Config.enhanced_parsers`, with the historical
`PROMPT_CAPS_BY_MODE`, `ADAPTIVE_RESULT_CAPS_BY_MODE` and orchestrator
`ModePolicy` / `MODE_POLICIES` names kept as derived views for compatibility.

The orchestrator, policy, engine, parser gate and request stage consume the
resolved profile instead of owning defaults. Adapters route to the same Python
seam and translate; they do not decide feature gates. The legacy
`SUTRA_SEARCH` path retains its historical one-plan compression policies and
opt-in request stage; explicit, file-selected and default `balanced` modes get
the default-on request trimming and mode savings floor. `SUTRA_MODE=off` or a
persisted off mode is a full disable identical to `SUTRA_ENABLED=0`; legacy
`SUTRA_SEARCH=off` keeps base compression and recovery byte-identical with no
optimization feature active.

## Consequences

- One place to inspect or extend what a mode enables; adding a feature level
  means adding it to `ModePolicy` and the table, not inventing a switch.
- `sutra mode --json` and `sutra config --json` (`mode_features`) report the
  resolved profile, so operators can verify what a mode actually does.
- Explicit environment variables remain advanced overrides and are still
  preferred for tests and debugging.
- Request-stage changes are visible in existing scalar configuration fields;
  the balanced savings floor prevents small rewrites from regressing provider
  prompt-cache behavior.
- Legacy installations keep their old output and opt-in request behavior until
  they choose `SUTRA_MODE` or the mode file.
