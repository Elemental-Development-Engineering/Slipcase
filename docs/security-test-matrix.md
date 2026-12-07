# Accession — Security test matrix (M8-05)

Status: 2026-11-08, branch `m8-security`. This is the evidence index the M8-10 release check uses:
each threat or control from `docs/security.md` (§3, §4, §5, §8 T1–T19, §10) and each review item
deferred to M8 maps to the tests that fail if the control breaks. Paths are relative to
`backend/tests/` unless they start with `clients/` or `frontend/`. `::name[*]` means every
parametrised case of that test.

How to run everything below: `make test-backend` (and `make test-cli` for the `clients/` rows).
Dependency and image scans: `make audit`, `make image-scan` (§ "Supply chain").

## Agent permission negative suite (M8 gate)

`integration/test_permission_matrix.py` generates its cases from FastAPI's route registry and the
MCP server's `tools/list`. A served route or listed tool without a matrix entry is a failing case,
so a new route cannot ship without a permission decision. Every case also asserts that no table
(token `last_used_at` aside) and no file under `$DATA_DIR` changed.

| Control | Test |
|---|---|
| Every REST route: no token → `401 missing` + `WWW-Authenticate: Bearer` | `integration/test_permission_matrix.py::test_route_refuses_the_credential[* [no_token]]` |
| Revoked / expired / sponsor-disabled token → `401` with that reason, next request | `…::test_route_refuses_the_credential[* [revoked]]`, `[* [expired]]`, `[* [sponsor_disabled]]` |
| Token missing exactly the route's scope → `403 INSUFFICIENT_SCOPE` naming it | `…::test_route_refuses_the_credential[* [missing_scope]]` |
| Agent on human-only routes (admin, settings, tokens, users, `proposals:approve`, AI analyses, password) → `403` | `…::test_route_refuses_the_credential[* [agent_human_only]]` |
| Agent that is not the initiator/submitter (job, AI analysis, proposal) → `404` | `…::test_route_refuses_the_credential[* [unrelated_agent]]` |
| Person-scoped token asking for another person's activity → `403 PROFILE_FORBIDDEN` / `404` | `…::test_route_refuses_the_credential[* [other_person]]` |
| Every MCP tool: no/revoked/expired/sponsor-disabled token → `401` at the gate; missing scope → `INSUFFICIENT_SCOPE`; other person → `PROFILE_FORBIDDEN` | `…::test_tool_refuses_the_credential[*]` |
| The probes fail for the credential, not the arguments (control) | `…::test_a_fully_scoped_token_reaches_every_tool` |
| CLI parity (`accessionctl` exit 3, the REST code, secret never printed) | `…::test_cli_refuses_the_credential[*]`, `…::test_cli_without_a_token_exits_3_without_calling` |
| A route/tool without a matrix entry fails; the matrix agrees with the contract index; the anonymous set is exactly security.md §2 | `…::test_route_refuses_the_credential[* [NO_MATRIX_ENTRY]]` (generated when needed), `…::test_every_listed_tool_has_a_matrix_entry`, `…::test_the_matrix_agrees_with_the_contract_index`, `…::test_the_matrix_names_only_served_routes`, `…::test_anonymous_routes_are_exactly_the_documented_set` |
| A bad bearer cannot end a session through logout | `…::test_logout_with_a_bad_token_touches_nothing` |

Generated case counts (2026-11-08): 427 REST, 78 MCP, 15 CLI.

## Authentication, sessions and setup (T1, T2, T5, T15, T16)

