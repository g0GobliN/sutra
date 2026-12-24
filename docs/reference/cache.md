# Cache layers, metadata and economics

A cache can sit in five places between a tool result and a reader. This page
states which of them SUTRA owns, what each keys on, what invalidates it, and the
arithmetic a caller can use before trusting one. The distinction that matters most: a
**provider prompt cache** is not the **local result cache**, and money is only
saved by the first when the provider reports cached input tokens.

## The five layers

| Layer | Status | Stores | Keyed by | Invalidated by |
|---|---|---|---|---|
| Local result | **implemented** (`store.py`, `store_crypto.py`, `reuse.py`) | encrypted originals keyed by SHA-256 | content hash | TTL, size caps, content mismatch, delete, key loss |
| Context | library only (`context.py`) | nothing automatically | item ids and hashes | dependency snapshot |
| Tool result | **implemented where a pre-dispatch frame exists** (`replay.py`) | read-only tool results, served by the Hermes `tool_execution` middleware | call fingerprint plus a hash/mtime/size stamp of every file named | changed dependency, expiry, session end, size caps |
| Provider prompt | **observed and prefix-stabilized** (`providers.py`, `cache_state.py`) | the provider keeps the prefix; SUTRA keeps an in-memory snapshot of the prefix it last sent | provider-specific prefix; the SUTRA ledger is keyed by `(namespace, provider, model, session_id)` where namespace covers host, profile, store and proxy upstream | provider policy; cold-miss observation, TTL, raw prefix mismatch, new session/model, config/mode change |
| Semantic | **not implemented** | nothing | would need embeddings | n/a |

Local result cache detail: entries are AES-256-GCM encrypted payloads plus
plaintext metadata (v2) and a sibling keyring file (`sutra-store.key`, `0600`,
override `SUTRA_STORE_KEY_FILE`), capped by count, total stored bytes (including
48 B/entry) and per-entry plaintext bytes, pruned by TTL. A lookup returns `ok`,
`missing`, `expired`, `invalid` or `unavailable` (including missing/invalid
key); it never returns a partial or unauthenticated original. A copied store
without the key cannot be read, while same-user processes and a home copy that
includes the key can decrypt. The full work is documented in
[recovery.md](recovery.md) and [store.md](store.md).

