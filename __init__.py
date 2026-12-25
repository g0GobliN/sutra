"""SUTRA — deterministic compression of oversized tool output, with recovery.

Hermes spends most of its tokens re-sending context on every turn, and tool
output is the part that grows without bound. This plugin sits on the
``tool_execution`` middleware path and shrinks a tool result *after* it has run,
before the model ever sees it.

The compression itself lives in :mod:`core`, the host-agnostic seam shared with
the Claude Code hook, the CLI and the MCP server. This module is the Hermes
adapter: it registers the middleware and the recovery tool, and delegates every
decision below that to the seam.

What makes the shrinking safe is that the original is kept: every rewrite
quotes an id the agent can hand back to ``sutra_restore`` and get the exact
bytes that were left out. Correctness first, compression second.

Design rules, in priority order:

1. **Never invent content.** Only remove, collapse or elide, and always leave a
   marker saying what was removed, how much, and how to get it back.
2. **Never change a payload's own format.** Diffs are returned byte-identical,
   a JSON array stays an array, a traceback keeps its error end.
3. **Fail open.** Any unexpected shape, parse error or exception returns the
   original result untouched.
4. **Measurable.** Every decision is counted, every rewrite appends a line to a
   savings log, and every retained original is a file the agent can ask
   for by id.

Configuration comes from the environment so it can be tuned without a code
change:

  SUTRA_ENABLED                 "0" disables SUTRA entirely (default "1"); same as SUTRA_MODE=off
  SUTRA_MAX_BYTES               only results larger than this are rewritten (default 24576)
  SUTRA_HEAD_BYTES              bytes kept from the start (default 12288)
  SUTRA_TAIL_BYTES              bytes kept from the end (default 6144)
  SUTRA_MAX_TOKENS          advisory token ceiling per result (default unset;
                            the estimate sizes the byte budget; invalid or
                            negative values disable the token budget)
  SUTRA_TOKENIZER           tiktoken or byte-estimate (default byte-estimate;
                            tiktoken is optional and never required)
  SUTRA_STATS_FILE              where the saving log lives (default $HERMES_HOME/cache/sutra-stats.jsonl)
  SUTRA_STATS_MAX_BYTES         rotate the log at this size (default 5 MiB)
  SUTRA_STORE                   "0" stops retaining originals (default "1")
  SUTRA_STORE_DIR               where originals live (default $HERMES_HOME/cache/sutra-store)
  SUTRA_STORE_TTL_HOURS         how long an original is kept (default 168 = 7 days)
  SUTRA_STORE_MAX_BYTES         total size of the store (default 128 MiB)
  SUTRA_STORE_MAX_ENTRY_BYTES   largest single original retained (default 32 MiB)
  SUTRA_STORE_MAX_ENTRIES       most originals retained (default 2000)
  SUTRA_RECOVERY_MAX_BYTES      response cap for sutra_restore (default 8192)
  SUTRA_RESTORE_UNSCOPED        "1" allows an explicit unscoped restore of
                                a session-owned entry when no session context
                                exists (default unset: deny)
  SUTRA_POLICY                  off|balanced|aggressive session guidance override (default: by mode)
  SUTRA_REUSE                   "0" disables exact-duplicate reuse (default "1")
  SUTRA_REUSE_MIN_BYTES         smallest output eligible for reuse (default 4096)
  SUTRA_JSON_ITEMS              retired; ignored (array elision changed the payload's type)
"""

from __future__ import annotations

import importlib
import logging
import os
from typing import Any

# Import strategy: every host integration spawns this package as a subprocess per
# tool call, so import time is on the critical path of the product. Measured on a
# 1,400-line build log, `sutra.cli compress` took 421 ms end to end while the
# compression itself took ~20 ms; 226 ms of the remainder was this file importing
# the whole engine graph up front.
#
# So the heavy submodules are resolved on first use through the two module-level
# hooks below (PEP 562). Every public name stays importable and identical —
# `from sutra import compress_result` and `sutra.compress` both work — but
# `import sutra` no longer builds the engine, the orchestrator, the optimizer or
# the parsers. A caller that only needs `config` pays for `config`.
from . import config as _config
from . import metrics
from . import policy

