"""A template line's Jinja attribute access read through to the relationship it loads."""

from __future__ import annotations

from repowise.core.evidence.next_step import UNNAMED, Silence
from repowise.core.evidence.template_loads import (
    RelationshipLoad,
    attribute_reads,
    binds,
    loaded_by,
    look_through,
    read_through,
    reads_attribute_access,
    rebinds,
    template_count_fact,
    window_loads,
)

M = "app/models/database.py"
INCIDENTS = RelationshipLoad(f"{M}::Department::incidents", 199, 0.0708, "production database")
OFFICER_INCIDENTS = RelationshipLoad(f"{M}::Officer::incidents", 167, 0.0004, "production database")
PLATES = RelationshipLoad(f"{M}::Incident::license_plates", 12, None, None)
LOADS = [INCIDENTS, OFFICER_INCIDENTS, PLATES]

LINE_27 = "            ({{ department.incidents | length | thousands_separator }} documented)"


def test_attribute_reads_reads_each_receiver_inside_jinja_only() -> None:
    assert attribute_reads(LINE_27) == [("department", "incidents")]
    assert attribute_reads("<td>{{ officer.incidents | length }}</td>") == [
        ("officer", "incidents")
    ]
    # Outside the delimiters, a method call, a string's content, the rest of a dotted path.
    assert attribute_reads("department.incidents {{ x }}") == []
    assert attribute_reads("{{ form.rank.iter_choices() }}") == [("form", "rank")]
    assert attribute_reads("{{ officer.items() }}") == []
    assert attribute_reads("{{ url_for('main.incidents', id=department.id) }}") == [
        ("department", "id")
    ]
    assert attribute_reads("{% for i in department.incidents %}") == [("department", "incidents")]
    assert attribute_reads("{%- if incident.license_plates -%}") == [("incident", "license_plates")]


def test_a_line_names_the_one_load_its_receiver_and_attribute_spell() -> None:
    assert loaded_by(LINE_27, LOADS) == INCIDENTS
    assert loaded_by("<td>{{ officer.incidents | length }}</td>", LOADS) == OFFICER_INCIDENTS
    # snake case for a two-word class.
    assert loaded_by("{{ incident.license_plates | length }}", LOADS) == PLATES


def test_a_line_whose_receiver_or_attribute_names_no_load_names_none() -> None:
    for line in (
        "{{ unit.incidents | length }}",  # a receiver no class of the window spells
        "{{ department.name }}",  # not a relationship of the window
        "{{ dept.incidents | length }}",  # an abbreviation is not the class
        "{{ department.incidents_count }}",
    ):
        assert loaded_by(line, LOADS) is None, line


def test_a_line_that_reads_two_loads_names_neither() -> None:
    line = "{{ department.incidents | length }} / {{ officer.incidents | length }}"
    assert loaded_by(line, LOADS) is None


def test_only_a_relationship_that_loads_on_access_is_a_candidate() -> None:
    rows = [(INCIDENTS.key, 199, 0.07, "db"), (OFFICER_INCIDENTS.key, 167, 0.0, "db")]
    loads = window_loads(rows, [INCIDENTS.key])
    assert [load.key for load in loads] == [INCIDENTS.key]
    assert loaded_by("<td>{{ officer.incidents | length }}</td>", loads) is None


def test_only_time_mostly_in_jinjas_attribute_access_reads_through() -> None:
    assert reads_attribute_access(Silence(UNNAMED, "Environment.getattr", 0.9997, "library"))
    assert not reads_attribute_access(Silence(UNNAMED, "Environment.getattr", 0.4, "library"))
    assert not reads_attribute_access(Silence(UNNAMED, "Context.call", 1.0, "library"))
    assert not reads_attribute_access(None)


def test_the_reason_names_the_line_the_load_and_its_share() -> None:
    found = Silence(UNNAMED, "Environment.getattr", 0.9997, "library")
    assert look_through(found, INCIDENTS) == (
        "100% of its time is in Environment.getattr reading `department.incidents`: the lazy "
        "load of relationship `Department.incidents` (199 loads, 7% of `production database` "
        "statement time)"
    )
    assert "(167 loads, <1% of" in look_through(found, OFFICER_INCIDENTS)
    assert look_through(found, PLATES).endswith("`Incident.license_plates` (12 loads)")


def test_the_reason_adds_the_subquery_eager_loads_a_load_sets_off() -> None:
    found = Silence(UNNAMED, "Environment.getattr", 0.9997, "library")
    rows = [(INCIDENTS.key, 199, 0.0708, "production database")]
    set_off = {INCIDENTS.key: (("Incident.officers", "Incident.links"), 0.26)}
    (load,) = window_loads(rows, [INCIDENTS.key], set_off)
    assert look_through(found, load).endswith(
        "(199 loads, 7% of `production database` statement time; 33% with the subquery-eager "
        "loads of `Incident.officers`, `Incident.links` they set off)"
    )
    # Past three, the rest are counted.
    many = {INCIDENTS.key: (("A.a", "B.b", "C.c", "D.d", "E.e"), 0.1)}
    (load,) = window_loads(rows, [INCIDENTS.key], many)
    assert "of `A.a`, `B.b`, `C.c` and 2 more they set off)" in look_through(found, load)


