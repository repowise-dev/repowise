"""Elixir dialect tests: units, clauses, arms and what is not code.

tree-sitter-elixir gives ``defmodule``, ``def``, ``case`` and an ordinary call
the same ``call`` node, told apart by the target's text. These tests pin the
call-target gates (what is a function, a module, control flow) and the
measures that follow from the language: a ``name/arity`` is one unit however
many clauses it has, and every pattern-selected clause is a path.
"""

from __future__ import annotations

from repowise.core.analysis.health.complexity import walk_file


def _walk(source: str, name: str = "lib/app/foo.ex"):
    return walk_file(f"/repo/{name}", "elixir", source.encode())


def _fn(fc, name: str):
    matches = [f for f in fc.functions if f.name == name]
    assert len(matches) == 1, f"{name}: {len(matches)} rows in {[f.name for f in fc.functions]}"
    return matches[0]


def _ccn(body: str, name: str = "f") -> int:
    """The CCN of function *name* in a module wrapping *body*."""
    return _fn(_walk(f"defmodule M do\n{body}\nend\n"), name).ccn


# --------------------------------------------------------------------------- #
# Units
# --------------------------------------------------------------------------- #


def test_clauses_of_one_name_arity_are_one_unit():
    fc = _walk(
        """defmodule M do
  def f(0), do: :zero
  def f(n) when n < 0, do: :neg
  def f(n), do: n
end
"""
    )
    row = _fn(fc, "f")
    # One path per clause: three clauses, nothing else branches.
    assert row.ccn == 3
    assert (row.start_line, row.end_line) == (2, 4)
    assert row.nloc == 3
    assert row.param_count == 1
    assert len(fc.functions) == 1


def test_a_branch_inside_one_clause_adds_to_the_group():
    fc = _walk(
        """defmodule M do
  def f(0), do: :zero
  def f(n) do
    if n > 100 do
      :big
    else
      :small
    end
  end
end
"""
    )
    # Two clauses, and one ``if`` in the second.
    assert _fn(fc, "f").ccn == 3


def test_different_arities_stay_apart():
    fc = _walk(
        """defmodule M do
  def f(a), do: a
  def f(a, b), do: a + b
end
"""
    )
    assert {f.param_count for f in fc.functions} == {1, 2}
    assert len(fc.functions) == 2


def test_the_same_name_and_arity_in_two_modules_is_two_units():
    fc = _walk(
        """defmodule A do
  def init(x), do: x
end

defmodule B do
  def init(x) when is_integer(x), do: x
  def init(_), do: nil
end
"""
    )
    rows = sorted((f.start_line, f.ccn) for f in fc.functions)
    # A's one clause, then B's two: nothing merged across the modules.
    assert rows == [(2, 1), (6, 2)]


def test_defp_and_defmacro_are_units_and_defdelegate_is_not():
    fc = _walk(
        """defmodule M do
  defp helper(x), do: x
  defmacro wrap(expr), do: expr
  defdelegate other(x), to: Other
  defguard is_small(x) when x < 10
end
"""
    )
    assert {f.name for f in fc.functions} == {"helper", "wrap"}


def test_a_signature_with_no_body_is_no_unit():
    fc = _walk(
        """defprotocol Show do
  def render(value)
end

defmodule D do
  def f(a, b \\\\ 1)
  def f(a, b), do: a + b
end
"""
    )
    # The protocol's declaration and the defaults-only head are signatures.
    (row,) = fc.functions
    assert (row.name, row.param_count, row.ccn) == ("f", 2, 1)


def test_an_ordinary_call_named_test_is_no_unit():
    fc = _walk(
        """defmodule M do
  def go(x), do: test(x, 1)
end
"""
    )
    assert [f.name for f in fc.functions] == ["go"]


