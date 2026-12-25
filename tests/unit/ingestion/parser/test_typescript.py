"""Unit tests for the unified ASTParser.

Tests parse inline byte strings so no filesystem I/O is needed.
Covers Python, TypeScript, Go, Rust, Java, C++ — one test class per language.
"""

from __future__ import annotations

import pytest

from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info

TS_SOURCE = b"""/**
 * Sample TypeScript client module.
 * Exports ApiClient and related types.
 */

import type {
  ApiClientConfig,
  CalculationRequest,
  CalculationResponse,
} from "./types";
import { validateRequest, parseApiError } from "./utils";

/** Error from the API. */
export class ApiClientError extends Error {
  public readonly apiError: unknown;
  constructor(apiError: unknown) {
    super("API error");
    this.apiError = apiError;
  }
}

/** Validation error. */
export class ValidationError extends Error {}

const DEFAULT_TIMEOUT_MS = 10_000;

/** Typed HTTP client. */
export class ApiClient {
  private readonly baseUrl: string;

  constructor(config: ApiClientConfig) {
    this.baseUrl = config.baseUrl;
  }

  async calculate(request: CalculationRequest): Promise<CalculationResponse> {
    return this.post("/calculations", request);
  }

  async healthCheck(): Promise<boolean> {
    return true;
  }

  private async post<T>(path: string, body: unknown): Promise<T> {
    return {} as T;
  }
}

export function createClient(config: ApiClientConfig): ApiClient {
  return new ApiClient(config);
}
"""


