"""Which languages can name and call each other's code in one build."""

from __future__ import annotations

#: A C header in C++ or Objective-C, a TypeScript module in JavaScript or a component
#: file, a Java class in Kotlin or Scala on the same JVM classpath, a C# service in a
#: Razor page, an Objective-C class in Swift, a C++ object registered for QML.
_CALLING_FAMILY: dict[str, str] = {
    "c": "cpp",
    "objectivec": "cpp",
    "swift": "cpp",
    "qml": "cpp",
    "kotlin": "java",
    "scala": "java",
    "clojure": "java",
    "razor": "csharp",
    "vbnet": "csharp",
    "fsharp": "csharp",
    "javascript": "typescript",
    "vue": "typescript",
    "svelte": "typescript",
    "astro": "typescript",
    "arkts": "typescript",
}


def calling_family(language: str) -> str:
    """The family of *language*, the language itself where it is on its own."""
    return _CALLING_FAMILY.get(language, language)
