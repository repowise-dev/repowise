"""Focused coverage for bounded OpenAPI 3.x schema extraction."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace import contracts as contracts_module
from repowise.core.workspace.config import ContractConfig, RepoEntry, WorkspaceConfig
from repowise.core.workspace.contract_schema import ContractSchema, SchemaField
from repowise.core.workspace.contracts import Contract, run_contract_extraction
from repowise.core.workspace.diagnostics import ExtractionDiagnostics, OpenApiCoverage
from repowise.core.workspace.extractors.openapi import (
    OpenApiExtractor,
    merge_openapi_providers,
)

FIXTURES = Path(__file__).parents[2] / "fixtures" / "openapi_contracts"


def _extract(name: str) -> tuple[list[Contract], dict[str, int]]:
    content = (FIXTURES / name).read_text(encoding="utf-8")
    stats: dict[str, int] = {}
    rows = OpenApiExtractor().extract(
        Path("."), "api", files=[("openapi.yaml", ".yaml", content)], stats=stats
    )
    return rows, stats


def _field(fields: list[SchemaField], name: str) -> SchemaField:
    return next(item for item in fields if item.name == name)


def test_openapi_30_recovers_recursive_shapes_enums_and_provenance() -> None:
    rows, stats = _extract("compatible-3.0-before.yaml")

    assert len(rows) == 1
    row = rows[0]
    assert row.contract_id == "http::POST::/orders"
    assert row.meta["schema_operation_pointer"] == "#/paths/~1orders/post"
    assert row.schema is not None
    assert row.schema.source_version == "3.0.4"
    assert row.schema.comparison_ready is True
    assert row.schema.request_state == row.schema.response_state == "complete"

    body = row.schema.request_fields[0]
    assert body.type == "object"
    assert _field(body.children, "sku").required is True
    assert _field(body.children, "priority").enum_values == ["standard", "express"]
    assert _field(row.schema.response_fields[0].children, "note").nullable is True
    assert stats == {
        "openapi_documents": 1,
        "openapi_documents_parsed": 1,
        "openapi_request_complete": 1,
        "openapi_response_complete": 1,
        "openapi_operations": 1,
        "openapi_providers": 1,
    }


def test_openapi_31_normalizes_union_nullability() -> None:
    rows, _ = _extract("compatible-3.1-after.yaml")

    schema = rows[0].schema
    assert schema is not None
    note = _field(schema.request_fields[0].children, "note")
    assert (note.type, note.nullable) == ("string", True)


def test_parameters_merge_by_location_and_operation_overrides_path_item() -> None:
    rows, _ = _extract("parameters-3.0.yaml")

    schema = rows[0].schema
    assert schema is not None
    assert [(field.location, field.name) for field in schema.request_fields] == [
        ("path", "userId"),
        ("header", "trace"),
        ("query", "verbose"),
    ]
    assert _field(schema.request_fields, "trace").required is True
    response = schema.response_fields[0]
    assert response.type == "array"
    assert response.items is not None
    assert _field(response.items.children, "id").type == "integer"


@pytest.mark.parametrize(
    ("serialization", "expected_state"),
    [
        ("style: form\n          explode: true\n          allowReserved: false", "complete"),
        ("style: pipeDelimited", "unsupported"),
        ("style: form\n          explode: false", "unsupported"),
        ("style: form\n          allowReserved: true", "unsupported"),
    ],
)
def test_parameter_serialization_is_complete_only_for_modeled_defaults(
    serialization: str, expected_state: str
) -> None:
    document = f"""
openapi: 3.0.4
paths:
  /search:
    get:
      parameters:
        - in: query
          name: tags
          {serialization}
          schema:
            type: array
            items: {{type: string}}
      responses:
        '204': {{description: empty}}