class TestTypeScriptParser:
    def test_finds_classes(self, parser: ASTParser) -> None:
        fi = _make_file_info("typescript_pkg/src/client.ts", "typescript")
        result = parser.parse_file(fi, TS_SOURCE)
        class_names = [s.name for s in result.symbols if s.kind == "class"]
        assert "ApiClient" in class_names
        assert "ApiClientError" in class_names
        assert "ValidationError" in class_names

    def test_finds_methods(self, parser: ASTParser) -> None:
        fi = _make_file_info("typescript_pkg/src/client.ts", "typescript")
        result = parser.parse_file(fi, TS_SOURCE)
        method_names = [s.name for s in result.symbols if s.kind == "method"]
        assert "calculate" in method_names
        assert "healthCheck" in method_names

    def test_finds_top_level_function(self, parser: ASTParser) -> None:
        fi = _make_file_info("typescript_pkg/src/client.ts", "typescript")
        result = parser.parse_file(fi, TS_SOURCE)
        fn_names = [s.name for s in result.symbols if s.kind == "function"]
        assert "createClient" in fn_names

    def test_parses_imports(self, parser: ASTParser) -> None:
        fi = _make_file_info("typescript_pkg/src/client.ts", "typescript")
        result = parser.parse_file(fi, TS_SOURCE)
        module_paths = [i.module_path for i in result.imports]
        assert "./types" in module_paths
        assert "./utils" in module_paths

    def test_relative_imports_flagged(self, parser: ASTParser) -> None:
        fi = _make_file_info("typescript_pkg/src/client.ts", "typescript")
        result = parser.parse_file(fi, TS_SOURCE)
        types_import = next(i for i in result.imports if i.module_path == "./types")
        assert types_import.is_relative is True

    def test_no_parse_errors(self, parser: ASTParser) -> None:
        fi = _make_file_info("typescript_pkg/src/client.ts", "typescript")
        result = parser.parse_file(fi, TS_SOURCE)
        assert result.parse_errors == []

    def test_nested_helpers_inside_component_not_extracted(self, parser: ASTParser) -> None:
        # Regression (D5): React component bodies contain helper function
        # declarations and arrow-const handlers (``handleSave``,
        # ``handleKeyDown``, ``Section``) that were being flattened to
        # top-level public symbols and surfacing as ``unused_export``
        # findings with confidence 1.0.
        src = b"""
export function GeneralForm({ onSave }: Props) {
  function addPattern(p: string) { return p; }
  async function handleSave() { onSave(); }
  const Section = ({ title }: { title: string }) => <div>{title}</div>;
  const handleKeyDown = (e: KeyboardEvent) => { e.preventDefault(); };
  return <Section title="x" />;
}

export const Wrapper = () => {
  const inner = () => 42;
  return inner();
};
"""
        fi = _make_file_info("ui/src/general-form.tsx", "typescript")
        result = parser.parse_file(fi, src)
        names = {s.name for s in result.symbols}
        assert "GeneralForm" in names
        assert "Wrapper" in names
        for hidden in ("addPattern", "handleSave", "Section", "handleKeyDown", "inner"):
            assert hidden not in names, f"nested helper {hidden} leaked to top level"

    def test_tsx_file_uses_jsx_grammar(self, parser: ASTParser) -> None:
        # .tsx files require the JSX-aware grammar variant; the default
        # typescript grammar errors out on ``<Component />`` and recovers
        # by hoisting nested helpers out of the broken component body.
        src = b"""
export function Card({ title }: { title: string }) {
  function handleClick() { console.log("clicked"); }
  return <div onClick={handleClick}>{title}</div>;
}
"""
        fi = _make_file_info("ui/src/card.tsx", "typescript")
        result = parser.parse_file(fi, src)
        assert result.parse_errors == []
        names = {s.name for s in result.symbols}
        assert "Card" in names
        assert "handleClick" not in names

    def test_ts_file_with_jsx_falls_back_to_tsx_grammar(self, parser: ASTParser) -> None:
        # A .ts file (not .tsx) containing JSX markup normally produces ERROR nodes.
        # The adaptive fallback detects parse errors and JSX tokens (/> or </)
        # and re-parses with the TSX grammar, yielding 0 parse errors.
        src = b"""
export function Button({ label }: { label: string }) {
  function handleClick() { console.log("clicked"); }
  return <button onClick={handleClick}>{label}</button>;
}
"""
        fi = _make_file_info("ui/src/Button.ts", "typescript")  # .ts extension
        result = parser.parse_file(fi, src)
        assert result.parse_errors == []
        names = {s.name for s in result.symbols}
        assert "Button" in names
        assert "handleClick" not in names  # nested helper must not be hoisted

    def test_ts_file_jsx_call_site_edges_captured_after_fallback(self, parser: ASTParser) -> None:
        # After the TSX grammar fallback, JSX component usages (<StatRow />,
        # <Section />) must appear in result.calls — the tsx.scm query file
        # carries the jsx_self_closing_element and jsx_opening_element captures
        # that map component tags to call-site edges.
        # Without the fallback a .ts file with these components would show
        # zero inbound callers, causing false-positive dead-code findings.
        src = b"""
export function StatRow({ value }: { value: number }) {
  return <span>{value}</span>;
}

export function Section({ title }: { title: string }) {
  return <h2>{title}</h2>;
}

export function Card() {
  return (
    <div>
      <Section title="x" />
      <StatRow value={1}></StatRow>
    </div>
  );
}
"""
        fi = _make_file_info("ui/src/card.ts", "typescript")  # .ts NOT .tsx
        result = parser.parse_file(fi, src)
        assert result.parse_errors == []
        targets = {c.target_name for c in result.calls}
        assert "StatRow" in targets  # self-closing JSX captured as call
        assert "Section" in targets  # paired JSX captured as call

    def test_ts_file_unrelated_syntax_error_with_html_in_string_preserves_original_parse(
        self, parser: ASTParser
    ) -> None:
        # Negative / safety-net case.
        # A .ts file whose parse error has nothing to do with JSX (here: an
        # invalid ``@`` decorator) and that incidentally contains ``</`` inside a
        # comment must come back with the original TypeScript parse tree
        # intact — the fallback must NOT clear the error.
        #
        # The TSX grammar sees the same structural error and produces an equal
        # or greater number of ERROR nodes, so
        # ``len(tsx_errors) < len(parse_errors)`` is False and the original
        # result is preserved.  This test pins that safety guarantee.
        src = b"""
export function f() {
  // renders </div> elements here
  return @invalid;
}
"""
        fi = _make_file_info("src/broken.ts", "typescript")
        result = parser.parse_file(fi, src)
        # The real TypeScript error must still be reported — fallback did not clear it.
        assert result.parse_errors != []

    def test_jsx_element_registers_as_call_target(self, parser: ASTParser) -> None:
        # Regression: ``<StatRow ... />`` inside the same file as the
        # ``StatRow`` component definition was not registering as a call,
        # so same-file-only sub-components surfaced as unused public
        # exports at confidence 1.0. The tsx-specific JSX captures now
        # emit a CallSite for both self-closing and paired elements.
        src = b"""
export function StatRow({ value }: { value: number }) {
  return <span>{value}</span>;
}

export function Section({ title }: { title: string }) {
  return <h2>{title}</h2>;
}

export function Card() {
  return (
    <div>
      <Section title="x" />
      <StatRow value={1}></StatRow>
    </div>
  );
}
"""
        fi = _make_file_info("ui/src/card.tsx", "typescript")
        result = parser.parse_file(fi, src)
        targets = {c.target_name for c in result.calls}
        assert "StatRow" in targets
        assert "Section" in targets
        # Intrinsic HTML tags must NOT be emitted as call targets
        assert "div" not in targets
        assert "span" not in targets
        assert "h2" not in targets

    def test_jsx_element_call_works_for_jsx_grammar(self, parser: ASTParser) -> None:
        # Same behaviour for .jsx (plain JavaScript grammar already
        # supports JSX node types natively).
        src = b"""
export function StatRow({ value }) {
  return <span>{value}</span>;
}

export function Card() {
  return <StatRow value={1} />;
}
"""
        fi = _make_file_info("ui/src/card.jsx", "javascript")
        result = parser.parse_file(fi, src)
        targets = {c.target_name for c in result.calls}
        assert "StatRow" in targets
        assert "span" not in targets

    def test_jsx_html_intrinsic_elements_filtered_and_member_expressions_captured(
        self, parser: ASTParser
    ) -> None:
        # Test .tsx, .jsx, and member-expression components (<Form.Item />).
        src = b"""
import { Form, Button } from 'antd';

export function MyForm() {
  return (
    <div className="container">
      <form>
        <Form.Item label="Username">
          <input type="text" />
        </Form.Item>
        <Button type="primary">Submit</Button>
      </form>
    </div>
  );
}
"""
        fi = _make_file_info("ui/src/form.tsx", "typescript")
        result = parser.parse_file(fi, src)
        targets = {c.target_name for c in result.calls}
        receivers = {c.receiver_name for c in result.calls if c.receiver_name}
        assert "Button" in targets
        assert "Item" in targets
        # @call.receiver must be captured so Form.Item and Card.Item are disambiguated
        assert "Form" in receivers
        assert "div" not in targets
        assert "form" not in targets
        assert "input" not in targets

    def test_jsx_literal_ampersands_in_text_and_attributes_parse_cleanly(
        self, parser: ASTParser
    ) -> None:
        # Regression (#6558): valid literal ampersands in JSX text and quoted
        # attribute values trigger false tree-sitter ERROR nodes and hide symbols.
        src = b"""
export const title = <span>Fees & quotes</span>;
export const link = <a href="/?a=1&b=2&amp;c=3">Open & save</a>;
export function SingleQuoted() {
  return <a href='/?x=1&y=2'>A & B & C</a>;
}
export function EntityStillWorks() {
  return <span>Fees &amp; &#123; quotes</span>;
}
"""
        for path, lang in (("ui/src/amp.tsx", "typescript"), ("ui/src/amp.jsx", "javascript")):
            fi = _make_file_info(path, lang)
            result = parser.parse_file(fi, src)
            assert result.parse_errors == []
            names = {s.name for s in result.symbols}
            assert {"SingleQuoted", "EntityStillWorks"} <= names

    def test_jsx_invalid_ampersand_outside_text_still_reports_parse_error(
        self, parser: ASTParser
    ) -> None:
        # Safety net: genuine syntax errors (empty attribute or dangling `&`
        # outside JSX text/attributes) must still surface parse_errors.
        for src in (
            b"export const broken = <span attr=>Fees & quotes</span>;\n",
            b"export const bad = a & ;\n",
        ):
            fi = _make_file_info("ui/src/broken.tsx", "typescript")
            result = parser.parse_file(fi, src)
            assert result.parse_errors != []

    def test_jsx_motion_and_styled_components_filtered(self, parser: ASTParser) -> None:
        # Regression: framer-motion / styled-components bring lowercase member
        # expressions like <motion.div>, <motion.span>, <styled.button> which
        # are HTML wrappers and must NOT be emitted as call targets.
        # Only <motion.Foo> where Foo starts with A-Z should be captured.
        src = b"""
import { motion } from 'framer-motion';
import styled from 'styled-components';
import { Form } from 'antd';

export function AnimatedCard() {
  return (
    <motion.div animate={{ opacity: 1 }}>
      <motion.span>Label</motion.span>
      <styled.button>Click</styled.button>
      <Form.Item>
        <motion.input />
      </Form.Item>
    </motion.div>
  );
}
"""
        fi = _make_file_info("ui/src/AnimatedCard.tsx", "typescript")
        result = parser.parse_file(fi, src)
        targets = {c.target_name for c in result.calls}
        receivers = {c.receiver_name for c in result.calls if c.receiver_name}
        # Capitalized member property (Form.Item) is a real component
        assert "Item" in targets
        assert "Form" in receivers
        # Lowercase member properties are HTML wrappers — must be filtered
        assert "div" not in targets  # motion.div
        assert "span" not in targets  # motion.span
        assert "button" not in targets  # styled.button
        assert "input" not in targets  # motion.input

    def test_class_methods_still_extracted(self, parser: ASTParser) -> None:
        # Negative for D5: methods inside class bodies must still be
        # extracted — only function/method *bodies* count as nesting.
        src = b"""
export class Service {
  run() { return 1; }
  private helper() { return 2; }
}
"""
        fi = _make_file_info("ui/src/service.ts", "typescript")
        result = parser.parse_file(fi, src)
        method_names = {s.name for s in result.symbols if s.kind == "method"}
        assert {"run", "helper"} <= method_names

    def test_unparenthesized_arrow_functions_extracted(self, parser: ASTParser) -> None:
        # Single-parameter unparenthesized arrow functions (x => x * 2) must be
        # extracted as function symbols just like parenthesized ones ((x) => x * 2).
        src = b"""
export const double = x => x * 2;
export const identity = (x: number) => x;
export const square = n => n * n;
export const add = (a: number, b: number) => a + b;
const priv = x => x;
"""
        fi = _make_file_info("src/math.ts", "typescript")
        result = parser.parse_file(fi, src)
        fn_symbols = {s.name: s for s in result.symbols if s.kind == "function"}
        # All four must be present — no unparenthesized arrow silently dropped.
        assert {"double", "identity", "square", "add", "priv"} <= set(fn_symbols.keys())
        # Unparenthesized single param is normalised to name(param) form.
        assert fn_symbols["double"].signature == "double(x)"
        # Exported symbols are public; unexported are private.
        assert fn_symbols["double"].visibility == "public"
        assert fn_symbols["priv"].visibility == "private"

    def test_unparenthesized_arrow_functions_extracted_javascript(self, parser: ASTParser) -> None:
        # javascript.scm was also patched — verify the same fix works for .js files.
        src = b"""
export const double = x => x * 2;
export const add = (a, b) => a + b;
"""
        fi = _make_file_info("src/math.js", "javascript")
        result = parser.parse_file(fi, src)
        fn_symbols = {s.name: s for s in result.symbols if s.kind == "function"}
        assert {"double", "add"} <= set(fn_symbols.keys())
        assert fn_symbols["double"].signature == "double(x)"