| Threat / control | Test |
|---|---|
| T1 setup code printed, rotates on restart, required, constant-time, throttled, one claim wins, `409` after | `integration/test_setup_api.py::test_empty_db_prints_a_code_and_restart_rotates_it`, `::test_setup_impossible_without_the_code`, `::test_code_check_uses_the_constant_time_path`, `::test_setup_throttle_per_client_ip`, `::test_concurrent_claims_let_exactly_one_succeed`, `::test_after_the_first_user_setup_gives_409` |
| Setup link `/setup#code=…`: printed in the banner only; the code rides in the URL fragment (never sent to the server) and the page removes it from the address bar; masked in any other log line | `unit/test_log.py::test_setup_code_banner_ignores_log_level[*]`, `::test_setup_link_is_masked_outside_the_banner`, `frontend/tests/auth-setup.test.tsx` ("fills the code in from the #code= link…") |
| Setup's optional choices change nothing on a failed claim; Open Library enabled at setup is the same audited setting as Settings and is ignored while `PROVIDERS_ENABLED` locks the list | `integration/test_setup_first_run.py::test_failed_setup_changes_no_setting`, `::test_book_lookups_enable_openlibrary_like_the_settings_switch`, `::test_book_lookups_ignored_when_providers_enabled_locks_the_list` |
| No default login; anonymous only on the documented routes | `integration/test_auth_api.py::test_no_default_login`, `::test_only_the_documented_routes_are_anonymous`, `integration/test_permission_matrix.py::test_anonymous_routes_are_exactly_the_documented_set` |
| Unknown user ≡ wrong password (dummy verify) | `integration/test_auth_api.py::test_unknown_user_and_wrong_password_are_indistinguishable` |
| Login throttle: 5 per user+IP, 30 per IP, `429` + `Retry-After` | `integration/test_auth_api.py::test_login_throttle_per_username_and_ip`, `::test_login_throttle_ceiling_per_ip` |
| T16 throttle not dodged by `X-Forwarded-For` from an untrusted peer or username spellings | `integration/test_security_hardening.py::test_the_login_throttle_ignores_forwarded_for_from_an_untrusted_peer` |
| Login failures logged, not audited, reveal nothing | `integration/test_security_hardening.py::test_login_failures_are_not_audited_and_reveal_nothing` |
| Session fixation, idle/absolute expiry, server-side logout | `integration/test_auth_api.py::test_session_id_changes_on_every_login`, `::test_idle_expiry`, `::test_absolute_expiry`, `::test_logout_invalidates_the_session_server_side` |
| Cookie `HttpOnly; SameSite=Lax; Path=/`; `Secure` with HTTPS or an `https` base URL | `integration/test_auth_api.py::test_login_success_shape_and_cookie`, `integration/test_setup_api.py::test_setup_through_a_tls_terminating_proxy`, `::test_forwarded_headers_ignored_from_untrusted_peer` |
| T15 plain-HTTP degraded mode: no `Secure`, `HttpOnly`/`SameSite` and CSRF kept | `integration/test_security_hardening.py::test_plain_http_degraded_mode_cookie_keeps_httponly_and_samesite` |
| Logout cookie carries the same attributes | `integration/test_security_hardening.py::test_logout_clears_the_cookie_with_the_same_attributes` |
| T5 invalid bearer throttle (30/min/IP) | `integration/test_agent_tokens_api.py::test_invalid_bearer_throttle` |
| Token in a query string refused | `integration/test_auth_api.py::test_token_in_query_string_is_rejected[*]`, `integration/test_mcp.py::test_token_in_the_query_string_is_rejected` |
| Garbage / forged tokens | `integration/test_agent_tokens_api.py::test_garbage_tokens[*]`, `::test_right_public_id_wrong_secret` |

## CSRF, Host and Origin (T2, T12)

