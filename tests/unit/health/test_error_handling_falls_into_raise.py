"""An empty handler whose ``try`` is followed by a raise swallows nothing: the
caller gets that error. Only a raise the handler surely reaches counts."""

from __future__ import annotations

import textwrap

import pytest

from repowise.core.analysis.health.complexity import walk_file


def _kinds(language: str, source: str) -> list[str]:
    hits = walk_file("<fixture>", language, textwrap.dedent(source).encode()).error_handling_hits
    return [h.kind for h in hits]


_RAISES = {
    "two return attempts": """
        def parse(s):
            try:
                return int(s)
            except ValueError:
                pass
            try:
                return float(s)
            except ValueError:
                pass
            raise TypeError("not a number")
        """,
    "three attempts with empty handlers and cleanup": """
        def parse(s):
            try:
                return first(s)
            except TypeError:
                pass
            except ValueError:
                ...
            try:
                value = decode(s)
                return second(value)
            except ValueError:
                pass
            finally:
                done()
            try:
                return third(s)
            except ValueError:
                pass
            raise ValueError(s)
        """,
    "next statement": """
        def size(s):
            try:
                v = int(s)
                if v > 0:
                    return v
            except ValueError:
                pass
            # nothing usable
            raise ValueError("bad size")
        """,
    "else and a finally that runs on": """
        def size(s):
            try:
                v = int(s)
            except ValueError:
                pass
            else:
                return v
            finally:
                done()
            raise ValueError("bad size")
        """,
    "every empty clause": """
        def size(s):
            try:
                return int(s)
            except ValueError:
                pass
            except TypeError:
                ...
            raise ValueError("bad size")
        """,
    "a bare clause": """
        def size(s):
            try:
                return int(s)
            except:
                pass
            raise ValueError("bad size")
        """,
    "a broad clause": """
        def size(s):
            try:
                return int(s)
            except Exception:
                pass
            raise ValueError("bad size")
        """,
    "inside a loop body": """
        def first(rows):
            for row in rows:
                try:
                    return int(row)
                except ValueError:
                    pass
                raise ValueError(row)
        """,
}

_STILL_SWALLOWS = {
    "cleanup is not an attempt": """
        def parse(s):
            try:
                cleanup()
            except ValueError:
                pass
            try:
                return load(s)
            except ValueError:
                pass
            raise ValueError(s)
        """,
    "work between attempts": """
        def parse(s):
            try:
                return int(s)
            except ValueError:
                pass
            report(s)
            try:
                return float(s)
            except ValueError:
                pass
            raise ValueError(s)
        """,
    "the next body can fall through": """
        def parse(s):
            try:
                return int(s)
            except ValueError:
                pass
            try:
                if s:
                    return float(s)
            except ValueError:
                pass
            raise ValueError(s)
        """,
    "the next try has no handler": """
        def parse(s):
            try:
                return int(s)
            except ValueError:
                pass
            try:
                return float(s)
            finally:
                done()
            raise ValueError(s)
        """,
    "the next handler returns a default": """
        def parse(s):
            try:
                return int(s)
            except ValueError:
                pass
            try:
                return float(s)
            except ValueError:
                return None
            raise ValueError(s)
        """,
    "raise behind an if": """
        def size(s):
            try:
                return int(s)
            except ValueError:
                pass
            if strict:
                raise ValueError("bad size")
        """,
    "a statement in between": """
        def size(s):
            try:
                return int(s)
            except ValueError:
                pass
            report(s)
            raise ValueError("bad size")
        """,
    "raise after the block the try closes": """
        def size(s):
            if s:
                try:
                    return int(s)
                except ValueError:
                    pass
            raise ValueError("bad size")
        """,
    "raise after the loop": """
        def first(rows):
            for row in rows:
                try:
                    return int(row)
                except ValueError:
                    pass
            raise ValueError("no number")
        """,
    "a finally that returns": """
        def size(s):
            try:
                return int(s)
            except ValueError:
                pass
            finally:
                if s:
                    return 0
            raise ValueError("bad size")
        """,
    "raise only in the else": """
        def size(s):
            try:
                v = int(s)
            except ValueError:
                pass
            else:
                raise ValueError(v)
        """,
}


@pytest.mark.parametrize("source", _RAISES.values(), ids=_RAISES)
def test_an_empty_handler_that_falls_into_a_raise_is_no_finding(source: str) -> None:
    assert _kinds("python", source) == []


@pytest.mark.parametrize("source", _STILL_SWALLOWS.values(), ids=_STILL_SWALLOWS)
def test_a_raise_the_handler_may_miss_does_not_count(source: str) -> None:
    assert _kinds("python", source) == ["swallowed_catch"]


@pytest.mark.parametrize("first, last", [("Exception", "ValueError"), ("ValueError", "Exception")])
def test_broad_catches_remain_visible_in_return_chains(first: str, last: str) -> None:
    source = f"""
        def parse(s):
            try:
                return int(s)
            except {first}:
                pass
            try:
                return float(s)
            except {last}:
                pass
            raise ValueError(s)
        """
    assert _kinds("python", source) == ["broad_except"]