def test_a_computed_name_gets_a_placeholder_and_an_operator_its_symbol():
    fc = _walk(
        """defmodule M do
  for name <- [:a, :b] do
    def unquote(name)(x), do: x
  end

  def a + b, do: a
end
"""
    )
    names = sorted(f.name for f in fc.functions)
    assert names == ["+", "<anonymous@3>"]
    assert _fn(fc, "+").param_count == 2


def test_a_unary_operator_definition_is_named_for_its_operator():
    fc = _walk("defmodule M do\n  def not value, do: !value\n  def -value, do: value\nend\n")
    assert {(f.name, f.param_count) for f in fc.functions} == {("not", 1), ("-", 1)}


def test_parameters_count_patterns_and_defaults():
    fc = _walk(
        """defmodule M do
  def f(%{id: id}, [h | t], {a, b}, opts \\\\ []), do: {id, h, t, a, b, opts}
end
"""
    )
    assert _fn(fc, "f").param_count == 4


# --------------------------------------------------------------------------- #
# Control flow
# --------------------------------------------------------------------------- #


def test_every_case_arm_but_the_default_is_a_path():
    assert (
        _ccn(
            """  def f(a, b) do
    case a do
      1 -> :one
      2 ->
        if b > 2 and b < 9 do
          :big
        else
          :small
        end
      _ -> :other
    end
  end"""
        )
        # base + two arms + if + and
        == 5
    )


def test_nesting_counts_the_case_and_the_branch_in_its_arm():
    fc = _walk(
        """defmodule M do
  def f(a, b) do
    case a do
      2 ->
        if b do
          :big
        end
      _ -> :other
    end
  end
end
"""
    )
    assert _fn(fc, "f").max_nesting == 2


def test_cond_arms_are_decisions_and_true_is_its_else():
    assert (
        _ccn(
            """  def f(x) do
    cond do
      x > 5 -> :big
      x > 0 -> :pos
      true -> :zero
    end
  end"""
        )
        == 3
    )


def test_each_refutable_with_step_and_each_else_clause_is_a_path():
    assert (
        _ccn(
            """  def f(x) do
    with {:ok, v} <- fetch(x),
         {:ok, v2} <- more(v) do
      {:ok, v + v2}
    else
      {:error, e} -> {:err, e}
      _ -> :none
    end
  end"""
        )
        # base + with (first step) + second step + two else clauses
        == 5
    )


def test_a_with_step_that_always_matches_is_no_decision():
    # ``total <- sum(v)`` binds whatever comes back and ``n = ...`` is a plain
    # match, so only the first step can leave for the else.
    assert (
        _ccn(
            """  def f(x) do
    with {:ok, v} <- fetch(x),
         n = length(v),
         total <- sum(v) do
      {n, total}
    end
  end"""
        )
        == 2
    )


def test_with_steps_are_flat_and_open_no_nesting_level():
    fc = _walk(
        """defmodule M do
  def f(x) do
    with {:ok, a} <- one(x),
         {:ok, b} when b > 0 <- two(a),
         [_ | _] = c <- three(b) do
      c
    end
  end
end
"""
    )
    f = _fn(fc, "f")
    assert (f.ccn, f.max_nesting) == (4, 1)
    # the with nests once (1); each further step is a flat point (1 + 1); the
    # guard's ``>`` is no boolean operator
    assert f.cognitive == 3


def test_a_one_clause_fn_is_a_lambda_not_a_branch():
    assert _ccn("  def f(xs), do: Enum.map(xs, fn x -> x + 1 end)") == 1


def test_an_fn_with_several_clauses_counts_all_but_the_first():
    assert (
        _ccn(
            """  def f(xs) do
    Enum.map(xs, fn
      0 -> :zero
      n when n > 1 -> n
      _ -> :other
    end)
  end"""
        )
        == 3
    )


def test_a_fn_clause_does_not_open_a_nesting_level():
    fc = _walk(
        """defmodule M do
  def f(xs) do
    Enum.map(xs, fn
      0 -> :zero
      n -> n
    end)
  end
end
"""
    )
    assert _fn(fc, "f").max_nesting == 0


