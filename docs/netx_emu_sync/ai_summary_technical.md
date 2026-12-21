# NetX ↔ EMu sync through the APIs — technical summary

Branch: `feature/netx-emu-sync` (built on `cleanup/pre-integration`, with draft PR #99's
branch `gitlab-scheduled-runs` merged in). Code: [`netx_emu_sync/`](../../netx_emu_sync/),
run as [`sync_emu_netx.py`](../../sync_emu_netx.py). Tests:
[`tests/test_netx_emu_sync.py`](../../tests/test_netx_emu_sync.py).

## What it does

Today NetX gets EMu's data in a nightly batch: EMu's XML exports → `prep_emu_xml.py` →
a DSS file that NetX's DSS job reads, and `prep_emu_media.py` → NetXIO for files. Nothing
goes back from NetX to EMu. The sync does the same work record by record through the
[EMu REST API](https://help.emu.axiell.com/emurestapi/latest/) and the
[NetX JSON-RPC API](https://developer.netx.net/), and adds the way back:

| Direction | What it changes | Which records |
|---|---|---|
| `emu-to-netx` | NetX attributes, from the EMu multimedia record. With `--media`, imports the file of a record NetX has no asset for; with `--reimport --irn`, replaces a named asset's file. | Published multimedia changed in the window (PR #99's `published_multimedia` filter), or `--irn` |
| `netx-to-emu` | Only the EMu columns listed in `data/config/netx_to_emu_fields.csv` (empty by default, so nothing) | Assets modified in the window (`modDate`), or `--asset-id` |
| `both` | `netx-to-emu`, then `emu-to-netx` | as above |

```
python3 sync_emu_netx.py emu-to-netx --irn 1213735                 # TEST, dry run
python3 sync_emu_netx.py emu-to-netx --since 2026-12-01 --until 2026-12-02 --report out.csv
python3 sync_emu_netx.py emu-to-netx --irn 1213735 --media --apply # import if missing
python3 sync_emu_netx.py both --env LIVE --apply --irn 1213735
```

It changes nothing without `--apply`. `--env` (default TEST) picks both EMu and NetX. The
exit status is 0 when done, 1 if any record had a conflict or error, 2 for bad arguments.
The old `emu_to_netx_updates.py LIVE|TEST` and `netx_to_emu_updates.py LIVE|TEST` still
work: they run the new sync over the last two days (and change nothing without `--apply`).

Settings in `.env` (see `.env.example`): the existing `DSS_XML`, `CONDITIONS_CSV`,
`DEPARTMENT_CSV`, `LOG_OUTPUT`, `[TEST_]EMU_API_*` and `[TEST_]NETX_API_*`, plus
`NETX_EMU_WRITEBACK_CSV`, `NETX_MEDIA_ROOT_FOLDER` and `SYNC_WORK_DIR` (all optional).

## Design

**It reuses the nightly pipeline instead of re-implementing it**, so a value set through
the API is the one the nightly DSS run would set:

1. `emu_records.dss_fields` writes one EMu REST record as the rows of EMu's five
   multimedia exports with PR #99's `Builder` (following references and reverse
   attachments to catalogue, event and exhibit-object records), then runs the existing
   `prep_emu_xml.parse_emu_to_dss` on them.
2. `mapping.load_attribute_map` reads the DSS column → NetX attribute map from
   `syncedMetadata.xml` (fixed on `cleanup/pre-integration`: it used to return `{}`).
3. `mapping.dss_value_to_netx` converts a DSS value as NetX's DSS does: a quoted list
   (`"Botany","Zoology"`) becomes several values, anything else one value, and an empty
   value clears the attribute (the map uses `skip_null="false"`). Comparisons treat
   `["a, b"]` and `["a", "b"]` as the same, in case NetX split unquoted text.
4. Files are downloaded and prepared by `prep_emu_media.copy_file_to_staging` with PR
   #99's `api_fetcher`, so imports carry the same embedded identifier as NetXIO's.
