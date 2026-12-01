"""The secret refinements out-of-tree callers import keep their private names working."""

from __future__ import annotations

from repowise.core.analysis.security import credentials, paths


def test_public_names_are_the_private_ones():
    assert credentials.is_secret_value is credentials._is_secret_value
    assert credentials.CREDENTIAL_KINDS is credentials._CREDENTIAL_KINDS
    assert paths.is_low_severity_path is paths._is_low_severity_path
