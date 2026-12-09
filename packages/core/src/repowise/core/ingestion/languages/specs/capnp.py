"""LanguageSpec for Cap'n Proto schemas."""

from ..spec import LanguageSpec

# A schema, not code: no dead-code, health or test-gap rule judges it.
# ``is_api_contract`` stays off until a contract extractor reads the format.
SPEC = LanguageSpec(
    tag="capnp",
    display_name="Cap'n Proto",
    extensions=frozenset({".capnp"}),
    is_code=False,
    is_passthrough=True,
)
