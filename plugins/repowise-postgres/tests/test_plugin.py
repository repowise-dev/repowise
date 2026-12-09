from repowise.core.plugin_testing import assert_plugin_passes


def test_plugin_meets_every_contract():
    assert_plugin_passes("repowise_postgres:register")