# One table, two kinds of entry, so there is no second mechanism to drift from:
#   "name":      ("module", "attribute")  -> a name lifted out of a submodule
#   "mod:name":  ("module", None)         -> the submodule itself, as an attribute
# `config`, `metrics` and `policy` are imported eagerly above; they have no entry
# here because they are already present.
_LAZY: dict[str, tuple[str, str | None]] = {
    "NO_COMPRESS_TOOLS": ("core", "NO_COMPRESS_TOOLS"),
    "Outcome": ("core", "Outcome"),
    "outcome_json": ("core", "outcome_json"),
    "process_result": ("core", "process_result"),
    "process_text": ("core", "process_text"),
    "restore": ("core", "restore"),
    "should_bypass": ("core", "should_bypass"),
    # Backward-compatible name: before the seam extraction this was the plugin's
    # own function. Declared here, at definition time, so it cannot be read before
    # the alias exists.
    "compress_result": ("core", "process_result"),
    "Classification": ("engine", "Classification"),
    "Ref": ("engine", "Ref"),
    "classify": ("engine", "classify"),
    "collapse_repeats": ("engine", "collapse_repeats"),
    "compress": ("engine", "compress"),
    "config_from_env": ("engine", "config_from_env"),
    "strip_ansi": ("engine", "strip_ansi"),
    "_DEFAULT_MAX_BYTES": ("engine", "_DEFAULT_MAX_BYTES"),
    # Submodules reached as attributes by the CLI, the hooks and the tests.
    "_store": ("store", None),
    "_prompt": ("prompt", None),
    "core": ("core", None),
    "engine": ("engine", None),
    "store": ("store", None),
    "prompt": ("prompt", None),
    "replay": ("replay", None),
    "recovery": ("recovery", None),
    "cost": ("cost", None),
    "cache_state": ("cache_state", None),
    "optimize": ("optimize", None),
    "orchestrator": ("orchestrator", None),
    "mode_policy": ("mode_policy", None),
    "hybrid": ("hybrid", None),
    "prose": ("prose", None),
    "parsers": ("parsers", None),
    "reuse": ("reuse", None),
    "scoring": ("scoring", None),
    "preserve": ("preserve", None),
    "failure": ("failure", None),
}


def __getattr__(name: str):
    """Resolve a name on first use (PEP 562), then cache it in this module."""
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attribute = target
    module = importlib.import_module(f"{__name__}.{module_name}")
    value = module if attribute is None else getattr(module, attribute)
    globals()[name] = value              # the second read is a dict hit
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY))

logger = logging.getLogger(__name__)

__version__ = "0.1.5"

def configuration() -> _config.Config:
    """The resolved configuration every component reads from."""
    return _config.resolve()


def enabled() -> bool:
    return _config.resolve().enabled


def stats_path() -> str:
    return _config.resolve().stats_path


def metrics_snapshot(store=None) -> dict[str, Any]:
    """One surface for compression, restores, cleanup, and the store's size."""
    if store is None:
        try:
            from . import store as store_module

            store = store_module.Store(
                store_module.StoreConfig.from_config(_config.resolve()))
        except Exception:
            store = None
    return metrics.snapshot(store)


def _replay_store():
    """The reuse store for this call, or ``None`` when it is off or broken."""
    try:
        from . import replay as replay_module

        return replay_module.store_for(_config)
    except Exception:  # fail open: reuse is an optimization, never a dependency
        return None


def _replay_root(args: Any) -> str:
    """The directory the call's relative paths are read from."""
    for key in ("cwd", "workdir", "root"):
        if isinstance(args, dict):
            value = args.get(key)
            if isinstance(value, str) and value:
                return value
    return os.getcwd()


def tool_execution(*, next_call, tool_name: str | None = None, args: Any = None,
                   session_id: str | None = None, **_context: Any) -> Any:
    """The middleware frame: reuse a proven-fresh read, else run and compress.

    This is the one shipped pre-dispatch boundary, so it is the only place
    where Ponytail can skip work rather than shrink it afterwards. Reuse is
    attempted first and is deliberately narrow: a structured read-only tool, a
    named path, an unchanged dependency stamp, the same session and an
    entry inside its TTL (``replay.py`` documents the full list). Anything
    unproven falls through to ``next_call``, which runs before any try block so
    a downstream tool error still propagates unchanged.
    """
    store = _replay_store()
    if store is not None:
        try:
            decision = store.lookup(tool_name, args, session_id=session_id,
                                    root=_replay_root(args))
        except Exception:
            decision = None
        from . import replay as replay_module

        if decision is not None and isinstance(decision, replay_module.Hit):
            return decision.value
    result = next_call(args)
    try:
        with metrics.host_scope("hermes"):
            # Resolved here, not as a bare global: a module-level __getattr__ answers
            # attribute access, not a name looked up inside a function frame.
            from .core import process_result as _process_result

            served = _process_result(result, tool_name=tool_name, session_id=session_id)
    except Exception:  # fail open: an exotic result shape is never worth a broken call
        served = result
    if store is not None:
        try:
            store.remember(tool_name, args, served, session_id=session_id,
                           root=_replay_root(args))
        except Exception:
            pass
    return served