def test_mts_file_uses_typescript_parser(parser: ASTParser) -> None:
    fi = _make_file_info("src/module.mts", "typescript")
    parsed = parser.parse_file(fi, b"export function load(): number { return 1; }\n")
    assert any(s.name == "load" for s in parsed.symbols)


def test_cts_file_uses_typescript_parser(parser: ASTParser) -> None:
    fi = _make_file_info("src/module.cts", "typescript")
    parsed = parser.parse_file(fi, b"export function load(): number { return 1; }\n")
    assert any(s.name == "load" for s in parsed.symbols)


class TestTypeScriptModuleConstants:
    """Top-level const/let with literal values are indexed as constants."""

    TS_CONST_SOURCE = b"""
import { x } from "./x";
export const MAX_ITEMS = 100;
const apiBase = "https://api.example.com";
export const CONFIG = {
  retries: 3,
};
export const handler = () => {
  const inner = 1;
  return inner;
};
function g() {
  const localConst = 2;
  return localConst;
}
"""

    def _symbols(self, parser: ASTParser):
        fi = _make_file_info("pkg/consts.ts", "typescript")
        return parser.parse_file(fi, self.TS_CONST_SOURCE).symbols

    def test_exported_screaming_const_is_constant(self, parser: ASTParser) -> None:
        syms = self._symbols(parser)
        const = next(s for s in syms if s.name == "MAX_ITEMS")
        assert const.kind == "constant"
        assert const.signature == "MAX_ITEMS = 100"

    def test_camel_case_const_is_variable(self, parser: ASTParser) -> None:
        syms = self._symbols(parser)
        var = next(s for s in syms if s.name == "apiBase")
        assert var.kind == "variable"

    def test_object_const_signature_is_first_line(self, parser: ASTParser) -> None:
        syms = self._symbols(parser)
        config = next(s for s in syms if s.name == "CONFIG")
        assert config.kind == "constant"
        assert config.signature == "CONFIG = {"

    def test_arrow_function_const_stays_function(self, parser: ASTParser) -> None:
        syms = self._symbols(parser)
        handler = next(s for s in syms if s.name == "handler")
        assert handler.kind == "function"

    def test_function_local_const_not_extracted(self, parser: ASTParser) -> None:
        syms = self._symbols(parser)
        names = {s.name for s in syms}
        assert "localConst" not in names
        assert "inner" not in names

    def test_typed_export_without_a_value_is_indexed(self, parser: ASTParser) -> None:
        src = b"""\
export let count: number;
export let onDone: () => void;
export let a: string, b: number;
let local: number;
export declare const AMBIENT: number;
"""
        fi = _make_file_info("pkg/state.ts", "typescript")
        kinds = {s.name: s.kind for s in parser.parse_file(fi, src).symbols}
        assert kinds == {
            "count": "variable",
            "onDone": "function",
            "a": "variable",
            "b": "variable",
        }


