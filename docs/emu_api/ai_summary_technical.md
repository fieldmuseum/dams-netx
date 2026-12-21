# EMu REST API client — `utils/emu_api.py`

*Part of the [clean-up assessment](../repo/ai_summary_technical.md). API reference:
<https://help.emu.axiell.com/emurestapi/latest/>.*

## What it is now

Every public function keeps its name and arguments. Underneath, each one now:

1. picks the env once — the `emu_env` argument if given, else `EMU_ENV` in `.env`, else
   TEST (`emu_api_resolve_env`) — and uses it for the base URL **and** the token;
2. signs in inside `emu_api_session()`, a context manager that always signs out again by
   deleting **only its own token** (`DELETE /{tenant}/tokens/{id}`, the id read from the
   JWT's `jti` claim);
3. sends requests through `emu_api_send()`, which applies a timeout and keeps the renewed
   token EMu returns with each response;
4. raises `EMuApiError` (a `RuntimeError`) for API errors and `ValueError` for bad
   arguments.

Searches are a POST with `X-HTTP-Method-Override: GET` and a form-encoded JSON `filter`
(`emu_api_build_filter` builds it), as the API docs recommend to stay under URL length
limits. Table schemas are cached for the run. New helpers: `emu_api_session`,
`emu_api_send`, `emu_api_search`, `emu_api_build_filter`, `emu_api_patch_operations`,
`emu_api_media_id`, `emu_api_token_id`.

PR #99 adds a class-based client, `utils/emu_rest.py` (`EMuRestClient`), built the same
way. The integration uses that one; see gap REPO-6 in the repo doc for converging the two.

## Known gaps

### EMU-1 — Every call ended every session of the API account
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — after each request,
`emu_api_delete_tokens` called `DELETE /{tenant}/tokens` (main, line 141), which deletes
all tokens of the signed-in account — and, for an admin account, everyone's.** A
concurrent run with the same account (such as PR #99's scheduled sync) would lose its
session mid-run. Sign-out now deletes only the caller's own token;
`all_tokens=True` is required for the old behaviour.
`test_session_signs_out_only_its_own_token` covers it.

### EMU-2 — The token could come from the other env
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `emu_api_get_token` and
`emu_api_delete_tokens` ignored their `emu_env` argument and read `EMU_ENV` from `.env`
(lines 48, 112), while `emu_api_setup_request` picked the base URL from its own
`emu_env`.** With `EMU_ENV="LIVE"` in `.env`, a call with `emu_env="TEST"` sent a LIVE token
to the TEST server (or the reverse). The env is now resolved once and used for both.

### EMU-3 — Schema and resource lookups leaked licensed sessions
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `emu_api_get_schema` and
`emu_api_get_resources` (lines 269, 212) signed in and never signed out; a range search
called `get_schema` each time, so each search left a session open until it timed out
(30 minutes by default), each holding an EMu licence.** Both now run inside
`emu_api_session()`, and schemas are cached per table and env.

### EMU-4 — Search filters broke on apostrophes
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — the filter was built with
`urllib.parse.quote(str(dict))` and then every `%27` replaced by `%22` (line 463), so
`"O'Brien"` became `"O"Brien"`, and `None`/`True` weren't valid JSON.** Filters are now
`json.dumps(...)` sent as form data.

### EMU-5 — Range searches mis-detected dates and failed on numbers
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `re.match` on the range's first
value (line 444) raised `TypeError` for numbers, and missed dates without zero-padding
("2024-1-5").** `emu_api_build_filter` handles both; it is tested without a server.

### EMU-6 — Media saved to the TEST folder in LIVE runs, file handles left open
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `emu_api_get_media` always
wrote to `TEST_EMU_FILE_OUT` (line 661), loaded the whole file in memory and didn't
close it; `emu_api_ingest_media_http` never closed its upload (line 745).** Media now
streams to `dest_dir` (default `EMU_FILE_OUT` or `TEST_EMU_FILE_OUT` by env), and both use
`with`.

### EMU-7 — 10-second timeouts, `print` instead of logging
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — searches, schema lookups and
sign-outs timed out after 10 s, too short for a large result set, and each function
printed its progress.** Requests now use (30 s connect, 300 s read), media (30 s, 900 s),
and progress goes to `logging`.

### EMU-8 — Searches return one response with no paging
`emu_api_query_text` sends no `limit`, so EMu decides how many matches to return in one
response, and a `Next-Search` header is ignored. Fine for lookups by irn or GUID; for
"everything changed since …" use PR #99's `EMuRestClient.search`, which pages. Add
`limit` and `Next-Search` handling here if scripts keep using this module for bulk
searches.

### EMU-9 — PATCH semantics for grouped and reference columns are undocumented
The API docs show PATCH paths for atoms (`/NamOrganisation`) and whole tables
(`/NamOtherNames_tab` with a list), but not for a column inside a `_grp`, nor how to write
a reference (`{"id": "emu:/fmnh/erights/46"}` vs an irn). `emu_api_update_record` sends
values as given. Confirm against TEST EMu before writing to grouped or reference columns
(the integration's write-back refuses them until then).

### EMU-10 — One token per call
Each public function signs in and out, so a script that updates 1,000 records makes 3,000
requests. Loops should use `emu_api_session()` with `emu_api_send` (or `EMuRestClient`
once PR #99 merges).