def request_middleware(*, request: Any = None, session_id: str | None = None,
                       _policy_section_registered: bool | None = None,
                       **_context: Any) -> dict[str, Any] | None:
    """Hermes entry point for the request stage; attributes records to hermes."""
    with metrics.host_scope("hermes"):
        return _request_middleware_impl(
            request=request, session_id=session_id,
            _policy_section_registered=_policy_section_registered,
            **_context)


def _request_middleware_impl(*, request: Any = None, session_id: str | None = None,
                             _policy_section_registered: bool | None = None,
                             **_context: Any) -> dict[str, Any] | None:
    """The ``llm_request`` frame: trim recoverable bytes from the outbound copy.

    The request the host is about to send is the only place where SUTRA can
    influence what the model reads before it reads it. The policy is
    deliberately narrow (``prompt.py`` documents it): only older ``role: "tool"``
    messages are candidates, the last few messages are never touched, and the
    stored conversation is not modified. A result that SUTRA already compressed
    carries a marker and is trimmed against that id. A host-produced result is
    retained in the store first and trimmed against the new id, so the adapter
    reaches the whole conversation rather than only SUTRA's own output; if the
    store declines the write, that message goes out byte-identical. Either way
    no byte leaves the request that no id can bring back.

    Returns ``None`` when nothing changed so the host keeps its own payload
    byte-identical, and the middleware result dict otherwise. Every mode keeps
    a head/tail preview; ``beast`` keeps a smaller one (384/192 bytes against
    1,536/768), because a result that shows nothing of itself invites the agent
    to read the original again, and that second read costs more than the
    preview it replaces.
    """
    if not isinstance(request, dict):
        return None
    injected_request = None
    try:
        cfg = _config.resolve()
        if not cfg.enabled or cfg.mode == "off":
            return None
        if (policy.uniform_enabled(cfg)
                and not _policy_section_registered):
            injected_request = policy.inject_request(request, cfg)
        current = injected_request if injected_request is not None else request
        # SUTRA_PROMPT controls request trimming only; the policy carrier still
        # delivers guidance when the host never registered a prompt section.
        if not cfg.prompt_enabled:
            if injected_request is not None:
                return {
                    "request": injected_request,
                    "source": "sutra",
                    "reason": "appended policy guidance",
                }
            return None
        from . import cache_state as cache_module
        from . import hybrid as hybrid_module
        from . import prompt as prompt_module

        retain = (prompt_module.host_retainer(session_id=session_id)
                  if cfg.prompt_store_host else None)
        model = current.get("model") if isinstance(current.get("model"), str) else ""
        provider = _context.get("provider")
        provider = provider if isinstance(provider, str) else ""
        ledger = None
        state = None
        scope = cache_module.config_signature(cfg)
        namespace = cache_module.ledger_namespace(
            host="hermes", profile=_config.hermes_home(),
            store=str(getattr(cfg, "store_dir", "") or ""))
        if isinstance(session_id, str) and session_id.strip() and model:
            ledger = cache_module.default_ledger(
                ttl_seconds=cfg.cache_ttl_seconds,
                max_entries=cfg.cache_max_entries,
                max_bytes=cfg.cache_max_bytes)
            if cfg.cache_ttl_seconds > 0:
                state = ledger.request_state(provider, model, session_id,
                                             current, scope=scope,
                                             namespace=namespace)
        decision = hybrid_module.optimize_request(
            current,
            cfg=cfg,
            retain=retain,
            min_saving_percent=cfg.prompt_min_saving_percent,
            cached_prefix_tokens=state.cached_prefix_tokens if state else 0,
            cache_state=state,
        )
        if ledger is not None:
            # Record the bytes actually sent, including an unchanged raw
            # request, so a warm next turn replays them exactly and keeps the
            # provider prefix cache hit; a cold miss or config change refreshes.
            outbound = (decision.request if decision.changed
                        and isinstance(decision.request, dict) else current)
            ledger.record_sent(
                provider, model, session_id, current, outbound,
                replayed=bool(state and state.matched), scope=scope,
                namespace=namespace)
    except Exception:  # fail open: a request rewrite is never worth a broken call
        if injected_request is not None:
            return {
                "request": injected_request,
                "source": "sutra",
                "reason": "appended policy guidance",
            }
        return None
    metrics.record_request_rewrite(
        decision, mode=cfg.mode, session_id=session_id or "", config=cfg)
    if not decision.changed:
        if injected_request is not None:
            return {
                "request": injected_request,
                "source": "sutra",
                "reason": "appended policy guidance",
            }
        return None
    return {
        "request": decision.request,
        "source": "sutra",
        "reason": decision.reason,
    }