| Threat / control | Test |
|---|---|
| Cookie unsafe request without/with wrong `X-CSRF-Token` → `403 CSRF_FAILED`, every unsafe route | `integration/test_auth_api.py::test_every_unsafe_cookie_route_requires_the_csrf_token` |
| Origin: foreign, scheme/port mismatch, `null`, Referer fallback, neither → `403` | `integration/test_auth_api.py::test_cookie_write_origin_rules_against_the_base_url[*]`, `integration/test_host_origin.py::test_cookie_unsafe_requests_origin_rules[*]`, `::test_all_unsafe_methods_checked[*]` |
| Bearer requests are CSRF-exempt and ignore cookies; `/mcp` rejects a present foreign Origin | `integration/test_agent_tokens_api.py::test_bearer_ignores_cookies_and_is_csrf_exempt`, `integration/test_host_origin.py::test_bearer_requests_are_exempt_except_mcp_foreign_origin`, `integration/test_mcp.py::test_origin_rules_on_mcp` |
| T12 foreign Host → `400 HOST_NOT_ALLOWED` on **every** route and `/mcp`, before auth | `integration/test_security_hardening.py::test_a_foreign_host_is_refused_on_every_route_before_anything_else[*]`, `integration/test_host_origin.py::test_configured_rejects_foreign_host` |
| Allowlist changes on the next request; first-run exemption, which ends with the first account (also one written by `create-admin` or a restore) whether or not a base URL exists; valid `HTTPS_HOSTS` entries are allowed (also fail-closed), invalid ones are not; `accession-admin hosts` edits Other addresses; health always reachable | `integration/test_host_origin.py::test_stored_base_url_applies_on_next_request`, `::test_first_run_exemption_accepts_any_host`, `::test_the_host_exemption_ends_when_the_instance_is_claimed`, `::test_claimed_without_base_url_uses_the_other_addresses_and_env`, `::test_a_user_written_elsewhere_ends_the_exemption_on_the_next_request`, `::test_https_hosts_names_are_allowed_hosts[*]`, `::test_https_hosts_names_are_allowed_when_settings_are_unreadable`, `integration/test_admin_cli.py::test_hosts_add_list_remove_like_settings_other_addresses`, `::test_hosts_add_rejects_what_settings_rejects[*]`, `::test_doctor_shows_https_hosts_as_allowed_and_warns_on_refused_certificate_names`, `integration/test_security_hardening.py::test_health_routes_stay_reachable_on_any_host` |
| Private IP-literal Host (LAN, Tailscale) allowed on any port; public literals, odd spellings and rebinding names refused | `integration/test_household_addresses.py::test_private_ip_literal_hosts_are_allowed_on_any_port[*]`, `::test_public_literals_names_and_odd_spellings_are_refused[*]`, `::test_rebinding_name_is_refused_at_the_host_check`, `unit/test_origins.py::test_is_private_ip_literal[*]` |
| Origin = the origin the browser addressed (same host and port as `Host`); cross-site Origin on an allowed IP Host and http downgrade on the https base host → `403`; on an HTTPS request a plain-`http` Origin never matches, the http base URL and loopback included | `integration/test_household_addresses.py::test_same_origin_unsafe_requests[*]`, `::test_bearer_mcp_same_origin_and_foreign_origin`, `integration/test_host_origin.py::test_https_request_never_accepts_a_plain_http_origin[*]`, `::test_plain_http_request_keeps_the_base_url_and_loopback_origins` |
| `Secure` session cookie decided per request (LAN http session beside an https base URL; trusted and untrusted proxies) | `integration/test_household_addresses.py::test_login_and_mutation_on_a_lan_ip_with_an_https_tailnet_base_url`, `::test_login_on_the_https_base_url_host_behind_an_untrusted_proxy_is_secure`, `::test_login_behind_a_trusted_proxy_on_an_allowed_host`, `::test_untrusted_proxy_cannot_claim_a_host_or_scheme` |
| Settings → Other addresses: admin-only, validated, audited, applies on the next request | `integration/test_settings_api.py::test_allowed_hosts_patch_stores_normalized_list_and_audits`, `::test_allowed_hosts_validation[*]`, `::test_allowed_hosts_requires_admin`, `::test_allowed_hosts_apply_on_the_next_request` |
| Blocked-host page for browser navigations names no host; API clients keep JSON | `integration/test_household_addresses.py::test_browser_navigation_to_blocked_host_gets_an_html_page[*]`, `::test_api_clients_keep_the_json_error[*]` |
| No CORS; security headers on every response | `integration/test_runtime_api.py::test_security_headers_and_request_id_everywhere` |

## Automatic HTTPS and sessions across addresses (ADR-0014, T15, T20)

