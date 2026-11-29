"""Elixir dialect tests: clause units, stab arms, call-node control flow.

The grammar gives ``defmodule``/``def``/``case`` and an ordinary call the same
``call`` node told apart by the target's text, so these tests pin the
call-target gates: what counts as a function, what as control flow, and what
a multi-clause ``name/arity`` merges into.
"""

from __future__ import annotations

from repowise.core.analysis.health.complexity import walk_file


def _walk(source: bytes, name: str = "lib/app/foo.ex"):
    return walk_file(f"/repo/{name}", "elixir", source)


def _fn(fc, name: str):
    matches = [f for f in fc.functions if f.name == name]
    assert len(matches) == 1, f"{name}: {len(matches)} rows"
    return matches[0]


def test_clauses_of_one_name_arity_are_one_unit():
    fc = _walk(
        b'''defmodule M do
  def f(0), do: :zero
  def f(n) when n < 0, do: :neg
  def f(n), do: n
end
'''
    )
    row = _fn(fc, "f")
    # One path per clause: 3 clauses, no other branching.
    assert row.ccn == 3
    assert (row.start_line, row.end_line) == (2, 4)
    assert row.nloc == 3
    assert row.param_count == 1
    assert len(fc.functions) == 1


def test_different_arities_stay_apart():
    fc = _walk(
        b'''defmodule M do
  def f(a), do: a
  def f(a, b), do: a + b
end
'''
    )
    assert len(fc.functions) == 2
    assert {f.param_count for f in fc.functions} == {1, 2}


def test_case_arms_if_nesting_and_guard_operators():
    fc = _walk(
        b'''defmodule M do
  def helper(a, b) do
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
  end
end
'''
    )
    row = _fn(fc, "helper")
    # base + case's point for the simple arms + the tangled arm + if + and
    assert row.ccn == 5
    # case opens one level, the if inside the arm another
    assert row.max_nesting == 2
    assert row.param_count == 2


def test_cond_arms_of_constants_share_one_point():
    fc = _walk(
        b'''defmodule M do
  def condy(x) do
    cond do
      x > 5 -> :big
      x > 0 -> :pos
      true -> :zero
    end
  end
end
'''
    )
    # A cond of one-line arms is a lookup table: one point, not one per arm.
    assert _fn(fc, "condy").ccn == 2


def test_with_else_arms_and_construct_are_branches():
    fc = _walk(
        b'''defmodule M do
  def withy(x) do
    with {:ok, v} <- fetch(x),
         {:ok, v2} <- more(v) do
      {:ok, v + v2}
    else
      {:error, e} -> {:err, e}
      _ -> :none
    end
  end
end
'''
    )
    row = _fn(fc, "withy")
    # with itself + its two else arms; the two ``<-`` lines are not branches
    assert row.ccn == 4
    assert row.max_nesting == 2


def test_anonymous_fn_clauses_count_for_the_enclosing_def():
    fc = _walk(
        b'''defmodule M do
  def piped(x) do
    x |> Enum.map(fn
      0 -> :zero
      n when n > 1 -> n
    end)
  end
end
'''
    )
    # Two fn clauses (stab arms); the ``when``'s ``>`` is no boolean operator.
    assert _fn(fc, "piped").ccn == 3


def test_boolean_operators_and_pipeline():
    fc = _walk(
        b'''defmodule M do
  def booly(a, b) do
    if a and b or not a do
      :yes
    else
      :no
    end
  end

  def piped(x) do
    x |> Enum.map(&(&1 * 2)) |> Enum.sum()
  end
end
'''
    )
    assert _fn(fc, "booly").ccn == 4  # if + and + or
    assert _fn(fc, "piped").ccn == 1  # a pipeline is flat


def test_module_row_counts_distinct_functions_not_clauses():
    fc = _walk(
        b'''defmodule M do
  def a(0), do: :zero
  def a(1), do: :one
  defp b(x), do: x
end
'''
    )
    (cls,) = fc.classes
    assert cls.name == "M"
    assert cls.method_count == 2
    assert cls.lcom4 == 1  # the no-signal valve: modules call siblings bare


def test_defmodule_and_defimpl_are_module_rows():
    fc = _walk(
        b'''defmodule M do
  defimpl Jason.Encoder, for: Tuple do
    def encode(value, opts) do
      value
    end
  end
end
'''
    )
    names = {c.name for c in fc.classes}
    assert "M" in names
    assert "Jason.Encoder" in names  # defimpl is renamed by the parser


def test_exunit_test_units_and_assertions():
    fc = _walk(
        b'''defmodule MTest do
  use ExUnit.Case, async: true

  describe "group" do
    test "sums" do
      assert M.a(1) == 1
      assert M.a(2) == 2
    end
  end

  test "works alone" do
    assert true
  end
end
''',
        name="test/m_test.exs",
    )
    rows = {f.name: f for f in fc.functions}
    assert len(rows) == 2
    assert all(f.is_test_case for f in rows.values())
    assert rows['test "sums"'].assertion_count == 2
    assert rows['test "works alone"'].assertion_count == 1
    (cls,) = fc.classes
    assert cls.method_count == 2


def test_doc_and_spec_are_not_function_lines():
    fc = _walk(
        b'''defmodule M do
  @moduledoc """
  A long module doc
  spanning lines.
  """

  @doc "docs"
  @spec f(integer()) :: integer()
  def f(x), do: x + 1
end
'''
    )
    row = _fn(fc, "f")
    assert row.nloc == 1
    assert row.ccn == 1