class TestTypeScriptCallExpressionBindings:
    """``const X = someCall(...)`` is a symbol.

    The whole React/Firebase idiom lives in this shape — forwardRef, memo,
    styled(), createContext(), zod schemas, ``export const f = onCall(...)``.
    Until the value allowlist admitted ``call_expression`` none of it was
    indexed at all, so such a file read as having almost no symbols.
    """

    TSX_SOURCE = b"""
import * as React from "react";
import { onCall } from "firebase-functions/v2/https";
import styled from "styled-components";
import { z } from "zod";

const AccordionItem = React.forwardRef((props, ref) => {
  return null;
});
const Memoized = React.memo(function Inner() { return null; });
const Ctx = createContext(null);
const KlassExpr = class Foo {};
const fnExpr = function named() { return 1; };
const wrapped = (makeThing());
const asserted = makeThing()!;
export const myFunction = onCall(async (req) => {
  return { ok: true };
});
export const Button = styled.button`color: red;`;
export const schema = z.object({ a: z.string() });
export const loaded = await loadThing();

function outer() {
  const memo = useMemo(() => 1, []);
  return memo;
}
"""

    def _names(self, parser: ASTParser, path: str = "src/accordion.tsx") -> set[str]:
        fi = _make_file_info(path, "typescript")
        return {s.name for s in parser.parse_file(fi, self.TSX_SOURCE).symbols}

    def test_forward_ref_component_is_indexed(self, parser: ASTParser) -> None:
        assert "AccordionItem" in self._names(parser)

    def test_memo_component_is_indexed(self, parser: ASTParser) -> None:
        assert "Memoized" in self._names(parser)

    def test_exported_firebase_handler_is_indexed(self, parser: ASTParser) -> None:
        assert "myFunction" in self._names(parser)

    def test_factory_and_schema_bindings_are_indexed(self, parser: ASTParser) -> None:
        assert {"Ctx", "Button", "schema"} <= self._names(parser)

    def test_class_and_function_expression_bindings_are_indexed(self, parser: ASTParser) -> None:
        assert {"KlassExpr", "fnExpr"} <= self._names(parser)

    def test_wrapped_call_bindings_are_indexed(self, parser: ASTParser) -> None:
        """Parenthesised / non-null / awaited calls unwrap to the same shape."""
        assert {"wrapped", "asserted", "loaded"} <= self._names(parser)

    def test_function_local_call_binding_is_not_indexed(self, parser: ASTParser) -> None:
        """The (program …) anchor is what keeps ``useMemo`` out of the index."""
        assert "memo" not in self._names(parser)

    def test_plain_ts_grammar_variant_agrees_with_tsx(self, parser: ASTParser) -> None:
        assert self._names(parser, "src/accordion.ts") == self._names(parser)


