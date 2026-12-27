"""Members of library classes that nobody has read."""

from __future__ import annotations

import re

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
        (r"django\.views\.generic\.(\w+\.)*\w+View", "get"),
        (
            r"django\.views\.generic\.(\w+\.)*\w+(?<!Redirect)View",
            "get_context_data get_template_names render_to_response",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*RedirectView",
            "get_redirect_url head post put patch delete",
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
            "get_queryset get_object get_serializer get_serializer_class get_serializer_context"
            " filter_queryset paginate_queryset",
        ),
        (r"rest_framework\.generics\.(List|Retrieve)\w*View", "get"),
        (r"rest_framework\.generics\.\w*CreateAPIView", "post create perform_create"),
        (r"rest_framework\.generics\.\w*Update\w*View", "put patch update perform_update"),
        (r"rest_framework\.generics\.\w*DestroyAPIView", "delete destroy perform_destroy"),
        (r"rest_framework\.(viewsets\.\w*ModelViewSet|mixins\.ListModelMixin)", "list"),
        (r"rest_framework\.(viewsets\.\w*ModelViewSet|mixins\.RetrieveModelMixin)", "retrieve"),
        (
            r"rest_framework\.(viewsets\.ModelViewSet|mixins\.CreateModelMixin)",
            "create perform_create get_success_headers",
        ),
        (
            r"rest_framework\.(viewsets\.ModelViewSet|mixins\.UpdateModelMixin)",
            "update partial_update perform_update",
        ),
        (
            r"rest_framework\.(viewsets\.ModelViewSet|mixins\.DestroyModelMixin)",
            "destroy perform_destroy",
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
