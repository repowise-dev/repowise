"""A multi-line reassignment reads the value from before it (#3393).

``x = g(\\n    x)`` writes ``x`` on the first line of the statement and reads
the old ``x`` on a later one, because the right-hand side is evaluated
first. Line order alone reads that as write-then-read, so the span dropped
``x`` from its inputs and the proposed helper referenced a name it was
never given. Python and Rust already recorded the write as running through
the end of its statement (``Occurrence.through_line``); the other dialects
did not, so the bug survived there after the Python case was fixed.
"""

from __future__ import annotations

import textwrap

import pytest

from repowise.core.analysis.health.dataflow import analyze_file
from repowise.core.analysis.health.dataflow import slice as slicing


def _in_out(language: str, ext: str, src: str, s: int, e: int):
    result = analyze_file(
        f"m.{ext}", language, textwrap.dedent(src).lstrip("\n").encode(), flagged_only=False
    )
    if result.stats.functions_seen == 0:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    fn = result.functions[0]
    def_use = fn.def_use
    def_lines, use_lines = slicing._var_lines(def_use)
    return slicing._infer_in_out(
        def_lines,
        use_lines,
        s,
        e,
        slicing._declared_before_read(def_use),
        reads=slicing._reads_observing(fn, def_lines),
        valueless=slicing._valueless_lines(def_use),
    )


# One plain multi-line self-assignment per dialect: the span is the
# assignment itself, and ``x`` (``y`` in Scala, whose parameter is not
# reassignable) must be both an input and an output.
_PLAIN = [
    pytest.param(
        "python",
        "py",
        """
        def f(x):
            a = 1
            x = [y
                 for y in x]
            b = 2
            return x
        """,
        (3, 4),
        "x",
        id="python",
    ),
    pytest.param(
        "javascript",
        "js",
        """
        function f(x) {
          let a = 1;
          x = g(
            x);
          let b = 2;
          return x;
        }
        """,
        (3, 4),
        "x",
        id="javascript",
    ),
    pytest.param(
        "typescript",
        "ts",
        """
        function f(x: number): number {
          let a = 1;
          x = g(
            x);
          let b = 2;
          return x;
        }
        """,
        (3, 4),
        "x",
        id="typescript",
    ),
    pytest.param(
        "java",
        "java",
        """
        class M {
          int f(int x) {
            int a = 1;
            x = g(
                x);
            int b = 2;
            return x;
          }
        }
        """,
        (4, 5),
        "x",
        id="java",
    ),
    pytest.param(
        "go",
        "go",
        """
        package m

        func f(x int) int {
        \ta := 1
        \tx = g(
        \t\tx)
        \tb := 2
        \t_ = a
        \t_ = b
        \treturn x
        }
        """,
        (5, 6),
        "x",
        id="go",
    ),
    pytest.param(
        "rust",
        "rs",
        """
        fn f(mut x: i32) -> i32 {
            let a = 1;
            x = g(
                x);
            let b = 2;
            x
        }
        """,
        (3, 4),
        "x",
        id="rust",
    ),
    pytest.param(
        "csharp",
        "cs",
        """
        class M {
          int F(int x) {
            int a = 1;
            x = G(
                x);
            int b = 2;
            return x;
          }
        }
        """,
        (4, 5),
        "x",
        id="csharp",
    ),
    pytest.param(
        "cpp",
        "cpp",
        """
        int g(int);
        int f(int x) {
          int a = 1;
          x = g(
              x);
          int b = 2;
          return x;
        }
        """,
        (4, 5),
        "x",
        id="cpp",
    ),
    pytest.param(
        "php",
        "php",
        """
        <?php
        function f($x) {
          $a = 1;
          $x = g(
            $x);
          $b = 2;
          return $x;
        }
        """,
        (4, 5),
        "x",
        id="php",
    ),
    pytest.param(
        "scala",
        "scala",
        """
        object M {
          def f(x: Int): Int = {
            var y = x
            val a = 1
            y = g(
              y)
            val b = 2
            y
          }
        }
        """,
        (5, 6),
        "y",
        id="scala",
    ),
    pytest.param(
        "pascal",
        "pas",
        """
        function F(X: Integer): Integer;
        var
          A, B: Integer;
        begin
          A := 1;
          X := G(
            X);
          B := 2;
          Result := X;
        end;
        """,
        (6, 7),
        "X",
        id="pascal",
    ),
]