class TestTypeScriptCallBindingKinds:
    """A call binding is classified by its value, not by its name.

    ``constant``/``variable`` is a naming rule, and it is the wrong answer for
    a component or a handler: kind drives page-selection weight (0.3 for a
    variable against 1.0 for a function), Key Concepts eligibility and symbol
    ranking, so a forwardRef component indexed as data gets scored as data.

    A value that literally is a function or a class settles itself. A call
    does not, and only the callee settles it: whether a call returns something
    callable is a fact about the callee, not about its arguments.
    """

    SOURCE = b"""
const AccordionItem = React.forwardRef((props, ref) => null);
const Memoized = React.memo(function Inner() { return null; });
const cb = useCallback(() => {}, []);
const KlassExpr = class Foo {};
const fnExpr = function named() { return 1; };
const parenArrow = ((x) => x);
export const myFunction = onCall(async (req) => 1);
export const schema = z.object({ a: 1 });
export const Button = styled.button`color: red;`;
const Ctx = createContext(null);
const KEYS = [...a, ...b].filter((key) => key !== "x");
const prepared = z.preprocess((val) => val, rawSchema);
const MAX_ITEMS = 100;
const apiBase = "https://api.example.com";
"""

    def _kinds(self, parser: ASTParser) -> dict[str, str]:
        fi = _make_file_info("src/kinds.tsx", "typescript")
        return {s.name: s.kind for s in parser.parse_file(fi, self.SOURCE).symbols}

    def test_hoc_wrapped_component_is_a_function(self, parser: ASTParser) -> None:
        kinds = self._kinds(parser)
        assert kinds["AccordionItem"] == "function"
        assert kinds["Memoized"] == "function"

    def test_handler_factory_binding_is_a_function(self, parser: ASTParser) -> None:
        kinds = self._kinds(parser)
        assert kinds["myFunction"] == "function"
        assert kinds["cb"] == "function"

    def test_class_expression_is_a_class(self, parser: ASTParser) -> None:
        assert self._kinds(parser)["KlassExpr"] == "class"

    def test_function_expression_and_wrapped_arrow_are_functions(self, parser: ASTParser) -> None:
        kinds = self._kinds(parser)
        assert kinds["fnExpr"] == "function"
        # A parenthesised arrow misses the bare-arrow pattern, so without the
        # value check it would land as data purely for having brackets.
        assert kinds["parenArrow"] == "function"

    def test_value_shaped_factories_are_not_functions(self, parser: ASTParser) -> None:
        kinds = self._kinds(parser)
        assert kinds["schema"] == "variable"
        assert kinds["Ctx"] == "variable"
        # Known ceiling: an unlisted callee falls back to the naming rule, so
        # a tagged-template component stays data.
        assert kinds["Button"] == "variable"

    def test_a_call_taking_a_function_can_still_bind_data(self, parser: ASTParser) -> None:
        """Why the callee decides and the arguments do not.

        Both of these hand a function to the call and both bind data. A rule
        keyed on "the call receives a function" promotes them, which is how
        this one was corrected — these two shapes were found mislabelled in a
        real TypeScript tree.
        """
        kinds = self._kinds(parser)
        assert kinds["KEYS"] == "constant"
        assert kinds["prepared"] == "variable"

    def test_naming_rule_still_decides_the_rest(self, parser: ASTParser) -> None:
        kinds = self._kinds(parser)
        assert kinds["MAX_ITEMS"] == "constant"
        assert kinds["apiBase"] == "variable"


