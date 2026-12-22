'''Tests for utils.setup'''

import os
import pytest
from utils import setup


def test_get_path_from_env():
    '''LIVE gets the live path; anything else gets the test path'''

    assert setup.get_path_from_env("LIVE", "path/to/live", "path/to/test") == "path/to/live"
    assert setup.get_path_from_env("TEST", "path/to/live", "path/to/test") == "path/to/test"


@pytest.mark.parametrize('argv, count, expected', [
    (['script.py'], 1, None),
    (['script.py', 'LIVE'], 1, 'LIVE'),
    (['script.py', 'TEST', '2024-1-2'], 2, ('TEST', '2024-1-2')),
    (['script.py', 'TEST', '2024-01-02', 'LIVE'], 3, ('TEST', '2024-01-02', 'LIVE')),
])
def test_get_sys_argv(monkeypatch, argv, count, expected):
    '''Command-line args come back in order'''

    monkeypatch.setattr(setup.sys, 'argv', argv)
    assert setup.get_sys_argv(count) == expected


@pytest.mark.parametrize('argv', [
    ['script.py', 'PROD'],
    ['script.py', 'TEST', '01/02/2024'],
    ['script.py', 'TEST', '2024-1-2', 'STAGE'],
])
def test_get_sys_argv_rejects_bad_args(monkeypatch, argv):
    '''Bad env names and dates are refused'''

    monkeypatch.setattr(setup.sys, 'argv', argv)
    with pytest.raises(Exception):
        setup.get_sys_argv(3)


def test_get_config_forces_test(monkeypatch):
    '''get_config_dams_netx("TEST") sets NETX_ENV to TEST'''

    monkeypatch.setattr(setup, 'dotenv_values', lambda _: {'NETX_ENV': 'LIVE'})
    assert setup.get_config_dams_netx('TEST')['NETX_ENV'] == 'TEST'


def test_get_config_without_env_file(monkeypatch):
    '''No .env is a clear error'''

    monkeypatch.setattr(setup, 'dotenv_values', lambda _: {})
    with pytest.raises(Exception, match='.env'):
        setup.get_config_dams_netx()


def test_get_most_recent_file_in_dir(tmp_path):
    '''The most recently modified file wins'''

    old = tmp_path / 'old.txt'
    new = tmp_path / 'sub' / 'new.txt'
    new.parent.mkdir()
    old.write_text('a')
    new.write_text('b')
    os.utime(old, (1, 1))

    assert setup.get_most_recent_file_in_dir(str(tmp_path)) == f'{new.parent}/new.txt'


@pytest.mark.live
def test_get_config_paths_exist(live_config):
    """The real .env's media and XML paths exist on this machine"""

    del live_config
    config = setup.get_config_dams_netx("TEST")

    for key in ["ORIGIN_PATH_MEDIA", "DESTIN_PATH_MEDIA", "ORIGIN_PATH_XML", "DESTIN_PATH_XML",
                "TEST_ORIGIN_PATH_MEDIA", "TEST_DESTIN_PATH_MEDIA", "TEST_ORIGIN_PATH_XML",
                "TEST_DESTIN_PATH_XML"]:
        assert key in config
        assert os.path.exists(config[key]), key