def test_set_off_loads_never_add_up_two_windows() -> None:
    from repowise.core.evidence.statement_join import Columns, SiteRelationship
    from repowise.core.evidence.template_loads import one_to_many_loads, set_off_loads

    eager = (
        "SELECT officers.id AS officers_id, anon_1.incidents_id AS anon_1_incidents_id FROM "
        "(SELECT incidents.id AS incidents_id FROM incidents WHERE $1 = incidents.department_id) "
        "AS anon_1 JOIN officer_incidents AS officer_incidents_1 ON anon_1.incidents_id = "
        "officer_incidents_1.incident_id JOIN officers ON officers.id = officer_incidents_1.officer_id"
    )
    by_department = SiteRelationship(
        INCIDENTS.key, key_filter=Columns(frozenset({"department_id"}))
    )
    parents = one_to_many_loads([("incidents", by_department)])
    officers = f"{M}::Incident::officers"
    found = set_off_loads(
        [("prod", officers, eager, 0.2), ("staging", officers, eager, 0.8)], parents
    )
    assert found == {
        ("prod", INCIDENTS.key): (("Incident.officers",), 0.2),
        ("staging", INCIDENTS.key): (("Incident.officers",), 0.8),
    }
    # A relationship onto the same table whose join the reader could not read
    # may send that subquery too: the table names no parent.
    unread = SiteRelationship(f"{M}::Location::incidents")
    assert one_to_many_loads([("incidents", by_department), ("incidents", unread)]) == {}


def test_one_relationship_in_two_windows_names_neither_windows_numbers() -> None:
    other = RelationshipLoad(INCIDENTS.key, 5, 0.5, "replica database")
    assert loaded_by(LINE_27, [INCIDENTS, other]) is None


VIEW = """
from app.models import Department


def list_officer(department_id):
    try:
        department = Department.query.filter_by(id=department_id).one()
    except NoResultFound:
        abort(404)
    return render_template("list_officer.html", form=form, department=department)


class Pages:
    def show(self, i):
        return render_template("list_officer.html", department=db.session.get(Department, i))
"""
TEMPLATE = "app/templates/list_officer.html"


def test_binds_reads_the_receiver_from_the_render_call() -> None:
    assert binds(VIEW, "list_officer", TEMPLATE, "department", "Department")
    assert binds(VIEW, "Pages.show", TEMPLATE, "department", "Department")
    # Another class, another template, a name bound another way, an unknown function.
    assert not binds(VIEW, "list_officer", TEMPLATE, "department", "Officer")
    assert not binds(VIEW, "list_officer", "app/templates/other.html", "department", "Department")
    looped = VIEW.replace("    try:\n", "    for department in []:\n        pass\n    try:\n")
    assert not binds(looped, "list_officer", TEMPLATE, "department", "Department")
    assert not binds(VIEW, "missing", TEMPLATE, "department", "Department")
    assert not binds("def (:", "list_officer", TEMPLATE, "department", "Department")


def test_rebinds_reads_the_templates_own_tags() -> None:
    assert rebinds("{% for department in departments %}", "department")
    assert rebinds("{%- set department = x -%}", "department")
    assert not rebinds("{{ department.name }}{# {% set department = x %} #}", "department")
    assert not rebinds("{% for d in department.incidents %}", "dept")


def test_read_through_needs_its_drivers_to_bind_the_receiver() -> None:
    files = {TEMPLATE: ["<h1>", LINE_27], "app/views.py": VIEW.splitlines()}
    row = f"{TEMPLATE}::<template>:2"
    drivers = [{"symbol": "app/views.py::list_officer", "share": 1.0}]
    assert read_through(row, drivers, files.get, LOADS) == INCIDENTS
    assert (
        read_through(
            row, [{"symbol": "app/views.py::list_officer", "share": 0.3}], files.get, LOADS
        )
        is None
    )
    assert read_through(row, [{"name": "list_officer", "share": 1.0}], files.get, LOADS) is None
    assert read_through(f"{TEMPLATE}::<template>:9", drivers, files.get, LOADS) is None


def test_rebinds_reads_only_the_names_a_tag_binds() -> None:
    assert not rebinds("{% set job = officer.job_title() %}", "officer")
    assert not rebinds("{% with obj=officer %}{% endwith %}", "officer")
    assert rebinds("{% with officer=obj %}{% endwith %}", "officer")
    assert rebinds("{% for i, officer in rows %}", "officer")
    assert rebinds("{% set officer %}x{% endset %}", "officer")
    assert rebinds("{% macro card(officer, size=1) %}", "officer")
    assert rebinds("{% call(officer) list() %}", "officer")