| Control | Test |
|---|---|
| Certificate: ECDSA P-256, SHA-256, CA:FALSE, digitalSignature, serverAuth, SAN (localhost, 127.0.0.1, ::1, hostname, `HTTPS_HOSTS`), ≤ 398 days | `unit/test_auto_tls.py::test_generates_a_modern_server_certificate`, `::test_validity_is_under_apples_limits`, `::test_ip_addresses_are_ip_entries` |
| Key 0600, directory 0700 (tightened on reuse); atomic writes | `unit/test_auto_tls.py::test_files_are_private_and_loadable_by_the_ssl_module`, `::test_tightens_loose_permissions_on_reuse` |
| Reused across restarts; replaced only when missing, damaged, mismatched, expiring, not yet valid or missing an `HTTPS_HOSTS` name | `unit/test_auto_tls.py::test_reuses_the_stored_certificate`, `::test_regenerates_when_a_new_name_is_needed`, `::test_regenerates_close_to_expiry`, `::test_regenerates_a_certificate_that_is_not_yet_valid`, `::test_regenerates_missing_or_unparseable_files[*]`, `::test_regenerates_when_key_and_certificate_do_not_match`, `::test_read_certificate_never_writes`, `integration/test_auto_https_server.py::test_restart_reuses_the_certificate` |
| `HTTPS_HOSTS` validated (no URL, port, wildcard, odd IPv4): a bad entry is left out with one warning and never stops start-up; empty means none; `HTTPS_PORT` ≠ `PORT` | `unit/test_config.py::test_bad_https_hosts_entries_are_left_out_not_fatal`, `::test_empty_https_hosts_and_published_port_mean_none[*]`, `::test_invalid_auto_https_values_fail_clearly[*]`, `::test_https_port_must_differ_from_port`, `unit/test_auto_tls.py::test_start_up_leaves_bad_https_hosts_out_with_one_warning`, `integration/test_admin_cli.py::test_doctor_reports_automatic_https` |
| One process, one app: one lifespan, one in-memory login throttle across both listeners; graceful SIGTERM; verified TLS with the stored certificate; fingerprint logged; no HSTS | `integration/test_auto_https_server.py::test_one_process_serves_one_app_on_http_and_https` |
| Automatic HTTPS never stops start-up (port taken, `tls/` unwritable); HTTP port taken still exits 3; `AUTO_HTTPS=false` and operator certificates keep one listener | `integration/test_auto_https_server.py::test_an_occupied_https_port_leaves_http_serving`, `::test_an_unwritable_certificate_directory_leaves_http_serving`, `::test_an_occupied_http_port_still_fails_start_up`, `::test_auto_https_off_serves_http_only`, `::test_operator_certificate_keeps_the_single_tls_port` |
| HTTPS cookie is `__Host-accession_session` with `Secure`; plain HTTP keeps `accession_session`; http session carries over to https; the `__Host-` cookie wins and counts for the CSRF Origin rule; logout ends both, also when the HTTPS one is stale or forged | `integration/test_https_sessions.py::*`, `integration/test_https_sessions.py::test_logout_ends_the_plain_session_when_the_https_one_is_stale[*]` |
| `Secure` from a same-origin `https` Origin only (not another port, not http, not a foreign Origin) | `integration/test_https_sessions.py::test_secure_follows_a_same_origin_https_origin[*]`, `::test_a_foreign_https_origin_never_reaches_the_cookie_rule`, `integration/test_household_addresses.py::test_untrusted_proxy_cannot_claim_a_host_or_scheme` |
| An `https://ip:8443` base URL does not make `http://ip:8080` count as HTTPS | `unit/test_origins.py::test_request_is_https_compares_an_explicit_host_port[*]`, `integration/test_https_sessions.py::test_signing_in_over_http_after_https_is_not_shadowed` |
| The certificate and key are never archived; a restore keeps them | `integration/test_backup_archive.py::test_the_https_certificate_and_private_key_are_never_archived`, `integration/test_restore.py::test_a_restore_keeps_this_machines_https_certificate`, `::test_a_clean_restore_brings_no_certificate` |
| `GET /api/v1/connection` is anonymous and reveals only on/off and the port | `integration/test_connection_api.py::*`, `integration/test_permission_matrix.py::test_anonymous_routes_are_exactly_the_documented_set` |
| `doctor` reports port, fingerprint, expiry, names; warns before a replacement; never writes | `integration/test_admin_cli.py::test_doctor_reports_automatic_https`, `::test_doctor_tls_with_auto_https_off_and_operator_files` |
| The UI offers the secure address only on a plain-HTTP page with automatic HTTPS on | `frontend/tests/secure-address.test.tsx` |

## Scopes, profiles and proposals (T8, T13, T18)

