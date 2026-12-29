; =============================================================================
; repowise — JavaScript symbol and import queries
; tree-sitter-javascript >= 0.23
; =============================================================================

; ---------------------------------------------------------------------------
; Symbols
; ---------------------------------------------------------------------------

(function_declaration
  name: (identifier) @symbol.name
  parameters: (formal_parameters) @symbol.params
) @symbol.def

(generator_function_declaration
  name: (identifier) @symbol.name
  parameters: (formal_parameters) @symbol.params
) @symbol.def

(class_declaration
  name: (identifier) @symbol.name
) @symbol.def

(method_definition
  name: [(property_identifier) (private_property_identifier)] @symbol.name
  parameters: (formal_parameters) @symbol.params
) @symbol.def

; Class field holding a function: ``static create = (...) => {}``,
; ``handler = function () {}``. JavaScript's grammar calls it field_definition
; and names it ``property``, so the TypeScript pattern never reached it. Gated
; on the value being a function, so ``count = 0`` mints no symbol. A value in
; parentheses, ``handler = (() => {})``, counts too.
(field_definition
  property: [(property_identifier) (private_property_identifier)] @symbol.name
  value: [
    (arrow_function parameters: (formal_parameters) @symbol.params)
    (arrow_function parameter: (identifier) @symbol.params)
    (function_expression parameters: (formal_parameters) @symbol.params)
    (arrow_function)
    (function_expression)
    (parenthesized_expression [
      (arrow_function parameters: (formal_parameters) @symbol.params)
      (arrow_function parameter: (identifier) @symbol.params)
      (function_expression parameters: (formal_parameters) @symbol.params)
      (arrow_function)
      (function_expression)
    ])
  ]
) @symbol.def

; Arrow function assigned to const/let (parenthesized)
(lexical_declaration
  (variable_declarator
    name: (identifier) @symbol.name
    value: (arrow_function
      parameters: (formal_parameters) @symbol.params
    )
  )
) @symbol.def

; Arrow function assigned to const/let (unparenthesized single parameter)
(lexical_declaration
  (variable_declarator
    name: (identifier) @symbol.name
    value: (arrow_function
      parameter: (identifier) @symbol.params
    )
  )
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
; ``Foo.prototype.e = ...``, function or arrow. ``this.x = ...`` and the
; whole-module ``module.exports = ...`` name no property of their own. The
; parser keeps only the assignments that run at load and gives a
; ``Foo.prototype.e`` / ``Foo.e`` its owner when the file declares ``Foo``.
; Kept in step with typescript.scm.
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
; ``var k = () => 2``. The pre-ES6 spelling of the const/let forms; a ``var``
; holding any other value is not indexed. The declarator is @symbol.def, as in
; the const/let bindings below, so it is classified the same way.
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
; function-local declarations never match.
;
; Kept in step with typescript.scm minus the TS-only node types
; (as_expression / satisfies_expression do not exist in the JS grammar and
; would fail query compilation). require() / import() declarators match
; (call_expression) here too; the parser drops them via
; ``declarator_value_is_module_ref`` rather than a query predicate, because
; the await / paren / non-null / member-pick shells hide the callee.
(program
  (lexical_declaration
    (variable_declarator
      name: (identifier) @symbol.name
      value: [
        (string) (template_string) (number) (true) (false) (null) (undefined)
        (array) (object) (unary_expression) (binary_expression)
        (new_expression) (member_expression)
        (call_expression) (function_expression) (class)
        (await_expression) (parenthesized_expression)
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
          (new_expression) (member_expression)
          (call_expression) (function_expression) (class)
          (await_expression) (parenthesized_expression)
          (regex) (ternary_expression)
        ]
      ) @symbol.def
    )
  )
)

; ---------------------------------------------------------------------------
; Imports
; ---------------------------------------------------------------------------

(import_statement
  source: (string) @import.module
) @import.statement

; Re-export (barrel) statements — only those with a `source` are imports of
; another module's symbols. Captured as @import.statement so the existing
; import pipeline resolves the edge and carries the re-exported names:
;   export { A, B } from "./module"
;   export { default as AppMain } from "./AppMain"
;   export * from "./module"
; Kept in step with typescript.scm, which has carried this pattern all along.
; Without it a .js barrel yielded no edge whatsoever, so every component it
; re-exported read as unreachable — 6 of the 8 residual dead-code findings on
; vue-element-admin traced back to exactly this.
(export_statement
  source: (string) @import.module
) @import.statement

; Dynamic import: import("./module") — the ESM code-splitting form, and how a
; router lazy-loads a route component:
;     component: () => import('@/views/user/profile')
; The specifier is a real module edge, so without this the target carries no
; inbound import and reads as unreachable. Kept in step with typescript.scm.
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
; See typescript.scm for why ``this`` rides an alternation in the receiver slot
; instead of a second pattern.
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
             (new_expression)] @call.object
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

; ---------------------------------------------------------------------------
; JSX element usage (treated as a call to the component)
; ---------------------------------------------------------------------------

; <Component ... /> — Capitalized React component
(jsx_self_closing_element
  name: (identifier) @call.target
  (#match? @call.target "^[A-Z]")
) @call.site

; <Component ... > ... </Component> — Capitalized React component
(jsx_opening_element
  name: (identifier) @call.target
  (#match? @call.target "^[A-Z]")
) @call.site

; <Form.Item ... /> or <Form.Item> ... </Form.Item> — Member expression component
; Casing filter prevents motion.div / styled.button from emitting fake edges.
; @call.receiver captures the object (e.g. "Form") so Form.Item and Card.Item
; resolve to distinct call sites via _extract_calls:851.
(jsx_self_closing_element
  name: (member_expression
    object: [(identifier) @call.receiver (member_expression) @call.object]
    property: (property_identifier) @call.target
  )
  (#match? @call.target "^[A-Z]")
) @call.site

(jsx_opening_element
  name: (member_expression
    object: [(identifier) @call.receiver (member_expression) @call.object]
    property: (property_identifier) @call.target
  )
  (#match? @call.target "^[A-Z]")
) @call.site


; Handler passed as a JSX attribute value: onClick={handle} / {this.handle}
(jsx_expression (identifier) @reference.name)
(jsx_expression (member_expression
  object: [(identifier) (this)] @reference.receiver
  property: (property_identifier) @reference.name))

; ---------------------------------------------------------------------------
; Value references: a function or class handed over by name, not called
; ---------------------------------------------------------------------------
; See typescript.scm for the shapes and why they are two alternations.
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
]
