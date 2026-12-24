# The correctness contract

What SUTRA guarantees for every tool result it touches, what it explicitly does
not guarantee, and which tests enforce each claim. Every statement here describes
verified behavior — code plus the named tests — not intent. Where a guarantee
depends on the host (Hermes), the dependency is named.

Related: [recovery.md](recovery.md) (the retrieval protocol in full),
[semantic-retrieval.md](../architecture/semantic-retrieval.md) (why ranked search is deferred),
[benchmark.md](../development/benchmark.md) (what is measured and what is not),
[SECURITY.md](../../SECURITY.md) (the security model), [../README.md](../../README.md)
(operation and configuration).

## 1. Scope and pass-through

| Guarantee | Enforced by |
|---|---|
| A tool result of any type is returned as the same type. `str` in → `str` out; `dict` in → `dict` out with the same key set; anything else (`None`, numbers, lists, bytes, objects) is returned unchanged. | `test_unknown_result_shapes_pass_through`, `test_json_envelope_keeps_its_top_level_type_and_keys` |
| When Claude Code persists a large Bash/PowerShell result, the hook rewrites only the complete file named by `persistedOutputPath`; a symlink, a size disagreement, a path outside the session's `tool-results` tree, a non-Bash tool, or a decode failure leaves the result untouched. The 30,000-character preview is never stored as an "original". | `test_a_persisted_result_is_compressed_from_the_full_file`, `test_a_persisted_result_that_disagrees_with_its_size_is_left_alone`, `test_a_symlinked_persisted_result_is_never_followed`, `test_a_persisted_path_outside_the_transcript_tree_is_refused`, `test_persisted_metadata_from_a_non_bash_tool_is_not_read` |
| Only the top-level text fields of a dict result are candidates (`output`, `stdout`, `stderr`, `content`, `text`, `result`, `data`); nested structures and unknown keys are never rewritten. | `test_dict_result_compresses_text_fields_only`, `test_nested_dict_text_fields_are_untouched`, `test_non_text_keys_are_untouched` |
| In `off` (`SUTRA_MODE=off` or `SUTRA_ENABLED=0`) every result — small or large — is returned unchanged, with no marker, store write, stats record or request edit; the input object identity is preserved for non-string results. In `balanced`, test- and log-shaped text above the mode's adaptive cap (4,096 B) is trimmed with the same head/tail preview and recovery marker; `aggressive` and `beast` use a lower 2,048 B cap. JSON, diffs, tracebacks and ordinary prose keep the configured threshold. | `test_small_result_untouched`, `test_disabled_returns_result_untouched`, `test_off_is_a_full_disable_identical_to_enabled_zero`, `test_the_result_cap_ladder_saves_more_as_the_mode_deepens`, `test_json_and_diff_stay_untouched_under_the_adaptive_cap`, `test_adaptive_rewrites_restore_byte_for_byte`, `test_long_log_keeps_every_distinct_failure_line_and_restores_exact`, `test_pipeline_keeps_cited_failure_facts_and_frozen_prefix` |
| The pipeline is idempotent: feeding a rewritten result through again changes nothing. | `test_rewritten_output_is_stable_on_a_second_pass`, `test_tabular_is_deterministic_and_idempotent`, `test_report_engine_integration_recovery_and_idempotence` |
| In `off` (`SUTRA_MODE=off` or `SUTRA_ENABLED=0`) the tabular (CSV, TSV, Markdown tables, SQL-style pipe rows) and structured test-report (JUnit XML, pytest JSON, Jest JSON) parsers do not claim a payload and the input stays byte-identical; legacy `SUTRA_SEARCH=off` skips only the newer parsers and keeps the earlier parser set, head-tail and JSON paths. | `test_off_mode_returns_new_parser_inputs_unchanged`, `test_legacy_search_off_keeps_historical_output_for_new_parser_inputs` |

## 2. Size and budgets

| Guarantee | Enforced by |
|---|---|
| A rewrite — marker included — fits `max_bytes`. Head and tail are scaled proportionally when the configured budgets exceed it; a JSON rewrite that cannot fit is declined and the original bytes are returned. | `test_max_bytes_is_a_real_cap`, `test_traceback_respects_max_bytes`, `test_a_document_that_cannot_fit_keeps_its_original_bytes`, `test_a_field_rewrite_that_cannot_fit_keeps_the_original` |
| One JSON document shares one budget across its string fields; no document grows past the cap, and multi-field documents each keep their own share. | `test_json_document_stays_within_the_budget`, `test_json_fields_share_one_budget` |
| Budgets too small to be useful (head + tail under 64 B after the marker reserve) return the original with `rule: budget-too-small`. | `test_budget_too_small_returns_the_original` |
| Inputs above 64 MiB are never rewritten (`too-large-kept`). | `test_over_max_input_is_returned_untouched`, `test_too_large_entry_is_refused_and_leaves_nothing` |

## 3. Content that is never rewritten