| Threat / control | Test |
|---|---|
| Token ≤ sponsor at issue and after a downgrade; `admin`/`proposals:approve` never grantable | `integration/test_agent_tokens_api.py::test_issue_time_validation[*]`, `::test_sponsor_downgrade_narrows_the_token_immediately`, `::test_admin_sponsor_may_grant_any_profile_but_never_admin` |
| Read token → `403` on every mutating route (spec scenario 15) | `integration/test_agent_tokens_api.py::test_read_token_gets_insufficient_scope_on_every_mutating_route`, `integration/test_permission_matrix.py` (above) |
| Cross-profile activity (404 vs 403), FTS has no activity | `integration/test_m5_gate.py::test_no_person_sees_or_edits_ungranted_history`, `::test_a_scoped_token_handles_only_permitted_people`, `integration/test_activity_api.py::test_activity_never_touches_the_search_index`, `::test_search_service_checks_the_activity_grant_itself` |
| Change feed never shows ungranted activity | `integration/test_changes_api.py::test_visibility_per_actor`, `integration/test_m6_gate.py::test_m6_09_reference_agent_story` |
| Proposals: fallback needs `proposals:write`; submission validated as the submitter; stale `409`; self-approval; inactive submitter | `integration/test_catalog_permissions.py::test_review_fallback_needs_proposals_write`, `integration/test_proposals_api.py::test_submission_validates_each_operation_as_the_submitter`, `::test_stale_approval_conflicts_stays_pending_then_resolved`, `::test_self_decisions_and_break_glass`, `::test_an_inactive_submitter_blocks_approval` |
| R4-05: reviewer scopes checked before a skip is decided (and for applied ops) | `integration/test_proposals_api.py::test_r4_05_reviewer_scopes_are_checked_before_a_skip_is_decided[*]` |
| Agent cannot approve; AI analyses are persons only (refused before the body is read) | `integration/test_permission_matrix.py::test_route_refuses_the_credential[POST /api/v1/proposals/{id}/approve [agent_human_only]]`, `[POST /api/v1/ai/analyses [agent_human_only]]` |
| T18 idempotency: scoped per actor, mismatch `409`, secret routes refuse keys | `integration/test_catalog_idempotency_audit.py::test_keys_are_scoped_per_actor_and_operation`, `::test_same_key_different_payload_conflicts`, `integration/test_agent_tokens_api.py::test_create_refuses_idempotency_key` |
| T17 unknown mutating query parameter `422`, dry run writes nothing | `integration/test_agent_tokens_api.py::test_revoke_dry_run_unknown_and_idempotency_key` |
| Rotation kills the old secret; snippets carry no token | `integration/test_agent_tokens_admin.py::test_rotate_kills_the_old_secret_and_shows_the_new_one_once`, `::test_snippets_reference_the_env_var_never_the_token` |

## MCP (T12, D30)

| Control | Test |
|---|---|
| Disabled → `404`; only `POST` (`405`, `Allow: POST`); no slash redirect | `integration/test_mcp.py::test_disabled_by_default_and_enabled_by_settings_without_restart`, `::test_only_post_is_accepted`, `::test_mcp_and_mcp_slash_are_served_without_redirect` |
| Missing/invalid/revoked → `401`; revocation applies on the next call | `integration/test_mcp.py::test_missing_invalid_and_revoked_tokens_get_401`, `::test_revocation_applies_on_the_next_call`, `integration/test_mcp_writes.py::test_revoked_token_cannot_write` |
| Session cookie never authenticates `/mcp`; foreign Host/Origin | `integration/test_mcp.py::test_session_cookie_never_authenticates_mcp`, `::test_foreign_host_and_origin_are_rejected` |
| 1 MiB body cap, 300/min per token, stateless | `integration/test_mcp.py::test_oversized_request_is_rejected_before_the_sdk`, `::test_requests_are_rate_limited_per_token`, `::test_stateless_mode_keeps_no_session` |
| stdio bridge: no token in argv, bad token exits 3 | `integration/test_mcp_stdio_bridge.py`, `clients/accessionctl/tests/test_mcp_bridge.py` |

## Host isolation (T6, T7)

T6 and T7 are host-trust threats: the controls are deployment ones (a separate Unix account for the
agent, no `/data` bind, the agent outside the `docker` group; deployment.md §8.5 and the M8-12
guide), so their residual risk is accepted in security.md §8. The application's part of the
control is tested (added at M8-10, which found these rows missing):