def test_each_rescue_clause_is_a_path():
    assert (
        _ccn(
            """  def f(x) do
    try do
      risky(x)
    rescue
      e in ArgumentError -> {:error, e}
      _ -> :error
    end
  end"""
        )
        == 3
    )


def test_receive_arms_and_its_timeout_are_paths():
    assert (
        _ccn(
            """  def f do
    receive do
      {:ok, v} -> v
    after
      1000 -> :timeout
    end
  end"""
        )
        == 3
    )


def test_unless_for_and_the_keyword_forms_count_like_if():
    assert _ccn("  def f(x), do: if(x, do: 1, else: 2)") == 2
    assert _ccn("  def f(x), do: unless(x, do: 1)") == 2
    assert _ccn("  def f(xs), do: for(x <- xs, do: x)") == 2


def test_each_for_filter_is_a_decision_and_a_generator_or_binary_is_not():
    # two filters, like Python's ``[x for x in xs if a if b]``
    assert _ccn("  def f(xs), do: for(x <- xs, x > 0, rem(x, 2) == 0, do: x)") == 4
    # a second generator and a bitstring generator are loops, not filters;
    # ``into:`` is an option
    assert _ccn("  def f(xs, ys), do: for(x <- xs, y <- ys, into: %{}, do: {x, y})") == 2
    assert _ccn("  def f(bin), do: for(<<c <- bin>>, c != ?\\s, do: c)") == 3


def test_boolean_operators_count_and_pipelines_and_guards_do_not():
    assert (
        _ccn(
            """  def f(a, b) do
    if a and b or not a do
      :yes
    end
  end"""
        )
        # if + and + or
        == 4
    )
    assert _ccn("  def f(x), do: x |> Enum.map(&(&1 * 2)) |> Enum.sum()") == 1
    assert _ccn("  def f(n) when n > 0 and n < 10, do: n") == 2
    assert _ccn("  def f(a, b), do: a && b || :x") == 3


def test_a_compound_condition_is_reported_with_its_construct():
    fc = _walk(
        """defmodule M do
  def f(a, b, c) do
    if a and b and c do
      :ok
    end
  end
end
"""
    )
    (cond,) = _fn(fc, "f").complex_conditions
    assert (cond.line, cond.operator_count, cond.enclosing_construct) == (3, 2, "if")


def test_a_large_case_is_one_dispatch():
    fc = _walk(
        """defmodule M do
  def f(op) do
    case op do
      :a -> 1
      :b -> 2
      :c -> 3
      :d -> 4
      :e -> 5
    end
  end
end
"""
    )
    row = _fn(fc, "f")
    assert row.ccn == 6
    assert row.dispatch_share == 1.0


# --------------------------------------------------------------------------- #
# Modules
# --------------------------------------------------------------------------- #


def test_module_row_counts_distinct_functions_not_clauses():
    fc = _walk(
        """defmodule M do
  def a(0), do: :zero
  def a(1), do: :one
  defp b(x), do: x
end
"""
    )
    (cls,) = fc.classes
    assert cls.name == "M"
    assert cls.method_count == 2
    assert cls.lcom4 == 1  # the no-signal valve: modules call siblings bare


def test_a_nested_module_owns_its_own_functions():
    fc = _walk(
        """defmodule Outer do
  def one, do: 1

  defmodule Inner do
    def two, do: 2
    def three, do: 3
  end
end
"""
    )
    methods = {c.name: c.method_count for c in fc.classes}
    assert methods == {"Outer": 1, "Inner": 2}


def test_each_defimpl_is_a_module_named_as_the_compiler_names_it():
    fc = _walk(
        """defimpl Show, for: Integer do
  def render(n), do: to_string(n)
end

defimpl Show, for: Atom do
  def render(a), do: Atom.to_string(a)
end
"""
    )
    # ``Proto.Type``, the name the symbol extractor gives the same block.
    assert sorted(c.name for c in fc.classes) == ["Show.Atom", "Show.Integer"]
    assert len(fc.functions) == 2


