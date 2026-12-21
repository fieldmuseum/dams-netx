# dams-netx: clean-up assessment before the NetX–EMu integration

*Assessed 2026-12-21 against `main` at `68620f5`, with draft PR #99 (`gitlab-scheduled-runs`) in view.*

This is the overview. It says what should be cleaned up before building API-based
retrieval, update and sync of media files and records between EMu and NetX, and why.
Each component's details and backlog are in its own doc:

| Component | Doc | Code |
|---|---|---|
| NetX API client | [docs/netx_api/ai_summary_technical.md](../netx_api/ai_summary_technical.md) | [utils/netx_api.py](../../utils/netx_api.py) |
| EMu REST API client | [docs/emu_api/ai_summary_technical.md](../emu_api/ai_summary_technical.md) | [utils/emu_api.py](../../utils/emu_api.py) |
| Tests and CI | [docs/tests_ci/ai_summary_technical.md](../tests_ci/ai_summary_technical.md) | [tests/](../../tests/), [.github/workflows/tests.yml](../../.github/workflows/tests.yml) |
| Repo structure, config, scripts | this doc | repo root |

## Branches

| Branch | From | Purpose |
|---|---|---|
| `develop` | `main` | The branch for new development. Clean-up and feature branches merge here first. |
| `cleanup/pre-integration` | `develop` | The fixes and refactoring this assessment recommends, the tests and the CI workflow. |
| `feature/netx-emu-sync` | `cleanup/pre-integration` + PR #99's branch | The NetX–EMu integration. See `docs/netx_emu_sync/` on that branch. |

## How this fits with draft PR #99

PR #99 (`gitlab-scheduled-runs`, by peteherbst) moves the nightly sync from EMu's XML
exports to the EMu REST API and runs it from GitLab. It adds a second EMu client,
`utils/emu_rest.py` (`EMuRestClient`), and fixes `tasks_dams_netx.py` (`sudo`,
`os.system`, a hard-coded home folder). So this branch:

- does not touch the files PR #99 rewrites (`tasks_dams_netx.py`, `prep_emu_media.py`,
  `check_netxio_errors.py`, `utils/setup.py`'s logging), to keep the two mergeable;
- makes the same change to `requirements.txt` (dropping `decouple`), so that hunk merges
  cleanly;
- fixes the older client, `utils/emu_api.py`, in place rather than replacing it, because the
  existing scripts use it and PR #99 isn't merged. Once PR #99 lands, `emu_api.py` should
  become a thin layer over `EMuRestClient` (gap REPO-6);
- builds the feature branch on `EMuRestClient` and on PR #99's export builder instead of
  writing a third EMu client.

## The recommendations, in order

1. **Fix the API clients first** – everything in the integration goes through them, and
   both had defects that would corrupt or stall a sync:
   - NetX: the JSON-RPC `method` was sent as a 1-item list; requests had no timeout; a
     network error crashed with `UnboundLocalError`; searches were silently cut off at 200
     or 1,000 results; file download, reimport and versioning could not work; custom
     attributes were "updated" with `updateAsset`, which NetX documents as changing only an
     asset's name and file name. → [netx_api doc](../netx_api/ai_summary_technical.md)
   - EMu: every call signed out with `DELETE /tokens`, which ends **every** session of the
     API account, including a concurrent sync's; the LIVE/TEST choice for the token ignored
     the caller's `emu_env`, so a TEST request could carry a LIVE token; schema lookups
     leaked a licensed session each; search filters were built with `str(dict)` and a
     `%27`→`%22` substitution that breaks on apostrophes. → [emu_api doc](../emu_api/ai_summary_technical.md)
2. **Make the tests runnable anywhere, and run them on every push** – on `main`, 4 test
   modules fail to import and 12 more tests fail without the author's `.env` and network.
   Now offline tests run by default, tests that need services are marked `live`, and a
   GitHub Actions workflow runs compile, `pylint --errors-only` and the tests on each
   push. → [tests_ci doc](../tests_ci/ai_summary_technical.md)
3. **Retire the draft sync scripts** – `emu_to_netx_updates.py` and
   `netx_to_emu_updates.py` have never run end to end (gaps REPO-3, REPO-4). Done on
   `feature/netx-emu-sync`: both are now wrappers around `sync_emu_netx.py`.
   → [netx_emu_sync doc](../netx_emu_sync/ai_summary_technical.md)