"""
    rows = OpenApiExtractor().extract(Path("."), "api", files=[("openapi.yaml", ".yaml", document)])

    assert rows[0].schema is not None
    assert rows[0].schema.request_state == expected_state
    if expected_state == "unsupported":
        assert rows[0].schema.issues[0].code == "openapi_parameter_serialization_unsupported"


@pytest.mark.parametrize("value", [".nan", ".inf", "-.inf"])
def test_non_finite_numeric_enums_are_unresolved(value: str) -> None:
    document = f"""
openapi: 3.0.4
paths:
  /numbers:
    get:
      parameters:
        - in: query
          name: value
          schema:
            type: number
            enum: [{value}]
      responses:
        '204': {{description: empty}}
"""
    rows = OpenApiExtractor().extract(Path("."), "api", files=[("openapi.yaml", ".yaml", document)])

    assert rows[0].schema is not None
    assert rows[0].schema.request_state == "unresolved"
    assert rows[0].schema.issues[0].code == "openapi_enum_number_non_finite"


def test_unsupported_constructs_refuse_only_the_affected_side() -> None:
    rows, stats = _extract("unresolved-3.2.yaml")

    assert len(rows) == 4
    by_path = {row.contract_id: row.schema for row in rows}
    assert by_path["http::GET::/remote"].response_state == "unsupported"
    assert by_path["http::POST::/choice"].request_state == "unsupported"
    assert by_path["http::POST::/choice"].response_state == "unresolved"
    assert by_path["http::GET::/tree"].response_state == "unresolved"
    assert by_path["http::GET::/xml"].response_state == "unsupported"
    assert {issue.code for schema in by_path.values() if schema for issue in schema.issues} == {
        "openapi_remote_ref",
        "openapi_composition_unsupported",
        "openapi_response_content_missing",
        "openapi_ref_cycle",
        "openapi_media_type_unsupported",
    }
    coverage = OpenApiCoverage.from_stats({"api": stats})
    assert coverage.operations == 4
    assert coverage.response_states == {
        "complete": 0,
        "partial": 0,
        "unsupported": 2,
        "unresolved": 2,
    }
    assert coverage.refusal_reasons["remote_ref"] == 1
    payload = ExtractionDiagnostics(openapi=coverage).to_dict()
    assert ExtractionDiagnostics.from_dict(payload).openapi == coverage


def test_legacy_schema_serialization_is_unchanged_and_new_shape_round_trips() -> None:
    legacy = ContractSchema(
        source="proto", request_fields=[SchemaField("id", "string", required=True)]
    )
    assert legacy.to_dict() == {
        "source": "proto",
        "request_fields": [{"name": "id", "type": "string", "required": True}],
        "response_fields": [],
    }

    rows, _ = _extract("compatible-3.0-before.yaml")
    schema_payload = rows[0].schema.to_dict()
    assert ContractSchema.from_dict(schema_payload).to_dict() == schema_payload
    contract_payload = rows[0].to_dict()
    assert Contract.from_dict(contract_payload).to_dict() == contract_payload


def test_merge_enriches_code_provider_and_keeps_spec_only_operations() -> None:
    spec_rows, _ = _extract("compatible-3.0-before.yaml")
    spec = spec_rows[0]
    code = Contract(
        repo="api",
        contract_id=spec.contract_id,
        contract_type="http",
        role="provider",
        file_path="src/orders.py",
        symbol_name="create_order",
        confidence=0.9,
    )
    extra = Contract.from_dict(spec.to_dict())
    extra.contract_id = "http::GET::/health"
    stats: dict[str, int] = {}

    merged = merge_openapi_providers([code, spec, extra], stats)

    assert merged == [code, extra]
    assert code.schema == spec.schema
    assert code.meta["schema_source_file"] == "openapi.yaml"
    assert stats == {"openapi_schemas_merged": 1, "openapi_spec_only_providers": 1}


def test_merge_retains_spec_when_multiple_code_providers_are_ambiguous() -> None:
    spec = _extract("compatible-3.0-before.yaml")[0][0]
    providers = [
        Contract(
            repo="api",
            contract_id=spec.contract_id,
            contract_type="http",
            role="provider",
            file_path=f"services/{name}/orders.py",
            symbol_name="create_order",
            confidence=0.9,
            service=name,
        )
        for name in ("one", "two")
    ]
    stats: dict[str, int] = {}

    merged = merge_openapi_providers([*providers, spec], stats)

    assert merged == [*providers, spec]
    assert all(provider.schema is None for provider in providers)
    assert stats == {"openapi_reason_provider_ambiguous": 1}


def test_non_candidates_and_unsupported_swagger_versions_are_refused() -> None:
    stats: dict[str, int] = {}
    rows = OpenApiExtractor().extract(
        Path("."),
        "api",
        files=[
            ("schema.yaml", ".yaml", "openapi: 3.0.0\npaths: {}\n"),
            ("swagger.json", ".json", '{"swagger": "1.2", "paths": {}}'),
        ],
        stats=stats,
    )

    assert rows == []
    assert stats["openapi_documents"] == 1
    assert stats["openapi_documents_unresolved"] == 1
    assert stats["openapi_reason_version_unsupported"] == 1


def test_swagger_20_extracts_providers_with_basepath_definitions_and_body_param() -> None:
    rows, _ = _extract("swagger-2.0.yaml")

    assert len(rows) == 2
    by_method = {row.symbol_name.split()[0].removeprefix("openapi:"): row for row in rows}

    get_row = by_method["GET"]
    assert get_row.contract_id == "http::GET::/v1/orders/{param}"
    assert get_row.symbol_name == "openapi:GET /v1/orders/{id}"
    assert get_row.meta["schema_operation_pointer"] == "#/paths/~1orders~1{id}/get"
    assert get_row.schema is not None
    assert get_row.schema.source_version == "2.0"
    assert get_row.schema.request_state == get_row.schema.response_state == "complete"
    assert len(get_row.schema.request_fields) == 1
    assert get_row.schema.request_fields[0].name == "id"
    assert get_row.schema.request_fields[0].location == "path"
    assert get_row.schema.request_fields[0].type == "string"
    assert get_row.schema.response_fields[0].type == "object"
    assert _field(get_row.schema.response_fields[0].children, "id").required is True

    post_row = by_method["POST"]
    assert post_row.contract_id == "http::POST::/v1/orders"
    assert post_row.symbol_name == "openapi:POST /v1/orders"
    assert post_row.meta["schema_operation_pointer"] == "#/paths/~1orders/post"
    assert post_row.schema is not None
    assert post_row.schema.request_state == post_row.schema.response_state == "complete"
    body = post_row.schema.request_fields[0]
    assert body.name == "$body"
    assert body.location == "body"
    assert body.type == "object"
    assert _field(body.children, "sku").required is True
    assert _field(body.children, "priority").enum_values == ["standard", "express"]


def _extract_text(text: str) -> tuple[list[Contract], dict[str, int]]:
    stats: dict[str, int] = {}
    rows = OpenApiExtractor().extract(
        Path("."), "api", files=[("openapi.yaml", ".yaml", text)], stats=stats
    )
    return rows, stats


_PING = "paths:\n  /owners:\n    get:\n      responses:\n        '204': {description: ok}\n"


@pytest.mark.parametrize(
    ("servers", "expected"),
    [
        ("servers:\n  - url: http://localhost:9966/petclinic/api/\n", "/petclinic/api/owners"),
        ("servers:\n  - url: /api/v1\n", "/api/v1/owners"),
        (
            "servers:\n  - url: https://{host}/{base}\n    variables:\n"
            "      host: {default: example.com}\n      base: {default: v2}\n",
            "/v2/owners",
        ),
        (
            "servers:\n  - url: https://api.example.com/v3\n  - url: http://localhost:8080/v3\n",
            "/v3/owners",
        ),
        ("servers:\n  - url: https://api.example.com\n", "/owners"),
        (
            "servers:\n  - url: http://localhost:{port}/api\n    variables:\n"
            "      port: {default: 9966}\n",
            "/api/owners",
        ),
        ("", "/owners"),
    ],
)
def test_openapi_3_paths_sit_under_the_servers_base_path(servers: str, expected: str) -> None:
    rows, stats = _extract_text("openapi: 3.0.3\n" + servers + _PING)

    assert rows[0].contract_id == f"http::GET::{expected}"
    assert rows[0].meta["schema_operation_pointer"] == "#/paths/~1owners/get"
    assert "openapi_reason_servers_base_ambiguous" not in stats


@pytest.mark.parametrize(
    "servers",
    [
        "servers:\n  - url: https://a.example.com/v1\n  - url: https://b.example.com/v2\n",
        "servers:\n  - url: https://a.example.com/v1\n  - url: https://b.example.com\n",
        "servers:\n  - url: https://a.example.com/{base}\n",
    ],
)
def test_servers_that_disagree_leave_paths_at_the_root(servers: str) -> None:
    rows, stats = _extract_text("openapi: 3.0.3\n" + servers + _PING)

    assert rows[0].contract_id == "http::GET::/owners"
    assert stats["openapi_reason_servers_base_ambiguous"] == 1


def _code_route(path: str) -> Contract:
    return Contract(
        repo="api",
        contract_id=f"http::GET::{path}",
        contract_type="http",
        role="provider",
        file_path="src/owners.py",
        symbol_name="list_owners",
        confidence=0.9,
    )


@pytest.mark.parametrize("declared", ["/petclinic/api/owners", "/api/owners", "/owners"])
def test_merge_matches_a_code_route_declared_under_part_of_the_servers_base(
    declared: str,
) -> None:
    text = "openapi: 3.0.3\nservers:\n  - url: http://localhost/petclinic/api\n" + _PING
    spec = _extract_text(text)[0][0]
    code = _code_route(declared)

    assert merge_openapi_providers([code, spec], {}) == [code]
    assert code.schema == spec.schema


def test_merge_prefers_the_code_route_at_the_served_path() -> None:
    spec = _extract_text("openapi: 3.0.3\nservers:\n  - url: /api\n" + _PING)[0][0]
    served, bare = _code_route("/api/owners"), _code_route("/owners")

    assert merge_openapi_providers([served, bare, spec], {}) == [served, bare]
    assert served.schema == spec.schema and bare.schema is None


def test_merge_matches_a_code_route_declared_without_the_servers_base() -> None:
    spec = _extract_text("openapi: 3.0.3\nservers:\n  - url: /api\n" + _PING)[0][0]
    code = Contract(
        repo="api",
        contract_id="http::GET::/owners",
        contract_type="http",
        role="provider",
        file_path="src/owners.py",
        symbol_name="list_owners",
        confidence=0.9,
    )

    merged = merge_openapi_providers([code, spec], {})

    assert merged == [code]
    assert code.schema == spec.schema


@pytest.mark.parametrize(("operation_id", "handler"), [("listOwners", "listOwners"), ("list-owners", None)])
def test_an_operation_id_fit_to_be_a_method_name_is_the_handler(
    operation_id: str, handler: str | None
) -> None:
    text = (
        "openapi: 3.0.3\npaths:\n  /owners:\n    get:\n"
        f"      operationId: {operation_id}\n"
        "      responses:\n        '204': {description: ok}\n"
    )
    rows = OpenApiExtractor().extract(Path("."), "api", files=[("openapi.yaml", ".yaml", text)])

    assert rows[0].meta.get("handler") == handler


async def test_a_spec_operation_binds_to_the_one_method_named_by_its_operation_id(
    tmp_path: Path,
) -> None:
    from repowise.core.ingestion.models import Symbol
    from repowise.core.workspace.contracts import bind_symbol_ids

    from ._repo_index import make_repo_index

    def method(name: str, path: str, kind: str = "method") -> Symbol:
        return Symbol(
            id=f"{path}::OwnerRestController::{name}",
            name=name,
            qualified_name=f"OwnerRestController.{name}",
            kind=kind,
            signature=f"ResponseEntity {name}()",
            start_line=10,
            end_line=20,
            docstring=None,
            visibility="public",
        )

    controller = "src/main/java/OwnerRestController.java"
    text = (
        "openapi: 3.0.3\npaths:\n  /owners:\n    get:\n      operationId: listOwners\n"
        "      responses:\n        '204': {description: ok}\n"
        "    post:\n      operationId: addOwner\n"
        "      responses:\n        '204': {description: ok}\n"
        "    put:\n      operationId: getOwner\n      tags: [owner-v2]\n"
        "      responses:\n        '204': {description: ok}\n"
        "    delete:\n      operationId: OwnerForm\n"
        "      responses:\n        '204': {description: ok}\n"
    )
    rows = OpenApiExtractor().extract(Path("."), "api", files=[("openapi.yaml", ".yaml", text)])
    index = await make_repo_index(
        tmp_path,
        {
            controller: [method("listOwners", controller), method("getOwner", controller)],
            "src/main/java/Pet.java": [method("getOwner", "src/main/java/Pet.java")],
            "src/main/java/OwnerForm.java": [
                method("OwnerForm", "src/main/java/OwnerForm.java", kind="class")
            ],
            "src/main/java/Other.java": [
                method("addOwner", "src/main/java/Other.java"),
                method("addOwner", "src/main/java/Again.java"),
            ],
        },
        external_edges=[(controller, "external:org.acme.api.OwnerV2Api", ["OwnerV2Api"])],
    )
    try:
        bind_symbol_ids(rows, index)
    finally:
        await index.close()

    by_method = {row.contract_id.split("::")[1]: row.symbol_id for row in rows}
    assert by_method == {
        "GET": f"{controller}::OwnerRestController::listOwners",
        "POST": None,  # two methods share the name and no tag says which
        "PUT": f"{controller}::OwnerRestController::getOwner",  # the OwnerV2Api importer
        "DELETE": None,  # a class is no handler, however unique its name
    }


def _owners(schemas: str, *, status: str = "200") -> Contract:
    text = f"""
