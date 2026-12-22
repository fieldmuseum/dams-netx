# Tests and CI — `tests/`, `pytest.ini`, `.github/workflows/tests.yml`

*Part of the [clean-up assessment](../repo/ai_summary_technical.md). pytest docs:
<https://docs.pytest.org/en/stable/>.*

## How to run the tests

```bash
pip install -r requirements.txt
pytest                 # offline tests only (the default)
pytest -m live         # tests that call the TEST EMu / NetX / RabbitMQ in your .env
```

- `pytest.ini` sets `testpaths = tests` and `addopts = -m "not live"`, and registers the
  `live` marker. A test that needs a real `.env` or a network service is marked
  `@pytest.mark.live` (or `pytestmark = pytest.mark.live` for a whole file), and skips
  itself when there is no `.env` (the `live_config` fixture).
- `tests/conftest.py` runs every test from the repo root (the scripts read `.env` and
  `data/` relative to the working directory), and provides `fake_config` and `data_dir`.
- `tests/fakes.py` has `FakeResponse`, `FakeSession` (records each request, answers from a
  queue) and `fake_jwt`, for testing API code without a server.
- Offline tests use the sample data already in the repo: `data/xml_good_examples/`,
  `data/sample_emurestapi_json/`, `data/sample_netxapi_json/`, `data/config/`.

## CI

[.github/workflows/tests.yml](../../.github/workflows/tests.yml) runs on every push to any
branch, on pull requests, and by hand (`workflow_dispatch`). On Python 3.9 (the sync
server) and 3.12 (PR #99's Docker image) it:

1. installs `requirements.txt`;
2. compiles every module (`compileall`), catching syntax errors in scripts no test imports;
3. runs `pylint --errors-only` with the repo's `.pylintrc` on `utils/`, `tests/` and the
   root scripts — errors only (undefined names, wrong arguments, missing imports), not
   style;
4. runs `pytest -ra` (offline tests; `live` tests are deselected).

No secrets are needed or used. Newer pushes to a branch cancel its older runs.

The jobs run on `ubuntu-24.04` rather than `ubuntu-latest`. `ubuntu-latest` became
Ubuntu 26.04, for which `actions/setup-python` has no Python 3.9 build, so the first
run on GitHub failed the 3.9 job before any code ran ("The version '3.9' with
architecture 'x64' was not found for Ubuntu 26.04"); 3.12 passed. The actions are
`actions/checkout@v7` and `actions/setup-python@v7`, which run on Node 24; v4 and v5
targeted Node 20, which GitHub has deprecated.

Both versions were checked in fresh virtual environments before this was committed:
compile, pylint and pytest (98 passed) succeed on 3.9 and 3.12. Two things came up and were
fixed on the branch: pylint 4 refuses `.pylintrc`'s old `suggestion-mode` option, and
`utils/python-stream/send.py` used `asyncio.Runner`, which only exists from Python 3.11
(it now calls `asyncio.run`, which does the same here).

## Known gaps

### TEST-1 — Four test modules couldn't be imported
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — `tests/test_netx_to_emu_mq.py`
and `tests/test_netx_to_emu_mq_live.py` imported `publish_to_rabbitmq` and connection
settings from `netx_to_emu_mq`, which no longer has them (main, line 7);
`tests/test_rmq_local.py` and `tests/test_rmq_remote.py` were scripts that connected to
RabbitMQ at import, failing collection without `.env`.** The webhook tests now use
Flask's test client with RabbitMQ replaced (4 tests); the RabbitMQ round-trip tests are
`live` test functions.

### TEST-2 — Most tests needed the author's `.env`, paths and live services
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — 12 of 16 collected tests failed
on a clean checkout: they read `TEST_ORIGIN_PATH_XML` for sample XML, wrote to the ignored
`testing/test_data_out/`, or called the TEST NetX and EMu APIs.** XML tests now read
`data/xml_good_examples/`; the CSV test writes to a temporary folder; API tests are
`live`, skip without `.env`, and are joined by offline tests of the same code.

### TEST-3 — Fuzz tests that tested nothing
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — the ghostwritten
`test_netx_add_folder.py` fed random dicts into functions that call the NetX API, so it
failed on a `KeyError` (or, with a `.env`, made real API calls); `test_example.py` was an
empty placeholder.** `test_netx_add_folder.py` now tests skip/add/lookup behaviour with
the API calls replaced; `test_example.py` is removed. The CSV fuzz test now checks what
it wrote.

### TEST-4 — No CI
**RESOLVED in PR #TBD (branch `cleanup/pre-integration`) — nothing ran the tests on
push.** See "CI" above.

### TEST-5 — Uncommitted local test edits will conflict
The main checkout has uncommitted edits to `tests/test_csv_tools.py`,
`tests/test_netx_to_emu_mq.py`, `tests/test_netx_to_emu_mq_live.py`,
`tests/test_utils_netx_api.py`, and an untracked `tests/test_utils_rabbit_tools.py`. This
branch rewrote the first four (they were broken on `main`). When merging, keep this
branch's versions and carry over any test cases from the local edits that aren't covered
— for example the local `test_netx_api_setup_request*` tests, which match
`tests/test_netx_client.py` here.

### TEST-6 — Live tests change TEST NetX
`tests/test_utils_netx_api.py` adds and removes asset 18201 from folder 341 in TEST NetX.
That is the intent, but it should restore the asset's original folders even when an
assertion fails (use a fixture with a `finally`), and pick a known asset rather than a
random row of a CSV.

### TEST-7 — `tests/test_utils_emu_api.py` tests the wrong thing
Its one test passes a file name from a NetX path-add CSV to `emu_api_get_media`, which
takes a multimedia irn, and then asserts on NetX-shaped keys. It is `live` now, so it
doesn't break CI, but it needs a TEST EMu irn (e.g. a `TEST_EMU_SAMPLE_IRN` in `.env`)
and assertions on the saved file.

### TEST-8 — No coverage report
Add `pytest-cov` and a coverage summary to CI once the backlog is smaller; the API modules
are the place to hold a high bar first.

### TEST-9 — Code that needs Python 3.11+ is caught only by CI
The sync server runs Python 3.9, but nothing in the repo says so (no `python_requires`,
no `.python-version`), so newer-only features such as `asyncio.Runner` are found only by
the 3.9 CI job. Record the supported versions (e.g. in the README and a
`.python-version`), and drop 3.9 from the matrix once the server moves to PR #99's
3.12 Docker image. The 3.9 job is also why the workflow pins `runs-on: ubuntu-24.04`;
when 3.9 is dropped, the pin can go back to `ubuntu-latest`. Until then, the 3.9 job
breaks again when GitHub retires the 24.04 runner image.