5. Clients: PR #99's `utils/emu_rest.EMuRestClient` for EMu (signed in once, signed out
   at the end, records cached) and `utils/netx_api.NetXClient` from the clean-up branch.

**Field ownership.** EMu owns every attribute in `syncedMetadata.xml`. NetX owns the
attributes listed in `netx_to_emu_fields.csv`; listing one there also stops
`emu-to-netx` from overwriting it. Only plain text columns and `DetSubject_tab`,
`AudSubjectOrientation_tab` and `AudSubjectPart_tab` may be listed: identifiers, file
names, publishing and security columns, audit columns and columns transformed on the way
to NetX are refused (`mapping.PROTECTED_EMU_COLUMNS`). Because each field has one owner,
the two directions don't undo each other, and a second run finds nothing to change.

**Matching.**
- EMu → NetX: the asset whose file name is DSS's `NetxFilename` (AudIdentifier +
  MulIdentifier's extension), else the asset whose `IRN` attribute is the irn. Two
  assets, or an asset whose `IRN` is another record's, is a *conflict*.
- NetX → EMu: the record whose irn is the asset's `IRN` attribute, else the record whose
  `AudIdentifier` is the asset's `Identifier` attribute (or file name without its
  extension). An irn whose record has another AudIdentifier, or an identifier on two
  records, is a *conflict*.

**Safety.**
- Dry run unless `--apply`; TEST unless `--env LIVE`.
- On LIVE, `--apply` with a date window is refused until PR #99's `NetX_emultimedia`
  export is marked `confirmed=True` (its search criteria are inferred). `--irn` is allowed.
- Never creates an EMu record, never deletes anything in either system, never clears an
  EMu column because a NetX value is empty, never creates NetX folders.
- `setAssetAttributes` is sent the asset's current attributes with the changed ones
  replaced, which is right whether NetX replaces all attributes or merges (gap SYNC-2).
- One record's error is that record's result; the run carries on. Conflicts and errors
  are logged as warnings, so `utils/run_report.py` counts them; `--report` writes every
  result (direction, action, irn, asset, file name, changes, message) to a CSV.

| Module | Role |
|---|---|
| `mapping.py` | Field maps (DSS and write-back), value conversion and comparison |
| `emu_records.py` | One EMu REST record → DSS fields, through PR #99's Builder and `parse_emu_to_dss` |
| `emu_to_netx.py` | `EmuToNetx`: match, compare, update, import, re-import |
| `netx_to_emu.py` | `NetxToEmu`: match, compare, JSON Patch to EMu |
| `report.py` | `SyncResult` / `SyncReport`: per-record outcome, summary, CSV |
| `cli.py` | Arguments, window, LIVE guard, clients; `sync_emu_netx.py` runs it |

## Tests

`tests/test_netx_emu_sync.py` (74 tests) runs offline in CI. It uses PR #99's sample EMu
records and fake EMu client, plus a fake NetX that keeps assets in memory. It covers value
conversion and the write-back allow-list, DSS fields from an API record, both directions
(dry run, apply, idempotence, conflicts, missing records, import and re-import, one bad
record not stopping the rest), the report, argument checks including the LIVE guard,
both directions end to end through `cli.main`, and the old scripts' wrappers.

Not tested: a run against the real TEST EMu or NetX (gap SYNC-1).

## Known gaps

Entries are marked in place when fixed: **RESOLVED in PR #…**, **PARTLY RESOLVED**, or
**NOT A DEFECT**.

### SYNC-1 — Not yet run against TEST EMu and NetX
Every test uses fakes built from the API documentation and PR #99's sample records. Before
any `--apply`: run `emu-to-netx --irn <a few irns>` on TEST, compare the reported changes
with what the nightly DSS set on those assets, then apply one record and check it in NetX.

### SYNC-2 — `setAssetAttributes` replace-or-merge is undocumented
NetX's documentation doesn't say whether attributes left out are kept or cleared, so the
sync sends every current attribute with the changed ones replaced. If NetX refuses
read-only attributes in that set, or merges (confirm on TEST), send only the changes
(`EmuToNetx.set_attributes`).

