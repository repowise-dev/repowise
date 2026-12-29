"""Consumer dialect: MyBatis XML mappers and array-form annotations."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ..base import ScanContext, line_at
from ..langs import JAVA
from .dialect import build_table_consumer, dedup_consumers
from .sql_strings import SqlStringsDialect

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

_XML_GATES = ("mybatis-3-mapper", "<mapper")
_JAVA_GATES = ("@Select", "@Insert", "@Update", "@Delete")

# XML statement elements
_XML_STATEMENT_RE = re.compile(
    r"<(?P<tag>select|insert|update|delete)\b(?P<attrs>[^>]*)>(?P<body>.*?)</(?P=tag)>",
    re.IGNORECASE | re.DOTALL,
)

# Reusable SQL, pulled into a statement with <include refid="...">
_SQL_FRAGMENT_RE = re.compile(
    r"<sql\b(?P<attrs>[^>]*)>(?P<body>.*?)</sql>", re.IGNORECASE | re.DOTALL
)
_INCLUDE_RE = re.compile(r'<include\b[^>]*\brefid=["\']([^"\']*)["\']', re.IGNORECASE)

# The mapper element's namespace is the Java interface's full name and a
# statement's id the method on it; together they name what runs the statement.
_MAPPER_RE = re.compile(
    r"<mapper\b(?P<attrs>[^>]*)>(?P<body>.*?)</mapper>", re.IGNORECASE | re.DOTALL
)
_NAMESPACE_ATTR_RE = re.compile(r'\bnamespace=["\']([^"\']*)["\']')
_ID_ATTR_RE = re.compile(r'\bid=["\']([^"\']*)["\']')

# Dynamic tags, CDATA, comments and MyBatis params
_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.DOTALL)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_PARAM_RE = re.compile(r"#\{[^}]*\}")


def _sql_text(body: str) -> str:
    """An element's body as SQL: CDATA kept, tags and MyBatis params out."""
    body = _CDATA_RE.sub(r"\1", body)
    body = _TAG_STRIP_RE.sub(" ", body)
    return _PARAM_RE.sub("?", body)


def _xml_fragments(ctx: ScanContext, block: str, base: int) -> dict[str, tuple[str, int]]:
    """A mapper body's ``<sql>`` fragments by id: their body and start line."""
    fragments: dict[str, tuple[str, int]] = {}
    for m in _SQL_FRAGMENT_RE.finditer(block):
        start = base + m.start()
        if ctx.in_comment(start):
            continue
        fid = _ID_ATTR_RE.search(m.group("attrs"))
        if fid is not None:
            fragments[fid.group(1)] = (m.group("body"), line_at(ctx.content, start))
    return fragments


def _nested_refids(frag_body: str, seen: set[str]) -> list[str]:
    """The fragment ids *frag_body* includes that *seen* does not hold yet."""
    return [r.group(1) for r in _INCLUDE_RE.finditer(frag_body) if r.group(1) not in seen]


# Array-form MyBatis annotations: @Select({"...", "..."}), @Update({...}), etc.
_ARRAY_ANN_RE = re.compile(
    r"@(?P<ann>Select|Insert|Update|Delete)\s*\(\s*(?:value\s*=\s*)?\{(?P<items>.*?)\}\s*\)",
    re.IGNORECASE | re.DOTALL,
)
_STRING_LITERAL_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')


