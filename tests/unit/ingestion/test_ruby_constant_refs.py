"""Ruby constant references resolve through the Zeitwerk index (``tests/fixtures/rails_app``).

Rails code names its dependencies as constants (``ConversationFinder.new``,
``::BulkActionsJob.perform_later``, ``include AutoAssignmentHandler``) and
never ``require``s them, so without these edges every service, job and
finder of a Rails app reads as unreachable and a model shows only its
``has_many`` neighbours as dependents.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.pipeline.incremental import build_repo_graph

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "rails_app"

CONVERSATIONS = "app/controllers/api/v1/accounts/conversations_controller.rb"
BULK_ACTIONS = "app/controllers/api/v1/accounts/bulk_actions_controller.rb"
FINDER = "app/finders/conversation_finder.rb"
MODEL = "app/models/conversation.rb"
CONCERN = "app/models/concerns/auto_assignment_handler.rb"
JOB = "app/jobs/bulk_actions_job.rb"


def _copy_lf(src: Path, dst: Path) -> None:
    for path in sorted(src.rglob("*")):
        if path.is_file():
            target = dst / path.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))


@pytest.fixture(scope="module")
def graph(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("rails") / "repo"
    _copy_lf(FIXTURE, root)
    _parsed, _sources, builder, _structure, _count = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    return builder.graph()


def _edge(graph, source: str, target: str) -> dict:
    data = graph.get_edge_data(source, target)
    assert data is not None, f"no edge {source} -> {target}"
    return data


class TestConstantReferenceEdges:
    def test_constant_receivers_link_files(self, graph) -> None:
        assert _edge(graph, CONVERSATIONS, FINDER)["edge_type"] == "type_use"
        assert _edge(graph, CONVERSATIONS, MODEL)["edge_type"] == "type_use"
        # ``::BulkActionsJob`` is top level; ``EnterpriseBilling`` lives in an
        # overlay ``lib`` that config/application.rb adds to the eager-load paths.
        assert _edge(graph, BULK_ACTIONS, JOB)["edge_type"] == "type_use"
        assert graph.has_edge(BULK_ACTIONS, "enterprise/lib/enterprise_billing.rb")

    def test_namespaced_constant_and_value_constant(self, graph) -> None:
        # ``AutoAssignment::Runner.new`` and ``Conversation::STATUSES``.
        assert graph.has_edge(CONCERN, "app/services/auto_assignment/runner.rb")
        assert graph.has_edge(FINDER, MODEL)

    def test_every_app_dir_and_concerns_are_autoload_roots(self, graph) -> None:
        # app/builders and app/listeners were missing from a fixed root list,
        # and a concern lives at the top level, not under ``Concerns::``.
        assert graph.has_edge(
            "app/listeners/conversation_listener.rb",
            "app/builders/campaign_conversation_builder.rb",
        )
        assert graph.has_edge(MODEL, CONCERN)

    def test_mixins_and_superclasses_widen_scope_other_mentions_do_not(self, graph) -> None:
        assert not _edge(graph, MODEL, CONCERN).get("no_scope_widening")
        assert not _edge(graph, MODEL, "app/models/application_record.rb").get("no_scope_widening")
        assert _edge(graph, CONVERSATIONS, FINDER).get("no_scope_widening")

    def test_definitions_and_library_constants_draw_no_edge(self, graph) -> None:
        # ``class ApplicationRecord < ActiveRecord::Base``: the name it defines
        # is no reference and ActiveRecord is no file of the repository.
        assert not any(
            data.get("edge_type") == "type_use"
            for _, _, data in graph.out_edges("app/models/application_record.rb", data=True)
        )


class TestConstantCallEdges:
    def test_new_reaches_initialize(self, graph) -> None:
        data = _edge(
            graph,
            f"{CONVERSATIONS}::Api::V1::Accounts::ConversationsController::conversation_finder",
            f"{FINDER}::ConversationFinder::initialize",
        )
        assert data["resolution_origin"] == "receiver_import"

    def test_perform_later_reaches_perform(self, graph) -> None:
        assert graph.has_edge(
            f"{BULK_ACTIONS}::Api::V1::Accounts::BulkActionsController::create",
            f"{JOB}::BulkActionsJob::perform",
        )

    def test_receiver_named_after_a_model_reaches_its_method(self, graph) -> None:
        data = _edge(
            graph,
            f"{CONVERSATIONS}::Api::V1::Accounts::ConversationsController::toggle_status",
            f"{MODEL}::Conversation::toggle_status",
        )
        assert data["resolution_origin"] == "receiver_typed_global"
        assert graph.has_edge(
            "app/services/auto_assignment/runner.rb::AutoAssignment::Runner::perform",
            f"{MODEL}::Conversation::toggle_status",
        )


def test_class_call_binds_only_the_receivers_own_method(tmp_path: Path) -> None:
    """Two classes in one file: ``Foo.new`` never reaches the other class's method."""
    root = tmp_path / "repo"
    files = {
        "config/application.rb": "module App; class Application; end; end\n",
        "app/services/report.rb": (
            "class Report\n  def build\n  end\nend\n\n"
            "class Report::Row\n  def initialize(cells)\n    @cells = cells\n  end\n\n"
            "  def perform\n  end\nend\n"
        ),
        "app/jobs/export_job.rb": (
            "class ExportJob\n  def perform(id)\n  end\nend\n\n"
            "class ExportJob::Retry\n  def perform(id)\n  end\nend\n"
        ),
        "app/controllers/reports_controller.rb": (
            "class ReportsController\n  def show\n    Report.new\n"
            "    ExportJob.perform_later(1)\n  end\nend\n"
        ),
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _parsed, _sources, builder, _structure, _count = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    graph = builder.graph()
    caller = "app/controllers/reports_controller.rb::ReportsController::show"
    assert not graph.has_edge(caller, "app/services/report.rb::Report::Row::initialize")
    assert graph.has_edge(caller, "app/jobs/export_job.rb::ExportJob::perform")
    assert not graph.has_edge(caller, "app/jobs/export_job.rb::ExportJob::Retry::perform")


def test_namespaced_receiver_resolves_its_whole_path(tmp_path: Path) -> None:
    """``Billing::Invoice.new`` is the namespaced class, not a top-level ``Invoice``."""
    root = tmp_path / "repo"
    files = {
        "config/application.rb": "module App; class Application; end; end\n",
        "app/models/invoice.rb": "class Invoice\n  def initialize(id)\n  end\nend\n",
        "app/services/billing/invoice.rb": (
            "class Billing::Invoice\n  def initialize(id)\n  end\nend\n"
        ),
        "app/controllers/invoices_controller.rb": (
            "class InvoicesController\n  def create\n    Billing::Invoice.new(1)\n  end\nend\n"
        ),
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _parsed, _sources, builder, _structure, _count = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    graph = builder.graph()
    caller = "app/controllers/invoices_controller.rb::InvoicesController::create"
    assert graph.has_edge(caller, "app/services/billing/invoice.rb::Billing::Invoice::initialize")
    assert not graph.has_edge(caller, "app/models/invoice.rb::Invoice::initialize")


def test_compact_namespaced_class_is_a_node_its_references_and_methods_meet(
    tmp_path: Path,
) -> None:
    """``class Billing::Invoice`` is a class node: its methods hang off it, it
    inherits from its superclass, and a reference to ``Billing::Invoice``
    reaches its file."""
    root = tmp_path / "repo"
    files = {
        "config/application.rb": "module App; class Application; end; end\n",
        "app/models/application_record.rb": "class ApplicationRecord\nend\n",
        "app/models/billing/invoice.rb": (
            "class Billing::Invoice < ApplicationRecord\n  def total\n  end\nend\n"
        ),
        "app/services/report.rb": (
            "class Report\n  def build\n    Billing::Invoice.where(paid: true)\n  end\nend\n"
        ),
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _parsed, _sources, builder, _structure, _count = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    graph = builder.graph()
    invoice = "app/models/billing/invoice.rb::Billing::Invoice"
    assert graph.nodes[invoice]["kind"] == "class"
    assert _edge(graph, invoice, f"{invoice}::total")["edge_type"] == "has_method"
    assert (
        _edge(graph, invoice, "app/models/application_record.rb::ApplicationRecord")["edge_type"]
        == "extends"
    )
    assert (
        _edge(graph, "app/services/report.rb", "app/models/billing/invoice.rb")["edge_type"]
        == "type_use"
    )


def test_nested_constant_is_named_on_the_edge_to_the_file_that_defines_it(tmp_path: Path) -> None:
    """``GatewayClient::TimeoutError`` has no file of its own: the edge to
    ``gateway_client.rb`` names both, and still opens no scope for bare calls."""
    root = tmp_path / "repo"
    files = {
        "config/application.rb": "module App; class Application; end; end\n",
        "app/services/gateway_client.rb": (
            "class GatewayClient\n  LIMIT = 3\n\n  class TimeoutError < StandardError; end\n\n"
            "  module Retry\n    class Exhausted < StandardError; end\n  end\n\n"
            "  def charge\n  end\nend\n"
        ),
        "app/services/refund_error.rb": "class RefundError < StandardError\nend\n",
        "app/controllers/payments_controller.rb": (
            "class PaymentsController\n  def create\n    charge\n"
            "  rescue GatewayClient::TimeoutError, RefundError\n    nil\n  end\nend\n"
        ),
        "app/jobs/retry_job.rb": (
            "class RetryJob\n  def perform\n    ::GatewayClient::LIMIT\n"
            "  rescue GatewayClient::Retry::Exhausted, GatewayClient::MissingError\n"
            "    nil\n  end\nend\n"
        ),
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _parsed, _sources, builder, _structure, _count = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    graph = builder.graph()
    client = "app/services/gateway_client.rb"
    controller = "app/controllers/payments_controller.rb"

    edge = _edge(graph, controller, client)
    assert edge["imported_names"] == ["GatewayClient", "TimeoutError"]
    assert edge.get("no_scope_widening")
    assert not graph.has_edge(
        f"{controller}::PaymentsController::create", f"{client}::GatewayClient::charge"
    )
    assert _edge(graph, controller, "app/services/refund_error.rb")["imported_names"] == [
        "RefundError"
    ]
    # Every segment the file defines counts; ``MissingError``, which it does not, stays out.
    assert set(_edge(graph, "app/jobs/retry_job.rb", client)["imported_names"]) == {
        "GatewayClient",
        "LIMIT",
        "Retry",
        "Exhausted",
    }