openapi: 3.0.3
paths:
  /owners:
    post:
      requestBody:
        content:
          application/json:
            schema: {{$ref: '#/components/schemas/Owner'}}
      responses:
        '{status}':
          description: ok
          content:
            application/json:
              schema: {{$ref: '#/components/schemas/Owner'}}
components:
  schemas:
{schemas}"""
    return OpenApiExtractor().extract(
        Path("."), "api", files=[("openapi.yaml", ".yaml", text)], stats={}
    )[0]


_OWNER_FIELDS = """    OwnerFields:
      type: object
      properties:
        firstName: {type: string, minLength: 1, maxLength: 30, pattern: '^[A-Z]'}
        telephone: {type: string, format: phone}
      required: [firstName]
"""


def _names(fields: list[SchemaField]) -> dict[str, bool]:
    return {field.name: field.required for field in fields[0].children}


def test_all_of_merges_object_members_and_hides_read_only_from_requests() -> None:
    row = _owners(
        _OWNER_FIELDS
        + """    Owner:
      description: A pet owner.
      allOf:
        - $ref: '#/components/schemas/OwnerFields'
        - type: object
          properties:
            id: {type: integer, format: int32, minimum: 0, readOnly: true}
            pets: {type: array, items: {type: string}, maxItems: 9}
      required: [id]