| Control | Test |
|---|---|
| `/data` is created `0700` (only the container UID can read the database and photos) | `integration/test_data_dir.py::test_preflight_creates_private_dirs` |
| `accession-admin doctor` warns when `/data` is readable by other accounts | `integration/test_admin_cli.py::test_doctor_warns_when_the_data_dir_is_readable_by_others` |
| `accessionctl` (every module, the stdio bridge included) is a network client only: no server package, SQLite, ORM, Docker or process launcher | `clients/accessionctl/tests/test_mcp_bridge.py::test_no_cli_module_can_reach_the_database_docker_or_the_host`, `::test_the_bridge_never_touches_the_backend_or_the_host` |
| Agent tokens never reach `admin`/operator routes (backup, restore, export, settings, tokens) | `integration/test_permission_matrix.py::test_route_refuses_the_credential` |

## Request handling (R2-02, T17)

| Control | Test |
|---|---|
| Bodies over 1 MiB `413` whatever the type, declared or streamed; nothing read past the limit | `integration/test_body_limit.py::test_declared_length_over_limit_is_refused_unread[*]`, `::test_chunked_body_stops_at_the_limit[*]` |
| R2-02: every `413` carries `Connection: close`; the real server drops the connection | `integration/test_body_limit.py::_drive` (asserted on every 413), `::test_multipart_login_over_limit_via_http`, `::test_server_closes_the_connection_after_a_413` |

## Outbound requests: SSRF (T11)

| Threat / control | Test |
|---|---|
| Non-HTTPS, non-allowlisted, credentials-in-URL refused before any request | `integration/test_providers.py::test_policy_refuses_bad_urls_before_any_request[*]` |
| DNS answers that are private/loopback/CGNAT/link-local/metadata refused | `integration/test_providers.py::test_hosts_resolving_to_non_public_addresses_are_refused[*]` |
| Redirects: allowlist only, to a private IP refused, at most 3 | `integration/test_providers.py::test_redirects_are_followed_only_within_the_allowlist` |
| DNS rebinding: connection pinned to the checked address; each hop re-resolved, re-validated, re-pinned | `integration/test_providers.py::test_connections_go_to_the_validated_address_with_the_hostname_for_tls`, `::test_a_rebinding_answer_after_the_check_is_never_used`, `::test_each_redirect_hop_is_resolved_validated_and_pinned_again` |
| Oversized and compressed responses (2 MB JSON / 15 MB image, gzip bomb, other encodings) | `integration/test_providers.py::test_size_caps_apply_to_declared_and_streamed_bodies`, `::test_a_gzip_bomb_is_refused_without_inflating_it_on_the_pinned_transport`, `::test_other_content_encodings_and_corrupt_bodies_are_refused` |
| Deadlines bound every read | `integration/test_providers.py::test_a_trickling_body_is_cut_at_the_total_deadline`, `::test_the_pinned_transport_bounds_every_socket_read_by_the_deadline` |
| Suffix allowlist entries match exactly one label (Open Library cover redirects) | `integration/test_providers.py::test_suffix_entries_match_exactly_one_label[*]`, `::test_openlibrary_cover_redirect_chain_passes_the_image_policy` |
| Provider-controlled image paths cannot steer `resolve_image` off the image host | `integration/test_security_hardening.py::test_a_tmdb_poster_path_cannot_steer_the_image_fetch[*]`, `::test_open_library_cover_ids_are_integers_only[*]` |
| Provider artwork passes the upload checks | `integration/test_images.py::test_provider_cover_goes_through_the_same_checks` |
| AI endpoint policy (public HTTPS 443, private opt-in, link-local always refused, no redirects) | `integration/test_ai.py` (M7 checklist rows in security.md §10) |
| Tests never reach the network | `integration/test_providers.py::test_the_real_network_is_unreachable_from_tests` |

Google Books is listed in the T11 allowlist but has no adapter in this release; nothing fetches
`www.googleapis.com` or `books.google.com`.

## Uploads and images (T10)