@pytest.mark.parametrize(("language", "ext", "src", "span", "var"), _PLAIN)
def test_a_multiline_reassignment_takes_the_old_value_as_an_input(language, ext, src, span, var):
    params, returns = _in_out(language, ext, src, *span)
    assert var in params
    assert var in returns


def test_a_javascript_destructuring_swap_takes_both_old_values():
    src = """
    function f(x, y) {
      let a = 1;
      [x, y] = [
        y,
        x];
      let b = 2;
      return x + y;
    }
    """
    assert _in_out("javascript", "js", src, 3, 5) == (("x", "y"), ("x", "y"))


def test_a_go_multi_assignment_takes_both_old_values():
    src = """
    package m

    func f(x, y int) int {
    \ta := 1
    \tx, y = y,
    \t\tx
    \tb := 2
    \t_ = a
    \t_ = b
    \treturn x + y
    }
    """
    assert _in_out("go", "go", src, 5, 6) == (("x", "y"), ("x", "y"))


def test_a_csharp_tuple_swap_takes_both_old_values():
    src = """
    class M {
      int F(int x, int y) {
        int a = 1;
        (x, y) = (y,
            x);
        int b = 2;
        return x + y;
      }
    }
    """
    assert _in_out("csharp", "cs", src, 4, 5) == (("x", "y"), ("x", "y"))


@pytest.mark.parametrize(
    ("src", "span"),
    [
        # The initializer reads the outer ``y`` it shadows, over two lines...
        (
            """
        object M {
          def f(y: Int): Int = {
            val a = 1
            val y = g(
              y)
            val b = 2
            y
          }
        }
        """,
            (4, 5),
        ),
        # ...and on one line, where the declaration was ordered before it.
        (
            """
        object M {
          def f(y: Int): Int = {
            val a = 1
            val y = g(y)
            val b = 2
            y
          }
        }
            """,
            (4, 4),
        ),
    ],
    ids=["multiline", "single-line"],
)
def test_a_scala_val_reading_the_name_it_shadows_keeps_it_an_input(src, span):
    params, _returns = _in_out("scala", "scala", src, *span)
    assert "y" in params


def test_a_write_then_a_read_in_separate_statements_is_not_an_input():
    """The control: the write really does come first here."""
    src = """
    function f(x) {
      let a = 1;
      x = [1,
           2];
      let y = x;
      return y;
    }
    """
    params, _returns = _in_out("javascript", "js", src, 3, 5)
    assert "x" not in params


def test_a_nested_assignment_that_completes_first_is_not_an_input():
    """``(x = 5)`` finishes before the read on the next line sees ``x``."""
    src = """
    function f(x) {
      let a = 1;
      let y = ((x = 5) +
               x);
      let b = 2;
      return y;
    }
    """
    params, _returns = _in_out("javascript", "js", src, 3, 4)
    assert "x" not in params


def test_a_single_line_self_assignment_is_an_input():
    """The control that already worked before the multi-line case did."""
    src = """
    function f(x) {
      let a = 1;
      x = g(x);
      let b = 2;
      return x;
    }
    """
    params, returns = _in_out("javascript", "js", src, 3, 3)
    assert params == ("x",)
    assert returns == ("x",)


def test_a_javascript_destructuring_default_reads_the_old_value():
    """``[x = g(\\n x)] = arr``: the default runs before ``x`` is written."""
    src = """
    function f(x, arr) {
      let a = 1;
      [x = g(
        x)] = arr;
      let b = 2;
      return x;
    }
    """
    params, returns = _in_out("javascript", "js", src, 3, 4)
    assert "x" in params
    assert "x" in returns
