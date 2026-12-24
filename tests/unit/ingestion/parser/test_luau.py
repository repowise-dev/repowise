"""Unit tests for Luau AST parsing: table methods, types, attributes, and visibility."""

from __future__ import annotations

import pytest

from repowise.core.ingestion.lang_helpers.luau_source_prep import prepare_luau_source
from repowise.core.ingestion.models import Symbol
from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info

LUAU_SOURCE = b"""--!strict
--- Module docstring placeholder.

local Players = game:GetService("Players")
local Signal = require(script.Parent.Signal)
local Shared = require(game.ReplicatedStorage.Shared.Util)

local MAX_RETRIES: number = 3

type Callback = (value: number) -> ()
export type GenericSignal<T> = {
    Connect: <U>(self: GenericSignal<T>, fn: (T) -> U) -> (),
}

function greet(name: string): string
    return "hello " .. name
end

function Calculator:add(x: number, y: number): number
    return x + y
end
"""

LUAU_MODULE_OOP_SOURCE = b"""--!strict
--[=[
    Profile session container.
]=]

local Profile = {}
Profile.__index = Profile

export type Profile = {
    Name: string,
}

--- Fast hash helper.
@native
local function hashKey(key: string): number
    return #key
end

--- Deprecated legacy shim.
@[deprecated { use = "Profile.new" }]
function Profile.create(name: string): Profile
    return Profile.new(name)
end

function Profile.new(name: string): Profile
    local self = setmetatable({ Name = name }, Profile)
    self.onClose = function() end
    return (self :: any) :: Profile
end

function Profile:Release(): ()
    local _ = hashKey(self.Name)
    self:_save()
end

function Profile:_save()
end

function Profile:__tostring(): string
    return self.Name
end

Profile.Reset = function(target: Profile)
end

return table.freeze(Profile)
"""

LUAU_INLINE_EXPORT_SOURCE = b"""--!strict
local function exportedHelper(x: number): number
    return x * 2
end

local function internalOnly(x: number): number
    return x + 1
end

local function runWithCallback()
    someCall({
        onDone = function() end,
    })
end

return {
    exportedHelper = exportedHelper,
    inlineFn = function(a: string): string
        return a
    end,
}
"""


pytest.importorskip("tree_sitter_luau", reason="run `uv sync --all-packages`")


def _matches_sym(sym: Symbol, name: str, start_line: int | None) -> bool:
    return sym.name == name and start_line in (None, sym.start_line)


def _find_symbol(symbols: list[Symbol], name: str, start_line: int | None = None) -> Symbol:
    return next(sym for sym in symbols if _matches_sym(sym, name, start_line))