class TestJavaScriptCallExpressionBindings:
    """JavaScript was strictly worse than TypeScript: its allowlist also
    omitted ``member_expression``, so even a plain alias yielded no symbol."""

    JS_SOURCE = b"""
const AccordionItem = React.forwardRef((props, ref) => null);
const Accordion = AccordionPrimitive.Root;
const KlassExpr = class Foo {};
const fnExpr = function named() { return 1; };
export const handler = onCall(async () => 1);
"""

    def _names(self, parser: ASTParser) -> set[str]:
        fi = _make_file_info("src/accordion.js", "javascript")
        return {s.name for s in parser.parse_file(fi, self.JS_SOURCE).symbols}

    def test_call_bindings_are_indexed(self, parser: ASTParser) -> None:
        assert {"AccordionItem", "handler"} <= self._names(parser)

    def test_member_expression_alias_is_indexed(self, parser: ASTParser) -> None:
        assert "Accordion" in self._names(parser)

    def test_class_and_function_expression_bindings_are_indexed(self, parser: ASTParser) -> None:
        assert {"KlassExpr", "fnExpr"} <= self._names(parser)


class TestTypeScriptPrivateMembers:
    """ECMAScript #private class members should produce a symbol and a call site.

    Regression for #1715: tree-sitter spells ``#foo`` as
    ``private_property_identifier``, which the symbol and member-call query
    patterns did not accept, so private methods were invisible at both ends.
    """

    def test_private_method_produces_symbol(self, parser: ASTParser) -> None:
        fi = _make_file_info("src/counter.ts", "typescript")
        src = b"""\
class Counter {
  #count = 0;
  #increment() { this.#count++; }
  inc() { this.#increment(); return this.#count; }
}"""
        result = parser.parse_file(fi, src)
        method_names = [s.name for s in result.symbols if s.kind == "method"]
        assert "#increment" in method_names

    def test_private_method_call_produces_call_site(self, parser: ASTParser) -> None:
        fi = _make_file_info("src/counter.ts", "typescript")
        src = b"""\
class Counter {
  #count = 0;
  #increment() { this.#count++; }
  inc() { this.#increment(); return this.#count; }
}"""
        result = parser.parse_file(fi, src)
        call_targets = [c.target_name for c in result.calls]
        assert "#increment" in call_targets


class TestTypeScriptClassFieldFunctions:
    """A class property holding a function is a symbol.

    Regression for #2302: the only ``public_field_definition`` pattern
    captured the property's *type annotation*, never the property, so the
    common ``static create = (...) => {}`` factory shape produced no symbol
    at all. It could not be called and could not be reported as unused.

    The new pattern is gated on the initialiser being an arrow function or a
    function expression. A pattern matching every class field would mint
    symbols for ordinary data properties, which is a different and much
    larger change, so the data-property case is pinned here too.
    """

    SOURCE = b"""\
class Thing {
  static create = (name: string) => new Thing(name);
  handler = () => { return 1; };
  named = function () { return 2; };
  unparenthesized = x => x;
  annotated: (x: number) => number = (x) => x;
  count = 0;
  label: string = "x";
  items = [1, 2, 3];
}
"""

    def _symbols(self, parser: ASTParser, path: str = "src/thing.ts"):
        fi = _make_file_info(path, "typescript")
        return parser.parse_file(fi, self.SOURCE).symbols

    def test_static_factory_field_is_a_symbol(self, parser: ASTParser) -> None:
        symbols = self._symbols(parser)
        create = next(s for s in symbols if s.name == "create")
        assert create.kind == "method"
        assert create.parent_name == "Thing"

    def test_instance_arrow_handler_is_a_symbol(self, parser: ASTParser) -> None:
        symbols = self._symbols(parser)
        handler = next(s for s in symbols if s.name == "handler")
        assert handler.kind == "method"
        assert handler.parent_name == "Thing"

    def test_function_expression_field_is_a_symbol(self, parser: ASTParser) -> None:
        assert "named" in {s.name for s in self._symbols(parser)}

    def test_unparenthesized_arrow_field_is_a_symbol(self, parser: ASTParser) -> None:
        # ``one = x => x`` carries a bare identifier, not a formal_parameters
        # node; the pattern accepts both parameter shapes.
        assert "unparenthesized" in {s.name for s in self._symbols(parser)}

    def test_annotated_function_field_is_a_symbol(self, parser: ASTParser) -> None:
        # A type annotation beside the initialiser must not stop the value
        # from matching: this property is both a type use and a definition.
        symbols = self._symbols(parser)
        annotated = next(s for s in symbols if s.name == "annotated")
        assert annotated.kind == "method"

    def test_plain_data_field_is_not_a_symbol(self, parser: ASTParser) -> None:
        """The scope of this change: data properties stay out.

        ``count = 0`` has no arrow_function / function_expression value, so
        the pattern must not match it. A pattern matching every class field
        would mint symbols for every data property in every class.
        """
        names = {s.name for s in self._symbols(parser)}
        assert "count" not in names
        assert "label" not in names
        assert "items" not in names

    def test_existing_type_annotation_capture_still_intact(self, parser: ASTParser) -> None:
        # The type-annotation pattern is untouched; the new definition pattern
        # sits beside it. ``f: Field`` must still emit its field_type ref.
        src = b"""\
class Holder {
  f: Field;
  g = () => 1;
}
"""
        fi = _make_file_info("src/holder.ts", "typescript")
        result = parser.parse_file(fi, src)
        refs = {(r.type_name, r.origin) for r in result.type_refs}
        assert ("Field", "field_type") in refs

    def test_class_field_function_visibility_follows_modifier(self, parser: ASTParser) -> None:
        src = b"""\
class Svc {
  private handler = () => 1;
  open = () => 2;
}
"""
        fi = _make_file_info("src/svc.ts", "typescript")
        symbols = {s.name: s for s in parser.parse_file(fi, src).symbols}
        assert symbols["handler"].visibility == "private"
        assert symbols["open"].visibility == "public"

    def test_tsx_grammar_variant_agrees(self, parser: ASTParser) -> None:
        from_ts = {s.name for s in self._symbols(parser, "src/thing.ts")}
        from_tsx = {s.name for s in self._symbols(parser, "src/thing.tsx")}
        assert from_ts == from_tsx
        assert "create" in from_tsx
        assert "count" not in from_tsx

    def test_method_inside_a_class_expression_field_stays_out(self, parser: ASTParser) -> None:
        """A consequence of the kind, pinned so it is deliberate.

        ``public_field_definition`` is now a callable kind, so it joins the
        callable-ancestor filter that already drops helpers nested inside
        another callable. A method inside a class *expression* assigned to a
        field therefore no longer lands as a member of the OUTER class, which
        is what it did before: it was attributed to a class it does not
        belong to. The module-level analogue
        (``const K = class Foo { m() {} }``) has always behaved this way.
        """
        src = b"""\
class Outer {
  f = class { inner() { return 1; } };
}
"""
        fi = _make_file_info("src/outer.ts", "typescript")
        symbols = parser.parse_file(fi, src).symbols
        assert [s.name for s in symbols] == ["Outer"]
        assert "inner" not in {s.name for s in symbols}


