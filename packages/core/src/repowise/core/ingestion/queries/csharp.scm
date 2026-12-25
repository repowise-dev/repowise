; =============================================================================
; repowise — C# symbol, import, and call queries
; tree-sitter-c-sharp >= 0.23
; =============================================================================

; ---------------------------------------------------------------------------
; Symbols — modifier-capturing patterns first (dedup keeps first match)
; ---------------------------------------------------------------------------

(class_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
) @symbol.def

(interface_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
) @symbol.def

(struct_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
) @symbol.def

(enum_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
) @symbol.def

(method_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

(constructor_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

(property_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
) @symbol.def

(record_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
) @symbol.def

(delegate_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

(event_declaration
  (modifier) @symbol.modifiers
  name: (identifier) @symbol.name
) @symbol.def

(event_field_declaration
  (modifier) @symbol.modifiers
  (variable_declaration
    (variable_declarator
      name: (identifier) @symbol.name))
) @symbol.def

(field_declaration
  (modifier) @symbol.modifiers
  (variable_declaration
    (variable_declarator
      name: (identifier) @symbol.name))
) @symbol.def

; ---------------------------------------------------------------------------
; Symbols — fallback without modifiers
; ---------------------------------------------------------------------------

(class_declaration
  name: (identifier) @symbol.name
) @symbol.def

(interface_declaration
  name: (identifier) @symbol.name
) @symbol.def

(struct_declaration
  name: (identifier) @symbol.name
) @symbol.def

(enum_declaration
  name: (identifier) @symbol.name
) @symbol.def

(method_declaration
  name: (identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

(constructor_declaration
  name: (identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

(property_declaration
  name: (identifier) @symbol.name
) @symbol.def

(record_declaration
  name: (identifier) @symbol.name
) @symbol.def

(delegate_declaration
  name: (identifier) @symbol.name
  parameters: (parameter_list) @symbol.params
) @symbol.def

(event_declaration
  name: (identifier) @symbol.name
) @symbol.def

(event_field_declaration
  (variable_declaration
    (variable_declarator
      name: (identifier) @symbol.name))
) @symbol.def

(field_declaration
  (variable_declaration
    (variable_declarator
      name: (identifier) @symbol.name))
) @symbol.def

; ---------------------------------------------------------------------------
; Namespaces (block + file-scoped C# 10+)
; ---------------------------------------------------------------------------

(namespace_declaration
  name: (qualified_name) @symbol.name
) @symbol.def

(namespace_declaration
  name: (identifier) @symbol.name
) @symbol.def

(file_scoped_namespace_declaration
  name: (qualified_name) @symbol.name
) @symbol.def

(file_scoped_namespace_declaration
  name: (identifier) @symbol.name
) @symbol.def

; ---------------------------------------------------------------------------
; Enum members
; ---------------------------------------------------------------------------

(enum_member_declaration
  name: (identifier) @symbol.name
) @symbol.def

; ---------------------------------------------------------------------------
; Imports (using directives)
; ---------------------------------------------------------------------------

; The alias of ``using R = X.Y;`` is the ``name:`` field, not an imported
; module, so a bare identifier only counts when it is not that field.
(using_directive
  !name
  (identifier) @import.module
) @import.statement

(using_directive
  name: (identifier)
  .
  (identifier) @import.module
) @import.statement

(using_directive
  (qualified_name) @import.module
) @import.statement

; ---------------------------------------------------------------------------
; Calls
; ---------------------------------------------------------------------------

; Simple call: Method(args) and Method<T>(args).
; A type argument list wraps the name in a `generic_name`, so matching only
; `(identifier)` drops every generic call. The capture sits inside each branch
; so the target is the bare name either way — capturing the alternation itself
; would name the target `Method<T>`, which no index holds.
(invocation_expression
  function: [
    (identifier) @call.target
    (generic_name (identifier) @call.target)
  ]
  arguments: (argument_list) @call.arguments
) @call.site

; Member call: obj.Method(args), this.Method(args), or a plain member path.
; ``this`` is an ANONYMOUS node in tree-sitter-c-sharp, so it is matched as the
; literal token "this"; `(this)` does not compile. See typescript.scm for why
; this is an alternation rather than a second pattern.
(invocation_expression
  function: (member_access_expression
    expression: [(identifier) "this" (member_access_expression)] @call.receiver
    name: [
      (identifier) @call.target
      (generic_name (identifier) @call.target)
    ]
  )
  arguments: (argument_list) @call.arguments
) @call.site

; Chained call: factory().Method(args). Carry the inner invocation as an AST
; node so resolution can use its declared return type without scanning text.
(invocation_expression
  function: (member_access_expression
    expression: (invocation_expression) @call.receiver_call
    name: [
      (identifier) @call.target
      (generic_name (identifier) @call.target)
    ]
  )
  arguments: (argument_list) @call.arguments
) @call.site

; Null-conditional call: obj?.Method(args).
; tree-sitter-c-sharp spells the `?.` form as a `conditional_access_expression`
; wrapping a `member_binding_expression`, not a `member_access_expression`, so
; none of the member-call patterns above can match it and the call site is
; never produced at all rather than produced unresolved.
; Scoped to the plain identifier receiver; the pattern for any other object
; below takes the rest.
(invocation_expression
  function: (conditional_access_expression
    condition: (identifier) @call.receiver
    (member_binding_expression
      name: [
        (identifier) @call.target
        (generic_name (identifier) @call.target)
      ]
    )
  )
  arguments: (argument_list) @call.arguments
) @call.site

; Any other object: base.M(), items[i].M(), (await x).M(), x!.M(), "s".M().
; These also match the calls above; that copy is dropped, since theirs names the
; receiver. What is left carries no receiver, and only the object's type binds it.
(invocation_expression
  function: [
    (member_access_expression
      name: [
        (identifier) @call.target
        (generic_name (identifier) @call.target)
      ]
    )
    (conditional_access_expression
      (member_binding_expression
        name: [
          (identifier) @call.target
          (generic_name (identifier) @call.target)
        ]
      )
    )
  ]
  arguments: (argument_list) @call.arguments
) @call.site

; Fluent construction: new Builder().Method(args).
; The receiver is captured from the constructed type rather than from a
; variable, because here the type is written at the call site. That keeps the
; site on the resolver's receiver-names-a-class path, which only binds when
; that class declares the method, instead of the bare-name pool.
(invocation_expression
  function: (member_access_expression
    expression: (object_creation_expression
      type: [
        (identifier) @call.receiver
        (generic_name (identifier) @call.receiver)
      ]
    )
    name: [
      (identifier) @call.target
      (generic_name (identifier) @call.target)
    ]
  )
  arguments: (argument_list) @call.arguments
) @call.site

; Constructor: new ClassName(args) and new ClassName<T>(args)
(object_creation_expression
  type: [
    (identifier) @call.target
    (generic_name (identifier) @call.target)
  ]
  arguments: (argument_list) @call.arguments
) @call.site

; Constructor with only an object initializer: new ClassName { A = 1 }.
; There is no argument list, so the parser records zero arguments.
(object_creation_expression
  type: [
    (identifier) @call.target
    (generic_name (identifier) @call.target)
  ]
  !arguments
) @call.site

; Constructor of a qualified type: new Outer.Inner(args), new Ns.Type { .. }.
; The last segment is the target and the qualifier its receiver, as for a
; member call. Target-typed new() names no type and is left out.
(object_creation_expression
  type: (qualified_name
    qualifier: (_) @call.receiver
    name: [
      (identifier) @call.target
      (generic_name (identifier) @call.target)
    ]
  )
  arguments: (argument_list)? @call.arguments
) @call.site

; ---------------------------------------------------------------------------
; Parameter type references
;
; Captures the type node of every parameter inside a constructor, method,
; or delegate signature so the graph builder can emit a "type_use" edge
; from the containing file to the file declaring the type. This is the
; backbone of DI-heavy resolution in C# / .NET — without it, classes that
; exist only to be injected as ctor parameters read as orphans.
; ---------------------------------------------------------------------------

(constructor_declaration
  parameters: (parameter_list
    (parameter
      type: (_) @param.type)))

(method_declaration
  parameters: (parameter_list
    (parameter
      type: (_) @param.type)))

(delegate_declaration
  parameters: (parameter_list
    (parameter
      type: (_) @param.type)))

; Primary constructors on records (C# 9+): `record Foo(IBar bar)`.
; tree-sitter-c-sharp 0.23 exposes the parameter list as an unnamed
; child of record_declaration rather than a named field, so we omit
; the `parameters:` field anchor that constructor_declaration uses.
(record_declaration
  (parameter_list
    (parameter
      type: (_) @param.type)))

; Generic type arguments are type uses even when they occur on an invocation
; rather than in a declaration, e.g. `services.AddScoped<IService, Service>()`.
; The pattern is global so nested arguments are captured recursively by their
; own `type_argument_list` node.
(type_argument_list
  (_) @param.type)

; `typeof(Service)` is an explicit type reference with an unambiguous type
; field, so it uses the same extraction and resolution path.
(typeof_expression
  type: (_) @param.type)

; ---------------------------------------------------------------------------
; Type mentions: every other position that names a type, read unfiltered by the
; C# extractor in lang_helpers/type_heads.py into ``ParsedFile.type_mentions``.
; No edge comes from these. ``@type.param`` is a type parameter the file
; declares, ``@type.head`` the first name of a member path (``HttpContext`` in
; ``HttpContext.Current.Request``), ``@type.var`` a name a body declares.
; ---------------------------------------------------------------------------
(_ type: (_) @type.mention)
(_ returns: (_) @type.mention)
(as_expression right: (_) @type.mention)
(base_list (_) @type.mention)
(attribute name: (_) @type.mention)
(explicit_interface_specifier (_) @type.mention)
(constant_pattern (identifier) @type.mention)
(type_parameter name: (identifier) @type.param)
(member_access_expression expression: [(identifier) (alias_qualified_name)] @type.head)
(variable_declarator name: (identifier) @type.var)
; ``var (a, b)``: tuple_pattern before tree-sitter-c-sharp 0.25, which removed
; the node and reads the names as a parenthesized_variable_designation.
(tuple_pattern name: (identifier) @type.var)
(parenthesized_variable_designation (identifier) @type.var)
(parameter name: (identifier) @type.var)
(implicit_parameter) @type.var
(foreach_statement left: (identifier) @type.var)
(declaration_pattern name: (identifier) @type.var)
(recursive_pattern name: (identifier) @type.var)
(declaration_expression name: (identifier) @type.var)
(catch_declaration name: (identifier) @type.var)
(from_clause name: (identifier) @type.var)
(let_clause . (identifier) @type.var)
(join_clause . (identifier) @type.var)
(join_into_clause (identifier) @type.var)
(query_expression (identifier) @type.var)
(local_function_statement name: (identifier) @type.var)
