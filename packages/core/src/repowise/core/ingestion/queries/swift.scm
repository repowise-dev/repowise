; =============================================================================
; repowise — Swift symbol and import queries. Calls are read by parser/flow/swift.py
; tree-sitter-swift
; =============================================================================

; ---------------------------------------------------------------------------
; Symbols — with modifiers (priority: these come first so dedup keeps them)
; ---------------------------------------------------------------------------

(function_declaration
  (modifiers) @symbol.modifiers
  (simple_identifier) @symbol.name
) @symbol.def

; ---------------------------------------------------------------------------
; Symbols — without modifiers (fallback)
; ---------------------------------------------------------------------------

; class/struct/enum all use class_declaration
(class_declaration
  (type_identifier) @symbol.name
) @symbol.def

; extension Foo: Protocol: name is nested under user_type.
; The `.` anchor is load-bearing. A qualified `extension Ns.Type: P {}`
; parses as one flat user_type holding two type_identifier children, and an
; unanchored capture matches both, so the qualifier is recorded as a symbol
; and as a conformance parent of its own. Anchor to the last child so only
; the trailing identifier is the name. Single-identifier user_types are
; unaffected.
(class_declaration
  (user_type
    (type_identifier) @symbol.name
    .
  )
) @symbol.def

(protocol_declaration
  (type_identifier) @symbol.name
) @symbol.def

(function_declaration
  (simple_identifier) @symbol.name
) @symbol.def

(property_declaration
  (pattern
    (simple_identifier) @symbol.name
  )
) @symbol.def

; Protocol method declarations
(protocol_function_declaration
  (simple_identifier) @symbol.name
) @symbol.def

; Swift subscript (Q6) — capture the `subscript` keyword as the name
(subscript_declaration
  "subscript" @symbol.name
) @symbol.def

; Initialisers and deinitialisers have no name of their own; the keyword is
; the name, as for subscripts. `init?` and `init!` are the same node.
(init_declaration
  (modifiers)? @symbol.modifiers
  "init" @symbol.name
) @symbol.def

(deinit_declaration
  "deinit" @symbol.name
) @symbol.def

; typealias Id = Int
(typealias_declaration
  (modifiers)? @symbol.modifiers
  name: (type_identifier) @symbol.name
) @symbol.def

; ---------------------------------------------------------------------------
; Imports
; ---------------------------------------------------------------------------

(import_declaration
  (identifier) @import.module
) @import.statement
