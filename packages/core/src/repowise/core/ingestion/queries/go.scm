; =============================================================================
; repowise — Go symbol and import queries
; tree-sitter-go >= 0.23
; =============================================================================

; ---------------------------------------------------------------------------
; Symbols
; ---------------------------------------------------------------------------

; Top-level function
(function_declaration
  name: (identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

; Method with receiver — @symbol.receiver is used to determine parent type
(method_declaration
  receiver: (parameter_list) @symbol.receiver
  name: (field_identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

; Type declaration (struct, interface, defined type)
; type_spec is always inside type_declaration
(type_spec
  name: (type_identifier) @symbol.name
) @symbol.def

; Alias declaration: type Old = int
; The `=` form is its own node, not a type_spec.
(type_alias
  name: (type_identifier) @symbol.name
) @symbol.def

; Interface method spec: type Reader interface { Peek() byte }
; A bodiless declaration parented by its interface (see parser._find_parent).
; Methods of an anonymous interface (a field or parameter type) have no named
; owner and are dropped there.
(method_elem
  name: (field_identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

; Package-level const: const MaxRetries = 3
; No `name:` field here: in the grammar it wraps the whole name list, so the
; field matches only the first name of `const X, Y = 3, 4`. Every direct
; `identifier` child is a name (the type and values sit in their own nodes).
(const_spec
  (identifier) @symbol.name
) @symbol.def

; Package-level var: var ErrNotFound = errors.New("not found")
(var_spec
  name: (identifier) @symbol.name
) @symbol.def

; ---------------------------------------------------------------------------
; Imports
; ---------------------------------------------------------------------------

; Single import: import "fmt"
(import_spec
  (interpreted_string_literal) @import.module
) @import.statement

; ---------------------------------------------------------------------------
; Calls
; ---------------------------------------------------------------------------

; Simple function call: foo(arg1, arg2)
(call_expression
  function: (identifier) @call.target
  arguments: (argument_list) @call.arguments
) @call.site

; Generic call with explicit type arguments and one argument: F[int](x)
; tree-sitter-go cannot tell this from a conversion to a generic type, so it is
; a type_conversion_expression, which no call_expression pattern matches. A
; real conversion (List[int](xs)) is captured too, and resolves to the type as
; a plain conversion (MyInt(x), a call_expression) always has.
(type_conversion_expression
  type: (generic_type
    type: (type_identifier) @call.target
  )
) @call.site

; The same through a package: pkg.NewQ[string](x)
(type_conversion_expression
  type: (generic_type
    type: (qualified_type
      package: (package_identifier) @call.receiver
      name: (type_identifier) @call.target
    )
  )
) @call.site

; One type argument with no argument or several: F[int](), F[int](a, b)
; Here the grammar reads F[int] as an index expression. (Two or more type
; arguments with two or more arguments parse as an ordinary call_expression
; with a type_arguments field, which the patterns above already match.)
(call_expression
  function: (index_expression
    operand: (identifier) @call.target
  )
  arguments: (argument_list) @call.arguments
) @call.site

; The same through a package: pkg.NewQ[string](), pkg.F[int](a, b)
(call_expression
  function: (index_expression
    operand: (selector_expression
      operand: (identifier) @call.receiver
      field: (field_identifier) @call.target
    )
  )
  arguments: (argument_list) @call.arguments
) @call.site

; Method call: obj.Method(args)
(call_expression
  function: (selector_expression
    operand: (identifier) @call.receiver
    field: (field_identifier) @call.target
  )
  arguments: (argument_list) @call.arguments
) @call.site

; Method call through a field: a.b.Method(args)
; The operand is itself a selector_expression (``o.in`` in ``o.in.Do()``),
; which the identifier-only pattern above does not match, so the call was
; missing from the graph entirely. Capture the whole receiver expression so
; the resolver has something to type; resolution is a separate, measured
; change and must not route the composed text to the bare-name lookup.
(call_expression
  function: (selector_expression
    operand: [(selector_expression) (index_expression)] @call.receiver
    field: (field_identifier) @call.target
  )
  arguments: (argument_list) @call.arguments
) @call.site

; Package-qualified call: pkg.Function(args)
; (same pattern as method call — receiver is the package alias)
; Captured by the selector_expression pattern above.

; Chained call: obj.Method1().Method2(args)
(call_expression
  function: (selector_expression
    operand: (call_expression) @call.receiver_call
    field: (field_identifier) @call.target
  )
  arguments: (argument_list) @call.arguments
) @call.site

; Qualified function value passed as call argument: f(pkg.Handler, ...)
; Rescues functions used as first-class values — passed as callbacks, middleware,
; or handlers rather than called directly. A reference and not a call: nothing
; here says ``Handler`` runs, only that something holds a handle to it.
(call_expression
  arguments: (argument_list
    (selector_expression
      operand: (_) @reference.receiver
      field: (field_identifier) @reference.name
    )
  )
)

; Function value in composite literal (keyed map/struct or slice/array element):
; template.FuncMap{"greet": greet, "handler": pkg.Handler}, Config{fn: greet}, []func(){greet}
(keyed_element
  value: (literal_element
    (identifier) @reference.name
  )
)

(keyed_element
  value: (literal_element
    (selector_expression
      operand: (_) @reference.receiver
      field: (field_identifier) @reference.name
    )
  )
)

(composite_literal
  body: (literal_value
    (literal_element
      (identifier) @reference.name
    )
  )
)

(composite_literal
  body: (literal_value
    (literal_element
      (selector_expression
        operand: (_) @reference.receiver
        field: (field_identifier) @reference.name
      )
    )
  )
)

; ---------------------------------------------------------------------------
; Type references — drive file-level ``type_use`` edges
; ---------------------------------------------------------------------------
; Go places a large share of its dependency surface in type positions that
; carry no import statement: a struct field of type ``pkg.Config``, a
; parameter or return of a sibling-package type, a ``pkg.Options{}``
; composite literal. The single ``@param.type`` capture name is reused
; across languages (see parser._extract_type_refs); the Go-specific head
; extractor unwraps ``*T`` / ``[]T`` / ``map[K]V`` / ``pkg.T`` / ``T[U]``.

; Parameter and receiver types: func f(o Options), func (c *Cache) ...
(parameter_declaration
  type: (_) @param.type)

; Struct field types: struct { Inner *Partition }
(field_declaration
  type: (_) @param.type)

; Single return type: func New() *Cache  (multi-returns are parameter_lists,
; already covered by the parameter_declaration pattern above)
(function_declaration
  result: (_) @param.type)
(method_declaration
  result: (_) @param.type)

; Composite-literal type: Options{...}, pkg.Cache{...} — the key signal that
; rescues struct types used only as values, never imported by name.
(composite_literal
  type: (_) @param.type)
