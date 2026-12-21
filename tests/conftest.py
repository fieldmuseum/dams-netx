'''Shared pytest fixtures for the dams-netx tests'''

import os
import pathlib
import pytest


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def run_from_repo_root(monkeypatch):
    '''The scripts read .env and data/ relative to the working directory, so run every
    test from the repo root, wherever pytest was started.'''

    monkeypatch.chdir(REPO_ROOT)


@pytest.fixture
def data_dir() -> pathlib.Path:
    '''The repo's sample-data folder'''

    return REPO_ROOT / 'data'


@pytest.fixture
def fake_config() -> dict:
    '''A stand-in for the .env config, with TEST and LIVE API settings'''

    return {
        'NETX_ENV': 'TEST',
        'NETX_API_BASE_URL': 'https://netx-live.example.org/api/',
        'NETX_API_TOKEN': 'live-netx-token',
        'TEST_NETX_API_BASE_URL': 'https://netx-test.example.org/api/',
        'TEST_NETX_API_TOKEN': 'test-netx-token',
        'EMU_ENV': 'TEST',
        'EMU_API_BASE_URL': 'https://emu-live.example.org:8080/fmnh/',
        'EMU_API_ID': 'live-user',
        'EMU_API_PW': 'live-pw',
        'TEST_EMU_API_BASE_URL': 'https://emu-test.example.org:8080/fmnh/',
        'TEST_EMU_API_ID': 'test-user',
        'TEST_EMU_API_PW': 'test-pw',
        'DSS_XML': os.path.join('data', 'config', 'syncedMetadata.xml'),
        'CONDITIONS_CSV': os.path.join('data', 'config', 'emu_netx_conditions.csv'),
        'DEPARTMENT_CSV': os.path.join('data', 'config', 'SecDepartment_hierarchy.csv'),
    }


@pytest.fixture
def live_config():
    '''The real .env, for tests marked "live"; skips the test when there is none'''

    from dotenv import dotenv_values  # pylint: disable=import-outside-toplevel

    config = dotenv_values(REPO_ROOT / '.env')
    if not config:
        pytest.skip('No .env file: live tests need one')
    return config
