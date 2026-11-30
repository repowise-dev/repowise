"""The next step for a Django lazy relation read once per row of a loop.

The loop comes from a ``lazy_load_in_loop`` finding on the measured function
(typed over model rows by the model index); the measured database callees
must agree with its access kind. Rows are py-spy shapes trimmed to what the
rule reads.
"""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Any

import pytest

from repowise.core.evidence.next_step import next_step, static_finding

SYMBOL = "shop/views.py::order_report"


def _row(inside: list[dict[str, Any]], symbol: str = SYMBOL) -> dict[str, Any]:
    return {
        "symbol_id": symbol,
        "inside": inside,
        "drivers": [{"symbol": "shop/urls.py::dispatch", "share": 1.0}],
        "workload_name": "shop load",
        "workload_class": "load_test",
    }


def _c(name: str, share: float) -> dict[str, Any]:
    return {"name": name, "kind": "library", "share": share}


def _lazy(subject: str, fix: str, function: str = "order_report") -> dict[str, Any]:
    return static_finding(
        "shop/views.py",
        function,
        "lazy_load_in_loop",
        f"{subject} is loaded lazily on each iteration of this loop, one query per row; "
        f"load it with the rows: {fix}",
        {"boundary_kind": "db", "relationship": subject, "eager_load": fix, "orm": "django"},
    )


FORWARD = _c("ForwardManyToOneDescriptor.__get__", 0.62)
ITER = _c("QuerySet.__iter__", 0.71)
REVERSE = _c("create_reverse_many_to_one_manager.<locals>.RelatedManager.get_queryset", 0.08)
M2M = _c("create_forward_many_to_many_manager.<locals>.ManyRelatedManager.get_queryset", 0.08)


def test_static_finding_carries_the_lazy_load_details() -> None:
    f = _lazy("Order.customer", 'select_related("customer")')
    assert (f["relationship"], f["eager_load"], f["orm"]) == (
        "Order.customer",
        'select_related("customer")',
        "django",
    )


def test_forward_foreign_key_per_row_says_select_related() -> None:
    row = _row([FORWARD, _c("QuerySet.__iter__", 0.2)])
    step = next_step(row, "python", [_lazy("Order.customer", 'select_related("customer")')])
    assert step is not None and step.rule == "db_read"
    assert step.callee == "ForwardManyToOneDescriptor.__get__"
    assert step.next == (
        "it loads Order.customer once per row of its loop (N+1): on the query that loads "
        'the rows, add select_related("customer")'
    )
    assert step.static == "lazy_load_in_loop"


@pytest.mark.parametrize("manager", [REVERSE, M2M], ids=["reverse_fk", "m2m"])
def test_reverse_or_many_to_many_manager_per_row_says_prefetch_related(
    manager: dict[str, Any],
) -> None:
    row = _row([ITER, manager])
    step = next_step(row, "python", [_lazy("Order.lines", 'prefetch_related("lines")')])
    assert step is not None and step.rule == "db_read"
    assert '(N+1): on the query that loads the rows, add prefetch_related("lines")' in step.next


def test_a_filtered_per_row_read_says_prefetch_with_to_attr() -> None:
    fix = (
        'prefetch_related(Prefetch("lines", queryset=<the query in the loop>, '
        'to_attr="<name>")), then read that list in the loop'
    )
    step = next_step(_row([ITER, REVERSE]), "python", [_lazy("Order.lines", fix)])
    assert step is not None
    assert "add prefetch_related(Prefetch(" in step.next and "to_attr=" in step.next


def test_a_queryset_evaluation_alone_never_says_prefetch() -> None:
    # The time may be the rows' own query: a collection read needs a manager frame.
    step = next_step(_row([ITER]), "python", [_lazy("Order.lines", 'prefetch_related("lines")')])
    assert step is not None and "N+1" not in step.next


def test_a_lone_foreign_key_read_with_no_loop_stays_silent() -> None:
    # One ``obj.fk`` read per request: no typed loop, so the descriptor is no database call.
    assert next_step(_row([FORWARD]), "python") is None


def test_a_loop_finding_on_another_function_does_not_make_the_read_per_row() -> None:
    finding = _lazy("Order.customer", 'select_related("customer")', function="other")
    assert next_step(_row([FORWARD]), "python", [finding]) is None


def test_access_kind_disagreeing_with_the_measured_time_never_says_n_plus_one() -> None:
    # The finding reads a forward key, but the run measured only the rows' own query.
    step = next_step(
        _row([ITER]), "python", [_lazy("Order.customer", 'select_related("customer")')]
    )
    assert step is not None and "N+1" not in step.next
    assert step.next.startswith("count the queries")


def test_a_single_row_read_like_a_footer_first_stays_silent() -> None:
    # ``FooterText.objects.first()``: one lookup per request, not a row of a loop.
    row = _row([_c("QuerySet.first", 0.9)], symbol="base/tags.py::get_footer_text")
    assert next_step(row, "python") is None


# -- end to end: the static pass on a tiny Django app feeds the step ---------


def test_a_django_loop_found_statically_reaches_the_measured_step(tmp_path: Path) -> None:
    from dataclasses import dataclass

    from repowise.core.analysis.health.biomarkers.base import FileContext
    from repowise.core.analysis.health.biomarkers.lazy_load_in_loop import BIOMARKER
    from repowise.core.analysis.health.complexity import FileComplexity
    from repowise.core.analysis.health.perf.lazy_load import collect_lazy_loads
    from repowise.core.ingestion.parser import _get_language

    if _get_language("python") is None:
        pytest.skip("tree-sitter language pack missing for python")

    @dataclass
    class _Info:
        path: str
        abs_path: str
        language: str

    @dataclass
    class _Parsed:
        file_info: _Info

    def write(name: str, src: str) -> _Parsed:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(src), encoding="utf-8")
        return _Parsed(_Info(name, str(p), "python"))

    models = write(
        "shop/models.py",
        """
        from django.db import models

        class Customer(models.Model):
            name = models.CharField(max_length=50)

        class Order(models.Model):
            customer = models.ForeignKey(Customer, on_delete=models.CASCADE)
        """,
    )
    views = write(
        "shop/views.py",
        """
        from .models import Order

        def order_report(request):
            return [o.customer.name for o in Order.objects.filter(open=True)]
        """,
    )
    fcx = FileComplexity(functions=[], classes=[])
    collect_lazy_loads([(views, fcx)], [models, views])
    ctx = FileContext("shop/views.py", "python", 4, False, None, perf_hits=fcx.perf_hits)
    findings = [
        static_finding("shop/views.py", r.function_name, r.biomarker_type, r.reason, r.details)
        for r in BIOMARKER.detect(ctx)
    ]
    assert len(findings) == 1
    step = next_step(_row([FORWARD, _c("QuerySet.__iter__", 0.3)]), "python", findings)
    assert step is not None
    assert step.next.endswith('add select_related("customer")')
    assert "Order.customer once per row" in step.next