"""
    )

    schema = row.schema
    assert schema is not None
    assert schema.request_state == schema.response_state == "complete"
    assert _names(schema.request_fields) == {"firstName": True, "telephone": False, "pets": False}
    assert _names(schema.response_fields) == {
        "firstName": True,
        "telephone": False,
        "id": True,
        "pets": False,
    }


def test_write_only_properties_are_left_out_of_responses() -> None:
    row = _owners(
        """    Owner:
      type: object
      properties:
        name: {type: string}
        password: {type: string, writeOnly: true}
"""
    )

    assert row.schema is not None
    assert _names(row.schema.request_fields) == {"name": False, "password": False}
    assert _names(row.schema.response_fields) == {"name": False}


def test_a_single_all_of_reference_is_its_member_with_the_nullable_beside_it() -> None:
    row = _owners(
        _OWNER_FIELDS
        + """    Owner:
      nullable: true
      description: wraps the reference to describe it
      allOf:
        - $ref: '#/components/schemas/OwnerFields'
"""
    )

    assert row.schema is not None
    assert row.schema.response_fields[0].nullable is True
    assert _names(row.schema.response_fields) == {"firstName": True, "telephone": False}


@pytest.mark.parametrize(
    ("owner", "code"),
    [
        (
            "      allOf:\n        - {type: string}\n        - {type: object}\n",
            "openapi_composition_unsupported",
        ),
        (
            "      allOf:\n        - $ref: '#/components/schemas/OwnerFields'\n"
            "        - properties: {firstName: {type: integer}}\n",
            "openapi_composition_conflict",
        ),
        (
            "      allOf:\n        - $ref: '#/components/schemas/OwnerFields'\n"
            "        - {additionalProperties: true}\n",
            "openapi_schema_keyword_unsupported",
        ),
    ],
)
def test_all_of_refuses_what_a_field_union_cannot_hold(owner: str, code: str) -> None:
    row = _owners(_OWNER_FIELDS + "    Owner:\n" + owner)

    assert row.schema is not None
    assert row.schema.request_state == row.schema.response_state == "unsupported"
    assert {issue.code for issue in row.schema.issues} == {code}


def test_read_only_reached_through_all_of_or_beside_a_reference_is_read() -> None:
    row = _owners(
        """    Id: {type: integer, readOnly: true}
    Status: {type: string, enum: [new, done]}
    Audit: {type: object, readOnly: true, properties: {at: {type: string}}}
    Owner:
      type: object
      properties:
        id: {allOf: [{$ref: '#/components/schemas/Id'}]}
        status:
          readOnly: true
          allOf: [{$ref: '#/components/schemas/Status'}]
        audit:
          allOf:
            - $ref: '#/components/schemas/Audit'
            - {properties: {by: {type: string}}}
        name: {type: string}
