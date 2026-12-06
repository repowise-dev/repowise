"""A template line's Jinja attribute access read through to the relationship it loads."""

from __future__ import annotations

from repowise.core.evidence.next_step import UNNAMED, Silence
from repowise.core.evidence.template_loads import (
    RelationshipLoad,
    attribute_reads,
    loaded_by,
    look_through,
    reads_attribute_access,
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
    assert attribute_reads("<td>{{ officer.incidents | length }}</td>") == [("officer", "incidents")]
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
