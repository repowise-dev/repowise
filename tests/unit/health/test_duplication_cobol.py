"""COBOL clone tokens: the grammar hides its keywords, so they are read back from the text."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.duplication.detector import detect_clones
from repowise.core.analysis.health.duplication.tokenizer import tokenize_file_rows

pytestmark = pytest.mark.usefixtures("cobol_grammar")


def _program(name: str, *procedure: str) -> str:
    return "\n".join(
        [
            "       IDENTIFICATION DIVISION.",
            f"       PROGRAM-ID. {name}.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       01 WS-A PIC 9.",
            "       PROCEDURE DIVISION.",
            *procedure,
            "",
        ]
    )


def _tokens(src: str) -> list[tuple]:
    return tokenize_file_rows("cobol", src.encode(), "P.cbl")


def test_verbs_and_names_are_tokens_in_source_order() -> None:
    rows = _tokens(_program("P", "       MAIN-PARA.", "           MOVE WS-A TO WS-B.", "           GOBACK."))
    kinds = [r[0] for r in rows]
    assert kinds[kinds.index("MOVE") : kinds.index("MOVE") + 5] == ["MOVE", "ID", "TO", "ID", "."]
    assert {r[5] for r in rows if r[0] == "ID"} >= {"WS-A", "WS-B"}
    assert [r[3] for r in rows] == sorted(r[3] for r in rows)


def test_a_different_verb_over_the_same_names_is_a_different_statement() -> None:
    def stream(verb: str) -> list[str]:
        return [r[0] for r in _tokens(_program("P", "       MAIN-PARA.", f"           {verb} WS-A TO WS-B."))]

    assert stream("MOVE") != stream("ADD")


_PROLOGUE = (
    "           MOVE SPACES TO WS-ERROR-MSG",
    "           MOVE DFHCOMMAREA (1:LENGTH OF WS-BANK-DATA) TO WS-BANK-DATA",
    "           MOVE SPACES TO BANK-ERROR-MSG",
    "           MOVE BANK-RETURN-MSG TO WS-RETURN-MSG",
    "           SET BANK-RETURN-MSG-OFF TO TRUE",
    "           MOVE WS-RETURN-MSG TO WS-ERROR-MSG",
    "           SET PFK-INVALID TO TRUE",
    "           IF BANK-AID-ENTER OR BANK-AID-PFK03",
    "              SET PFK-VALID TO TRUE",
    "           END-IF",
    "           IF BANK-AID-PFK01 AND BANK-HELP-INACTIVE",
    "              SET BANK-HELP-ACTIVE TO TRUE",
    "              SET PFK-VALID TO TRUE",
    "           END-IF",
    "           IF PFK-INVALID",
    "              SET BANK-AID-ENTER TO TRUE",
    "           END-IF",
)


def test_a_prologue_copied_into_two_programs_is_a_clone(tmp_path: Path) -> None:
    files = []
    for name, tail in (("PROGA", "DISPLAY 'A'"), ("PROGB", "ADD 1 TO WS-A")):
        path = tmp_path / f"{name}.cbl"
        path.write_text(_program(name, "       MAIN-PARA.", *_PROLOGUE, f"           {tail}", "           GOBACK."))
        info = SimpleNamespace(path=path.name, abs_path=str(path), language="cobol")
        files.append(SimpleNamespace(file_info=info, symbols=[]))
    pairs = [p for p in detect_clones(files, window_tokens=20, min_lines=4).pairs if not p.is_intra_file]
    assert pairs
    assert {pairs[0].file_a, pairs[0].file_b} == {"PROGA.cbl", "PROGB.cbl"}


def test_cobol_branch_words_mark_decision_lines() -> None:
    from repowise.core.analysis.health.duplication.tokenizer import decision_lines

    src = _program(
        "P",
        "       MAIN-PARA.",
        "           MOVE WS-A TO WS-B",
        "           IF WS-A = 1 OR WS-B = 2",
        "              MOVE 3 TO WS-C",
        "           END-IF.",
    )
    lines = decision_lines("cobol", src.encode(), "P.cbl")
    # The IF line holds the branch and its OR; the MOVE lines hold none.
    assert lines == frozenset({9})


def test_a_file_control_select_is_no_branch() -> None:
    from repowise.core.analysis.health.duplication.tokenizer import decision_lines

    src = "\n".join(
        [
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. P.",
            "       ENVIRONMENT DIVISION.",
            "       INPUT-OUTPUT SECTION.",
            "       FILE-CONTROL.",
            "           SELECT ACCT-FILE ASSIGN TO ACCTDAT.",
            "       PROCEDURE DIVISION.",
            "       MAIN-PARA.",
            "           GOBACK.",
            "",
        ]
    )
    assert decision_lines("cobol", src.encode(), "P.cbl") == frozenset()


def test_a_body_digest_tells_one_verb_from_another() -> None:
    from repowise.core.analysis.symbol_body import body_digest, body_parts, file_body_rows

    def digest(verb: str) -> str:
        src = _program("P", "       MAIN-PARA.", f"           {verb} WS-A TO WS-B.").encode()
        return body_digest(body_parts(file_body_rows("cobol", src, "P.cbl"), src, "MAIN-PARA"))

    assert digest("MOVE") != digest("ADD")
