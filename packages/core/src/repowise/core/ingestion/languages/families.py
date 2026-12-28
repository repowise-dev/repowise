"""Which languages can name and call each other's code in one build."""

from __future__ import annotations

from functools import cache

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

#: Languages whose prototypes and bodies pair member by member, and whose
#: ``static`` (or anonymous-namespace) symbols no other translation unit sees.
C_LINKAGE_LANGUAGES = ("c", "cpp", "objectivec")

#: Pairs of two families where the first calls the second and never the reverse: a Kotlin
#: Multiplatform module is a framework to Swift and Objective-C.
_ALSO_CALLS = frozenset({("swift", "kotlin"), ("objectivec", "kotlin")})


def calling_family(language: str) -> str:
    """The family of *language*, the language itself where it is on its own."""
    return _CALLING_FAMILY.get(language, language)


@cache
def called_groups(caller: str) -> tuple[str, ...]:
    """What code in language *caller* can call: its family, then single languages."""
    return (calling_family(caller), *sorted(to for by, to in _ALSO_CALLS if by == caller))


@cache
def groups_of(callee: str) -> tuple[str, ...]:
    """The groups of :func:`called_groups` a file in language *callee* is in."""
    return tuple(dict.fromkeys((calling_family(callee), callee)))


@cache
def can_call(caller: str, callee: str) -> bool:
    """Whether code in language *caller* can name what a *callee* file declares."""
    return not set(called_groups(caller)).isdisjoint(groups_of(callee))