"""
    )

    schema = row.schema
    assert schema is not None
    assert schema.request_state == schema.response_state == "complete"
    assert _names(schema.request_fields) == {"name": False}
    assert set(_names(schema.response_fields)) == {"id", "status", "audit", "name"}


@pytest.mark.parametrize(("first", "second"), [("true", "false"), ("false", "true")])
def test_all_of_is_nullable_only_when_every_member_is(first: str, second: str) -> None:
    row = _owners(
        f"""    Owner:
      allOf:
        - {{type: object, nullable: {first}, properties: {{a: {{type: string}}}}}}
        - {{type: object, nullable: {second}, properties: {{b: {{type: string}}}}}}
"""
    )

    assert row.schema is not None
    assert row.schema.response_fields[0].nullable is False


def test_a_refused_keyword_in_an_all_of_member_points_at_that_member() -> None:
    row = _owners(
        _OWNER_FIELDS
        + "    Owner:\n      allOf:\n        - $ref: '#/components/schemas/OwnerFields'\n"
        "        - {discriminator: {propertyName: kind}}\n"
    )

    assert row.schema is not None
    issue = row.schema.issues[0]
    assert issue.code == "openapi_schema_keyword_unsupported"
    assert issue.source_pointer == "#/components/schemas/Owner/allOf/1/discriminator"


def test_a_no_content_response_is_complete_and_empty() -> None:
    text = (
        "openapi: 3.0.3\npaths:\n  /owners/{id}:\n    delete:\n"
        "      parameters:\n        - {name: id, in: path, required: true, schema: {type: integer}}\n"
        "      responses:\n        '204': {description: deleted}\n"
    )
    rows = OpenApiExtractor().extract(Path("."), "api", files=[("openapi.yaml", ".yaml", text)])
    schema = rows[0].schema
    assert schema is not None
    assert schema.response_state == "complete"
    assert schema.response_fields == []
    assert schema.response_status_code == "204"


def test_malformed_union_and_excessive_parse_depth_become_diagnostics() -> None:
    malformed_union = """
