"""Members of library classes that nobody has read."""

from __future__ import annotations

import re

#: The public methods and properties of the library classes that a repo mostly derives from:
#: Django 6.1, Django REST framework 3.18, Flask 3.1 and the standard library.
_DECLARED_THERE = tuple(
    (re.compile(classes), frozenset(names.split()))
    for classes, names in (
        (
            r"(unittest|django|rest_framework)\.(\w+\.)*\w*TestCase",
            "addClassCleanup addCleanup addTypeEqualityFunc assertAlmostEqual assertCountEqual"
            " assertDictEqual assertEqual assertFalse assertGreater assertGreaterEqual assertIn"
            " assertIs assertIsInstance assertIsNone assertIsNot assertIsNotNone assertLess"
            " assertLessEqual assertListEqual assertLogs assertMultiLineEqual assertNoLogs"
            " assertNotAlmostEqual assertNotEqual assertNotIn assertNotIsInstance assertNotRegex"
            " assertRaises assertRaisesRegex assertRegex assertSequenceEqual assertSetEqual"
            " assertTrue assertTupleEqual assertWarns assertWarnsRegex countTestCases debug"
            " defaultTestResult doClassCleanups doCleanups enterClassContext enterContext fail"
            " id run setUp setUpClass shortDescription skipTest subTest tearDown tearDownClass",
        ),
        (
            r"(django|rest_framework)\.(\w+\.)*\w*TestCase",
            "assertContains assertFieldOutput assertFormError assertFormSetError"
            " assertHTMLEqual assertHTMLNotEqual assertInHTML assertJSONEqual assertJSONNotEqual"
            " assertNotContains assertNotInHTML assertRaisesMessage assertRedirects"
            " assertTemplateNotUsed assertTemplateUsed assertURLEqual assertWarnsMessage"
            " assertXMLEqual assertXMLNotEqual ensure_connection_patch_method modify_settings"
            " settings",
        ),
        (
            r"(django|rest_framework)\.(\w+\.)*\w*(?<!Simple)TestCase",
            "assertNumQueries assertQuerySetEqual",
        ),
        (
            r"django\.(\w+\.)*TestCase|rest_framework\.(\w+\.)*APITestCase",
            "captureOnCommitCallbacks setUpTestData",
        ),
        (
            r"django\.(\w+\.)*\w*LiveServerTestCase",
            "allowed_host live_server_url",
        ),
        (
            r"django\.views\.(\w+\.)*\w*View|rest_framework\.(\w+\.)*\w*View(Set)?",
            "as_view dispatch http_method_not_allowed options setup view_is_async",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*RedirectView",
            "delete get get_redirect_url head patch post put",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*\w+(?<!Redirect)View",
            "get get_context_data get_template_names render_to_response",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*(List|\w*Archive\w*)View",
            "get_allow_empty get_context_object_name get_ordering get_paginate_by"
            " get_paginate_orphans get_paginator get_queryset paginate_queryset",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*\w*(Archive\w*|DateDetail)View",
            "get_allow_future get_context_object_name get_date_field get_queryset"
            " uses_datetime_field",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*(\w*Detail|Create|Update|Delete)View",
            "get_context_object_name get_object get_queryset get_slug_field",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*(Form|Create|Update|Delete)View",
            "form_invalid form_valid get_form get_form_class get_form_kwargs get_initial"
            " get_prefix get_success_url post",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*(Form|Create|Update)View",
            "put",
        ),
        (
            r"django\.views\.generic\.(\w+\.)*DeleteView",
            "delete",
        ),
        (
            r"rest_framework\.(\w+\.)*\w*View(Set)?",
            "allowed_methods check_object_permissions check_permissions check_throttles"
            " default_response_headers determine_version finalize_response"
            " get_authenticate_header get_authenticators get_content_negotiator"
            " get_exception_handler get_exception_handler_context get_format_suffix"
            " get_parser_context get_parsers get_permissions get_renderer_context get_renderers"
            " get_throttles get_view_description get_view_name handle_exception initial"
            " initialize_request perform_authentication perform_content_negotiation"
            " permission_denied raise_uncaught_exception throttled",
        ),
        (
            r"rest_framework\.viewsets\.\w*ViewSet",
            "get_extra_action_url_map get_extra_actions reverse_action",
        ),
        (
            r"rest_framework\.(generics\.\w+View|viewsets\.\w*(Model|Generic)ViewSet)",
            "filter_queryset get_object get_paginated_response get_queryset get_serializer"
            " get_serializer_class get_serializer_context paginate_queryset paginator",
        ),
        (
            r"rest_framework\.(viewsets\.\w*ModelViewSet|mixins\.ListModelMixin|generics\.List\w*View)",
            "list",
        ),
        (
            r"rest_framework\.(viewsets\.\w*ModelViewSet|mixins\.RetrieveModelMixin|generics\.Retrieve\w*View)",
            "retrieve",
        ),
        (
            r"rest_framework\.(viewsets\.ModelViewSet|mixins\.CreateModelMixin|generics\.\w*CreateAPIView)",
            "create get_success_headers perform_create",
        ),
        (
            r"rest_framework\.(viewsets\.ModelViewSet|mixins\.UpdateModelMixin|generics\.\w*Update\w*View)",
            "partial_update perform_update update",
        ),
        (
            r"rest_framework\.(viewsets\.ModelViewSet|mixins\.DestroyModelMixin|generics\.\w*DestroyAPIView)",
            "destroy perform_destroy",
        ),
        (
            r"rest_framework\.generics\.(List|Retrieve)\w*View",
            "get",
        ),
        (
            r"rest_framework\.generics\.\w*CreateAPIView",
            "post",
        ),
        (
            r"rest_framework\.generics\.\w*Update\w*View",
            "patch put",
        ),
        (
            r"rest_framework\.generics\.\w*DestroyAPIView",
            "delete",
        ),
        (
            r"rest_framework\.serializers\.\w*Serializer",
            "bind context create data errors fail get_attribute get_default get_initial"
            " get_validators get_value is_valid many_init root run_validation run_validators"
            " save to_internal_value to_representation update validate_empty_values"
            " validated_data validators",
        ),
        (
            r"rest_framework\.serializers\.(?!Base|List)\w*Serializer",
            "fields get_fields set_value validate",
        ),
        (
            r"rest_framework\.serializers\.\w*ModelSerializer",
            "build_field build_nested_field build_property_field build_relational_field"
            " build_standard_field build_unknown_field build_url_field get_default_field_names"
            " get_extra_kwargs get_field_names get_unique_for_date_validators"
            " get_unique_together_constraints get_unique_together_validators"
            " get_uniqueness_extra_kwargs include_extra_kwargs",
        ),
        (
            r"flask\.views\.\w*View",
            "as_view dispatch_request",
        ),
        (
            r"django\.db\.models\.(\w+\.)*Model",
            "adelete arefresh_from_db asave check clean clean_fields date_error_message delete"
            " from_db full_clean get_constraints get_deferred_fields prepare_database_save"
            " refresh_from_db save save_base serializable_value unique_error_message"
            " validate_constraints validate_unique",
        ),
        (
            r"django\.forms\.(\w+\.)*\w*Form",
            "add_error add_initial_prefix add_prefix as_div as_p as_table as_ul changed_data"
            " clean errors full_clean get_context get_initial_for_field has_changed has_error"
            " hidden_fields is_multipart is_valid media non_field_errors order_fields render"
            " template_name visible_fields",
        ),
        (
            r"django\.forms\.(\w+\.)*\w*ModelForm",
            "save validate_constraints validate_unique",
        ),
        (
            r"django\.contrib\.(gis\.)?admin\.(\w+\.)*\w*(ModelAdmin|Inline)",
            "check formfield_for_choice_field formfield_for_dbfield formfield_for_foreignkey"
            " formfield_for_manytomany get_autocomplete_fields get_empty_value_display"
            " get_exclude get_field_queryset get_fields get_fieldsets get_inlines get_ordering"
            " get_prepopulated_fields get_queryset get_readonly_fields get_sortable_by"
            " get_view_on_site_url has_add_permission has_change_permission"
            " has_delete_permission has_module_permission has_view_or_change_permission"
            " has_view_permission lookup_allowed media to_field_allowed",
        ),
        (
            r"django\.contrib\.(gis\.)?admin\.(\w+\.)*\w*ModelAdmin",
            "action_checkbox add_view change_view changeform_view changelist_view"
            " construct_change_message delete_model delete_queryset delete_view get_action"
            " get_action_choices get_actions get_changeform_initial_data get_changelist"
            " get_changelist_form get_changelist_formset get_changelist_instance"
            " get_deleted_objects get_form get_formset_kwargs get_formsets_with_inlines"
            " get_inline_formsets get_inline_instances get_list_display get_list_display_links"
            " get_list_filter get_list_select_related get_model_perms get_object get_paginator"
            " get_preserved_filters get_search_fields get_search_results get_urls history_view"
            " log_addition log_change log_deletions message_user render_change_form"
            " render_delete_form response_action response_add response_change response_delete"
            " response_post_save_add response_post_save_change save_form save_formset save_model"
            " save_related urls",
        ),
        (
            r"django\.core\.management\.(\w+\.)*\w*Command",
            "add_arguments add_base_argument check check_migrations create_parser execute"
            " get_check_kwargs get_version handle print_help run_from_argv",
        ),
        (
            r"threading\.Thread|multiprocessing\.(\w+\.)*Process",
            "daemon ident is_alive join name run start",
        ),
    )
)


def library_declares(type_: str, name: str) -> bool:
    """Whether the library class *type_*, a full name, is known to have a member *name*."""
    return any(name in names and classes.fullmatch(type_) for classes, names in _DECLARED_THERE)
