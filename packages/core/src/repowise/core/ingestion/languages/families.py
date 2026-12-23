"""Which languages can name and call each other's code in one build."""

from __future__ import annotations

#: A C header in C++ or Objective-C, a TypeScript module in JavaScript or a component
#: file, a Java class in Kotlin or Scala on the same JVM classpath.
_CALLING_FAMILY: dict[str, str] = {
    "c": "cpp",
    "objectivec": "cpp",
    "kotlin": "java",
    "scala": "java",
    "javascript": "typescript",
    "vue": "typescript",
    "svelte": "typescript",
    "astro": "typescript",
    "arkts": "typescript",
}


def calling_family(language: str) -> str:
    """The family of *language*, the language itself where it is on its own."""
    return _CALLING_FAMILY.get(language, language)
