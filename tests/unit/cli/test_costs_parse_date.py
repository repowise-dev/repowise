from datetime import datetime

import click
import pytest

from repowise.cli.commands.costs_cmd import _parse_date


def test_iso_date_is_parsed():
    assert _parse_date("2026-12-01") == datetime(2026, 12, 1)


def test_non_iso_date_names_the_value_and_an_example():
    with pytest.raises(click.BadParameter) as err:
        _parse_date("1 Dec 2026")
    assert "1 Dec 2026" in err.value.message
    assert "2026-01-01" in err.value.message
    assert err.value.exit_code == 2