openapi: 3.1.0
paths:
  /bad:
    get:
      responses:
        '200':
          description: bad union
          content:
            application/json:
              schema: {type: [string, {bad: value}]}
"""
    stats: dict[str, int] = {}
    rows = OpenApiExtractor().extract(
        Path("."),
        "api",
        files=[("openapi.yaml", ".yaml", malformed_union)],
        stats=stats,
    )
    assert rows[0].schema.response_state == "unresolved"
    assert rows[0].schema.issues[0].code == "openapi_type_union_invalid"

    deep_stats: dict[str, int] = {}
    deep_yaml = "openapi: 3.1.0\npaths: " + "[" * 3000 + "]" * 3000
    assert (
        OpenApiExtractor().extract(
            Path("."),
            "api",
            files=[("openapi.yaml", ".yaml", deep_yaml)],
            stats=deep_stats,
        )
        == []
    )
    assert deep_stats["openapi_reason_parse_error"] == 1


@pytest.mark.asyncio
async def test_workspace_orchestrator_extracts_openapi_in_its_single_repo_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = tmp_path / "api"
    web = tmp_path / "web"
    for repo in (api, web):
        (repo / ".repowise").mkdir(parents=True)
    (api / "openapi.yaml").write_text(
        (FIXTURES / "compatible-3.0-before.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    config = WorkspaceConfig(
        repos=[RepoEntry(path="api", alias="api"), RepoEntry(path="web", alias="web")],
        contracts=ContractConfig(),
    )
    monkeypatch.setattr(contracts_module, "save_contract_store", lambda store, root: root)

    store = await run_contract_extraction(config, tmp_path, [])

    provider = next(row for row in store.contracts if row.contract_id == "http::POST::/orders")
    assert provider.schema is not None
    assert provider.schema.source == "openapi"
    assert store.extraction_stats["api"]["walks"] == 1
    assert store.extraction_stats["api"]["openapi_documents_parsed"] == 1


def test_a_root_operation_reaches_a_root_code_route() -> None:
    root = "paths:\n  /:\n    get:\n      responses:\n        '204': {description: ok}\n"
    spec = _extract_text("openapi: 3.0.3\nservers:\n  - url: /petclinic/api\n" + root)[0][0]
    bare = _code_route("/")

    assert merge_openapi_providers([bare, spec], {}) == [bare]
    assert bare.schema == spec.schema


def test_all_of_members_that_are_all_nullable_make_the_shape_nullable() -> None:
    row = _owners(
        """    Owner:
      allOf:
        - {type: object, nullable: true, properties: {a: {type: string}}}
        - {type: object, nullable: true, properties: {b: {type: string}}}
"""
    )

    assert row.schema is not None
    assert row.schema.response_fields[0].nullable is True


@pytest.mark.parametrize(
    ("member", "code"),
    [
        ("{type: object, properties: null}", "openapi_properties_invalid"),
        ("{type: object, required: name}", "openapi_required_invalid"),
    ],
)
def test_a_malformed_all_of_member_refuses_the_side(member: str, code: str) -> None:
    row = _owners(
        _OWNER_FIELDS
        + f"    Owner:\n      allOf:\n        - $ref: '#/components/schemas/OwnerFields'\n        - {member}\n"
    )

    assert row.schema is not None
    assert {issue.code for issue in row.schema.issues} == {code}


def test_a_refused_property_of_an_all_of_member_points_at_that_member() -> None:
    row = _owners(
        _OWNER_FIELDS
        + "    Owner:\n      allOf:\n        - $ref: '#/components/schemas/OwnerFields'\n"
        "        - {properties: {kind: {oneOf: [{type: string}, {type: integer}]}}}\n"
    )

    assert row.schema is not None
    assert row.schema.issues[0].source_pointer == (
        "#/components/schemas/Owner/allOf/1/properties/kind/oneOf"
    )
