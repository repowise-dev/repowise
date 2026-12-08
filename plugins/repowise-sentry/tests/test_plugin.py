import pytest

from repowise.core.evidence.kinds import evidence_kinds
from repowise.core.plugin_testing import assert_plugin_passes


@pytest.mark.skipif(
    "error_event" not in evidence_kinds, reason="this repowise does not read error_event yet"
)
def test_plugin_meets_every_contract():
    assert_plugin_passes("repowise_sentry:register")
