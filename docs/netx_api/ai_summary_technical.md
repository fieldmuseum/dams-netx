# NetX API client — `utils/netx_api.py`

*Part of the [clean-up assessment](../repo/ai_summary_technical.md). API reference:
<https://developer.netx.net/>.*

## What it is now

`utils/netx_api.py` has two layers:

- **`NetXClient`** — for new code (the integration uses it). One `requests.Session`, a base
  URL and token from `.env` (`NetXClient.from_config(netx_env='LIVE'|'TEST')`), timeouts on
  every request, and:
  - `call(method, params)` / `result(...)`: JSON-RPC 2.0, raising `NetXApiError` (with the
    JSON-RPC `code` and `data`) on an HTTP or JSON-RPC error;
  - `iter_query(query, data, page_size)` / `query(...)`: `getAssetsByQuery` paged to the end,
    with `exact_clause()` and `range_clause()` to build the query (system fields use
    `"field"`, custom attributes `"attribute"`);
  - `get_assets`, `get_asset_attributes`, `set_asset_attributes`, `get_folder_by_path`;
  - `import_asset`, `reimport_asset` (multipart uploads, file handles closed) and
    `download_file` (streams to a `.part` file, then renames).
- **The `netx_*` functions** — kept with their signatures for the existing scripts. They
  build a client per call and return NetX's whole JSON-RPC response, so a JSON-RPC error is
  still returned as `{"error": {...}}` (scripts such as `netx_add_folder.py` check for it).
  They now raise `NetXApiError` only when NetX can't be reached or returns an HTTP error.

## Facts from the NetX docs that shaped the fixes

- `method` must be a string; JSON-RPC calls must be POSTs to `/api/rpc`.
- Auth header: `Authorization: apiToken <token>`, on every request including file transfers.
- `updateAsset` "updates asset filename and/or name". Custom attributes are set with
  `setAssetAttributes(assetId, {"Name": ["value"]})`. The docs don't say whether attributes
  left out are kept or cleared (gap NX-11).
- Files: `GET /api/file/asset/<id>` (original), `/zoom`, `/preview`, `/thumbnail`.
- Imports: `POST /api/import/asset` (multipart `file`, `folderId`, `fileName`);
  `PUT /api/import/asset/<id>` (reimport); `POST /api/import/asset/<id>/version` checks in a
  file that "MUST have already been uploaded" — it takes no file.
- Dates in searches are epoch milliseconds; no maximum page size is documented.

## Known gaps

### NX-1 — JSON-RPC `method` sent as a list
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — a trailing comma made `method`
a 1-item tuple, sent as `["getAssets"]` (main, line 50), where JSON-RPC requires a
string.** It is now a string; `test_request_body_method_is_a_string` covers it.

### NX-2 — No timeouts
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — JSON-RPC calls and uploads had
no timeout (line 129), so a hung NetX hung the nightly run.** Calls use (30 s connect,
300 s read); file transfers (30 s, 30 min).

### NX-3 — A network error crashed with `UnboundLocalError`
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — on a `RequestException` it
printed and then returned `r.json()` with `r` never assigned (lines 141–143).** It now
raises `NetXApiError` from the original error.

### NX-4 — Upload file handles never closed
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `open(file, 'rb')` was passed
to `requests` and never closed (line 131).** Uploads open the file in a `with` block.

### NX-5 — Searches silently truncated
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `netx_get_asset_by_field` and
`netx_get_asset_by_range` fetched one page, capped at 200 and 1,000 results (lines 591,
671), and dropped the rest with only a `print`.** They now page to the end (optional
`max_results`); `test_get_asset_by_field_returns_all_pages` covers 250 results.

### NX-6 — `netx_api_try_request` used GET
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — it sent JSON-RPC by GET to the
base URL (line 157); NetX accepts JSON-RPC only by POST to `rpc/`.** Fixed.

### NX-7 — Reimport, version and file retrieval could not work
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `netx_reimport_asset` put an
open file object inside the JSON body (line 854), which can't serialize;
`netx_version_asset` posted a JSON-RPC body where NetX wants form fields;
`netx_retrieve_asset_file` POSTed and parsed the file as JSON (line 1136).** Reimport is a
multipart PUT; version posts `fileName` as a form field; retrieval GETs the file, to
`dest_path` or as bytes.

### NX-8 — Attributes "updated" with `updateAsset`
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — the draft EMu→NetX sync called
`netx_update_asset` to set custom attributes (line 725 is the method it used); NetX's
`updateAsset` sets only name and file name.** Added `netx_set_asset_attributes` and
`NetXClient.set_asset_attributes`; `netx_update_asset`'s docstring now says so.

### NX-9 — `netx_test` vs `netx_env`
**PARTLY RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — two search functions
named their env argument `netx_test` (lines 520, 602) while every other function uses
`netx_env`.** Both now take `netx_env`; `netx_test` still works so existing callers don't
break. Still standing: remove `netx_test` once no script passes it.

### NX-10 — Dates converted as UTC
`convert_date_for_netx` reads "YYYY-M-D [H:M:S]" as UTC, while callers pass local
(America/Chicago) times, so a `modDate` window is off by 5–6 hours. Harmless for
"changed in the last N days" windows with overlap; fix before relying on exact cut-offs
(take an aware `datetime`, or a time zone).

### NX-11 — `setAssetAttributes` replace-or-merge is undocumented
The NetX docs don't say whether attributes missing from a `setAssetAttributes` call are
kept or cleared. Code that sets attributes should send the asset's full attribute set
(read it with `getAssetAttributes` first), which is right under either behaviour. The
integration does this. Confirm on a TEST asset and record the answer here.

### NX-12 — Paging order is unspecified
`iter_query` pages by `startIndex` with no sort unless one is given; if assets change
mid-search NetX may shift rows between pages. `iter_query` drops repeats, but could miss a
row. Pass a stable `sort` once a sortable unique field is confirmed (gap: confirm whether
`assetId` is sortable).

### NX-13 — Module-level functions make a new session per call
Each `netx_*` call builds a `NetXClient` and a new HTTP session, so a script that makes
thousands of calls opens thousands of connections. Scripts that loop (e.g.
`netx_add_folder.py`, `netx_update_collections.py`) should build one `NetXClient` and use
it.
