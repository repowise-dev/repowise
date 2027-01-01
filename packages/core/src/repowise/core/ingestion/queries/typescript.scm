; =============================================================================
; repowise — TypeScript symbol and import queries
; tree-sitter-typescript >= 0.23
; =============================================================================

; ---------------------------------------------------------------------------
; Symbols
; ---------------------------------------------------------------------------

; Top-level function declaration
(function_declaration
  name: (identifier) @symbol.name
  parameters: (formal_parameters) @symbol.params
) @symbol.def

; Generator function
(generator_function_declaration
  name: (identifier) @symbol.name
  parameters: (formal_parameters) @symbol.params
) @symbol.def

; Class declaration
(class_declaration
  name: (type_identifier) @symbol.name
) @symbol.def

; Abstract class
(abstract_class_declaration
  name: (type_identifier) @symbol.name
) @symbol.def

; Interface
(interface_declaration
  name: (type_identifier) @symbol.name
) @symbol.def

; Type alias
(type_alias_declaration
  name: (type_identifier) @symbol.name
) @symbol.def

; Enum
(enum_declaration
  name: (identifier) @symbol.name
) @symbol.def

; Method inside class body, including ECMAScript #private members. One
; pattern carries both the accessibility modifier and the parameters: the
; parser keeps the first match per (line, name), so a second pattern for
; ``private foo(...)`` used to win the dedup with no @symbol.params.
(method_definition
  (accessibility_modifier)? @symbol.modifiers
  name: [(property_identifier) (private_property_identifier)] @symbol.name
  parameters: (formal_parameters) @symbol.params
) @symbol.def

; Arrow function assigned to const/let: const foo = (...) => { }
(lexical_declaration
  (variable_declarator
    name: (identifier) @symbol.name
    value: (arrow_function
      parameters: (formal_parameters) @symbol.params
    )
  )
) @symbol.def

; Arrow function assigned to const/let (unparenthesized single parameter): const foo = x => { }
(lexical_declaration
  (variable_declarator
    name: (identifier) @symbol.name
    value: (arrow_function
      parameter: (identifier) @symbol.params
    )
  )
) @symbol.def

; Class property holding a function: ``static create = (...) => {}`` and
; ``handler = function () {}``.
;
; Gated on the initialiser actually being an arrow_function or a
; function_expression, so an ordinary data property (``count = 0``,
; ``label: string``) still mints no symbol. The property's *type annotation*
; keeps its own pattern further down; this one supplies the callable
; definition that pattern never carried, which is why the common
; static-factory idiom was absent from every symbol table.
;
; The optional accessibility_modifier capture keeps ``private handler =
; () => {}`` from reading as public, matching the method pattern above.
(public_field_definition
  (accessibility_modifier)? @symbol.modifiers
  name: [(property_identifier) (private_property_identifier)] @symbol.name
  value: [
    (arrow_function parameters: (formal_parameters) @symbol.params)
    (arrow_function parameter: (identifier) @symbol.params)
    (function_expression parameters: (formal_parameters) @symbol.params)
    (arrow_function)
    (function_expression)
  ]
) @symbol.def

; A function kept in an object: ``const routes = { home: () => "/" }``. The parser
; keeps those of an object that the module holds.
(pair
  key: (property_identifier) @symbol.name
  value: [
    (arrow_function parameters: (formal_parameters) @symbol.params)
    (arrow_function parameter: (identifier) @symbol.params)
    (function_expression parameters: (formal_parameters) @symbol.params)
  ]
) @symbol.def

; ``export default function () {}`` and ``export default () => {}`` have no name but
; the one others import them by.
(export_statement
  "default" @symbol.name
  value: [
    (arrow_function parameters: (formal_parameters) @symbol.params)
    (arrow_function parameter: (identifier) @symbol.params)
    (function_expression !name parameters: (formal_parameters) @symbol.params)
  ]
) @symbol.def

; ``const save = useCallback(() => {...})``. The parser keeps it where the function
; around it hands ``save`` out.
(variable_declarator
  name: (identifier) @symbol.name
  value: (call_expression
    arguments: (arguments . [
      (arrow_function parameters: (formal_parameters) @symbol.params)
      (function_expression parameters: (formal_parameters) @symbol.params)
    ] @symbol.def))
)

