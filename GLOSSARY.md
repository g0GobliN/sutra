# Glossary

Domain terms used across SUTRA's code, documentation and adapters.

- **Adapter** — host-specific glue that translates a host's hook, middleware or
  CLI protocol into calls to the shared core and translates the result back. An
  adapter never decides compression or optimization policy.
- **Engine** — the deterministic tool-result layer that classifies a payload,
  selects a parser or compression path, validates preservation and produces a
  rewritten result plus statistics.
- **Marker** — the `[sutra: ...]` line embedded in a rewritten result that names
  what was omitted, the recovery id when one exists, and how to restore it.
- **Mode** — the single optimization setting: `off`, `balanced` (default),
  `aggressive` or `beast`. Each mode selects one immutable `ModePolicy` profile
  covering optimizer search, request trimming, adaptive result caps, agent
  policy guidance and enhanced parsers.
- **Preservation** — the exact protected-span check that every candidate must
  pass before it can replace bytes (paths, URLs, identifiers, numbers,
  negations, error/security terms, code fences and format rules).
- **Policy** — bounded efficiency guidance injected into a host's session
  prompt. Its level follows the mode (`off`, `balanced`, `aggressive`) and can
  be overridden explicitly in active modes with `SUTRA_POLICY`.
- **Recovery** — retrieving omitted bytes by recovery id through
  `sutra_restore`, bounded by response size, matching lines and session
  ownership.
- **Reuse / replay** — returning a previously stored result or marking an exact
  repeat instead of repeating work or bytes. Reuse is bounded by tool class,
  dependency stamps, session and TTL; mandatory checks are never reused.
- **Request stage** — the outbound-request trimming path (Hermes `llm_request`
  middleware and the OpenCode `shorten-results` seam) that shortens older
  recoverable tool results in a copy of the request. It is mode-enabled in
  active modes and disabled in `off`, with explicit `SUTRA_PROMPT=0` override.
- **Seam** — the host-agnostic Python boundary (`core.process_text`,
  `core.process_result`, `core.restore`, configuration resolution) that every
  adapter and integration routes through so behaviour is shared and adapters
  stay thin.
