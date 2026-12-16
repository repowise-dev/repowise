# repowise-grammars

Prebuilt tree-sitter grammars for [repowise](https://github.com/repowise-dev/repowise):
COBOL, Apex, Perl, Tcl, SOQL and SOSL. repowise depends on this package, so
an install from PyPI or an internal mirror gets these grammars from a wheel and
downloads nothing while it runs.

Platform wheels exist for Linux (x86_64, aarch64, glibc 2.34 or newer), macOS
15 or newer (x86_64, arm64) and Windows (x86_64, arm64). Elsewhere pip installs
the `py3-none-any` wheel, which holds no libraries, and repowise downloads the
grammars on first use. Stage them for an
offline machine with `repowise grammars fetch DIR` and `REPOWISE_GRAMMAR_DIR`.

The libraries are repackaged unchanged from the
[tree-sitter-language-pack](https://github.com/xberg-io/tree-sitter-language-pack)
release bundles. The grammars and the pack are MIT licensed. See `LICENSE`.