4. **Then restructure** (later, once PR #99 and the user's local work are merged): move
   scripts into a package, one config loader, logging instead of `print` (gaps REPO-7 to
   REPO-10).

## Known gaps

Entries are marked in place when fixed: **RESOLVED in PR #…**, **PARTLY RESOLVED**, or
**NOT A DEFECT**. "PR #TBD" means the branch named has the fix and its PR has no number yet.

### REPO-1 — `requirements.txt` installs the wrong `decouple`
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `requirements.txt` listed
`decouple`, an unrelated PyPI package (0.0.7); the scripts' `from decouple import config`
lines need `python-decouple`, and are all commented out.** The line is removed, the same
change PR #99 makes.

### REPO-2 — `utils/redact_input.py` is dead and broken
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — the module was copied from
EMu-xml-to-json, was imported nowhere, needed pandas (not a dependency), and its
`__main__` called `redact_input()` without two required arguments.** It is deleted; it
stays in git history.

### REPO-3 — `netx_to_emu_updates.py` would create duplicate EMu records
**PARTLY RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — "updating" a matched
record called `emu_api_add_record`, which inserts a new record (main, line 73); it read
`asset['attribute']` (line 70).** Both are fixed. Still standing: `emu_updates_from_netx`
is used before it is assigned (line 178); `get_dss_xml(config)` is given the whole config
instead of a path (line 54 in `emu_to_netx_updates.py`, same pattern here);
`get_emu_netx_map` returns a list but is indexed like a dict; the final CSV step fails on
an empty list (line 205).

**RESOLVED in PR #TBD (branch `feature/netx-emu-sync`) — the faults still standing above
went with the draft code.** The script is now a wrapper that runs
`sync_emu_netx.py netx-to-emu`, which updates (never creates) EMu records, and only the
columns listed in `data/config/netx_to_emu_fields.csv`.

### REPO-4 — `emu_to_netx_updates.py` can't run
**PARTLY RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — it called
`netx_update_asset(asset_id=...)`, a keyword that function doesn't take (line 103), to set
custom attributes, which `updateAsset` can't set.** It now calls
`netx_set_asset_attributes`. Still standing: EMu REST records have `data`, not
`attributes` (line 86); the inner loop shadows `emu_field`; it reads `'asset.id'` from
results whose key is `id`.

**RESOLVED in PR #TBD (branch `feature/netx-emu-sync`) — the faults still standing above
went with the draft code.** The script is now a wrapper that runs
`sync_emu_netx.py emu-to-netx`, which reads EMu records' `data`, and sets attributes
through `NetXClient.set_asset_attributes`.

### REPO-5 — `tasks_dams_netx.py` runs NetXIO with `sudo` and a hard-coded home folder
Lines 61, 68 and 89 shell out with `os.system` and `sudo`, and `chown` a folder under
`/home/kwebbink/`. Not changed here: PR #99 rewrites this file (subprocess, no `sudo`,
no hard-coded path, exit 1 on failure). Mark resolved when PR #99 merges.

### REPO-6 — Two EMu clients
PR #99 adds `utils/emu_rest.py` (`EMuRestClient`: one session, renewed tokens, paging by
`Next-Search`, streamed downloads, sign-out by token id). `utils/emu_api.py` now behaves
the same way for sign-out and env choice, but keeps its function-per-call shape for the
existing scripts. Once PR #99 merges, re-implement `emu_api`'s functions on
`EMuRestClient` and move write operations (PATCH, POST, media PUT) into it.

### REPO-7 — Scripts live at the repo root, and import each other
28 scripts sit at the root; `tasks_dams_netx.py` imports eight of them as modules, and
tests import them too, so importing must have no side effects (`imu_to_netx.py` raises at
import without `.env`). Recommend a package (e.g. `dams_netx/`) with thin entry-point
scripts, once PR #99 and local work-in-progress are merged, to avoid a large rename
conflict.

### REPO-8 — Config is read relative to the working directory, in several ways
`dotenv_values(".env")` appears in ~70 places (`utils/setup.py`, `utils/rabbit_tools.py`,
`netx_to_emu_mq.py`, tests), so scripts only work when started from the repo root, and
environment variables (as a CI runner or container would set them) are ignored. Recommend
one loader in `utils/setup.py` that reads `.env` from the repo root and lets `os.environ`
override it.

### REPO-9 — `print` instead of logging
Most scripts and `utils/` modules `print`. `utils/netx_api.py` and `utils/emu_api.py` now
log through `logging.getLogger(__name__)`; the rest should follow, so a scheduled run's
log has everything (PR #99 already sends the log to stdout as well as the file).

### REPO-10 — Generic `raise Exception(...)` and bare `except Exception`
Errors are raised as `Exception` throughout, so callers can't tell a config error from an
API error. The two API modules now raise `NetXApiError` / `EMuApiError` (subclasses of
`RuntimeError`, so existing `except Exception` blocks still catch them) and `ValueError`
for bad arguments. The other scripts should follow.

### REPO-11 — Large untracked output files in the working copy
`test_out_fh_proj_mon.json` (2.4 MB), `test_out_fish_proj_mon.json` (1.9 MB),
`ms_team_*.json`, `emurestapi_*_error.json` and `mm_schema_v9.json` sit untracked at the
repo root of the main checkout. Move them under `data/` (if they are fixtures) or
`testing/` (ignored), or add them to `.gitignore`, so they can't be committed by accident.

### REPO-12 — `imu_to_netx.py` is a stub for the retired IMu API
It connects with `imu_api` at import time and does nothing else. Removal recommended
(owner's call); `imu-api` could then leave `requirements.txt`.

### REPO-13 — No formatter or line-length check in CI
`.pylintrc` sets `max-line-length=100`; PEP 8 lets a team raise the limit to 99, so set
99 to match it (new code in `utils/` and `tests/` keeps to 99). CI checks errors only. Once the
backlog above is worked down, add a full `pylint` (or `ruff`) run as a non-blocking step,
then make it blocking.
