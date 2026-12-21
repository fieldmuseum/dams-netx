'''Tests for utils.csv_tools'''

import csv
import os
import tempfile
import pytest
from hypothesis import given, strategies as st
import utils.csv_tools


def test_rows_function_fails_given_no_file():
    """Tests the rows function fails in a certain way, given no file"""

    with pytest.raises(FileNotFoundError):
        utils.csv_tools.rows("")


def test_rows_returns_list_of_dicts():
    '''Tests that a list of dictionaries is returned'''

    rows = utils.csv_tools.rows(file="data/csv_good_examples/pathAdd_20220811_test.csv")
    assert isinstance(rows, list)
    assert isinstance(rows[0], dict)


# This test was first written by the `hypothesis.extra.ghostwriter` module.
@given(output_csv_file_name=st.from_regex(r'[a-zA-Z0-9]{1,20}', fullmatch=True))
def test_fuzz_write_list_of_dict_to_csv(output_csv_file_name: str) -> None:
    '''Writes the rows to a CSV with a range of file names, and reads them back'''

    input_records = [{'a': 1, 'b': 2}, {'a': 3, 'b': 4}]
    field_names = list(input_records[0].keys())

    with tempfile.TemporaryDirectory() as out_dir:
        out_file = os.path.join(out_dir, f'{output_csv_file_name}.csv')
        utils.csv_tools.write_list_of_dict_to_csv(
            input_records=input_records,
            field_names=field_names,
            output_csv_file_name=out_file
        )

        with open(out_file, encoding='utf-8', newline='') as csv_file:
            assert list(csv.DictReader(csv_file)) == [
                {'a': '1', 'b': '2'}, {'a': '3', 'b': '4'}]
