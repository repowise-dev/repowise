"""What a risky call looks like in each language :mod:`.sinks` reads from its syntax tree.

One :class:`SinkSpec` per language: the grammar's node names and the library
names of the SQL, process, deserialization and TLS calls. The rules themselves
hold no language's name, so a language is added here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SinkSpec:
    """The syntax and library names the rules read in one language."""

    grammar: str
    #: A file with none of these in its text, and no SQL text, is not parsed.
    #: Plain words, since searching for them costs far less than a pattern.
    prefilter: tuple[str, ...]
    calls: frozenset[str]
    creations: frozenset[str]
    #: A lambda or an anonymous function.
    lambdas: frozenset[str]
    #: What a local belongs to: a method, a constructor, a local function.
    functions: frozenset[str]
    types: frozenset[str]
    parameters: frozenset[str]
    #: A loop that declares its variable: (node type, field of the name, field of the iterated value).
    loop: tuple[str, str, str]
    fields: frozenset[str]
    #: Modifiers that together make a field a constant; any one set is enough.
    constant_modifiers: tuple[frozenset[str], ...]
    members: frozenset[str]
    strings: frozenset[str]
    #: The literal text inside a string node.
    string_parts: frozenset[str]
    literals: frozenset[str]
    arrays: frozenset[str]
    #: ``Type.method`` calls that build a list of their arguments.
    list_calls: frozenset[str]
    #: ``Type.method`` calls that fill a format string, and its slots.
    format_calls: frozenset[str]
    format_slot: re.Pattern[str]
    #: Declared types that hold text, so a value of one can carry SQL.
    text_types: frozenset[str]
    #: Declared types that never can: numbers, dates, ids.
    inert_types: frozenset[str]

    #: Methods whose first argument is the statement to run.
    sql_calls: frozenset[str]
    #: Types whose constructor takes the statement first.
    sql_types: re.Pattern[str] | None
    #: A property that holds the statement.
    sql_property: str | None

    #: (receiver or type pattern, method) pairs that start a process.
    process_calls: tuple[tuple[re.Pattern[str], str], ...]
    process_types: frozenset[str]
    #: The properties naming a process's file and its argument text.
    process_properties: tuple[str, str] | None
    #: Whether one string argument holds the program and its arguments.
    process_command_line: bool

    #: Types that rebuild any object a stream names.
    deserializers: frozenset[str]
    #: The methods that do it; empty when constructing the reader is the sign.
    deserialize_calls: frozenset[str]
    #: Text in the file or function that limits the types, or shows the stream is the program's own.
    deserialize_guard: re.Pattern[str]

    #: Calls, types and properties that take a certificate or host name check.
    tls_calls: frozenset[str]
    tls_types: frozenset[str]
    tls_properties: frozenset[str]
    #: Interface -> the method that rejects a peer, and whether it does by
    #: returning false (else by throwing, so an empty body accepts).
    tls_checks: dict[str, tuple[str, bool]]
    #: Library members that accept every peer.
    tls_accept_all: re.Pattern[str]


_INERT_NAMES = frozenset({"UUID", "Guid", "LocalDate", "LocalDateTime", "Instant", "Date", "DateTime",
                          "DateTimeOffset", "DateOnly", "TimeSpan", "Timestamp", "BigInteger",
                          "BigDecimal"})

JAVA = SinkSpec(
    grammar="java",
    prefilter=(
        "getRuntime", "ProcessBuilder", "ObjectInputStream", "HostnameVerifier", "TrustManager",
        "TrustStrategy", "TrustAllStrategy", "ALLOW_ALL_HOSTNAME_VERIFIER", "loadTrustMaterial",
        "hostnameVerifier",
    ),
    calls=frozenset({"method_invocation"}),
    creations=frozenset({"object_creation_expression"}),
    lambdas=frozenset({"lambda_expression"}),
    functions=frozenset(
        {"method_declaration", "constructor_declaration", "compact_constructor_declaration",
         "static_initializer"}
    ),
    types=frozenset({"class_declaration", "interface_declaration", "enum_declaration",
                     "record_declaration"}),
    parameters=frozenset({"formal_parameter", "spread_parameter", "catch_formal_parameter",
                          "resource"}),
    loop=("enhanced_for_statement", "name", "value"),
    fields=frozenset({"field_declaration", "constant_declaration"}),
    constant_modifiers=(frozenset({"final"}),),
    members=frozenset({"field_access"}),
    strings=frozenset({"string_literal"}),
    string_parts=frozenset({"string_fragment", "multiline_string_fragment", "escape_sequence"}),
    literals=frozenset(
        {"decimal_integer_literal", "hex_integer_literal", "octal_integer_literal",
         "binary_integer_literal", "decimal_floating_point_literal", "character_literal", "true",
         "false", "null_literal", "class_literal"}
    ),
    arrays=frozenset({"array_creation_expression", "array_initializer"}),
    list_calls=frozenset({"Arrays.asList", "List.of", "Lists.newArrayList", "ImmutableList.of"}),
    format_calls=frozenset({"String.format"}),
    format_slot=re.compile(r"%(?:\d+\$)?[-#+ 0,(]*\d*(?:\.\d+)?[a-mo-zA-Z]"),
    text_types=frozenset({"String", "CharSequence", "Object"}),
    inert_types=_INERT_NAMES
    | frozenset({"int", "long", "short", "byte", "float", "double", "boolean", "char", "Integer",
                 "Long", "Short", "Byte", "Float", "Double", "Boolean", "Character"}),
    sql_calls=frozenset(
        {"executeQuery", "executeUpdate", "executeLargeUpdate", "execute", "addBatch",
         "prepareStatement", "prepareCall", "createNativeQuery", "createQuery", "createSQLQuery",
         "query", "queryForList", "queryForObject", "queryForMap", "queryForRowSet",
         "queryForStream", "update", "batchUpdate"}
    ),
    sql_types=None,
    sql_property=None,
    process_calls=((re.compile(r"getRuntime\(\)$|^(?:rt|runtime)$", re.I), "exec"),),
    process_types=frozenset({"ProcessBuilder"}),
    process_properties=None,
    process_command_line=True,
    deserializers=frozenset({"ObjectInputStream"}),
    deserialize_calls=frozenset(),
    deserialize_guard=re.compile(
        r"\b(?:ObjectOutputStream|setObjectInputFilter|\w*SerializationFilter\w*|getResource\w*)\b"
    ),
    tls_calls=frozenset({"setHostnameVerifier", "setDefaultHostnameVerifier",
                         "setSSLHostnameVerifier", "hostnameVerifier", "loadTrustMaterial"}),
    tls_types=frozenset({"HostnameVerifier", "TrustStrategy"}),
    tls_properties=frozenset(),
    tls_checks={
        "HostnameVerifier": ("verify", True),
        "X509HostnameVerifier": ("verify", True),
        "TrustStrategy": ("isTrusted", True),
        "X509TrustManager": ("checkServerTrusted", False),
        "X509ExtendedTrustManager": ("checkServerTrusted", False),
    },
    tls_accept_all=re.compile(
        r"(?:NoopHostnameVerifier|TrustAllStrategy|InsecureTrustManagerFactory)\.INSTANCE"
        r"|\w+\.ALLOW_ALL_HOSTNAME_VERIFIER"
    ),
)

CSHARP = SinkSpec(
    grammar="csharp",
    prefilter=(
        "ProcessStartInfo", "Process.Start", "BinaryFormatter", "SoapFormatter", "LosFormatter",
        "ObjectStateFormatter", "NetDataContractSerializer", "CertificateValidationCallback",
        "CertificateCustomValidationCallback", "SslStream",
    ),
    calls=frozenset({"invocation_expression"}),
    creations=frozenset({"object_creation_expression"}),
    lambdas=frozenset({"lambda_expression", "anonymous_method_expression"}),
    functions=frozenset(
        {"method_declaration", "constructor_declaration", "local_function_statement",
         "accessor_declaration", "property_declaration", "operator_declaration"}
    ),
    types=frozenset({"class_declaration", "struct_declaration", "record_declaration",
                     "interface_declaration"}),
    parameters=frozenset({"parameter"}),
    loop=("foreach_statement", "left", "right"),
    fields=frozenset({"field_declaration", "property_declaration"}),
    constant_modifiers=(frozenset({"const"}), frozenset({"readonly"})),
    members=frozenset({"member_access_expression", "conditional_access_expression"}),
    strings=frozenset({"string_literal", "verbatim_string_literal", "raw_string_literal"}),
    string_parts=frozenset(
        {"string_literal_content", "string_content", "escape_sequence", "raw_string_content"}
    ),
    literals=frozenset({"integer_literal", "real_literal", "character_literal", "boolean_literal",
                        "null_literal", "typeof_expression"}),
    arrays=frozenset({"array_creation_expression", "implicit_array_creation_expression",
                      "collection_expression"}),
    list_calls=frozenset(),
    format_calls=frozenset({"string.Format", "String.Format"}),
    format_slot=re.compile(r"\{\d+[^{}]*\}"),
    text_types=frozenset({"string", "String", "object", "dynamic"}),
    inert_types=_INERT_NAMES
    | frozenset({"int", "uint", "long", "ulong", "short", "ushort", "byte", "sbyte", "float",
                 "double", "decimal", "bool", "char", "Int32", "Int64"}),
    sql_calls=frozenset(
        {"Query", "QueryAsync", "QueryFirst", "QueryFirstAsync", "QueryFirstOrDefault",
         "QueryFirstOrDefaultAsync", "QuerySingle", "QuerySingleAsync", "QuerySingleOrDefault",
         "QuerySingleOrDefaultAsync", "QueryMultiple", "QueryMultipleAsync", "Execute",
         "ExecuteAsync", "ExecuteScalar", "ExecuteScalarAsync", "ExecuteReader",
         "ExecuteReaderAsync", "ExecuteNonQuery", "ExecuteQuery", "FromSqlRaw", "ExecuteSqlRaw",
         "ExecuteSqlRawAsync", "CreateSQLQuery", "CreateQuery"}
    ),
    sql_types=re.compile(
        r"(?:Sql|SqlCe|OleDb|Odbc|Oracle|MySql|Npgsql|SQLite|Sqlite|DB2|Fb)(?:Command|DataAdapter)"
    ),
    sql_property="CommandText",
    process_calls=((re.compile(r"(?:^|\.)Process$"), "Start"),),
    process_types=frozenset({"ProcessStartInfo"}),
    process_properties=("FileName", "Arguments"),
    process_command_line=False,
    deserializers=frozenset({"BinaryFormatter", "SoapFormatter", "NetDataContractSerializer",
                             "LosFormatter", "ObjectStateFormatter"}),
    deserialize_calls=frozenset({"Deserialize", "UnsafeDeserialize", "ReadObject"}),
    deserialize_guard=re.compile(r"\.\s*(?:Unsafe)?Serialize\s*\(|\bBinder\s*=|GetManifestResource"),
    tls_calls=frozenset(),
    tls_types=frozenset({"RemoteCertificateValidationCallback", "SslStream"}),
    tls_properties=frozenset({"ServerCertificateValidationCallback",
                              "ServerCertificateCustomValidationCallback",
                              "RemoteCertificateValidationCallback"}),
    tls_checks={},
    tls_accept_all=re.compile(r"[\w.]*\bDangerousAcceptAnyServerCertificateValidator"),
)

#: File suffix -> the language's rules.
SINK_SPECS: dict[str, SinkSpec] = {".java": JAVA, ".cs": CSHARP}
