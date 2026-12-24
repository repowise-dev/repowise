"""Which languages can name and call each other's code in one build."""

from __future__ import annotations

#: A C header in C++ or Objective-C, a TypeScript module in JavaScript or a component
#: file, a Java class in Kotlin or Scala on the same JVM classpath, a C# service in a
#: Razor page, an Objective-C class in Swift.
_CALLING_FAMILY: dict[str, str] = {
    "c": "cpp",
    "objectivec": "cpp",
    "swift": "cpp",
    "kotlin": "java",
    "scala": "java",
    "razor": "csharp",
    "vbnet": "csharp",
    "fsharp": "csharp",
    "javascript": "typescript",
    "vue": "typescript",
    "svelte": "typescript",
    "astro": "typescript",
    "arkts": "typescript",
}

#: Pairs of two families where the first calls the second and never the reverse: a Kotlin
#: Multiplatform module is a framework to Swift and Objective-C.
_ALSO_CALLS = frozenset({("swift", "kotlin"), ("objectivec", "kotlin")})


def calling_family(language: str) -> str:
    """The family of *language*, the language itself where it is on its own."""
    return _CALLING_FAMILY.get(language, language)


def can_call(caller: str, callee: str) -> bool:
    """Whether code in language *caller* can name what a *callee* file declares."""
    return calling_family(caller) == calling_family(callee) or (caller, callee) in _ALSO_CALLS