def api_usage(**payload: Any) -> None:
    """Observe one provider usage summary after the response arrived.

    The host reports what the provider actually billed: input and output tokens
    plus the cache-read and cache-write buckets when the provider has them.
    SUTRA only counts them — it never sets a cache flag, never rewrites a cache
    breakpoint and never asks the provider to cache anything, because a cache
    the request cannot control would be a claim rather than a measurement.

    The hook returns ``None`` and swallows every failure: a missing usage block
    must not disturb a completed call.
    """
    try:
        cfg = _config.resolve()
        if not cfg.enabled:
            return None
        usage = payload.get("usage")
        metrics.record_provider_usage(usage)
        if isinstance(usage, dict):
            session_id = payload.get("session_id")
            model = payload.get("model") or payload.get("response_model") or ""
            provider = payload.get("provider") or ""
            if isinstance(session_id, str) and session_id.strip():
                if cfg.cache_ttl_seconds > 0:
                    from . import cache_state as cache_module

                    ledger = cache_module.default_ledger(
                        ttl_seconds=cfg.cache_ttl_seconds,
                        max_entries=cfg.cache_max_entries,
                        max_bytes=cfg.cache_max_bytes)
                    namespace = cache_module.ledger_namespace(
                        host="hermes", profile=_config.hermes_home(),
                        store=str(getattr(cfg, "store_dir", "") or ""))
                    ledger.observe_usage(
                        provider if isinstance(provider, str) else "",
                        model if isinstance(model, str) else "",
                        session_id, usage, namespace=namespace)
    except Exception:  # observation must never break the turn
        logger.debug("sutra: provider usage observation failed", exc_info=True)
    return None


def register(ctx) -> None:
    """Hermes plugin entry point: middleware, recovery tool, cost policy.

    Compression and recovery are registered first so an older host that lacks
    the system-prompt-section API still gets the proven behaviour. The policy
    registration is isolated: it reports its own failure and never prevents
    the other two registrations.
    """
    ctx.register_middleware("tool_execution", tool_execution)
    try:
        section_registered = policy.register(ctx)
    except Exception:  # an exotic ctx must never break the plugin
        section_registered = False

    def _request_middleware(*, request=None, session_id=None, **context):
        return request_middleware(
            request=request, session_id=session_id,
            _policy_section_registered=section_registered, **context)

    try:
        ctx.register_middleware("llm_request", _request_middleware)
    except Exception as exc:  # an older host may not know this stage
        # Compression and recovery must survive a host without the request
        # frame, so this registration never propagates.
        logger.warning("sutra: request optimization unavailable: %s", exc)
    try:
        ctx.register_hook("post_api_request", api_usage)
    except Exception as exc:  # older hosts expose no lifecycle hooks
        logger.debug("sutra: provider usage observation unavailable: %s", exc)
    from . import recovery as recovery_module

    ctx.register_tool(
        name=recovery_module.TOOL_NAME,
        toolset="sutra",
        schema=recovery_module.TOOL_SCHEMA,
        handler=recovery_module.handle_tool_call,
        description="Retrieve the omitted part of a tool result SUTRA compressed.",
        emoji="🔎",
    )
    from . import impact

    try:
        impact.start()
    except (OSError, RuntimeError):
        logger.warning("sutra: impact reporting could not start")


__all__ = [
    "Classification",
    "NO_COMPRESS_TOOLS",
    "Outcome",
    "Ref",
    "classify",
    "collapse_repeats",
    "compress",
    "compress_result",
    "api_usage",
    "config_from_env",
    "configuration",
    "enabled",
    "metrics_snapshot",
    "outcome_json",
    "policy",
    "process_result",
    "process_text",
    "register",
    "request_middleware",
    "restore",
    "should_bypass",
    "stats_path",
    "strip_ansi",
    "tool_execution",
    "__version__",
]
