"""Names of the types that Python's front end asks for."""

from __future__ import annotations

import re
from typing import Any

from ...definitions import NEVER
from ...types import Type

#: A class object, nobody knows of which class.
SOME_CLASS: Any = ("y", None)
#: Nothing of that name, which is not the same as a name of unknown type.
MISSING: Any = ("missing",)
#: Annotations that leave the type to the value.
ANY_FORMS = frozenset(("x", f"typing.{name}", ()) for name in ("Final", "ClassVar", "TypeAlias"))


#: In the place of type arguments, on a value outside the repo: what kind of value it is.
#: Without one it is an object, made by code that nobody has read.
A_MODULE = (("m", ""),)
#: What a module there calls by that name: a class, a function or an object.
BY_NAME = (("m", "."),)
#: Read off an object. Whoever set it decides what it is, so it may have any name that
#: code of the repo has.
OFF_OBJECT = (("m", "?"),)
#: Functions of a library that make an instance of one of its classes.
FACTORIES = {
    "requests.session": "requests.Session",
    "requests.sessions.session": "requests.Session",
}
KINDS = (A_MODULE, BY_NAME, OFF_OBJECT)

#: What the library classes that a repo mostly derives from declare, of the names that its
#: own classes give to methods too.
_DECLARED_THERE = tuple(
    (re.compile(classes), frozenset(names.split()))
    for classes, names in (
        (
            r"(unittest|django|rest_framework)\.(\w+\.)*\w*TestCase",
            "setUp tearDown setUpClass tearDownClass run debug id fail skipTest subTest"
            " addCleanup doCleanups shortDescription assertEqual assertNotEqual assertTrue"
            " assertFalse assertIs assertIsNot assertIsNone assertIsNotNone assertIn assertNotIn"
            " assertIsInstance assertRaises assertRaisesRegex assertLogs assertAlmostEqual"
            " assertGreater assertLess assertRegex assertDictEqual assertListEqual assertCountEqual",
        ),
        (
            r"(django|rest_framework)\.(\w+\.)*\w*TestCase",
            "assertContains assertNotContains assertRedirects assertTemplateUsed assertHTMLEqual"
            " assertJSONEqual assertFormError",
        ),
        (
            r"django\.(\w+\.)*TestCase|rest_framework\.(\w+\.)*APITestCase",
            "setUpTestData assertNumQueries assertQuerySetEqual",
        ),
        (
            r"django\.views\.(\w+\.)*\w*View|rest_framework\.(\w+\.)*\w*View(Set)?",
            "as_view setup dispatch options http_method_not_allowed",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*\w+(?<!Redirect)View",
            "get get_context_data get_template_names render_to_response",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*(List|Detail|Create|Update|Delete)View",
            "get_queryset",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*(Form|Create|Update|Delete)View",
            "post get_form get_form_class get_form_kwargs form_valid form_invalid get_success_url",
        ),
        (r"django\.views\.generic\.(\w+\.)*(Detail|Create|Update|Delete)View", "get_object"),
        (
            r"rest_framework\.generics\.\w+View|rest_framework\.viewsets\.\w*ModelViewSet",
            "get_queryset get_object get_serializer get_serializer_class",
        ),
        (r"flask\.views\.\w*View", "as_view dispatch_request"),
        (
            r"django\.db\.models\.(\w+\.)*Model",
            "save delete clean full_clean clean_fields validate_unique refresh_from_db",
        ),
        (
            r"django\.forms\.(\w+\.)*\w*Form",
            "clean full_clean is_valid add_error has_changed add_prefix",
        ),
        (r"threading\.Thread|multiprocessing\.(\w+\.)*Process", "run start join is_alive"),
    )
)


def library_declares(type_: str, name: str) -> bool:
    """Whether the library class *type_*, a full name, is known to have a member *name*."""
    return any(name in names and classes.fullmatch(type_) for classes, names in _DECLARED_THERE)


def builtin(name: str, *args: Type) -> Any:
    """An instance of a class the bundled signatures declare (``typing.Generator``)."""
    module, _, last = name.partition(".")
    return ("c", f"~{module}|{last}", args)


def known_union(t: Type) -> Type:
    return None if t == NEVER else t
