"""Extract Paragraph: Extract Method for COBOL, a span PERFORMed from a new paragraph."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from repowise.core.analysis.health.refactoring import extract_paragraph as xp
from repowise.core.analysis.health.refactoring.extract_method import ExtractMethodDetector
from repowise.core.analysis.health.refactoring.models import RefactoringContext

pytestmark = pytest.mark.usefixtures("cobol_grammar")


@dataclass
class _Finding:
    biomarker_type: str
    function_name: str
    line_start: int
    health_impact: float
    details: dict = field(default_factory=dict)


def _program(*procedure: str) -> bytes:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. DEMO.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-A PIC 9.",
        "       PROCEDURE DIVISION.",
        *procedure,
    ]
    return ("\n".join(lines) + "\n").encode()


#: MAIN-PARA ends in GOBACK, so nothing falls into what follows it.
_MAIN = (
    "       MAIN-PARA.",
    "           PERFORM WORK-PARA THRU WORK-PARA-EXIT",
    "           PERFORM SET-ATTRS THRU SET-ATTRS-EXIT",
    "           GOBACK.",
)

def _dispatch(subject: str, total: str) -> tuple[str, ...]:
    """One EVALUATE with a decision in two of its arms: CCN 5, ten lines."""
    return (
        f"           EVALUATE {subject}",
        "              WHEN 1",
        "                  IF WS-B = 1",
        f"                      ADD 1 TO {total}",
        "                  END-IF",
        "              WHEN 2",
        "                  IF WS-B = 3",
        f"                      SUBTRACT 1 FROM {total}",
        "                  END-IF",
        "              WHEN OTHER",
        f"                  MOVE 0 TO {total}",
        "           END-EVALUATE",
    )


_WORK = (
    "       WORK-PARA.",
    *_dispatch("WS-C", "WS-D"),
    "",
    *_dispatch("WS-F", "WS-G"),
    "",
    "           IF WS-D > 9",
    "               GO TO WORK-PARA-EXIT",
    "           END-IF",
    "           IF WS-E = 1",
    "               DISPLAY 'ONE'",
    "           END-IF",
    "           IF WS-E = 2",
    "               DISPLAY 'TWO'",
    "           END-IF",
    "           DISPLAY 'END'.",
    "       WORK-PARA-EXIT.",
    "           EXIT.",
)

_LOG = (
    "       LOG-IT.",
    "           DISPLAY WS-D.",
)


def _attrs(guarded: str = "MOVE 1 TO F4C") -> tuple[str, ...]:
    """A screen-attribute paragraph: each decision only sets a field."""
    return (
        "       SET-ATTRS.",
        "           PERFORM PROTECT-ALL THRU PROTECT-ALL-EXIT",
        "           IF FLG-1-BAD",
        "              MOVE DFHRED TO F1C",
        "           END-IF",
        "           IF FLG-2-BAD",
        "              MOVE DFHRED TO F2C",
        "           END-IF",
        "           EVALUATE TRUE",
        "              WHEN FLG-3-BAD",
        "              WHEN FLG-3-BLANK",
        "                 MOVE -1 TO F3L",
        "              WHEN FLG-4-BAD",
        "                 " + guarded,
        "              WHEN FLG-5-BAD",
        "                 MOVE -1 TO F5L",
        "              WHEN OTHER",
        "                 MOVE -1 TO F1L",
        "           END-EVALUATE",
        "           IF FLG-6-BAD",
        "              GO TO SET-ATTRS-EXIT",
        "           END-IF",
        "           IF FLG-7-BAD",
        "              SET ATTR-7-RED TO TRUE",
        "           END-IF.",
        "       SET-ATTRS-EXIT.",
        "           EXIT.",
        "       PROTECT-ALL.",
        "           MOVE DFHBMPRF TO F1A F2A F3A.",
        "       PROTECT-ALL-EXIT.",
        "           EXIT.",
    )


def _procedures(source: bytes) -> dict[str, xp.CobolProcedure]:
    return {p.name: p for p in xp.flagged_procedures("DEMO.cbl", source)}


def test_a_paragraph_whose_decisions_only_set_fields_is_flat() -> None:
    procs = _procedures(_program(*_MAIN, *_WORK, *_LOG, *_attrs()))
    attrs = procs["SET-ATTRS"]
    assert attrs.ccn >= 9
    # A PERFORM of a flat range, a GO TO its own exit: still only field sets.
    assert xp.flat(attrs)
    assert xp.refusal(attrs) == xp.REFUSED_FLAT
    assert not xp.flat(procs["WORK-PARA"])


@pytest.mark.parametrize(
    ("guarded", "flat"),
    [
        ("COMPUTE F4N = FUNCTION NUMVAL-C(F4I)", True),
        ("COMPUTE F4N = F4I * 2", False),
        ("PERFORM LOG-IT", False),
        ("EXIT PROGRAM", False),
    ],
)
def test_a_conversion_copies_a_field_and_arithmetic_or_a_call_is_logic(
    guarded: str, flat: bool
) -> None:
    procs = _procedures(_program(*_MAIN, *_WORK, *_LOG, *_attrs(guarded)))
    assert xp.flat(procs["SET-ATTRS"]) is flat


def test_an_unguarded_receive_before_the_field_copies_keeps_a_paragraph_flat() -> None:
    copies = [
        line
        for n in range(1, 10)
        for line in (
            f"           IF F{n}I = SPACES",
            f"              MOVE LOW-VALUES TO WS-F{n}",
            "           ELSE",
            f"              MOVE F{n}I TO WS-F{n}",
            "           END-IF",
        )
    ]
    receive = (
        "       READ-MAP.",
        "           EXEC CICS RECEIVE MAP('M1') INTO(MAPI) END-EXEC",
        *copies,
        "           .",
    )
    procs = _procedures(_program(*_MAIN, *_WORK, *_LOG, *receive, *_attrs()))
    assert xp.flat(procs["READ-MAP"])


def test_spans_hold_whole_statements_and_never_a_jump() -> None:
    work = _procedures(_program(*_MAIN, *_WORK, *_LOG, *_attrs()))["WORK-PARA"]
    spans = xp.paragraph_spans(work, set())
    assert spans
    lines = _program(*_MAIN, *_WORK, *_LOG, *_attrs()).decode().split("\n")
    goto = next(i for i, line in enumerate(lines, 1) if "GO TO WORK-PARA-EXIT" in line)
    for span in spans:
        assert not span.start_line <= goto <= span.end_line
        first = lines[span.start_line - 1].split()
        assert first[0] not in ("WHEN", "ELSE", "END-IF", "END-EVALUATE")


def test_the_new_paragraph_goes_after_one_control_never_runs_off() -> None:
    work = _procedures(_program(*_MAIN, *_WORK, *_LOG, *_attrs()))["WORK-PARA"]
    place = xp.placement(work)
    # The PERFORM THRU range returns at WORK-PARA-EXIT, and nothing falls into
    # or jumps past it: the nearest such boundary after the host.
    assert place is not None and place.after == "WORK-PARA-EXIT"


def test_no_safe_place_refuses_the_plan() -> None:
    # Control falls from each paragraph into the next, and none ends in a transfer.
    chain = ("       FIRST-PARA.", "           DISPLAY 'A'.", *_WORK[:-2], *_LOG)
    work = _procedures(_program(*chain))["WORK-PARA"]
    assert xp.refusal(work) == xp.REFUSED_PLACEMENT


def test_the_detector_writes_a_perform_plan() -> None:
    source = _program(*_MAIN, *_WORK, *_LOG, *_attrs())
    work = _procedures(source)["WORK-PARA"]
    ctx = RefactoringContext(
        file_path="DEMO.cbl",
        language="cobol",
        nloc=120,
        findings=[_Finding("complex_method", "WORK-PARA", work.start_line, 1.5)],
        function_analyses=list(_procedures(source).values()),
    )
    plans = [s for s in ExtractMethodDetector().detect(ctx) if s.target_symbol == "WORK-PARA"]
    assert len(plans) == 1
    body = plans[0].plan
    symbol = body["new_symbol"]
    assert symbol["kind"] == "paragraph" and symbol["params"] == [] and symbol["returns"] == []
    assert symbol["place_after"]["name"] == "WORK-PARA-EXIT"
    assert body["call_site"]["new_text"].startswith("PERFORM ")
    # The flat paragraph gets none, and says why.
    attrs_ctx = RefactoringContext(
        file_path="DEMO.cbl",
        language="cobol",
        nloc=120,
        findings=[_Finding("complex_method", "SET-ATTRS", _procedures(source)["SET-ATTRS"].start_line, 1.0)],
        function_analyses=list(_procedures(source).values()),
    )
    assert not [
        s for s in ExtractMethodDetector().detect(attrs_ctx) if s.target_symbol == "SET-ATTRS"
    ]


def test_opening_statements_that_end_in_goback_take_the_new_paragraph() -> None:
    # A COPY of procedure text after WORK-PARA-EXIT may fall into what follows,
    # so the one safe boundary is after the opening statements' GOBACK.
    source = _program(
        "           PERFORM WORK-PARA THRU WORK-PARA-EXIT",
        "           GOBACK.",
        *_WORK,
        "           COPY TRAILER.",
        *_LOG,
    )
    work = _procedures(source)["WORK-PARA"]
    place = xp.placement(work)
    assert place is not None and place.after == "DEMO"
    assert place.line == 8


def _sealed_names(source: bytes, name: str) -> set[str]:
    program = _procedures(source)[name].program
    return {program.ends[i][0] for i in program.sealed}


def test_a_jump_target_or_a_range_interior_is_no_boundary() -> None:
    # LOG-IT is entered by GO TO from MAIN-PARA's range, so control can run off
    # its end; WORK-PARA sits inside a PERFORM THRU range.
    source = _program(
        "       MAIN-PARA.",
        "           PERFORM WORK-PARA THRU WORK-PARA-EXIT",
        "           IF WS-A = 9",
        "               GO TO LOG-IT",
        "           END-IF",
        "           GOBACK.",
        *_WORK,
        *_LOG,
        "       TAIL-PARA.",
        "           DISPLAY 'TAIL'.",
    )
    sealed = _sealed_names(source, "WORK-PARA")
    assert "WORK-PARA" not in sealed and "LOG-IT" not in sealed
    assert "WORK-PARA-EXIT" in sealed


def test_a_span_ending_on_a_period_keeps_it_on_the_perform() -> None:
    # The period on a line of its own closes the paragraph's last sentence.
    # The tail after the GO TO guard is its own block: a blank line ends the guard's.
    at = _WORK.index("           DISPLAY 'END'.")
    guard = _WORK.index("           IF WS-E = 1")
    work_lines = (
        *_WORK[:guard],
        "",
        *_WORK[guard:at],
        "           DISPLAY 'END'",
        "           .",
        *_WORK[at + 1 :],
    )
    source = _program(*_MAIN, *work_lines, *_LOG, *_attrs())
    work = _procedures(source)["WORK-PARA"]
    lines = source.decode().split("\n")
    spans = xp.paragraph_spans(work, set())
    closing = [x for x in spans if lines[x.end_line - 1].rstrip().endswith(".")]
    assert closing
    assert all(xp.ends_sentence(work, x) for x in closing)
    assert not any(xp.ends_sentence(work, x) for x in spans if x not in closing)


@pytest.mark.parametrize(
    "verb",
    [
        "EXEC CICS RETURN END-EXEC",
        "NEXT SENTENCE",
        "EXEC CICS SEND MAP('M1') END-EXEC",
    ],
)
def test_a_span_never_holds_a_terminator_or_a_command_a_label_handle_routes(verb: str) -> None:
    # HANDLE CONDITION with a label: a command in a PERFORMed paragraph could
    # jump to that label and abandon the PERFORM.
    handle = (
        "       MAIN-PARA.",
        "           EXEC CICS HANDLE CONDITION MAPFAIL(LOG-IT) END-EXEC",
        *_MAIN[1:],
    )
    work = list(_WORK)
    at = work.index("                  IF WS-B = 1")
    work.insert(at, "                  " + verb)
    source = _program(*handle, *work, *_LOG, *_attrs())
    lines = source.decode().split("\n")
    row = next(i for i, line in enumerate(lines, 1) if verb.split()[0] in line and i > 12)
    for span in xp.paragraph_spans(_procedures(source)["WORK-PARA"], set()):
        assert not span.start_line <= row <= span.end_line


def test_a_next_sentence_elsewhere_keeps_every_period_in_place() -> None:
    at = _WORK.index("           DISPLAY 'END'.")
    guard = _WORK.index("           IF WS-E = 1")
    work_lines = (
        *_WORK[:guard],
        "",
        *_WORK[guard:at],
        "           DISPLAY 'END'",
        "           .",
        *_WORK[at + 1 :],
    )
    first = work_lines.index("           IF WS-A = 1") if "           IF WS-A = 1" in work_lines else 1
    with_next = (*work_lines[:first], "           IF WS-Z = 1 NEXT SENTENCE END-IF", *work_lines[first:])
    source = _program(*_MAIN, *with_next, *_LOG, *_attrs())
    work = _procedures(source)["WORK-PARA"]
    assert not [x for x in xp.paragraph_spans(work, set()) if xp.ends_sentence(work, x)]


@pytest.mark.parametrize(
    ("last", "terminal"),
    [
        ("GOBACK.", True),
        ("STOP RUN.", True),
        ("STOP 'WAIT'.", False),
        ("EXEC CICS RETURN END-EXEC.", True),
        ("EXEC CICS RETURN RESP(WS-R) END-EXEC.", False),
        # A name with INVALID in it is no INVALID KEY handler.
        ("MOVE MSG-INVALID-KEY TO WS-A\n           EXEC CICS RETURN END-EXEC.", True),
    ],
)
def test_only_an_unconditional_transfer_seals_the_opening_statements(last: str, terminal: bool) -> None:
    source = _program(
        "           PERFORM WORK-PARA THRU WORK-PARA-EXIT",
        "           " + last,
        *_WORK,
        "           COPY TRAILER.",
        *_LOG,
    )
    assert (xp.placement(_procedures(source)["WORK-PARA"]) is not None) is terminal


def test_a_jump_to_an_exit_from_outside_any_range_enters_it() -> None:
    # The opening statements GO TO WORK-PARA-EXIT without performing the range:
    # control then runs off its end, so nothing may follow it.
    source = _program(
        "           PERFORM WORK-PARA THRU WORK-PARA-EXIT",
        "           IF WS-A = 5",
        "               GO TO WORK-PARA-EXIT",
        "           END-IF",
        "           GOBACK.",
        *_WORK,
        *_LOG,
    )
    assert "WORK-PARA-EXIT" not in _sealed_names(source, "WORK-PARA")


def test_an_entry_point_or_a_whenever_target_closes_or_enters_the_program() -> None:
    entry = _program(*_MAIN, *_WORK, "           ENTRY 'ALT'.", *_LOG, *_attrs())
    assert xp.refusal(_procedures(entry)["WORK-PARA"]) == xp.REFUSED_PLACEMENT
    whenever = (
        "       MAIN-PARA.",
        "           EXEC SQL WHENEVER SQLERROR GO TO WORK-PARA-EXIT END-EXEC",
        *_MAIN[1:],
    )
    assert "WORK-PARA-EXIT" not in _sealed_names(
        _program(*whenever, *_WORK, *_LOG), "WORK-PARA"
    )


def test_a_span_takes_its_statements_end_terminator() -> None:
    work = list(_WORK)
    at = work.index("           IF WS-E = 1")
    work[at:at] = [
        "           CALL 'SUB1' USING WS-A",
        "           END-CALL",
    ]
    source = _program(*_MAIN, *work, *_LOG, *_attrs())
    lines = source.decode().split("\n")
    call = next(i for i, line in enumerate(lines, 1) if "CALL 'SUB1'" in line)
    for span in xp.paragraph_spans(_procedures(source)["WORK-PARA"], set()):
        assert span.end_line != call


def test_an_unguarded_loop_is_logic_in_a_flat_paragraph() -> None:
    attrs = list(_attrs())
    attrs.insert(2, "           PERFORM LOG-IT UNTIL WS-D > 5")
    procs = _procedures(_program(*_MAIN, *_WORK, *_LOG, *attrs))
    assert not xp.flat(procs["SET-ATTRS"])


def test_a_block_copied_into_other_programs_gets_no_paragraph() -> None:
    from repowise.core.analysis.health.duplication.detector import ClonePair

    source = _program(*_MAIN, *_WORK, *_LOG, *_attrs())
    procs = _procedures(source)
    work = procs["WORK-PARA"]

    def plans(spans: list[tuple[int, int]]) -> list:
        clones = [ClonePair("DEMO.cbl", "OTHER.cbl", a, b, a, b, 80) for a, b in spans]
        finding = _Finding("complex_method", "WORK-PARA", work.start_line, 1.5)
        ctx = RefactoringContext(
            file_path="DEMO.cbl",
            language="cobol",
            nloc=120,
            findings=[finding],
            function_analyses=list(procs.values()),
            clones=clones,
        )
        return [s for s in ExtractMethodDetector().detect(ctx) if s.target_symbol == "WORK-PARA"], finding

    alone, _ = plans([])
    first = alone[0].plan["span"]
    # The lifted block is copied elsewhere: the plan moves to the other one.
    other, _ = plans([(first["start"], first["end"])])
    assert other and other[0].plan["span"] != first
    # Both blocks are copied: no plan, and the finding says why.
    second = other[0].plan["span"]
    none, finding = plans([(first["start"], first["end"]), (second["start"], second["end"])])
    assert not none
    assert finding.details["extract_method_refused"] == xp.REFUSED_COPIED


def test_the_worker_job_hands_its_clones_to_the_detector(monkeypatch, tmp_path) -> None:
    from repowise.core.analysis.health import file_evaluator
    from repowise.core.analysis.health.duplication.detector import ClonePair

    seen = []
    monkeypatch.setattr(ExtractMethodDetector, "detect", lambda self, ctx: seen.append(ctx) or [])
    source = _program(*_MAIN, *_WORK, *_LOG, *_attrs())
    path = tmp_path / "DEMO.cbl"
    path.write_bytes(source)
    clone = ClonePair("DEMO.cbl", "OTHER.cbl", 12, 23, 12, 23, 80)
    job = file_evaluator.ExtractMethodJob(str(path), "cobol", "DEMO.cbl", source, [], (clone,))
    file_evaluator.run_extract_method_job(job)
    assert seen and seen[0].clones == [clone]


def test_the_new_paragraph_never_splits_a_paragraph_from_its_exit() -> None:
    # Nothing performs WORK-PARA THRU WORK-PARA-EXIT and nothing jumps to the
    # exit, but the pair is written for that range: a paragraph between them
    # would run inside it. The exit itself takes the new paragraph.
    work = [line for line in _WORK if "GO TO" not in line]
    at = work.index("           IF WS-D > 9")
    work[at : at + 2] = ["           IF WS-D > 9", "               DISPLAY 'BIG'"]
    main = ("       MAIN-PARA.", "           PERFORM WORK-PARA", "           GOBACK.")
    source = _program(*main, *work, *_LOG)
    sealed = _sealed_names(source, "WORK-PARA")
    assert "WORK-PARA" not in sealed and "WORK-PARA-EXIT" in sealed
    place = xp.placement(_procedures(source)["WORK-PARA"])
    assert place is not None and place.after == "WORK-PARA-EXIT"


@pytest.mark.parametrize("exit_name", ["VALIDATE-EXIT", "9000-EXIT"])
def test_a_paragraph_between_a_jump_and_its_exit_is_no_boundary(exit_name: str) -> None:
    # VALIDATE jumps over VALIDATE-ERROR to the exit it shares with it, by its
    # own name or by a numbered one.
    source = _program(
        *_MAIN,
        *_WORK,
        "       VALIDATE.",
        "           SET WS-OK TO TRUE",
        f"           GO TO {exit_name}.",
        "       VALIDATE-ERROR.",
        "           SET WS-BAD TO TRUE.",
        f"       {exit_name}.",
        "           EXIT.",
        *_LOG,
    )
    sealed = _sealed_names(source, "WORK-PARA")
    assert not {"VALIDATE", "VALIDATE-ERROR"} & sealed
    assert {"MAIN-PARA", "WORK-PARA-EXIT"} <= sealed


def test_a_jump_to_an_exit_in_a_copybook_runs_to_the_end() -> None:
    # WORK-PARA's exit is not in this text: no boundary after it is known safe.
    work = [line.replace("WORK-PARA-EXIT", "WORK-OUT-EXIT") for line in _WORK[:-2]]
    main = ("       MAIN-PARA.", "           PERFORM WORK-PARA", "           GOBACK.")
    sealed = _sealed_names(_program(*main, *work, *_LOG), "WORK-PARA")
    assert sealed == {"MAIN-PARA"}


def test_a_paragraph_with_no_exit_partner_keeps_its_boundary() -> None:
    # LOG-IT has no exit paragraph and nothing falls into it: the boundary
    # after it stays, as do those after MAIN-PARA and WORK-PARA-EXIT.
    source = _program(*_MAIN, *_WORK, *_LOG, "       TAIL-PARA.", "           DISPLAY 'T'.")
    sealed = _sealed_names(source, "WORK-PARA")
    assert {"MAIN-PARA", "WORK-PARA-EXIT", "LOG-IT"} <= sealed


def test_a_program_with_sections_keeps_its_boundaries() -> None:
    # The entry section is never performed and the range returns at its exit:
    # the new paragraph follows WORK-PARA-EXIT, inside the host's section.
    source = _program(
        "       MAIN-SEC SECTION.",
        "       MAIN-PARA.",
        "           PERFORM WORK-PARA THRU WORK-PARA-EXIT",
        "           GOBACK.",
        *_WORK,
        *_LOG,
    )
    place = xp.placement(_procedures(source)["WORK-PARA"])
    assert place is not None and place.after == "WORK-PARA-EXIT"


def test_a_section_is_not_split_from_its_exit_paragraph() -> None:
    # MAIN-SEC and MAIN-SEC-EXIT are a pair too: the new paragraph follows
    # the exit, never the section's body before it.
    source = _program(
        "       MAIN-SEC SECTION.",
        "           PERFORM WORK-PARA THRU WORK-PARA-EXIT",
        "           GOBACK.",
        "       MAIN-SEC-EXIT.",
        "           EXIT.",
        *_WORK,
        *_LOG,
    )
    sealed = _sealed_names(source, "WORK-PARA")
    assert "MAIN-SEC" not in sealed and "MAIN-SEC-EXIT" in sealed


def test_an_exit_paragraph_in_another_section_still_closes_the_pair() -> None:
    source = _program(
        "       MAIN-SEC SECTION.",
        "       MAIN-PARA.",
        "           PERFORM WORK-PARA",
        "           GOBACK.",
        *_WORK[:-2],
        *_LOG,
        "       EXIT-SEC SECTION.",
        "       WORK-PARA-EXIT.",
        "           EXIT.",
    )
    assert not {"WORK-PARA", "LOG-IT"} & _sealed_names(source, "WORK-PARA")