; Function assigned to a property, named by the property: ``obj.a = function
; a() {}``, ``exports.d = ...``, ``module.exports.x = ...``,
; ``Foo.prototype.e = ...``, function or arrow. See javascript.scm.
(assignment_expression
  left: (member_expression
    object: [(identifier) (member_expression)]
    property: (property_identifier) @symbol.name) @_assigned_lhs
  right: [
    (function_expression parameters: (formal_parameters) @symbol.params)
    (arrow_function parameters: (formal_parameters) @symbol.params)
    (arrow_function parameter: (identifier) @symbol.params)
  ]
  (#not-eq? @_assigned_lhs "module.exports")
) @symbol.def

; Top-level ``var`` bound to a function: ``var h = function h() {}``,
; ``var k = () => 2``. See javascript.scm.
(program
  (variable_declaration
    (variable_declarator
      name: (identifier) @symbol.name
      value: [(function_expression) (arrow_function)]
    ) @symbol.def
  )
)

(program
  (export_statement
    (variable_declaration
      (variable_declarator
        name: (identifier) @symbol.name
        value: [(function_expression) (arrow_function)]
      ) @symbol.def
    )
  )
)

; Top-level const/let bindings — module constants and call-expression
; bindings. The declarator (not the lexical_declaration) is @symbol.def so
; the kind map can distinguish it from the arrow-function pattern above.
; Anchored at (program …) — directly or under an export_statement — so
; function-local declarations never match; without that anchor every
; module-internal ``const x = useMemo(...)`` would flood the index.
;
; (call_expression) is what makes forwardRef / memo / styled() /
; createContext() / zod schemas / Firebase ``export const f = onCall(...)``
; indexable at all. CommonJS declarators (``const svc = require('./svc')``,
; ``await import('./lazy')``) match this too but are module references, not
; symbols — the parser drops them via ``declarator_value_is_module_ref``,
; which unwraps the await / paren / non-null / member-pick shells that a
; query predicate cannot see through.
(program
  (lexical_declaration
    (variable_declarator
      name: (identifier) @symbol.name
      value: [
        (string) (template_string) (number) (true) (false) (null) (undefined)
        (array) (object) (unary_expression) (binary_expression)
        (new_expression) (member_expression) (as_expression) (satisfies_expression)
        (call_expression) (function_expression) (class)
        (await_expression) (parenthesized_expression) (non_null_expression)
        (regex) (ternary_expression)
      ]
    ) @symbol.def
  )
)

(program
  (export_statement
    (lexical_declaration
      (variable_declarator
        name: (identifier) @symbol.name
        value: [
          (string) (template_string) (number) (true) (false) (null) (undefined)
          (array) (object) (unary_expression) (binary_expression)
          (new_expression) (member_expression) (as_expression) (satisfies_expression)
          (call_expression) (function_expression) (class)
          (await_expression) (parenthesized_expression) (non_null_expression)
          (regex) (ternary_expression)
        ]
      ) @symbol.def
    )
  )
)

; Ambient typed export const/let declarations without an initialiser value
; (e.g. ``export const render: (buf: ArrayBuffer) => ArrayBuffer;`` in N-API .d.ts).
(program
  (export_statement
    (lexical_declaration
      (variable_declarator
        name: (identifier) @symbol.name
        type: (type_annotation)
        !value
      ) @symbol.def
    )
  )
)

; Overload signatures: ``function f(a: string): string;`` and a class body's
; ``m(a: string): void;``. Bodiless, so the parser marks them declarations; the
; implementation under the same id is the symbol that is served, and one with
; no implementation (an ambient ``declare``) is dropped there. An interface's
; method_signature is a member shape, not an overload, and stays out.
(function_signature
  name: (identifier) @symbol.name
  parameters: (formal_parameters) @symbol.params
) @symbol.def

(class_body
  (method_signature
    (accessibility_modifier)? @symbol.modifiers
    name: [(property_identifier) (private_property_identifier)] @symbol.name
    parameters: (formal_parameters) @symbol.params
  ) @symbol.def
)

; An abstract class's ``abstract run(): T;``. Bodiless like an overload, but it
; is the member itself: subclasses implement it and callers dispatch through it,
; as with an abstract method in Java, C# or Kotlin. Not a declaration, so the
; overload rule that drops an unimplemented signature leaves it alone.
(abstract_method_signature
  (accessibility_modifier)? @symbol.modifiers
  name: [(property_identifier) (private_property_identifier)] @symbol.name
  parameters: (formal_parameters) @symbol.params
) @symbol.def

; ---------------------------------------------------------------------------
; Imports
; ---------------------------------------------------------------------------

; import { A, B } from "./module"
; import type { T } from "./types"
; import DefaultExport from "module"
(import_statement
  source: (string) @import.module
) @import.statement

; Re-export (barrel) statements — only those with a `source` are imports of
; another module's symbols. Captured as @import.statement so the existing
; import pipeline resolves the edge and carries the re-exported names:
;   export { A, B } from "./module"
;   export { A as B } from "./module"
;   export * from "./module"
;   export * as ns from "./module"
;   export type { T } from "./types"
(export_statement
  source: (string) @import.module
) @import.statement

; Dynamic import: import("./module") — the ESM code-splitting form, and how
; a router lazy-loads a route component:
;     component: () => import('@/views/user/profile')
; The specifier is a real module edge, so without this the target carries no
; inbound import and reads as unreachable. That is the dominant dead-code
; false positive on any app with a lazy route table (Vue Router, React.lazy,
; Angular loadChildren) — it flagged 94 of 131 components on vue-element-admin.
; Named as @import.statement on the call so multiple lazy imports in one route
; table are not deduped into a single edge.
(call_expression
  function: (import)
  arguments: (arguments [(string) (template_string)] @import.module)
) @import.statement

; Vite glob import: import.meta.glob('./dir/*.ts') or (['./a/*.ts', '!./a/x.ts'], {...}).
; The bundler loads every file the patterns match, so each gets an edge from
; the caller (extractors/imports/ts_js.py expands the patterns).
(call_expression
  function: (member_expression
    object: (meta_property)
    property: (property_identifier) @_glob)
  arguments: (arguments . [(string) (template_string) (array)] @import.module)
  (#eq? @_glob "glob")
) @import.statement

; new URL('./worker.js', import.meta.url): a file the bundler emits beside the
; caller and the caller loads (a worker, a plugin, an asset).
(new_expression
  constructor: (identifier) @_url
  arguments: (arguments
    . (string) @import.module
    . (member_expression
        object: (meta_property)
        property: (property_identifier) @_meta_url))
  (#eq? @_url "URL")
  (#eq? @_meta_url "url")
) @import.statement

; CommonJS: const svc = require('./svc')  /  const { a, b } = require('./svc')
; Tag the individual declarator so multi-declarator statements aren't deduped.
(variable_declarator
  value: (call_expression
    function: (identifier) @_require
    arguments: (arguments (string) @import.module))
  (#eq? @_require "require")
) @import.statement

; CommonJS member pick: var x = require('./svc').member — the value is a
; member_expression WRAPPING the call, so the bare-call declarator pattern
; above never matches it (express's lib/*.js are full of this shape).
(variable_declarator
  value: (member_expression
    object: (call_expression
      function: (identifier) @_require_member
      arguments: (arguments (string) @import.module)))
  (#eq? @_require_member "require")
) @import.statement

; CommonJS re-export / property assignment:
;   module.exports = require('./x')
;   exports.foo = require('./y')
;   module.exports.foo = require('./z')
; (any member-expression LHS is a genuine dependency; the parser decides
; whether the shape is a re-export from the statement context)
(assignment_expression
  left: (member_expression)
  right: (call_expression
    function: (identifier) @_require_assign
    arguments: (arguments (string) @import.module))
  (#eq? @_require_assign "require")
) @import.statement

; CommonJS hub: Object.assign(module.exports, require('./a'), require('./b'))
; The parser walks the whole statement for every require() it contains, so
; multi-require hubs survive raw-statement dedup.
(call_expression
  function: (member_expression) @_objassign_fn
  arguments: (arguments
    (call_expression
      function: (identifier) @_require_arg
      arguments: (arguments (string) @import.module)))
  (#eq? @_objassign_fn "Object.assign")
  (#eq? @_require_arg "require")
) @import.statement

; ---------------------------------------------------------------------------
; Calls
; ---------------------------------------------------------------------------

; Simple function call: foo(arg1, arg2), super(arg1), tag`text`
(call_expression
  function: [(identifier) (super)] @call.target
  arguments: [(arguments) (template_string)] @call.arguments
) @call.site

; Method call: obj.method(args) — and self-dispatch: this.method(args).
; ``this`` is its own node type, not an identifier, so it is an alternation in
; the receiver slot rather than a second pattern: one pattern means tree-sitter
; does not run an extra match pass over every call_expression (measured +29-40%
; parse time on angular for the two-pattern form, ~0% for this one), and there
; is no duplicate rule to keep in sync. ``receiver_name`` then reads "this",
; which call_resolver Strategy 3 already resolves against the caller's class.
; A member_expression receiver (``this.a.b.m()``) is kept only when it is a
; plain dotted path, which the parser checks; the resolver types it field by
; field.
(call_expression
  function: (member_expression
    object: [(identifier) (this) (member_expression)] @call.receiver
    property: [(property_identifier) (private_property_identifier)] @call.target
  )
  arguments: [(arguments) (template_string)] @call.arguments
) @call.site

; Chained call: obj.method1().method2(args)
(call_expression
  function: (member_expression
    object: (call_expression) @call.receiver_call
    property: [(property_identifier) (private_property_identifier)] @call.target
  )
  arguments: [(arguments) (template_string)] @call.arguments
) @call.site

; A call on something without a name: ``(await a).m()``, ``list[0].m()``. A literal
; (``[a, b].map()``) is left out, for what it runs is the library's.
(call_expression
  function: (member_expression
    object: [(super) (subscript_expression) (parenthesized_expression)
             (new_expression) (non_null_expression)] @call.object
    property: [(property_identifier) (private_property_identifier)] @call.target
  )
  arguments: [(arguments) (template_string)] @call.arguments
) @call.site

; new expression: new Foo(args), new Foo, new space.Foo(args)
(new_expression
  constructor: (identifier) @call.target
  arguments: (arguments)? @call.arguments
) @call.site

(new_expression
  constructor: (member_expression
    object: (_) @call.object
    property: (property_identifier) @call.target
  )
  arguments: (arguments)? @call.arguments
) @call.site

; ``await a.b<T>(x)``, which the grammar reads as ``(await a.b)<T>(x)``, and ``a.b!(x)``
(call_expression
  function: [
    (await_expression (identifier) @call.target)
    (non_null_expression (identifier) @call.target)
    (await_expression (member_expression
      object: (_) @call.object
      property: (_) @call.target))
    (non_null_expression (member_expression
      object: (_) @call.object
      property: (_) @call.target))
  ]
  arguments: (arguments) @call.arguments
) @call.site

; ---------------------------------------------------------------------------
; Value references: a function or class handed over by name, not called
; ---------------------------------------------------------------------------
; register(fn), [fn], { handler: fn }, { fn }, return fn, x = fn, export default fn.
; Each becomes a ``references`` edge once the name resolves to a function or
; class; one alternation per spelling keeps it to two query patterns.
[
  (arguments (identifier) @reference.name)
  (array (identifier) @reference.name)
  (pair value: (identifier) @reference.name)
  (shorthand_property_identifier) @reference.name
  (return_statement (identifier) @reference.name)
  (variable_declarator value: (identifier) @reference.name)
  (assignment_expression right: (identifier) @reference.name)
  (export_statement value: (identifier) @reference.name)
]

; The same positions holding mod.fn or this.handle
[
  (arguments (member_expression
    object: [(identifier) (this)] @reference.receiver
    property: (property_identifier) @reference.name))
  (array (member_expression
    object: [(identifier) (this)] @reference.receiver
    property: (property_identifier) @reference.name))
  (pair value: (member_expression
    object: [(identifier) (this)] @reference.receiver
    property: (property_identifier) @reference.name))
  (assignment_expression right: (member_expression
    object: [(identifier) (this)] @reference.receiver
    property: (property_identifier) @reference.name))
]

; A name read in place: an operand, a member or index base (``OP.equals``,
; ``s3.send()``), a spread, a computed key, a template hole, a condition, an
; arrow body. Same captures, so the same shadow scan and resolution floor
; apply; what differs is that a module-level ``const``/``let`` may be the
; target, which is how a binding used only inside its own file reads as used.
; A write (``x = 1``, ``x++``) is no read and is not captured.
[
  (member_expression object: (identifier) @reference.name)
  (subscript_expression object: (identifier) @reference.name)
  (subscript_expression index: (identifier) @reference.name)
  (binary_expression left: (identifier) @reference.name)
  (binary_expression right: (identifier) @reference.name)
  (unary_expression argument: (identifier) @reference.name)
  (spread_element (identifier) @reference.name)
  (computed_property_name (identifier) @reference.name)
  (template_substitution (identifier) @reference.name)
  (ternary_expression condition: (identifier) @reference.name)
  (ternary_expression consequence: (identifier) @reference.name)
  (ternary_expression alternative: (identifier) @reference.name)
  (arrow_function body: (identifier) @reference.name)
  (parenthesized_expression (identifier) @reference.name)
  (await_expression (identifier) @reference.name)
  (yield_expression (identifier) @reference.name)
  (switch_case value: (identifier) @reference.name)
  (for_in_statement right: (identifier) @reference.name)
  (throw_statement (identifier) @reference.name)
  (augmented_assignment_expression right: (identifier) @reference.name)
  (assignment_pattern right: (identifier) @reference.name)
  (object_assignment_pattern right: (identifier) @reference.name)
  (as_expression (identifier) @reference.name)
  (satisfies_expression (identifier) @reference.name)
  (non_null_expression (identifier) @reference.name)
  (required_parameter value: (identifier) @reference.name)
  (optional_parameter value: (identifier) @reference.name)
  (type_query (identifier) @reference.name)
]

; ---------------------------------------------------------------------------
; Type references (non-import positions)
;
; Mirrors the C# / Go pattern: a single ``@param.type`` capture name fans
; in every position where a user-defined type appears outside an import
; statement. The TypeScript head extractor in lang_helpers/type_heads.py unwraps
; ``Foo[]`` / ``Promise<Foo>`` / ``ns.Foo`` / ``Foo | Bar`` shells and
; filters TS builtins (``string`` / ``number`` / ``Promise`` / ...). The
; result lets the dead-code analyzer see an ``interface Foo`` referenced
; as ``bar: Foo`` in another file even when no value-import binds ``Foo``.
; ---------------------------------------------------------------------------

; Function / method parameter types: (x: Qux) / (y?: Quux)
(required_parameter
  type: (type_annotation (_) @param.type))
(optional_parameter
  type: (type_annotation (_) @param.type))

; Interface field types: { bar: Baz }
(property_signature
  type: (type_annotation (_) @param.type))

; Class field types: class C { f: Field }
(public_field_definition
  type: (type_annotation (_) @param.type))

; Return types on function / method / arrow / call-signature declarations
(function_declaration
  return_type: (type_annotation (_) @param.type))
(method_definition
  return_type: (type_annotation (_) @param.type))
(method_signature
  return_type: (type_annotation (_) @param.type))
(abstract_method_signature
  return_type: (type_annotation (_) @param.type))
(arrow_function
  return_type: (type_annotation (_) @param.type))
(function_signature
  return_type: (type_annotation (_) @param.type))

; Generic-parameter constraints: <T extends Constraint>
(type_parameter
  (constraint (_) @param.type))

; Type alias RHS: type Alias = OtherType
(type_alias_declaration
  value: (_) @param.type)

; Class heritage — file-level type_use edges complement the symbol-level
; ``extends`` / ``implements`` edges the heritage extractor emits, so a
; concrete class importing an interface only to implement it counts as a
; consumer of the interface's file for unused-export purposes.
(extends_clause
  value: (_) @param.type)
(implements_clause
  (_) @param.type)
; Interface extends: interface A extends B
(extends_type_clause
  (_) @param.type)

; Compound type expressions — descend so the leaf type names inside
; ``A | B``, ``A & B`` and conditional types (``X extends Y ? A : B``)
; are reachable. Without these patterns ``type R = X | DefaultRenderer``
; would never surface ``DefaultRenderer`` as a type reference because
; the head extractor refuses to pick a single name out of a union.
(union_type (_) @param.type)
(intersection_type (_) @param.type)
(conditional_type (_) @param.type)

; Generic type arguments can be the only mention of an ambient type:
; ``Partial<AmbientSettings>`` or ``decodeConfig<AmbientSettings>()``.
(type_arguments (type_identifier) @param.type)
