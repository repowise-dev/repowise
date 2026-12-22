"""The one owner of the method names every Java class or enum has from the JDK."""

from __future__ import annotations

#: The methods of ``java.lang.Object``, which every class inherits.
OBJECT_METHODS: frozenset[str] = frozenset(
    {
        "clone",
        "equals",
        "finalize",
        "getClass",
        "hashCode",
        "notify",
        "notifyAll",
        "toString",
        "wait",
    }
)

#: The methods every enum has: those of ``java.lang.Enum`` and the implicit ``values`` (JLS 8.9.3).
ENUM_METHODS: frozenset[str] = OBJECT_METHODS | {
    "compareTo",
    "describeConstable",
    "getDeclaringClass",
    "name",
    "ordinal",
    "valueOf",
    "values",
}

#: Two JDK interfaces that declare no method.
MARKER_INTERFACES: frozenset[str] = frozenset({"java.io.Serializable", "java.lang.Cloneable"})