The context layer is available to a host that asks (`sutra context`), but no
shipped adapter hands SUTRA the conversation before the prompt is assembled, so
nothing is selected automatically — see
[integrations.md](../integrations/integrations.md#which-lifecycle-stage-each-adapter-reaches).

The tool-result layer does run automatically, but only where the host exposes a
frame that sees a call before it executes. Hermes is the only one: its
`tool_execution` middleware consults the replay store first and serves the
recorded result when the call is a read-only tool naming regular files whose
hash, mtime and size still match, in the same session, within the TTL. Writes,
commands, tests, lint, type checks, security scans, directory listings and
remote fetches are never served, in any mode, because a directory stamp does not
cover the files inside it and side effects are unobservable. Every other adapter
sees the result after the fact and can only compress it.

The provider prompt cache is observable but not controllable. SUTRA never
decides what a provider caches, so it never counts a provider cache hit as a
SUTRA saving. What it does read is the provider's own usage payload: OpenAI's
`cached_tokens`, Anthropic's `cache_read_input_tokens` and
`cache_creation_input_tokens`, Google's `cachedContentTokenCount`, DeepSeek's
`prompt_cache_hit_tokens`, plus the OpenAI-compatible
`prompt_tokens_details.cached_tokens` shape. Those numbers are priced by
`sutra cost --usage-file` and labelled as provider-reported, never as
estimated. A payload without them leaves the field unavailable rather than
zero.

## Cache-aware request state (in memory)

`cache_state.py` turns that observation into a small bounded in-process
`CacheLedger` so a multi-turn conversation does not keep rewriting the prefix
a provider already cached. Each row is keyed by `(namespace, provider, model,
session_id)` and holds the timestamps, last normalized usage, the raw prefix
digest and the transformed prefix SUTRA last sent. The namespace includes the
host (`hermes` or `proxy`), active profile (`HERMES_HOME`), store directory and
the proxy upstream, so profiles, stores or upstreams sharing one process do not
share ledger rows. Session keys come only from the host's own non-auth fields
(`session_id`, `model`, `provider` in the Hermes payload) or an explicit
allowlist of session headers (`x-opencode-session`, `x-session-id`,
`x-sutra-session`, `x-conversation-id`, `x-thread-id`, `session-id`). The
ledger never reads authorization headers or API keys, never writes to disk,
never logs request content, and fails open on malformed state. Bytes accounting
tracks the frozen snapshot bytes and subtracts them on TTL expiry, invalidation,
cold-miss clearing, eviction and clearing; expired rows are purged from entry
counts on trim, `stats()` and `len()`. It is bounded by
`SUTRA_CACHE_MAX_ENTRIES` (default 64), `SUTRA_CACHE_MAX_BYTES` (default 32 MiB
of frozen snapshots) and `SUTRA_CACHE_TTL_SECONDS` (default 3600; `0` disables
freezing and replay). A request without a known session keeps the previous
behaviour and bypasses the ledger.

When the raw prefix matches the previously sent raw prefix within the TTL,
the optimizer replays the previously sent `system`/`instructions`/`tools` and
message prefix byte-for-byte from the in-memory snapshot and optimizes only
messages appended after it. The savings floor applies to the appended suffix
only: the frozen prefix already passed the floor when it was accepted and its
replay changes none of the sent prefix bytes, so re-applying a whole-request
floor as the conversation grows would refuse a stable prefix and defeat cache
replay. The final replay decision still requires a smaller byte-sized request
and a lower weighted cost. Already-sent messages are not rewritten when they
leave `keep_last`, so a later citation cannot mutate a frozen preview; earlier
recovery markers and their store entries are unchanged, and `cache_control`
blocks inside frozen messages are copied exactly. The first request of a
conversation reports zero cached tokens because no prefix existed yet; its
snapshot is still kept so the next matching request can produce a hit. A
snapshot is refreshed (a new freeze epoch) when a replayed prefix is observed
cold (`cached_tokens == 0`), when the TTL expires, when the session/model/
provider or optimization mode/configuration changes, when the raw prefix no
longer matches, or when freezing is disabled; the next request then gets one
full optimization pass and freezes the new output.

On the loopback HTTP proxy, session headers are client-supplied. A local client
that reuses another session's header value can at most cause state pollution
(warm/cold bookkeeping) for that namespace/provider/model/session row: it
cannot replay another session's content because the exact raw-prefix hash is
the content gate, and the proxy never serves a stored response or discloses
another row's bytes. Do not expose the proxy beyond loopback without adding an
authentication boundary.

The TTL is conservative because providers do not expose a guaranteed cache
lifetime: Anthropic documents a 5-minute default TTL (refreshed on each hit)
and a 1-hour extended TTL, while DeepSeek documents automatic clearing
"usually within a few hours to a few days" with no fixed value. One hour stays
below both windows and can be lowered or disabled by the operator. A provider
that never reports cache buckets cannot confirm a hit, so SUTRA keeps the
snapshot within the TTL rather than inventing a miss or a saving.

The ledger and its frozen prefix are per-process in-memory state. Restarting
the host or the loopback proxy, or running each turn in a fresh subprocess —
for example the OpenCode plugin's short-lived subprocess per tool call or
request stage, or the stateless `sutra optimize-request` CLI — starts with an
empty ledger. Frozen-prefix replay and cache-hit accounting are lost, and the
next request takes a cold full pass that can rewrite a prefix the provider had
already cached. Recovery remains exact: existing markers still restore their
stored originals. For cross-turn prefix replay, keep the requesting process
alive (Hermes `llm_request` in the host process or the loopback proxy).

Freezing stabilizes the prefix; it does not by itself compress newly appended
content. New messages are still optimized under the active `keep_last` window.
Lowering `SUTRA_PROMPT_KEEP_LAST` (for example to `0`) is an explicit
operator trade-off that lets new content be compressed on first send; the
default values stay unchanged until quality evaluation justifies a different
default.

## Entry metadata

`cache.Metadata` carries what an entry needs to be invalidatable:

| Field | Why it is there |
|---|---|
| `input_fingerprint` | identifies the input the entry was built from |
| `provider`, `model` | an answer must never cross providers or models |
| `tool`, `tool_version` | a tool's output format changes between versions |
| `config_version` | a configuration change invalidates derived results |
| `dependencies` (name → stamp) | file and version stamps the result depends on |
| `created`, `expires` | expiry is explicit; `None` means no expiry |
| `validation` | `valid`, `expired`, `invalidated` or `unverified` |

`usable()` is `validation == "valid"` and not expired. `cache_key()` digests all
of the identity fields plus the sorted dependency map, so changing any one of
them produces a different key. Round-trip JSON is provided for storing the
metadata beside an entry.

## Economics

A cache layer is only worth writing when, over `N` reuses:

```
C_write + N * C_read < N * C_miss
N > C_write / (C_miss - C_read)          (when C_miss > C_read)
```

`sutra cache` evaluates that with your own unit — dollars, tokens, seconds —
and never assumes a price:

```console
$ sutra cache --write-cost 10 --read-cost 1 --miss-cost 5 --reuses 3
...
economics: C_write + N*C_read < N*C_miss
  saving per reuse: 4.0
  break-even reuses: 2.5
  net at 3 reuses: 2.0 (worth it: True)
```

If a hit costs at least as much as a miss, `break_even()` returns `None` and
the verdict is `False` for every reuse count: a cache that cannot win is
reported as such rather than being given a flattering number.

## Rules encoded here

- A cache key includes provider, model, tool, tool version, config version and
  dependencies, so no entry can leak across a version or provider change.
- There is no cross-user sharing: metadata has no user identity, and the local
  store is per user.
- Validation state is explicit; an `unverified` entry is not usable.
- Nothing in this module calls a provider or measures a token. It is
  arithmetic and metadata; the measurements live in
  [benchmark.md](../development/benchmark.md), the request-wide
  [hybrid optimizer design](../architecture/hybrid-optimizer-design.md), and the repository
  [eval harness](../development/eval-harness.md).

## Why there is no semantic cache

The fifth layer is deliberately absent, and the reason is not effort. A semantic
cache would serve a stored result because a new request *looks* like the old one.
Similarity is not equivalence: two requests can embed close together and still
differ in a way that changes the answer — a different branch, a different file,
a different flag, one changed word in an instruction. Serving the old answer
then produces a confidently wrong result that no downstream check catches,
because the result arrives looking exactly like a real one.

For a reuse decision to be safe, the following would all have to be true, and
none of them is available today:

| Requirement | Why it is unmet |
|---|---|
| An exactness check after similarity | Needs to prove the two requests are *equivalent*, not close. No local model does that, and a threshold is a probability, not a proof. |
| Dependency equality | The stored entry's file/version/config stamps must still match. That part exists (`cache.Metadata.dependencies`), but it answers "unchanged?", not "same question?". |
| Freshness and session isolation | A near-duplicate match across sessions would leak one user's tool output into another's answer. The local store has no cross-session sharing, and a semantic index would have to prove it does not either. |
| Invalidation on dependency drift | A semantic index cannot invalidate precisely: it stores vectors, not the stamps that would show a file changed. |
| Economics | Without a hit rate, `C_w + N·C_r < N·C_n` cannot be evaluated. An index build also costs on every write, not only on reads. |
| No side effects | A cached *action* is never acceptable. Only read-only results could ever qualify — the same rule `replay.py` already applies. |

What the project does instead, in the order a caller would meet it:

1. `replay.py` reuses a result only when the request is *identical* (canonical
   arguments, session, tool) and every named file's hash, mtime and size still
   match; when uncertain it executes.
2. `redundancy.py` classifies a repeated call so a host can see it; it never
   fabricates a result from a nearby one.
3. `context.py` detects near-duplicate *items* with SimHash/MinHash, and that
   detection only ever **reports** overlap — it never removes an item on the
   strength of a similarity score.

Revisit conditions, all required: an offline, pinned local embedder; exact
verification of the candidate pair after retrieval (not a similarity threshold);
per-entry dependency stamps stored beside the vector; session- and
user-scoped indexes with the same isolation the local store has; measured hit
rate and cost; a labelled "approximate" result shape; and an A/B task evaluation
showing better outcomes with no correctness regression. Until then a repeated
question executes again, which is slower and always right.