| Guarantee | Enforced by |
|---|---|
| A payload that *is or contains* a patch — `diff --git`, `--- `/`+++ ` header pairs, `@@ ` hunks, or plain `diff` output (change command + `<`/`>` rows) — is returned byte-identical (`diff-kept`). One marker line anywhere protects the whole payload; this is deliberate conservatism, priced visibly in the benchmark (the patch row saves 0%). | `test_diff_is_never_rewritten`, `test_plain_unified_diff_without_git_prefix_is_never_rewritten`, `test_plain_diff_output_is_never_rewritten`, `test_a_patch_fragment_protects_the_whole_payload` |
| A traceback keeps its error end: at least 1 KiB of tail, at most 2 KiB of head, inside the same budget. | `test_traceback_keeps_the_error_end`, `test_traceback_respects_max_bytes` |
| A payload that is empty after ANSI stripping is not rewritten. | `test_ansi_only_payload_is_not_rewritten` |
| Text fidelity: CRLF and the final newline survive; cuts never split a UTF-8 character, and the marker's offsets name the cut boundaries in the stored original — the visible copy may drop ANSI escapes or collapsed lines after the offsets are fixed; repeat collapse removes whole lines and preserves terminators. | `test_crlf_and_final_newline_are_preserved`, `test_missing_final_newline_is_preserved`, `test_unicode_cut_does_not_produce_replacement_characters`, `test_a_head_cut_inside_a_character_is_moved_to_its_boundary`, `test_a_tail_cut_inside_a_character_is_moved_to_its_boundary`, `test_collapse_repeats_preserves_line_endings` |
| Text that cannot be encoded as UTF-8 — a lone surrogate such as the JSON escape `\ud800` — is returned unchanged (`invalid-utf8-kept`), with no replacement character or `?`, no marker and no id. Because it has no UTF-8 representation, both reported byte counts are 0. | `test_unencodable_text_is_never_replaced`, `test_compress_preserves_text_that_is_not_utf8_encodable` |
| Transport boundaries never silently repair bytes: the CLI rejects invalid UTF-8 on stdin or `--file` with exit 1 and an explicit error; the Claude Code hook returns `{}` for an invalid-UTF-8 envelope; the MCP server returns one `-32700` for that line and keeps serving. JSON responses are ASCII-escaped, so a non-UTF-8 stdout cannot fail them. | `test_invalid_utf8_on_stdin_is_rejected_not_replaced`, `test_invalid_utf8_file_is_rejected_not_replaced`, `test_malformed_and_unexpected_inputs_fail_open`, `test_invalid_utf8_is_one_parse_error_and_the_server_survives`, `test_non_ascii_output_survives_an_ascii_stdout` |

## 4. Markers — the machine-readable surface

For tool-result rewrites, every content-eliding rewrite carries one single-line
marker stating: completeness (`partial`), the omitted byte count and reason, the
JSON pointer when the elision is inside a field, the retention id, the retention
window, and an exact `sutra_restore` call for the omitted range (byte offsets) or
the omitted lines (repeat collapse). A lossless rewrite — formatting or wording
with `omitted_bytes == 0` — changes the text without a marker because there is
no omitted content to recover. The request-wide hybrid prose layers are
governed separately in §10. Engine-generated request-stage markers and hybrid
preview notices use compact forms such as
`[sutra: elided id="su_…" sutra_restore]` and the combined preview header
`[sutra: request copy · id="su_…" sutra_restore]`; legacy separate notice and
marker forms (such as `[sutra: request copy · restore id below]`) remain
recognised, and the `[sutra: request copy ·` prefix, `su_` plus 32 lowercase hex
id grammar and `sutra_restore` pointer are unchanged.

