; =============================================================================
; repowise — Luau symbol and import queries
; tree-sitter-luau >= 1.2
;
; Luau is a gradually-typed superset of Lua 5.1 used by the Roblox engine.
; Rojo maps filesystem layout to Roblox instance paths via *.project.json;
; `require()` accepts instance paths such as `script.Parent.Foo`,
; `script.Foo`, or `game.ReplicatedStorage.Shared.Foo`.
; =============================================================================

; Plain & local free function: `function foo(...) end`, `local function foo(...) end`
(function_declaration
  name: (identifier) @symbol.name
  parameters: (parameters) @symbol.params
) @symbol.def

; Table / class static function: `function M.foo(...) end`, `function M.Sub.foo(...) end`
(function_declaration
  name: (dot_index_expression
    field: (identifier) @symbol.name
  )
  parameters: (parameters) @symbol.params
) @symbol.def

; Table / class method: `function M:foo(...) end`, `function M.Sub:foo(...) end`
(function_declaration
  name: (method_index_expression
    method: (identifier) @symbol.name
  )
  parameters: (parameters) @symbol.params
) @symbol.def

; Top-level local function value: `local foo = function(...) end`
; Placed ahead of the generic variable_declaration pattern so the match with
; `@symbol.params` wins `(line, name, offset)` deduplication.
(chunk
  (variable_declaration
    (assignment_statement
      (variable_list
        name: (identifier) @symbol.name
      )
      (expression_list
        value: (function_definition
          parameters: (parameters) @symbol.params
        )
      )
    )
  ) @symbol.def
)

; Top-level local container table or constant: `local M = {}`, `local MAX: number = 3`
(chunk
  (variable_declaration
    (assignment_statement
      (variable_list
        .
        name: (identifier) @symbol.name
      )
      (expression_list
        .
        value: (_)
      )
    )
  ) @symbol.def
)

; Function assigned to a table member at module load: `M.foo = function(...) end`
(assignment_statement
  (variable_list
    name: (dot_index_expression
      field: (identifier) @symbol.name
    )
  )
  (expression_list
    value: (function_definition
      parameters: (parameters) @symbol.params
    )
  )
) @symbol.def

; Global container table declaration: `M = {}`
(chunk
  (assignment_statement
    (variable_list
      .
      name: (identifier) @symbol.name
      .
    )
    (expression_list
      .
      value: (_)
      .
    )
  ) @symbol.def
)

; Function field in a top-level module/class or returned table constructor:
; `local M = { foo = function(...) end }` or `return { foo = function(...) end }`
(field
  name: (identifier) @symbol.name
  value: (function_definition
    parameters: (parameters) @symbol.params
  )
) @symbol.def

; Type alias (plain and generic): `type Foo = ...`, `export type Signal<T...> = ...`
(type_definition
  name: [
    (identifier) @symbol.name
    (generic_type . (identifier) @symbol.name)
  ]
) @symbol.def

; ---------------------------------------------------------------------------
; Imports — captured as raw argument text for the resolver to parse.
; ---------------------------------------------------------------------------
(function_call
  (identifier) @_require_name
  (arguments (_) @import.module)
  (#eq? @_require_name "require")
) @import.statement

; ---------------------------------------------------------------------------
; Calls
; ---------------------------------------------------------------------------
(function_call
  (identifier) @call.target
  (arguments) @call.arguments
) @call.site

; Method call: obj:method(args) — the receiver sits one level below `name:`.
(function_call
  name: (method_index_expression
    table: (_) @call.receiver
    method: (identifier) @call.target
  )
  (arguments) @call.arguments
) @call.site

; Field call: obj.method(args)
(function_call
  name: (dot_index_expression
    table: (_) @call.receiver
    field: (identifier) @call.target
  )
  (arguments) @call.arguments
) @call.site