class MyBatisDialect:
    """Consumers from MyBatis XML mapper files and array-form Java annotations."""

    name = "mybatis"
    extensions = frozenset({".xml"}) | JAVA
    requires = _XML_GATES + _JAVA_GATES

    def extract(self, ctx: ScanContext) -> list[Contract]:
        if ctx.suffix == ".xml":
            return self._extract_xml(ctx)
        if ctx.suffix in JAVA:
            return self._extract_java(ctx)
        return []

    def _extract_xml(self, ctx: ScanContext) -> list[Contract]:
        if not (ctx.has_any((_XML_GATES[0],)) and ctx.has_any((_XML_GATES[1],))):
            return []
        sql_strings = SqlStringsDialect()
        out: list[Contract] = []
        for mapper in _MAPPER_RE.finditer(ctx.content):
            out.extend(self._mapper_rows(ctx, sql_strings, mapper))
        return out

    def _mapper_rows(
        self, ctx: ScanContext, sql_strings: SqlStringsDialect, mapper: re.Match[str]
    ) -> list[Contract]:
        """One mapper element's rows: its statements and the fragments they include.

        A statement's ``namespace`` and ``id`` name the mapper method that runs
        it; ``bind_symbol_ids`` reads the pair from ``meta``. A fragment's SQL
        is a row of its own, at the fragment's line, and names no method, so it
        stays unbound.
        """
        ns = _NAMESPACE_ATTR_RE.search(mapper.group("attrs"))
        namespace = ns.group(1).strip() if ns else None
        block = mapper.group("body")
        base = mapper.start("body")

        fragments = _xml_fragments(ctx, block, base)
        out, included = self._statement_rows(ctx, sql_strings, namespace, block, base)
        out.extend(self._fragment_rows(ctx, sql_strings, fragments, included))
        return out

    def _statement_rows(
        self,
        ctx: ScanContext,
        sql_strings: SqlStringsDialect,
        namespace: str | None,
        block: str,
        base: int,
    ) -> tuple[list[Contract], list[str]]:
        """A mapper body's statement rows, and the fragment ids they include."""
        out: list[Contract] = []
        included: list[str] = []
        for m in _XML_STATEMENT_RE.finditer(block):
            start = base + m.start()
            if ctx.in_comment(start):
                continue
            line = line_at(ctx.content, start)
            verb = m.group("tag").lower()
            statement = _ID_ATTR_RE.search(m.group("attrs"))
            method = (
                {"namespace": namespace, "id": statement.group(1)}
                if namespace and statement
                else {}
            )
            included.extend(r.group(1) for r in _INCLUDE_RE.finditer(m.group("body")))

            # One row per table per statement: two statements on a table are
            # two rows, each on the method that runs it.
            out.extend(
                self._sql_rows(
                    ctx,
                    sql_strings,
                    _sql_text(m.group("body")),
                    verb=verb,
                    line=line,
                    method=method,
                )
            )
        return out, included

    def _fragment_rows(
        self,
        ctx: ScanContext,
        sql_strings: SqlStringsDialect,
        fragments: dict[str, tuple[str, int]],
        included: list[str],
    ) -> list[Contract]:
        """The rows of the included ``<sql>`` fragments, nested ones included."""
        out: list[Contract] = []
        seen_fragments: set[str] = set()
        queue = list(dict.fromkeys(included))
        idx = 0
        while idx < len(queue):
            refid = queue[idx]
            idx += 1
            if refid in seen_fragments or refid not in fragments:
                continue
            seen_fragments.add(refid)
            frag_body, frag_line = fragments[refid]
            queue.extend(_nested_refids(frag_body, seen_fragments))
            # A fragment is a piece of a query, most often the read half.
            out.extend(
                self._sql_rows(
                    ctx,
                    sql_strings,
                    _sql_text(frag_body),
                    verb="select",
                    line=frag_line,
                    method={},
                )
            )
        return out

    def _sql_rows(
        self,
        ctx: ScanContext,
        sql_strings: SqlStringsDialect,
        body: str,
        *,
        verb: str,
        line: int,
        method: dict[str, str],
    ) -> list[Contract]:
        """One SQL body's table rows, tagged with the mapper *method* if any."""
        out: list[Contract] = []
        for table_raw, sql_verb in sql_strings._tables_in(body):
            contract = build_table_consumer(
                ctx,
                table_raw=table_raw,
                verb=sql_verb or verb,
                client=self.name,
                line=line,
                origin=ContractOrigin.SQL_STRING,
            )
            if contract is None:
                continue
            contract.meta.update(method)
            out.append(contract)
        return out

    def _extract_java(self, ctx: ScanContext) -> list[Contract]:
        found: list[tuple[str, str, int]] = []
        sql_strings = SqlStringsDialect()

        for m in _ARRAY_ANN_RE.finditer(ctx.content):
            if ctx.in_comment(m.start()):
                continue
            query = _PARAM_RE.sub("?", " ".join(_STRING_LITERAL_RE.findall(m.group("items"))))
            line = line_at(ctx.content, m.start())
            found += [
                (table_raw, verb or m.group("ann").lower(), line)
                for table_raw, verb in sql_strings._tables_in(query)
            ]
        return dedup_consumers(
            ctx, self.name, found, origin=ContractOrigin.SQL_STRING, per_verb=False
        )