| Guarantee | Enforced by |
|---|---|
| The marker is the only place omission is recorded, and it never claims bytes it did not keep. If the store is disabled, the entry is over a limit, the write fails, the marker pass fails, or the marker would cost at least the bytes the rewrite removed, the original is returned unchanged with no marker and no id; `stats.rule` records which recovery step refused (`recovery-unavailable-kept`, `recovery-over-limit-kept`, `recovery-store-failed-kept`, `recovery-marker-failed-kept`, `recovery-marker-cost-kept`). | `test_disabled_store_keeps_the_original`, `test_a_write_that_pushes_the_store_over_quota_keeps_the_original`, `test_a_markerless_rewrite_is_rejected_not_merely_unclaimed`, `test_every_marker_renders_exactly` |
| Every emitted retrieval hint parses as a Python call and returns evidence when executed against the real store. | `test_every_marker_hint_parses_and_runs` |
| Byte offsets address the stored original — computed before ANSI stripping and de-duplication, never against the rewritten copy. Tabular and test-report markers quote the stored original's byte range and line count; recovery by bytes, lines, search and full returns the original. | `test_byte_offsets_address_the_stored_original_after_dedupe_and_ansi`, `test_tabular_middle_clue_is_restorable_by_search_bytes_and_full`, `test_report_engine_integration_recovery_and_idempotence` |
| Repeat-collapse markers name the omitted line range in the retained original; where line numbers cannot be aligned (exotic breaks, tail fragments), the marker says so and quotes no call. | `test_repeat_collapse_hint_returns_the_omitted_lines`, `test_tail_dedupe_hint_uses_original_line_numbers`, `test_unaddressable_line_breaks_quote_no_hint` |
| A field pointer is emitted only when it can be quoted faithfully and resolved by recovery (≤256 UTF-8 bytes, no `"` `\` newline `]` `)`); such fields are left uncompressed on both passes. | `test_field_pointer_over_the_budget_is_not_truncated`, `test_field_with_unquotable_key_is_left_alone` |

## 5. JSON documents

| Guarantee | Enforced by |
|---|---|
| A JSON document in is a JSON document out, same top-level type, never byte-sliced; `json.loads` on the output succeeds or the original is returned (`json-kept`). Recognized pytest JSON and Jest JSON test reports are the one exception: they are summarized as text with counts, every failure's name/message/stack/details and a recovery marker quoting the stored id, byte range and line count; malformed, non-report or zero-test JSON falls open. | `test_json_document_is_never_byte_sliced`, `test_json_invariant_guard_returns_the_original`, fuzz invariant in `test_generated_payloads_keep_the_promises`, `test_pytest_json_counts_and_every_failure_are_preserved`, `test_jest_json_counts_and_every_failure_are_preserved`, `test_report_parsers_fail_open_for_non_reports_malformed_and_zero_tests` |
| Tabular CSV, TSV, Markdown and SQL-style pipe output with at least eight consistent rows keeps its header, first/last rows, failure/anomaly rows and numeric column extrema, and adds a bounded same-format marker row naming the same delimiter/columns, recovery id, byte range and line count; CRLF, final newline and quoting survive, the output must be smaller and re-parseable in the same format or the original is returned. A pipe table may sit after a short non-pipe command echo and before trailing footer lines; those context lines are preserved verbatim while only the table rows are compressed. Non-tabular prose, JSON and markdown without consistent rows are untouched. | `test_tabular_detects_and_preserves_header_and_columns`, `test_csv_quoting_and_crlf_and_final_newline_are_preserved`, `test_tabular_keeps_failure_anomaly_and_numeric_extreme_rows`, `test_tabular_does_not_trigger_on_prose_json_or_non_tables`, `test_tabular_fails_open_when_output_would_not_fit_or_shrink`, `test_psql_table_with_command_and_footer_preserves_context_and_restores` |
| Only string values are rewritten; numbers, booleans, nulls, array shapes and key sets are untouched. | `test_json_document_with_only_small_strings_is_left_alone`, `test_json_array_stays_an_array` |
| Re-encoding normalizes whitespace/indentation and collapses duplicate keys to the last value. This is a **visible-copy change**; the original bytes stay in the store and markers address them. | documented here and in the README; `test_json_with_escaped_unicode_stays_valid` (round-trip) |
| A document whose bytes are indentation is re-rendered without it (`json-compact`): same value, same element count, same keys, same top-level type, re-encoded with Python's default `(", ", ": ")` separators, so a text search for `"id": 4` still finds it. No recovery id is quoted, because nothing was omitted. Applies only when the compact form fits `max_bytes`; otherwise the original is returned with `json-kept`, so no rewrite ever exceeds the cap. | `test_a_pretty_document_over_budget_is_compacted`, `test_compaction_omits_nothing_and_quotes_no_id`, `test_the_top_level_type_survives`, `test_non_finite_numbers_are_never_compacted`, `test_a_document_that_cannot_fit_keeps_its_original_bytes` |
| A document that is already compact with no large string fields is returned untouched (`json-kept`) — the price of keeping its shape. A preview that elides or replaces elements is never emitted: it can pass the top-level-type check while changing element count, element types or key sets. The evaluation is recorded in [json-array-preview.md](json-array-preview.md). | `test_json_array_of_small_objects_is_returned_byte_identical`, `test_an_already_compact_document_is_left_alone`, benchmark row "8,000-item JSON array" |
| In `balanced`, `aggressive` and `beast`, each string field's rewrite eligibility is measured against its shared per-field budget using a four-byte-per-character worst-case bound, so multi-field documents with medium strings are rewritten (`json-fields`) when the rewrite fits. `off` is a full disable and returns the document unchanged without storing or parsing it. A document whose ideal field rewrite still could not fit `max_bytes` skips the field pass and falls through to compaction or `json-kept`. | `test_multi_field_documents_compress_in_balanced`, `test_off_mode_returns_json_inputs_unchanged`, `test_many_short_fields_skip_field_walk_quickly` |
| `SUTRA_JSON_ITEMS` is retired: parsed, warned about once, ignored. | `test_json_retired_array_option_is_ignored` |

## 6. Recovery (`sutra_restore`)

Full protocol: [recovery.md](recovery.md). The guarantees:

| Guarantee | Enforced by |
|---|---|
| Paged `mode=bytes` is byte-exact: concatenating successive pages reproduces the original slice, multi-byte text included; paging stops on UTF-8 boundaries. A requested range whose `start` or `end` splits a character is an explicit `error`, never a short page that claims the whole range. A literal U+FFFD is returned as content, never trimmed as a partial-decode artifact. | `test_bytes_mode_pages_out_the_exact_original_slice`, `test_byte_mode_preserves_literal_replacement_characters`, `test_byte_mode_preserves_a_replacement_character_at_a_page_start`, `test_byte_mode_rejects_ranges_that_split_a_character`, `test_byte_restore_rejects_a_range_that_splits_a_character`, `test_byte_restore_preserves_a_literal_replacement_character`, `test_byte_restore_preserves_a_literal_replacement_character_at_the_range_end` |
| Search is literal, bounded and has no user-supplied regex surface. `case_sensitive=false` escapes the query before matching it, so metacharacters stay literal and a clipped long line is centred on the original match, not on a length-changing lowercase copy. | `test_search_is_literal_and_case_sensitive_by_default`, `test_search_treats_regex_metacharacters_literally`, `test_case_insensitive_search_keeps_the_match_in_a_clipped_line`, `test_case_insensitive_restore_keeps_a_match_inside_a_clipped_line` |
| Every request returns an explicit status — `ok`, `not_found`, `expired`, `too_large`, `unavailable`, `denied`, `error` — and never raises into the agent loop. | `test_restore_never_raises`, `test_missing_and_malformed_ids`, `test_invalid_mode_is_an_error` |
| Restore authorization is evaluated before any scope bytes are read: the caller's host-supplied session must match an owner (writer `session_id` or a `callers[]` session on a reused entry); a mismatched session or a session supplied for an unowned entry is `denied` with no content or size/offset fields; an owned entry with no caller session is `denied` unless the explicit local escape (`--unscoped` / `SUTRA_RESTORE_UNSCOPED=1`) is used; an unowned entry with no session remains allowed. | `test_same_session_restore_is_allowed`, `test_other_session_and_copied_id_are_denied_without_content`, `test_reused_content_addressed_entry_is_restorable_by_writer_and_caller`, `test_unowned_entry_rule`, `test_owned_entry_denied_without_session_and_escape_hatch_is_explicit`, `test_session_and_unscoped_in_tool_arguments_are_ignored` |
| Returned content is bounded: 8 KiB default, 64 KiB hard cap, ≤20 matches, ≤200-char literal query, no regex. | `test_lines_mode_is_bounded`, `test_search_respects_max_matches_and_reports_more`, `test_query_length_is_bounded` |
| `mode=full` reports `sha256_verified` from the store's own digest check over exactly the bytes returned. | `test_full_mode_verifies_the_hash`, `test_full_mode_uses_the_store_verifier`, `test_full_mode_reports_a_corrupted_entry` |
| Field-scoped requests resolve RFC 6901 pointers against the stored original and serve that field's bytes; unresolvable pointers error without content. | `test_field_scope_returns_the_exact_field_text`, `test_unresolvable_field_pointer_errors_without_content` |
| Every issued id resolves to the original it was issued for, or to an explicit failure (`not_found`/`expired`) — never to a different payload. | `test_end_to_end_journey`, `test_profiles_do_not_share_the_store` |
| Host dependency: the tool is visible to the model only when the `sutra` toolset is enabled for the platform. With Hermes' Tool Search active, plugin tools may additionally be **deferred** behind the `tool_search`/`tool_describe`/`tool_call` bridge; the tool still exists and dispatches, but a model may need to search for it first. Operators can keep it eager via Hermes' `tools.tool_search` defer configuration. | verified against Hermes v0.22.2+3030.g4d04303; not testable without the host |

## 7. Storage and security

Full model: [SECURITY.md](../../SECURITY.md). The guarantees:

| Guarantee | Enforced by |
|---|---|
| On POSIX originals are written atomically (temp + rename), `0600`, `O_NOFOLLOW` for data *and* metadata, in a `0700` directory that is tightened if it pre-exists (Windows uses `lstat` checks and user-profile ACLs); a symlinked store path or entry file is refused; a failed new-entry metadata write leaves no data orphan; a rewrap crash window is authenticated and repaired under the lock; an interrupted, size-mismatched or tampered entry is never served. New payloads are AES-256-GCM encrypted at rest under a local sibling keyring (`0600`, strict permissions/schema); missing key or crypto support fails closed (`put` returns `None`, v2 reads are unavailable); legacy v1 plaintext entries are readable and migrate lazily. | `test_store_permissions_are_private`, `test_a_preexisting_loose_store_directory_is_tightened`, `test_symlinked_store_directory_is_refused`, `test_symlinked_metadata_is_not_followed`, `test_failed_metadata_write_leaves_no_orphan`, `test_truncated_write_is_not_served`, `test_data_without_meta_is_not_served`, `test_meta_without_data_is_not_served`, `test_put_encrypts_at_rest_and_roundtrips_exact_bytes`, `test_tampering_any_record_byte_fails_without_content`, `test_wrong_and_missing_keys_fail_closed` |
| Bounds are enforced in code, with these defaults (each configurable): 32 MiB per entry, 128 MiB total, 2,000 entries, 168 h TTL; quota and count checked on every write; expired entries refused on read. | `test_entry_size_cap_refuses`, `test_quota_prunes_oldest_first`, `test_entry_count_is_bounded`, `test_ttl_expiry_deletes_and_reports`, `test_store_too_small_for_the_entry_returns_none` |
| Caller input never builds a filesystem path: ids are validated against `^su_[0-9a-f]{32}$` before any path. Engine recovery ids are deterministic truncated SHA-256 content hashes; host-retainer ids from `Store.host_entry_id` are keyed with a per-store local secret (HMAC-SHA256 truncated to 32 hex characters) so they are stable on this install but not derivable offline from the payload; a direct `Store.put()` without an explicit id uses random `secrets.token_hex(16)`. None are capability tokens. Session ownership is derived from the writer `session_id` and `callers[]` metadata (`Entry.owners`), and the denial status is counted/recorded without leaking content or owner ids. | `test_path_traversal_is_rejected`, `test_missing_and_malformed_ids`, `test_entry_owners_are_backward_compatible_with_writer_only_metadata`, `test_host_retainer_ids_are_keyed_stable_and_reject_mismatch`, `test_denial_is_counted_and_telemetry_is_safe` |
| Host adapters inject session context rather than reading it from model arguments: Hermes uses its `session_id` handler kwarg, the CLI accepts `--session-id`/`--unscoped`, OpenCode/OpenClaw restore tools pass host tool context, and the MCP server ignores model-supplied session/scoped arguments (its stdio process is opted into unscoped recovery only by explicit operator environment). | `test_hermes_handler_uses_host_session_kwarg_not_args`, `test_cli_restore_session_id_and_unscoped_escape`, `test_mcp_boundary_denies_owned_entry_unless_operator_opted_in`, `test_mcp_schema_exposes_no_session_argument`, `test_plugin_restore_passes_the_host_session_but_not_model_args` |
| Metadata and the stats log never contain tool output. In this release compression runs in-process and makes no network calls by default; optional OTLP telemetry is off unless `SUTRA_TELEMETRY=1`, carries no tool output, and uses bounded best-effort export. The stats log is opened `O_NOFOLLOW`. | `test_meta_does_not_contain_the_payload`, `test_a_symlinked_stats_file_is_not_appended_through` |
| Concurrent writes/reads and cleanup-during-read are safe: readers see a complete entry or an explicit failure. | `test_concurrent_puts_and_reads`, `test_cleanup_between_lookup_and_read_is_reported` |
| The request-stage retention memo is safe under concurrent sessions: one payload keeps one id under parallel calls, the table stays within `MAX_RETAINED`, and a second identical request is returned unchanged so a provider prefix cache is not invalidated. | `test_concurrent_requests_share_one_bounded_cache`, `test_the_shared_cache_evicts_old_payloads`, `test_a_second_identical_request_is_left_alone` |
| The stage runs inside a real host, not only in unit tests: Hermes discovers and loads the plugin through its own loader, its middleware dispatch returns the shortened request, the marker's stored copy is byte-identical to the original, and its observation hook receives the usage it is handed. | `test_the_host_dispatch_shortens_a_request_and_fires_the_usage_hook` |
| Retention keeps the store inside its ceiling when several sessions retain at once: the write and the budget sweep are one critical section, and a refused retention leaves the message byte-identical. | `test_concurrent_retention_stays_within_the_store_budget`, `test_a_refused_retention_leaves_the_message_untouched` |
| Encrypted payloads protect a store copy without its key; metadata stays plaintext (sizes, SHA-256, tool/session labels), same-user processes and a full-home copy including the sibling key can decrypt, legacy plaintext backups are not erased, and losing the key loses the cache entries. `SUTRA_STORE=0` disables retention entirely. | documented; per-profile isolation tested in `test_profiles_do_not_share_the_store` |

## 8. Failure behavior

| Guarantee | Enforced by |
|---|---|
| Compression never raises into the host: any internal error returns the original result and counts `fail-open`. | `test_compress_result_never_raises`, `test_deeply_nested_json_does_not_raise` |
| The middleware runs the tool exactly once, never swallows downstream errors, and never recompresses its own recovery tool's output. | `test_middleware_calls_next_exactly_once`, `test_downstream_errors_are_not_swallowed`, `test_middleware_does_not_recompress_its_own_evidence` |
| Configuration is parsed in one place per call; invalid values warn once and fall back to documented defaults; explicit `0` arguments are honored. | `test_invalid_env_values_fall_back_to_defaults`, `test_fail_open_is_honoured_from_the_resolved_config`, `test_explicit_zero_head_is_not_overridden_by_env` |

## 9. Observability

| Guarantee | Enforced by |
|---|---|
| `sutra.metrics_snapshot()` returns process-scoped counters (compression decisions, restore outcomes, cleanup, observed provider usage, request-stage rewrites per mode) plus current store size, and says so; the JSONL log is durable and records rewrites only. | `test_snapshot_is_explicitly_process_scoped_across_a_restart`, `test_snapshot_and_stats_log_agree_on_the_rewrite_subset` |
| `sutra stats` reads that log — the current file plus at most one rotated predecessor — and reports records, bytes before and after, saved percentage, the date range and a per-rule and per-tool table. A line it cannot parse is counted and the rest of the file still produces a number; a missing log is zero records, not an error; and the human report names the counters it cannot see because they live in the host process. | `test_the_log_aggregates_records_rules_and_tools`, `test_the_rotated_file_is_read_too`, `test_an_unreadable_line_is_counted_and_the_rest_still_parses`, `test_the_human_report_states_what_it_cannot_see`, `test_a_missing_log_is_zero_records_not_an_error` |
| Every request-stage decision is counted once for its mode (`requests`, `rewritten`, `unchanged`, `original_bytes`, `trimmed_bytes`, `saved_bytes`, and a `by_mode` table), so the depth a mode reaches can be measured on live traffic; a counter failure never breaks the request. | `test_a_rewrite_is_counted_with_its_bytes`, `test_each_mode_keeps_its_own_row`, `test_the_counter_never_raises_on_a_foreign_object`, `test_the_middleware_counts_the_request_it_rewrites` |
| A shortened request appends one content-free record to `<stats>-request.jsonl` (time, mode, session, before, after, saved) and an untouched request appends nothing; `sutra stats` reports the aggregate and names the log when it is empty, and the A/B runner attributes records to the session that sent them. | `test_a_shortened_request_is_written_with_its_session`, `test_a_request_left_alone_writes_nothing`, `test_the_stats_command_reports_the_request_stage`, `test_a_request_rewrite_is_attributed_to_its_session` |
| Request-stage shortening never removes a result the conversation still depends on: a result cited by a later message through its recovery id, or matched by a distinctive token (path, symbol, id-like name) that a later message also contains, stays byte-identical; a result nothing later refers to is still shortened. | `test_a_result_a_later_message_refers_to_is_never_trimmed`, `test_a_result_nothing_later_refers_to_is_still_trimmed`, `test_an_ordinary_word_is_not_a_dependency`, `test_dependency_protection_reads_the_responses_shape`, `test_the_system_prompt_is_not_a_dependency` |
| Provider usage is observed, never controlled: reported buckets are summed, a summary that did not arrive counts as unreported rather than zero, and the handler returns `None` without raising. | `test_reported_buckets_are_summed`, `test_a_missing_usage_block_counts_as_unreported`, `test_the_hook_never_raises_and_returns_none` |
| Metric failures never change a tool result or a restore. | `test_compression_metric_failure_never_breaks_the_result`, `test_metric_failures_never_break_the_tool` |

## 10. Request-wide hybrid optimizer

Active modes run the request-wide controller in `hybrid.py` wherever the host
seam exposes the full request (Hermes `llm_request`, proxy rewrite,
`sutra optimize-request`, and OpenCode's opt-in spoken-text extension). It
composes the existing `prompt.prepare` tool-result stage with preserve-gated
prose layers and recoverable history previews; `off` and legacy
`SUTRA_SEARCH` profiles keep it disabled. Design:
[hybrid-optimizer-design.md](../architecture/hybrid-optimizer-design.md).

| Guarantee | Enforced by |
|---|---|
| The caller's request is never mutated. Each layer evaluates a copy against one immutable baseline; the decision returns a new request only when it changes. Invalid input, a layer exception, a retention refusal, a floor refusal or a candidate whose weighted objective does not beat the baseline returns the original request unchanged. | `test_combined_request_compresses_layers_and_preserves_contracts`, `test_fail_open_on_bad_input_and_layer_error`, `test_combined_floor_refuses_small_change` |
| User task text, roles, non-text blocks and the tool schema contract stay intact. The `tool_catalog` layer compacts and caps top-level and nested `description` strings and removes only `$schema` keys recursively; tool names, `title`, types, `required`, `enum`, `default`, property order, `$id` and any other keys are unchanged. Prose and description caps/annotation removal carry no recovery marker or id. | `test_combined_request_compresses_layers_and_preserves_contracts`, `test_tool_catalog_compacts_nested_descriptions_and_preserves_structure`, `test_tool_catalog_strips_only_schema_annotation_and_caps_descriptions`, `test_schema_annotation_removal_saves_bytes_without_changing_contract` |
| Instructions, tool descriptions and memory entries are compacted only by deterministic, preserve-gated prose (`prose.py`) or, for instructions when a retainer is available and the profile enables `instruction_preview`, by a strictly smaller recoverable line-based preview that keeps head/tail lines, headings/directive lines within budget and complete small fences. Protected spans survive, code fences/inline code/markers/quotes/templates stay byte-identical, and the candidate must be strictly smaller. Compression runs deterministically in-process. Retained instruction previews carry a marker id and restore byte-exactly; prose fallback, tool-description compaction and memory compaction emit no recovery id and do not retain omitted wording. | `test_compact_text_preserves_negations_numbers_paths_and_urls`, `test_code_fences_inline_code_and_markers_are_untouched`, `test_template_and_code_like_lines_are_untouched`, `test_fenced_code_indentation_and_content_stay_byte_identical`, `test_inline_code_multiple_spaces_stay_unchanged`, `test_marker_line_double_space_stays_unchanged`, `test_preserve_rejection_returns_original`, `test_hybrid_instructions_layer_preserves_fenced_system_whitespace`, `test_hybrid_instructions_layer_compacts_nested_text_blocks`, `test_prose_saving_is_kept_when_preview_would_not_be_smaller`, `test_instruction_preview_preserves_shape_directives_fences_and_exact_restore`, `test_instruction_preview_prioritizes_hard_directives_within_budget`, `test_instruction_preview_preserves_compact_fenced_directive_block`, `test_instruction_preview_noops_without_retain_previewed_or_tiny`, `test_instruction_preview_pending_retain_deferred_until_floor`, `test_instruction_preview_is_linear_on_large_unselected_fence` |
| Assistant-history and tool-history previews that elide content are recoverable and a marker id appears only when the original was retained. Cited non-fence long lines use bounded citation-window excerpts that keep every cited token span whole; cited lines are capped per mode; a closed cited fence is kept whole up to the fence cap or replaced by a bounded syntactically closed excerpt, and an unclosed cited fence refuses safely. Later-text citation checks read only later spoken user and assistant text, excluding later tool results and assistant tool-call arguments. Already-previewed older assistant/tool messages are re-previewed at the active mode's budgets, preserving existing marker lines exactly without a new store write, and are idempotent; previews with the current compact notice are treated as up to date, while legacy notices still re-preview. Notices and host/duplicate markers are compact while keeping the `[sutra: request copy ·` prefix, `su_` plus 32 lowercase hex id grammar and `sutra_restore`; legacy marker forms remain recognised. Retention is deferred until the layer is selected and the final floor accepts the request; a refused retention or absent retainer leaves the message unchanged, and `tool_history` is a no-op without a retainer. A code fence is never split; existing marker lines stay visible. | `test_cited_assistant_history_is_compacted_with_cited_line_visible`, `test_code_fence_in_old_assistant_message_is_not_split`, `test_complete_small_fence_fits_preview_intact`, `test_assistant_history_retains_only_after_selection`, `test_pending_retains_are_unique_across_both_history_layers`, `test_tool_history_trims_results_beyond_request_cap_and_restores`, `test_tool_history_is_disabled_without_a_retainer`, `test_tool_history_compacts_cited_old_result_and_restores`, `test_tool_history_preserves_anthro_and_responses_containers`, `test_history_preview_keeps_cited_marker_lines_and_complete_fences`, `test_cited_line_excerpt_preserves_all_tokens_within_byte_budget`, `test_cited_line_excerpt_multiple_tokens_unicode_and_impossible_budget`, `test_cited_fence_is_excerpted_when_body_budget_is_tight`, `test_fence_excerpt_preserves_long_marker_line_whole`, `test_excerpt_legacy_preview_never_breaks_long_fence_opener_with_token`, `test_repreview_shrinks_preserves_markers_and_restores_existing_id`, `test_tool_history_repreviews_baseline_first_pass_preview`, `test_short_marker_reaches_legacy_id_grammar_and_is_recognised`, `test_legacy_host_marker_is_recognised_and_preserved_on_repreview`, `test_later_text_uses_only_spoken_user_and_assistant_text`, `test_tool_result_echo_does_not_pin_earlier_preview`, `test_spoken_assistant_citation_pins_preview_line`, `test_repreview_shrinks_when_mode_budgets_tighten`, `test_repreview_shrinks_cited_fence_when_mode_budget_tightens`, `test_cited_line_that_exceeds_remaining_budget_is_excerpted_not_dropped` |
| Keep-last and protocol message groups hold for both history layers: the newest messages, every user message and items after the first kept protocol group stay byte-identical. | `test_assistant_history_respects_protocol_message_groups`, `test_tool_history_respects_protocol_message_groups`, `test_tool_history_protocol_group_boundary_is_a_prefix`, `test_the_recent_messages_are_never_touched`, `test_keep_last_never_rewrites_recent_messages` |
| Weighted cost validation and selection are deterministic: all six weights are finite non-negative numbers, token counts are non-negative integers, and cache buckets cannot exceed input. A cached-prefix rewrite pays `cached_prefix_tokens * max(0, cache_write - cached_input)` when cached-prefix state is supplied; greedy rounds are bounded, each layer applies at most once, and a second pass is idempotent in every active mode. Prose and tool-history changes must beat the combined floor and weighted objective; a policy-only change may skip the byte floor only when explicit output benefit beats the objective; `--inject-policy` or `policy_inject` only permits evaluation, and without expected-output benefit the added input cost makes the layer net-negative and it is refused. | `test_weighted_cost_formula_includes_every_bucket`, `test_request_tokens_is_deterministic_and_falls_as_request_shrinks`, `test_restores_and_retries_are_reported`, `test_max_rounds_bounds_greedy_applications`, `test_hybrid_is_idempotent_in_every_active_mode`, `test_cache_guard_rejects_small_rewrite_on_cached_prefix`, `test_tool_history_respects_cache_guard`, `test_memory_only_compaction_uses_consistent_request_bytes`, `test_policy_layer_requires_explicit_output_benefit`, `test_policy_inject_without_output_inputs_does_not_apply`, `test_policy_with_insufficient_output_benefit_refuses`, `test_policy_with_sufficient_output_benefit_records_it`, `test_policy_only_skips_default_balanced_floor_with_net_benefit`, `test_policy_never_replaces_unmodeled_system_content` |
| `off` and legacy profiles disable the hybrid controller and leave requests byte-identical; active host seams run the same controller and fail open. Hermes middleware and `sutra optimize-request` return a changed request plus report only when accepted; parsing failures in the CLI return an error or the original object; the OpenCode `spoken_texts` extension is opt-in and preserves the legacy result-only payload shape. | `test_off_and_legacy_disable_hybrid`, `test_hermes_middleware_runs_the_hybrid_layer_on_a_full_request`, `test_hermes_middleware_tool_history_trims_beyond_request_cap`, `test_cli_optimize_request_round_trip`, `test_shorten_results_spoken_texts_extension_compacts_old_assistant_text`, `test_a_messages_request_is_shortened_and_the_key_survives_the_hop`, `test_off_mode_forwards_every_messages_body_untouched`, `test_unparsable_json_is_forwarded_untouched` |

## 11. Explicitly not guaranteed

- **The visible copy is not the original.** Elision, repeat collapse, ANSI
  stripping and JSON re-encoding all change it; only the retained original is
  byte-exact, and only while the entry lives (TTL, quota).
- **A collapsed run is matched by shape, not by text.** In a result large enough
  to trim, a run of lines that share a shape is collapsed to the line that opened
  it plus a count. Shape matching blanks numbers before it compares, so twenty
  log lines that differ only in a frame number or a byte offset are one shape:
  the first is shown, the other nineteen are a count, and the numbers they
  carried are not in the visible copy. The notice only says the repeated lines
  were collapsed and points to the restore id in the preview header; the visible
  copy also keeps a shaped-omission line, so a reader is sent to `sutra_restore` rather than
  told the run's content survived. A kept line longer than the preview's
  per-line bound ends in `[sutra: line cut]` instead of stopping silently.
  `test_a_same_shape_run_does_not_claim_its_numbers_survived` and
  `test_a_line_cut_by_the_preview_says_it_was_cut` fail if either statement stops
  being true.
- **Recoverability has a lifetime.** `expired` and `not_found` are normal,
  expected outcomes; the marker's retention window is the promise's duration.
- **Local key file, no multi-user ACL.** The store is encrypted with a sibling
  local key file (`0600`); filesystem permissions are the cross-user boundary
  and session-bound recovery restricts cross-session reads through the tool/CLI
  seams, but any process running as the same OS user can read the key and store
  files or ask the running app to decrypt, and metadata/old plaintext backups
  remain exposed. The raw MCP stdio
  boundary has no per-call session id, so an operator who opts it into
  `SUTRA_RESTORE_UNSCOPED=1` makes that local channel unscoped by design.
- **No broad live-model claims.** Unless marked live, token counts in the README
  are `tiktoken o200k_base` measurements of payload text, not bills; the
  eight-session full-prompt aggregate is an offline measurement over local
  Hermes sessions, not provider billing or live task-quality evidence. The
  bounded live checks cover one large-result task per host, three small
  synthetic tasks per mode for a single-turn request-wide A/B and one synthetic
  four-turn pipeline A/B on one model, with list cost rather than subscription
  billing; broad coding-workload task success has not been measured (see
  benchmark.md, "Not measured"). The hybrid optimizer's weighted cost is a
  relative token objective, not provider currency; broad live billing effects
  of prose compaction remain unmeasured, while the policy's incremental effect
  is reported as single-model synthetic results in
  [agent-policy.md](agent-policy.md).
- **Hybrid prose compaction is not byte-recoverable.** Prose fallback for
  instructions, tool descriptions, memory entries and non-preview
  assistant-history rewrites may lose filler, duplicate sentences or excess
  prose. The preserve gate protects spans and schema contracts, not original
  wording; a recovery marker and id appear only when a tool result, history
  preview, re-previewed preview or retained instruction preview stored the
  original. A refused retention, absent retainer or preview that would not be
  strictly smaller leaves the message unchanged or falls back to prose with no
  marker.
- **Host-dependent visibility.** Whether the model sees `sutra_restore` depends
  on Hermes' toolset and Tool Search configuration (§6); SUTRA cannot force the
  host to surface it.
- **Search is literal, not semantic.** A natural-language query does not find
  related text. Ranked semantic retrieval is deferred with its evidence and
  revisit conditions in [semantic-retrieval.md](../architecture/semantic-retrieval.md).
- **A marker is taken as proof of retention, not checked against the store.**
  When a request is trimmed, a payload that already carries a recovery marker
  with an id is treated as recoverable as it stands. Trimming does not re-open
  the store to confirm the id still resolves, so a marker whose entry expired,
  or one the model wrote itself, is trusted the same as a fresh one. A marker
  that carried a digest of the elided range would allow that check without a
  store read; the marker grammar does not have one yet.
- **SPC compares protected-span counts, not values.** `preservation_ok` rejects
  a candidate that drops a path, command, identifier, URL or secret, and rejects
  one that drops a number, but a number that is *changed* keeps the count and
  passes: rewriting `100` to `200` is accepted. Numbers are the one span kind
  exempt from exact-text matching, because a legitimate rewrite may reflow the
  text around them.
- **A record with no file dependency carries an empty freshness stamp.** Reuse
  decides staleness by re-hashing the files a record names. A record that names
  none — a digest-only entry, or a call whose arguments yield no path — stores
  an empty stamp, and an empty stamp reads as "nothing to re-check" rather than
  "unverified". Such a record can only go stale through content outside the
  filesystem, which the store TTL bounds.
- **A collapsed run is a run of lines with the same shape, not the same text.**
  When the middle of a large result repeats itself, the run is collapsed in
  place, and the notice says the repeated lines were collapsed and points to
  the restore id in the preview header rather than claiming every differing line survived.
  Shape matching blanks numbers before it compares, so twenty log lines that
  differ only in their frame number or byte offset count as one shape: the first
  is shown and the other nineteen are replaced by a count. A kept line longer
  than 400 bytes ends in `[sutra: line cut]`, which can drop the tail that made
  it differ. The original stays recoverable through the marker, but a collapsed
  preview is not a complete list of the distinct lines it replaced.

## Verification status

Every table row above cites the test that fails if the guarantee breaks. The
suite runs on Python 3.11–3.14 in CI; the plugin manifest is validated against
the pinned Hermes revision. The end-to-end loop (real Hermes gateway, real
terminal tool, real middleware, real store, recovery through the host's Tool
Search bridge) was verified against Hermes Agent v0.22.2+3030.g4d04303.

## OpenClaw adapter support

The SUTRA core is compatible with OpenClaw's generated plugin contract. OpenClaw
users can install the OpenClaw plugin via `sutra install --client openclaw`. Adapter
support is verified with scripted providers; live host testing is pending (see
integrations.md for per-environment status).

## Adapter deployment and proxy guarantees

| Guarantee | Enforced by |
|---|---|
| The installed copy is compared with the package; missing stages are reported rather than passed. | `test_a_copy_without_the_request_stage_is_stale`, `test_changed_files_make_a_copy_stale`, `test_a_missing_manifest_is_unknown_not_current`, `test_the_formatter_names_the_missing_stage` |
| The proxy counts the usage the provider reported without changing the answer: a `/v1/messages` answer's `usage` is read (JSON, or the first event of a stream), its cache buckets map onto the counters' names, and an answer without usage counts as not reported, not as zero; the client receives the provider's bytes unchanged. | `test_a_json_answer_reports_its_usage_and_arrives_unchanged`, `test_a_streamed_answer_reports_the_usage_of_its_first_event`, `test_an_answer_without_usage_is_counted_as_unreported`, `test_the_counters_never_change_what_the_client_receives` |
| The proxy is a request boundary for a host without a hook: `sutra proxy` shortens a `POST` whose path ends in `/v1/messages` or `/chat/completions` — a host's base URL may add a prefix — and forwards everything else untouched, preserving credentials, paths and the response body, falling back to the original bytes on any failure. | `test_a_messages_request_is_shortened_and_the_key_survives_the_hop`, `test_an_openai_chat_body_is_shortened_on_the_plain_path`, `test_a_prefixed_chat_path_is_shortened_too`, `test_a_host_produced_result_is_retained_and_its_id_restores_the_bytes`, `test_a_non_messages_path_is_forwarded_untouched`, `test_unparsable_json_is_forwarded_untouched`, `test_a_streamed_response_arrives_unchanged`, `test_a_head_request_gets_headers_and_no_body`, `test_the_cli_serves_a_request_in_its_own_process`, `test_a_dead_upstream_reports_a_proxy_error_without_the_url` |
| An Anthropic `tool_result` inside a user message is a result: the block's content is shortened and a marker quoted, `tool_use_id`/`is_error`/`cache_control` unchanged, and only a single-result message may become a pointer. | `test_a_tool_result_block_is_shortened_and_restorable`, `test_a_tool_result_block_of_parts_keeps_its_other_keys`, `test_a_repeated_tool_result_collapses_onto_the_first_copy`, `test_two_results_in_one_message_are_never_collapsed`, `test_an_anthropic_tool_result_body_is_shortened` |
| The OpenCode request hook shortens a result only when it can restore it: `sutra shorten-results` applies the same policy as `prompt.prepare` to bodies handed over with message context; a batch maps by position, keep-last and floors hold, citations and duplicates are protected, and a refused retention leaves the text unchanged. | `test_a_large_result_is_shortened_and_restorable`, `test_a_refused_retention_leaves_the_text_alone`, `test_the_batch_is_mapped_by_position`, `test_keep_last_never_rewrites_recent_messages`, `test_min_saving_percent_refuses_a_small_win`, `test_a_result_a_later_message_cites_is_protected`, `test_duplicate_results_collapse_onto_the_first_copy`, `test_helper_matches_prompt_prepare_on_an_equivalent_conversation` |