### SYNC-3 — NetX's import response is assumed to name the new asset
`imported_asset_id` looks for `assetId` or `id`. If NetX returns neither, the sync looks
the asset up by file name. If NetX hasn't indexed it yet, the result says so and the next
run sets its attributes. Check the real response on TEST.

### SYNC-4 — A changed EMu file can't be detected
`prep_emu_media` embeds the XMP Identifier in jpg/dng/tif copies before NetX gets them,
so NetX's checksum never equals EMu's `ChaMd5Sum`. The sync therefore replaces a file only
when asked (`--media --reimport --irn`). To detect changes, carry `ChaMd5Sum` into a NetX
attribute through the DSS map and compare that.

### SYNC-5 — The nightly DSS still writes NetX-owned attributes
An attribute listed in `netx_to_emu_fields.csv` must also be removed from
`syncedMetadata.xml`, or the nightly DSS run overwrites the NetX edit with EMu's value
before `netx-to-emu` copies it to EMu. Until then, run `netx-to-emu` before the nightly
exports. Nothing is listed yet, so this doesn't happen today.

### SYNC-6 — Unpublished and deleted records are left to the nightly pipeline
The sync only updates and imports records published to the DAMS. Removing the assets of
unpublished or deleted records stays with the existing audit exports and
`netx_remove_asset.py`.

### SYNC-7 — "Published" is inferred
Records count as published when `AdmPublishWebPassword` is `Yes`, as in PR #99's
`published_multimedia`. EMu's own export criteria haven't been compared; LIVE date-window
runs are refused until they are (see Safety).

### SYNC-8 — File names keep the case of the EMu file's extension
NetX file names end with MulIdentifier's extension as typed (e.g. `.JPG`), and matching by
`fileName` is exact; the `IRN` attribute is the fallback. Separately (pre-existing),
`prep_emu_media` only tags lower-case extensions (`(dng|jpg|jpeg|tif|tiff)+$`), so `.JPG`
files reach NetX untagged.

### SYNC-9 — Two rules for the file extension (pre-existing)
`prep_emu_media.prep_file` takes everything after the last dot (`(.*)(\..*)`), and
`prep_emu_xml` takes only a final 2–4 character extension (`(.*)(\..{2,4}$)`). A
MulIdentifier with no dot gives `AudIdentifier + MulIdentifier` in both, and one with a
longer extension gives different names in each, so NetXIO's file and DSS's key would
disagree. The sync uses the DSS name throughout. Pick one rule (in `prep_emu_xml`) and use
it in both.

### SYNC-10 — Windows use the machine's time zone
The NetX window is whole days in local time (PR #99's Docker image sets
`TZ=America/Chicago`); EMu's is whole days in date mode. Overlapping windows are harmless,
since a second run changes nothing.

### SYNC-11 — No concurrency control
EMu PATCHes are sent without the record's version, and NetX attributes are read, then
written. An edit made between the two can be overwritten. The window is small; if it
matters, check whether EMu's API can make an update conditional on the record's version.

### SYNC-12 — One NetX search per record
Each EMu record costs a `getAssetsByQuery` (two if the file name doesn't match). That's
fine for a nightly window. A large back-fill should batch file names into one query.
`EMuRestClient` also caches every record it reads for the whole run.

### SYNC-13 — Where new assets go in NetX is assumed
New files go to the department folder from `DEPARTMENT_CSV`, under
`NETX_MEDIA_ROOT_FOLDER`. Check this against where NetXIO puts them (`netxio.properties`)
before using `--media` on LIVE. Missing folders are an error, not created.

### SYNC-14 — The branch carries PR #99
`feature/netx-emu-sync` merges PR #99's branch, because the sync uses its EMu client and
export builder. Merge PR #99 first, then rebase this branch onto `main`, so its pull
request shows only the sync.