| Threat / control | Test |
|---|---|
| Type from the bytes, not the name or declared type; polyglot stored as a clean re-encode | `integration/test_images.py::test_type_comes_from_the_bytes_not_the_name_or_declared_type` |
| SVG, HTML, GIF, PDF and wrong magic → `415` | `integration/test_images.py::test_other_types_are_415[*]` |
| Corrupt, truncated, PNG header bombs, >50 MP → `422`, nothing stored | `integration/test_images.py::test_corrupt_and_bomb_files_are_422[*]` |
| JPEG header bombs (huge or extreme dimensions) → `422 image_too_many_pixels` | `integration/test_security_hardening.py::test_a_jpeg_header_bomb_is_refused_before_decoding[*]` |
| Oversized `413` without reading the body | `integration/test_images.py::test_oversized_uploads_are_413_without_reading_the_body` |
| EXIF/GPS/XMP/ICC stripped; HEIC, PNG, WebP accepted and sanitised | `integration/test_images.py::test_upload_strips_exif_gps_and_applies_orientation`, `::test_png_webp_and_heic_are_accepted_and_sanitised`, `unit/test_heif_decoder.py::test_heic_is_decoded_and_re_encoded_without_its_metadata` |
| Storage keys never from user input | `integration/test_images.py::test_store_refuses_anything_but_generated_keys` |
| Decode concurrency bounded | `integration/test_image_decode_limit.py::test_decode_slots_bound_concurrency_and_can_be_resized` |
| Agent cannot delete/replace an image | `integration/test_images.py::test_an_agent_cannot_delete_or_replace_an_image_without_review`, `integration/test_m6_gate.py::test_an_agent_image_delete_is_refused_with_no_proposal` |

## Injection and rendering (T3, T9)

| Threat / control | Test |
|---|---|
| FTS5 operators and quotes are literal text | `unit/test_search_text_query.py::test_fts5_syntax_is_always_literal_text` |
| Provider text with HTML/"instructions" stays a candidate | `integration/test_metadata.py::test_resolve_stages_provider_candidates_when_nothing_local_matches` |
| AI output is data; injection titles change nothing | `integration/test_ai.py::test_adversarial_output_is_rejected_as_data` |
| The SPA has no raw HTML sinks (`dangerouslySetInnerHTML`, `innerHTML`, `eval`, …) | `unit/test_frontend_html_sinks.py::test_no_raw_html_sinks_in_the_spa` |
| No third-party URLs in the built SPA | `make check-assets` (`pnpm check:assets`) |

## Logging and secrets (T4, T14)

| Threat / control | Test |
|---|---|
| Scrubber masks tokens, bearer, key/password params, setup codes | `unit/test_log.py::test_scrubber_masks_corpus`, `::test_scrub_keeps_uuids_intact_but_masks_setup_codes` |
| Logs carry no credentials; access log uses the route template, no query | `integration/test_auth_api.py::test_logs_contain_no_credentials`, `integration/test_runtime_api.py::test_access_log_uses_route_template_and_no_query` |
| Token shown once, DB holds only the hash | `integration/test_agent_tokens_api.py::test_create_shape_and_the_secret_is_shown_once` |
| T14 exports exclude password hashes, token hashes and public ids, sessions, idempotency records, `secrets/`; users are names and roles only (M8-01) | `integration/test_export.py::test_json_export_is_versioned_complete_and_secret_free`, `::test_csv_export_is_a_zip_of_tables_with_a_manifest` |
| T14 archives exclude `secrets/`, `ai-staging/`, sessions and idempotency rows; agent token hashes redacted (M8-02, api-contract §15 B4) | `integration/test_backup_archive.py::test_secrets_staging_sessions_and_token_hashes_are_excluded` |
| A restored token cannot authenticate until rotated; no session survives a restore (§15 B9) | `integration/test_restore.py::test_restored_token_does_not_authenticate_before_rotation`, `::test_restored_instance_serves_search_images_and_logins`, `::test_clean_instance_restore_brings_everything_back` |
| Export, backup status and backup requests are admin-only, people only | `integration/test_export.py::test_export_requires_admin`, `integration/test_backup_archive.py::test_backup_routes_are_admin_only`, `::test_a_backup_requested_by_a_demoted_admin_fails`, `integration/test_permission_matrix.py::test_route_refuses_the_credential` |
| CLI export files are `0600` and never overwrite silently | `integration/test_export.py::test_cli_export_writes_private_files` |
| TMDB key entered in Settings: admin-only, people only, write-only (never returned), `$DATA_DIR/secrets/` `0600`, never in the DB, audit, idempotency records, logs, export, backup or `doctor`; `TMDB_API_KEY` wins and locks it; no `Idempotency-Key` | `integration/test_provider_credentials.py::test_save_a_key_makes_tmdb_configured_and_never_returns_it[*]`, `::test_replace_and_remove_are_audited_without_the_key`, `::test_key_never_in_logs_export_backup_or_doctor`, `::test_env_key_wins_and_is_read_only`, `::test_requires_admin_and_refuses_idempotency_keys`, `::test_malformed_key_is_422_without_echoing_it[*]`, `integration/test_permission_matrix.py::test_route_refuses_the_credential` |