@pytest.mark.parametrize("end", ["if strict: raise ValueError(s)", "return None", ""])
def test_attempts_need_an_unconditional_raise(end: str) -> None:
    source = f"""
        def parse(s):
            try:
                return int(s)
            except ValueError:
                pass
            try:
                return float(s)
            except ValueError:
                pass
            {end}
        """
    assert _kinds("python", source) == ["swallowed_catch"] * 2


def test_a_finally_that_can_leave_breaks_the_chain() -> None:
    source = """
        def parse(s):
            try:
                return int(s)
            except ValueError:
                pass
            try:
                return float(s)
            except ValueError:
                pass
            finally:
                if fallback:
                    return None
            raise ValueError(s)
        """
    assert _kinds("python", source) == ["swallowed_catch"] * 2


def test_a_handler_that_leaves_never_reaches_the_raise() -> None:
    source = """
        def size(s):
            try:
                return int(s)
            except Exception:
                return None
            raise ValueError("bad size")
        """
    assert _kinds("python", source) == ["broad_except"]


_OTHER_LANGUAGES = {
    "javascript": "function f() {{ try {{ return g(); }} catch (e) {{}} {0}throw new E(); }}",
    "typescript": "function f() {{ try {{ return g(); }} catch {{}} {0}throw new E(); }}",
    "java": "class A {{ int m() {{ try {{ return g(); }} catch (E e) {{}} {0}throw new E(); }} }}",
    "cpp": "int f() {{ try {{ return g(); }} catch (E& e) {{}} {0}throw E(); }}",
    "kotlin": "fun f(): Int {{\n try {{ return g() }} catch (e: E) {{}}\n {0}throw E()\n}}",
    "php": "<?php function f() {{ try {{ return g(); }} catch (E $e) {{}} {0}throw new E(); }}",
    "dart": "int f() {{ try {{ return g(); }} catch (e) {{}} {0}throw E(); }}",
}


@pytest.mark.parametrize(("language", "source"), _OTHER_LANGUAGES.items(), ids=_OTHER_LANGUAGES)
def test_the_same_shape_in_other_languages(language: str, source: str) -> None:
    assert _kinds(language, source.format("")) == []
    assert _kinds(language, source.format("if (a) ")) == ["swallowed_catch"]


def test_each_clause_is_judged_on_its_own() -> None:
    source = """
        def size(s):
            try:
                return int(s)
            except ValueError:
                pass
            except Exception:
                return None
            raise ValueError("bad size")
        """
    assert _kinds("python", source) == ["broad_except"]


def test_a_throw_a_directive_may_compile_out() -> None:
    body = "try {{ return g(); }} catch ({0}) {{}}\n#if DEBUG\n throw {1}E();\n#endif\n return 1;"
    csharp = "class A { int M() {\n " + body.format("E e", "new ") + " } }"
    assert _kinds("csharp", csharp) == ["swallowed_catch"]
    cpp = "int f() {\n " + body.format("E& e", "") + " }"
    assert _kinds("cpp", cpp) == ["swallowed_catch"]


def test_a_deep_finally_is_walked_without_recursion() -> None:
    deep = " + ".join(["a"] * 800)
    source = (
        "def f():\n    try:\n        g()\n    except ValueError:\n        pass\n"
        f"    finally:\n        x = {deep}\n    raise ValueError(x)\n"
    )
    assert _kinds("python", source) == []


def test_a_kotlin_elvis_throw_is_not_the_next_statement() -> None:
    # The handler's value is Unit, not null, so the right side never runs.
    source = "fun f() {\n val x = try { g() } catch (e: E) {} ?: throw E()\n}"
    assert _kinds("kotlin", source) == ["swallowed_catch"]
    source = "fun f() {\n try { g() } catch (e: E) {} ?: throw E()\n}"
    assert _kinds("kotlin", source) == ["swallowed_catch"]


@pytest.mark.parametrize("leave", ["return 0", "break", "continue", "break@a"])
def test_a_kotlin_finally_that_leaves(leave: str) -> None:
    source = (
        "fun f(): Int {\n a@ while (a) {\n try { return g() } catch (e: E) {} "
        f"finally {{ {leave} }}\n throw E()\n }}\n return 1\n}}"
    )
    assert _kinds("kotlin", source) == ["swallowed_catch"]


@pytest.mark.parametrize(
    ("language", "source"),
    [
        (
            "python",
            "def f():\n    try:\n        return g()\n    except E:\n        pass\n"
            "    finally:\n        def h():\n            return 1\n        h()\n    raise E()\n",
        ),
        (
            "javascript",
            "function f() { try { return g(); } catch (e) {} "
            "finally { xs.forEach((x) => { return x; }); } throw new E(); }",
        ),
    ],
)
def test_a_return_in_a_function_inside_finally_does_not_leave_it(
    language: str, source: str
) -> None:
    assert _kinds(language, source) == []


def test_a_return_in_a_kotlin_lambda_inside_finally_leaves_it() -> None:
    source = "fun f(): Int {\n try { return g() } catch (e: E) {} finally { run { return 0 } }\n throw E()\n}"
    assert _kinds("kotlin", source) == ["swallowed_catch"]