def test_a_defimpl_without_for_is_the_enclosing_modules():
    fc = _walk(
        """defmodule Money do
  defimpl Show do
    def render(m), do: m
  end
end
"""
    )
    assert sorted(c.name for c in fc.classes) == ["Money", "Show.Money"]


def test_defprotocol_is_a_module_row():
    fc = _walk("defprotocol Show do\n  def render(value)\nend\n")
    assert [c.name for c in fc.classes] == ["Show"]
    assert fc.functions == []


# --------------------------------------------------------------------------- #
# ExUnit
# --------------------------------------------------------------------------- #

_EXUNIT = """defmodule MTest do
  use ExUnit.Case, async: true

  describe "group" do
    test "sums" do
      assert M.a(1) == 1
      assert M.a(2) == 2
    end

    test "negative" do
      refute M.a(-1)
    end
  end

  describe "other" do
    test "sums" do
      assert true
    end
  end

  test "alone" do
    flunk("nothing")
  end

  def helper, do: :ok
end
"""


def test_exunit_tests_are_named_as_the_runner_names_them():
    fc = _walk(_EXUNIT, name="test/m_test.exs")
    tests = {f.name for f in fc.functions if f.is_test_case}
    # The same test name in two groups is two rows.
    assert tests == {
        'test "group sums"',
        'test "group negative"',
        'test "other sums"',
        'test "alone"',
    }
    assert not _fn(fc, "helper").is_test_case


def test_a_helper_named_like_a_test_is_not_a_test_case():
    fc = _walk(
        """defmodule MTest do
  use ExUnit.Case

  def test_user(attrs), do: Map.merge(%{name: "a"}, attrs)

  test "uses it" do
    assert test_user(%{}).name == "a"
  end
end
""",
        name="test/m_test.exs",
    )
    assert not _fn(fc, "test_user").is_test_case
    assert _fn(fc, 'test "uses it"').is_test_case


def test_exunit_assertions_are_counted_including_refute_and_flunk():
    fc = _walk(_EXUNIT, name="test/m_test.exs")
    counts = {f.name: f.assertion_count for f in fc.functions}
    assert counts['test "group sums"'] == 2
    assert counts['test "group negative"'] == 1
    assert counts['test "alone"'] == 1


def test_the_test_module_counts_its_tests_as_methods():
    fc = _walk(_EXUNIT, name="test/m_test.exs")
    (cls,) = fc.classes
    assert cls.method_count == 5


# --------------------------------------------------------------------------- #
# What is not code
# --------------------------------------------------------------------------- #


def test_documentation_attributes_are_not_lines_of_code():
    fc = _walk(
        '''defmodule M do
  @moduledoc """
  A long module doc
  spanning lines.
  """

  @doc "one line of docs"
  @spec f(integer()) :: integer()
  def f(x), do: x + 1

  @typedoc false
  @type t :: integer()
end
'''
    )
    (module,) = fc.classes
    # module line, @spec, def, @type, end: the three doc attributes are text.
    assert module.total_nloc == 5
    assert _fn(fc, "f").nloc == 1


def test_other_attributes_stay_code():
    fc = _walk("defmodule M do\n  @timeout 5000\n  @spec f() :: :ok\n  def f, do: :ok\nend\n")
    (module,) = fc.classes
    assert module.total_nloc == 5


def test_a_script_with_top_level_calls_reports_no_units():
    fc = _walk("Enum.each(1..3, &IO.puts/1)\nIO.puts(:done)\n", name="priv/seed.exs")
    assert fc.functions == []
    assert fc.classes == []


def test_comments_are_not_lines_of_code():
    fc = _walk("# header\ndefmodule M do\n  # note\n  def f, do: 1\nend\n")
    (module,) = fc.classes
    assert module.total_nloc == 3