def test_a_line_or_view_that_may_read_another_object_names_nothing() -> None:
    # Another attribute on the line may hold its time; a comment opened above it.
    assert loaded_by("{{ department.incidents if x else slow.value }}", LOADS) is None
    files = {
        TEMPLATE: ["{# opens here", "{{ department.incidents }} #}{{ x }}"],
        "app/views.py": VIEW.splitlines(),
    }
    drivers = [{"symbol": "app/views.py::list_officer", "share": 1.0}]
    assert read_through(f"{TEMPLATE}::<template>:2", drivers, files.get, LOADS) is None
    # An attribute of the queried row is another object.
    other = VIEW.replace(".one()\n", ".one().officer\n")
    assert not binds(other, "list_officer", TEMPLATE, "department", "Department")
    assert rebinds('{% import "cards.html" as department %}', "department")
    assert rebinds('{% from "m.html" import card as department %}', "department")


SIDEBAR = """{% for element in sidebar %}
  <li>{{ element.name }}</li>
{% endfor %}
{% for shelf in g.shelves_access %}
  <li><a href="{{ url_for('shelf', shelf_id=shelf.id) }}">{{ shelf.name }} <span>{{shelf.books.all()|length}}</span></a></li>
  <li>{{ shelf.books.count() }}</li>
{% endfor %}
<p>{{ user.books.all()|length }}</p>
{# {{ shelf.books.all()|length }} #}
"""
T = "app/templates/layout.html"


def _count(line: int, text: str = SIDEBAR) -> dict | None:
    return template_count_fact(f"{T}::<template>:{line}", text.splitlines())


def test_a_count_of_a_loop_items_relationship_is_a_fact() -> None:
    assert _count(5) == {
        "kind": "template_count",
        "symbol": f"{T}::<template>:5",
        "file_path": T,
        "line": 5,
        "receiver": "shelf",
        "attr": "books",
        "loads_rows": True,
    }
    fact = _count(6)
    assert fact is not None and (fact["receiver"], fact["loads_rows"]) == ("shelf", False)


def test_a_count_outside_a_loop_or_of_another_name_is_no_fact() -> None:
    # ``user`` is no loop target; the loops closed before line 8.
    assert _count(8) is None
    assert _count(5, SIDEBAR.replace("{% for shelf in", "{% for item in")) is None
    # A count inside a comment, or a line with no count.
    assert _count(9) is None
    assert _count(2) is None


def test_two_counts_on_one_line_or_a_count_in_a_string_are_no_fact() -> None:
    two = SIDEBAR.replace(
        "{{ shelf.books.count() }}", "{{ shelf.books.count() }} {{ shelf.tags.count() }}"
    )
    assert _count(6, two) is None
    lines = ["{% for shelf in shelves %}", "{{ 'shelf.books.count()' }}", "{% endfor %}"]
    assert template_count_fact(f"{T}::<template>:2", lines) is None


def test_a_loop_opened_and_counted_on_one_line_is_a_fact() -> None:
    text = "{% for s in shelves %}{{ s.books.count() }}{% endfor %}"
    fact = template_count_fact(f"{T}::<template>:1", [text])
    assert fact is not None and fact["receiver"] == "s"
    # Counted after the loop closed on the same line.
    after = "{% for s in shelves %}{% endfor %}{{ s.books.count() }}"
    assert template_count_fact(f"{T}::<template>:1", [after]) is None


def _one(lines: list[str], line: int) -> dict | None:
    return template_count_fact(f"{T}::<template>:{line}", lines)


def test_another_call_or_a_conditional_on_the_line_is_no_fact() -> None:
    loop = "{% for s in shelves %}"
    # url_for and gettext send no query; another call may.
    ok = "<a href=\"{{ url_for('x', id=s.id) }}\">{{ _('n') }} {{ s.books.count() }}</a>"
    assert _one([loop, ok, "{% endfor %}"], 2) is not None
    assert _one([loop, "{{ load(s) }} {{ s.books.count() }}", "{% endfor %}"], 2) is None
    # Filters and tests are no calls.
    assert _one([loop, "{{ s.name|truncate(9) }} {{ s.books.count() }}", "{% endfor %}"], 2)
    assert _one([loop, "{{ s.books.count() if s.big else 0 }}", "{% endfor %}"], 2) is None


def test_a_loops_else_branch_raw_blocks_and_rebinding_tags_are_no_fact() -> None:
    lines = ["{% for s in shelves %}", "{% else %}", "{{ s.books.count() }}", "{% endfor %}"]
    assert _one(lines, 3) is None
    # An if/else inside the loop keeps the loop's name.
    lines = ["{% for s in xs %}", "{% if a %}{% else %}", "{{ s.books.count() }}", "{% endfor %}"]
    assert _one(lines, 3) is not None
    raw = ["{% raw %}{% for s in xs %}{% endraw %}", "{{ s.books.count() }}"]
    assert _one(raw, 2) is None
    quoted = ["{{ '{% for s in xs %}' }}", "{{ s.books.count() }}"]
    assert _one(quoted, 2) is None
    rebound = ["{% for s in xs %}", "{% set s = top %}", "{{ s.books.count() }}", "{% endfor %}"]
    assert _one(rebound, 3) is None
    # ``{%+`` closes a loop like ``{%``.
    closed = ["{% for s in xs %}{%+ endfor %}", "{{ s.books.count() }}"]
    assert _one(closed, 2) is None