class TestLuauParser:
    def test_finds_top_level_function_and_method(self, parser: ASTParser) -> None:
        fi = _make_file_info("luau_pkg/init.luau", "luau")
        result = parser.parse_file(fi, LUAU_SOURCE)
        assert result.parse_errors == []
        assert result.docstring == "Module docstring placeholder."
        by_name = {s.name: s for s in result.symbols}
        assert by_name["greet"].signature == "function greet(name: string) -> string"
        assert by_name["greet"].visibility == "public"
        assert by_name["add"].parent_name == "Calculator"
        assert by_name["add"].kind == "method"
        assert not ({"Players", "Signal", "Shared"} & by_name.keys())

    def test_finds_constants_and_type_aliases(self, parser: ASTParser) -> None:
        fi = _make_file_info("luau_pkg/init.luau", "luau")
        result = parser.parse_file(fi, LUAU_SOURCE)
        by_name = {s.name: s for s in result.symbols}
        assert by_name["MAX_RETRIES"].kind == "constant"
        assert by_name["MAX_RETRIES"].visibility == "private"
        assert by_name["Callback"].kind == "type_alias"
        assert by_name["Callback"].visibility == "private"
        assert by_name["GenericSignal"].kind == "type_alias"
        assert by_name["GenericSignal"].is_exported_symbol is True
        assert by_name["GenericSignal"].signature == "export type GenericSignal<T>"

    def test_parses_require_imports(self, parser: ASTParser) -> None:
        fi = _make_file_info("luau_pkg/init.luau", "luau")
        result = parser.parse_file(fi, LUAU_SOURCE)
        raw = [i.module_path for i in result.imports]
        assert len(raw) == 2
        assert "script.Parent.Signal" in raw[0]
        assert "game.ReplicatedStorage.Shared.Util" in raw[1]

    def test_oop_table_methods_attributes_and_type_value_twins(self, parser: ASTParser) -> None:
        fi = _make_file_info("src/Profile.luau", "luau")
        result = parser.parse_file(fi, LUAU_MODULE_OOP_SOURCE)
        assert result.parse_errors == []
        assert result.docstring == "Profile session container."

        by_id = {s.id: s for s in result.symbols}
        assert by_id["src/Profile.luau::Profile"].kind == "class"
        assert by_id["src/Profile.luau::Profile"].visibility == "public"
        assert by_id["src/Profile.luau::Profile#type"].kind == "type_alias"
        assert by_id["src/Profile.luau::Profile#type"].visibility == "public"

        helper = by_id["src/Profile.luau::hashKey"]
        assert helper.visibility == "private"
        assert helper.is_exported_symbol is False
        assert helper.docstring == "Fast hash helper."
        assert "native" in helper.decorators

        legacy = by_id["src/Profile.luau::Profile::create"]
        assert legacy.parent_name == "Profile"
        assert legacy.visibility == "public"
        assert 'deprecated { use = "Profile.new" }' in legacy.decorators

        assert by_id["src/Profile.luau::Profile::new"].visibility == "public"
        assert by_id["src/Profile.luau::Profile::Release"].visibility == "public"
        assert by_id["src/Profile.luau::Profile::_save"].visibility == "private"
        assert by_id["src/Profile.luau::Profile::__tostring"].visibility == "public"
        assert by_id["src/Profile.luau::Profile::Reset"].visibility == "public"
        assert by_id["src/Profile.luau::Profile::Reset"].kind == "method"
        assert "src/Profile.luau::onClose" not in by_id

    def test_returned_data_table_is_variable_not_class(self, parser: ASTParser) -> None:
        source = b"""--!strict
local internalCache = { a = 1 }
local Elements = {
    Fire = { power = 10 },
    Water = { power = 8 },
}
return table.freeze(Elements)
"""
        fi = _make_file_info("src/Elements.luau", "luau")
        result = parser.parse_file(fi, source)
        assert result.parse_errors == []
        by_name = {s.name: s for s in result.symbols}
        assert "internalCache" not in by_name
        assert by_name["Elements"].kind == "variable"
        assert by_name["Elements"].visibility == "public"
        assert by_name["Elements"].is_exported_symbol is True

    def test_inline_return_table_promotes_referenced_locals_and_drops_callbacks(
        self, parser: ASTParser
    ) -> None:
        fi = _make_file_info("src/Util.luau", "luau")
        result = parser.parse_file(fi, LUAU_INLINE_EXPORT_SOURCE)
        by_name = {s.name: s for s in result.symbols}

        assert by_name["exportedHelper"].visibility == "public"
        assert by_name["exportedHelper"].is_exported_symbol is True
        assert by_name["internalOnly"].visibility == "private"
        assert by_name["internalOnly"].is_exported_symbol is False
        assert by_name["inlineFn"].visibility == "public"
        assert by_name["inlineFn"].is_exported_symbol is True
        assert "onDone" not in by_name

    def test_source_prep_preserves_byte_offsets_and_newlines(self) -> None:
        raw = (
            b"--!strict\r\n"
            b"export type UseFn = <T>(target: UsedAs<T>) -> T\r\n"
            b"export type MakeFn = () -> <T, U = Box<Array<T>>>(x: T) -> U\r\n"
            b"export type Result<T, E = string, F = (a: number) -> ()> = { ok: T, err: E }\r\n"
            b"export type Props = {\r\n"
            b"\t[typeof(Scope.Children)]: ChildrenList?,\r\n"
            b"\tcurrentItem: typeof(Store.NewScope():Value(nil :: ItemDef?)),\r\n"
            b"}\r\n"
            b"export type function Merge(a: type, b: type): type\r\n"
            b"\tif a:is(\"table\") then\r\n"
            b"\t\tlocal z = if b then 1 else 2\r\n"
            b"\t\tfor k, v in b:properties() do\r\n"
            b"\t\t\tlocal f = function() return k end\r\n"
            b"\t\tend\r\n"
            b"\tend\r\n"
            b"\treturn a\r\n"
            b"end\r\n"
            b"local s = `escaped \\{ type T = <U>() -> U \\} and { `inner \\{` }`\r\n"
            b"local ls = [=[ export type X = <T>() -> T ]=]\r\n"
            b"--[=[ type Ignored = <T ]=]\r\n"
            b"local runtime = typeof(s)\r\n"
        )
        prepared = prepare_luau_source(raw)
        assert len(prepared) == len(raw)
        assert raw.count(b"\n") == prepared.count(b"\n")
        assert raw.count(b"\r") == prepared.count(b"\r")
        assert b"`escaped \\{ type T = <U>() -> U \\} and { `inner \\{` }`" in prepared
        assert b"[=[ export type X = <T>() -> T ]=]" in prepared
        assert b"--[=[ type Ignored = <T ]=]" in prepared
        assert b"local runtime = typeof(s)" in prepared

    def test_parses_modern_luau_types_and_type_functions_with_zero_errors(
        self, parser: ASTParser
    ) -> None:
        source = b"""--!strict
--- Signal module doc.

export type UseFn = <T>(target: UsedAs<T>) -> T
export type MakeFn = () -> <T>(x: T) -> T
export type Result<T, E = string, F = (a: number) -> ()> = { ok: T, err: E }
export type OptionalItem = typeof(Store.NewScope():Value(nil :: string?))

export type Props = {
    [typeof(Scope.Children)]: ChildrenList?,
    currentItem: typeof(Store.NewScope():Value(nil :: ItemDef?)),
    onNext: () -> (),
}

export type function Merge(a: type, b: type): type
    if a:is("table") then
        local chosen = if b then a else b
        for k, v in chosen:properties() do
            local fn = function()
                return k
            end
        end
    end
    return a
end

--- Formats elapsed seconds.
@native
local function formatMMSS(sec: number): string
    return tostring(sec)
end

local M = {}
M.Sub = {}
function M.Sub:foo(x: number): number
    return x
end

return {
    formatMMSS = formatMMSS,
    M = M,
}
"""
        fi = _make_file_info("src/SignalCard.luau", "luau")
        result = parser.parse_file(fi, source)
        assert result.parse_errors == []
        assert result.docstring == "Signal module doc."
        by_name = {s.name: s for s in result.symbols}
        assert "UseFn" in by_name
        assert "MakeFn" in by_name
        assert "Result" in by_name
        assert "OptionalItem" in by_name
        assert "Props" in by_name
        assert by_name["formatMMSS"].docstring == "Formats elapsed seconds."
        assert "native" in by_name["formatMMSS"].decorators
        assert by_name["foo"].parent_name == "M.Sub"
        assert by_name["foo"].kind == "method"

    def test_returned_table_key_does_not_export_unrelated_same_named_local(
        self, parser: ASTParser
    ) -> None:
        source = b"""--!strict
local MAX_ITEMS = 10
local function new()
    return MAX_ITEMS
end
local function exportedHelper()
    return new()
end

return {
    new = function()
        return exportedHelper()
    end,
    MAX_ITEMS = 99,
    helper = exportedHelper,
}
"""
        fi = _make_file_info("src/Factory.luau", "luau")
        result = parser.parse_file(fi, source)
        assert result.parse_errors == []

        local_new = _find_symbol(result.symbols, "new", 3)
        inline_new = _find_symbol(result.symbols, "new", 11)
        max_const = _find_symbol(result.symbols, "MAX_ITEMS")
        helper = _find_symbol(result.symbols, "exportedHelper")

        assert local_new.visibility == "private"
        assert local_new.is_exported_symbol is False
        assert inline_new.visibility == "public"
        assert inline_new.is_exported_symbol is True
        assert max_const.visibility == "private"
        assert max_const.is_exported_symbol is False
        assert helper.visibility == "public"
        assert helper.is_exported_symbol is True

    def test_signatures_preserve_original_typeof_and_bracket_attributes_keep_inner_commas(
        self, parser: ASTParser
    ) -> None:
        source = b"""--!strict
local a = { x = 1 }
local b = "ok"

export type Result<T, E = string> = { ok: T, err: E }

@[native, deprecated { use = "Profile.new", since = "1.0" }, checked]
local function transform(x: typeof(a) | nil, cb: <T>(v: T) -> T, ...: typeof(b) | number): typeof(b) | string
    local y: typeof(a) | nil = x
    for k: string, v: typeof(a) | nil in ({} :: any) do
        local _ = k
    end
    return tostring(y)
end

return transform
"""
        fi = _make_file_info("src/TypedSigs.luau", "luau")
        result = parser.parse_file(fi, source)
        assert result.parse_errors == []
        by_name = {s.name: s for s in result.symbols}

        assert by_name["Result"].signature == "export type Result<T, E = string>"
        fn = by_name["transform"]
        assert fn.visibility == "public"
        assert fn.is_exported_symbol is True
        assert "typeof(a) | nil" in fn.signature
        assert "cb: <T>(v: T) -> T" in fn.signature
        assert "...: typeof(b) | number" in fn.signature
        assert fn.signature.endswith("-> typeof(b) | string")
        assert "any" not in fn.signature
        assert fn.decorators == [
            "native",
            'deprecated { use = "Profile.new", since = "1.0" }',
            "checked",
        ]

    def test_source_prep_handles_escaped_quotes_operators_and_nested_exprs(self) -> None:
        plain = b"local x = 1\nreturn x\n"
        assert prepare_luau_source(plain) is plain

        raw = (
            b'local q1 = "escaped \\" <T>() -> T" .. \'single \\\' @native\'\n'
            b"local acc = 'a'\n"
            b"acc ..= `interp { { a = 1 } } and -- comment`\n"
            b"local n = 10\n"
            b"n //= 2\n"
            b"type function Helper<T>(t)\n"
            b"    local r = if t then if true then t else t else t\n"
            b"    r.type = 1\n"
            b"    return r\n"
            b"end\n"
            b"@[checked]\n"
            b"local v: typeof(acc) & string = (acc :: typeof(acc) | string) :: any\n"
        )
        prepared = prepare_luau_source(raw)
        assert len(prepared) == len(raw)
        assert b'"escaped \\" <T>() -> T"' in prepared
        assert b"'single \\' @native'" in prepared

    def test_iife_load_assignments_frozen_table_methods_and_pcall_require(
        self, parser: ASTParser
    ) -> None:
        source = b"""--!strict
local ok, Dep = pcall(require, script.Parent.Dep)
GlobalRegistry = {
    ping = function()
        return ok
    end,
}
local Frozen = table.freeze(({
    run = function()
        local inner = {}
        inner.cb = function() end
    end,
}))
setmetatable(Frozen, Frozen)
;((function()
    Frozen.boot = function() end
end))()
return Frozen
"""
        fi = _make_file_info("src/Boot.luau", "luau")
        result = parser.parse_file(fi, source)
        by_id = {s.id: s for s in result.symbols}
        assert "src/Boot.luau::GlobalRegistry::ping" in by_id
        assert "src/Boot.luau::Frozen::run" in by_id
        assert "src/Boot.luau::Frozen::boot" in by_id
        assert "src/Boot.luau::inner::cb" not in by_id
        assert "src/Boot.luau::Dep" not in by_id