## Backup, restore and retention (M8-02, M8-03, M8-04)

| Control | Test |
|---|---|
| Retention prunes only app-created archives (name pattern **and** manifest id), never other files, renamed archives or unreadable ones | `integration/test_backup_archive.py::test_retention_prunes_only_old_generations` |
| An archive is verified completely (manifest, allowed names, exact member set, sizes, SHA-256) before a restore trusts it; a damaged archive changes nothing | `integration/test_backup_archive.py::test_verify_rejects_tampered_archives`, `integration/test_restore.py::test_a_damaged_archive_changes_nothing` |
| Restore refuses beside a running app (instance lock), an existing catalog without `--force`, an archive from a newer schema | `integration/test_restore.py::test_refuses_while_an_app_uses_the_data_dir`, `::test_refuses_an_existing_catalog_without_force`, `::test_refuses_an_archive_from_a_newer_schema`, `unit/test_maintenance_gate.py::test_instance_lock` |
| The maintenance gate refuses writes during the snapshot (`503 MAINTENANCE_IN_PROGRESS`, `Retry-After`), across processes; reads continue | `unit/test_maintenance_gate.py::test_a_held_gate_refuses_mutations_with_retry_after`, `::test_the_gate_works_across_processes`, `integration/test_backup_archive.py::test_writes_get_503_while_the_gate_is_held_and_reads_continue` |
| No dangling images: every referenced original and variant is in the archive; a missing one is reported | `integration/test_backup_archive.py::test_archive_holds_db_every_referenced_image_manifest_and_export`, `::test_a_missing_image_is_reported_not_silently_dropped` |
| A full disk fails a backup as `disk_full` (job and CLI) and leaves no archive | `integration/test_backup_archive.py::test_a_full_disk_fails_the_backup_as_disk_full_and_leaves_no_archive` |
| A failed migration leaves the DB untouched and the app not ready; a restore rolls back reproducibly | `integration/test_upgrade_rehearsal.py::test_failed_upgrade_is_safe_and_recovery_by_restore_is_reproducible`, `::test_restoring_an_old_archive_into_a_clean_instance_upgrades_it` |

## Resilience (M8-08)

See `docs/resilience.md` and `integration/test_resilience.py` (provider/AI offline, SQLite busy,
disk full, interrupted upload, killed job, restart with an idempotency key, token revoked between
steps).

## Supply chain (T19, R1-23)

| Control | Evidence |
|---|---|
| Every GitHub Action pinned to a commit SHA with a version comment | `unit/test_supply_chain_pins.py::test_every_action_is_pinned_to_a_commit_sha_with_its_version[*]` |
| Every Dockerfile base image (and the syntax frontend) pinned by digest; no build arg chooses a base | `unit/test_supply_chain_pins.py::test_every_dockerfile_base_image_is_pinned_by_digest` |
| Tool images `make` runs (Trivy) pinned by digest | `unit/test_supply_chain_pins.py::test_tool_images_run_by_make_are_pinned_by_digest` |
| Known-vulnerability scan of locked production dependencies | `make audit` (pip-audit on both `uv.lock`s, `pnpm audit --prod --audit-level high`); needs the network; part of `make ci`. Result 2026-11-08: no known vulnerabilities. |
| Image vulnerability scan | `make image-scan` (Trivy, fixable HIGH/CRITICAL fail) |
| Licences | `make licenses`, `make notices-check` |