class TestObjectLiteralMethods:
    """An object-literal method no named function encloses is a symbol.

    Its calls are keyed to it, not to whatever binding encloses the whole
    expression, and it is qualified by that binding so same-named methods of
    two objects in one file keep distinct ids.
    """

    MIXIN = b"""\
import * as checks from "./checks";
export const ZodNumber = $constructor("ZodNumber", (inst, def) => {
  install(inst, {
    gt(v, p) { return checks.gtCheck(v, p); },
    positive(p) { return checks.gtCheck(0, p); },
  });
});
export const ZodBigInt = $constructor("ZodBigInt", (inst, def) => {
  install(inst, {
    gt(v, p) { return checks.gtCheck(v, p); },
  });
});
export const api = {
  get(url) { return fetchIt(url); },
};
"""

    def _parse(self, parser: ASTParser, src: bytes, path: str, language: str = "typescript"):
        return parser.parse_file(_make_file_info(path, language), src)

    def test_mixin_methods_are_symbols_under_their_binding(self, parser: ASTParser) -> None:
        result = self._parse(parser, self.MIXIN, "src/schemas.ts")
        ids = {s.id: s for s in result.symbols}
        for sid in (
            "src/schemas.ts::ZodNumber::gt",
            "src/schemas.ts::ZodNumber::positive",
            "src/schemas.ts::ZodBigInt::gt",
            "src/schemas.ts::api::get",
        ):
            assert sid in ids, sid
            assert ids[sid].kind == "method"

    def test_calls_inside_are_keyed_to_the_method(self, parser: ASTParser) -> None:
        result = self._parse(parser, self.MIXIN, "src/schemas.ts")
        callers = {(c.line, c.target_name): c.caller_symbol_id for c in result.calls}
        assert callers[(4, "gtCheck")] == "src/schemas.ts::ZodNumber::gt"
        assert callers[(5, "gtCheck")] == "src/schemas.ts::ZodNumber::positive"
        assert callers[(10, "gtCheck")] == "src/schemas.ts::ZodBigInt::gt"
        assert callers[(3, "install")] == "src/schemas.ts::ZodNumber"

    def test_javascript_shares_the_rule(self, parser: ASTParser) -> None:
        result = self._parse(parser, self.MIXIN, "src/schemas.js", "javascript")
        ids = {s.id for s in result.symbols}
        assert "src/schemas.js::ZodNumber::gt" in ids
        assert "src/schemas.js::ZodBigInt::gt" in ids

    def test_methods_inside_a_named_function_stay_local(self, parser: ASTParser) -> None:
        src = b"""\
export function outer() {
  const helper = () => 1;
  return { inner() { return helper(); } };
}
export const arrow = () => ({ viaArrow() { return 1; } });
export const table = { handler: () => ({ viaPair() { return 1; } }) };
export class K {
  m() { return { deep() { return 1; } }; }
}
"""
        names = {s.name for s in self._parse(parser, src, "src/local.ts").symbols}
        for hidden in ("helper", "inner", "viaArrow", "viaPair", "deep"):
            assert hidden not in names, hidden
        assert {"outer", "arrow", "K", "m"} <= names

    def test_nested_object_is_owned_by_its_property_key(self, parser: ASTParser) -> None:
        src = b"""\
export const useStore = defineStore("s", {
  actions: { inc() { return 1; } },
  getters: { inc() { return 2; } },
});
"""
        ids = {s.id for s in self._parse(parser, src, "src/store.ts").symbols}
        assert "src/store.ts::actions::inc" in ids
        assert "src/store.ts::getters::inc" in ids
        assert "src/store.ts::inc" not in ids

    def test_no_symbol_without_a_plain_owner_name(self, parser: ASTParser) -> None:
        src = b"""\
export const a = f({ "odd-key": { m() { return 1; } } });
export const { b } = f({ n() { return 2; } });
"""
        names = {s.name for s in self._parse(parser, src, "src/owners.ts").symbols}
        assert "m" not in names
        assert "n" not in names

    def test_methods_kept_before_keep_their_ids(self, parser: ASTParser) -> None:
        # No callable encloses these, so they were symbols already: unchanged.
        src = b"""\
export default { data() { return {}; }, methods: { inc() { return 1; } } };
var legacy = { run() { return 1; } };
"""
        ids = {s.id for s in self._parse(parser, src, "src/options.ts").symbols}
        assert {"src/options.ts::data", "src/options.ts::inc", "src/options.ts::run"} <= ids


class TestFlowTypedJsFallback:
    """Flow-typed .js files with generic annotations must fall back to TSX grammar (Issue #3059)."""

    def test_flow_generic_annotations_in_js_recovers_all_symbols(self, parser: ASTParser) -> None:
        src = b"""\
// @flow
function before(wip) {
  return wip;
}

function updateHostRoot() {
  if (nextCache !== prevState.cache) {
    const overrideState: RootState = {};
    const updateQueue: UpdateQueue<RootState> =
    workInProgress.memoizedState = overrideState;
    if (workInProgress.flags & ForceClientRender) {
      while (node) {}
    }
    if (nextChildren === prevChildren) {}
  }
}

function helperA(wip) {
  if (wip.flags) {
    return wip.child;
  }
  return null;
}

function helperB(wip) {
  if (wip.flags) {
    return wip.child;
  }
  return null;
}
"""
        fi = _make_file_info("src/ReactFiberBeginWork.js", "javascript")
        result = parser.parse_file(fi, src)

        assert len(result.parse_errors) == 0
        symbols_by_name = {s.name: s for s in result.symbols if s.kind == "function"}
        assert {"before", "updateHostRoot", "helperA", "helperB"} <= set(symbols_by_name.keys())

        # updateHostRoot span must not stretch to the end of the file.
        host_root = symbols_by_name["updateHostRoot"]
        assert host_root.start_line == 6
        assert host_root.end_line == 16

        helper_a = symbols_by_name["helperA"]
        assert helper_a.start_line == 18
        assert helper_a.end_line == 23

        helper_b = symbols_by_name["helperB"]
        assert helper_b.start_line == 25
        assert helper_b.end_line == 30

    @pytest.mark.parametrize("header", [b"#!/usr/bin/env node\n", b"/* " + b"x" * 5000 + b" */\n"])
    def test_flow_pragma_after_script_header(self, parser: ASTParser, header: bytes) -> None:
        source = header + b"// @flow\nfunction run() { const value: Option<State> = {}; }\n"
        result = parser.parse_file(_make_file_info("src/script.js", "javascript"), source)

        assert result.parse_errors == []
        assert any(symbol.name == "run" for symbol in result.symbols)

    def test_flow_pragma_after_code_is_ignored(self) -> None:
        from repowise.core.ingestion.parser.grammars import _has_flow_signal

        assert not _has_flow_signal(b"/* license */ const value = 1; // @flow\n")

    def test_plain_js_with_syntax_error_keeps_javascript_grammar(self) -> None:
        from repowise.core.ingestion.parser.grammars import _get_language, _parse_tree

        # A plain JS file containing object colons and comparison brackets, with a syntax error
        src = b"""\
const config = { timeout: 1000, retries: 3 };
if (count < limit) {
  function broken( {
    return true;
  }
}
"""
        js_lang = _get_language("javascript")
        assert js_lang is not None
        _root, parse_errors, grammar_tag, lang_obj = _parse_tree(
            "javascript", js_lang, "javascript", src
        )
        assert len(parse_errors) > 0
        assert grammar_tag == "javascript"
        assert lang_obj == js_lang


def test_only_what_is_exported_is_public(parser: ASTParser) -> None:
    source = b"""
class Kept {}
export class Shown {}
class Later {}
export { Later };
export default () => 1;
"""
    found = parser.parse_file(_make_file_info("a.ts", "typescript"), source).symbols
    assert {s.name: s.visibility for s in found if s.kind != "module"} == {
        "Kept": "private", "Shown": "public", "Later": "public", "default": "public",
    }  # fmt: skip
