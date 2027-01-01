# Package usage

`repowise packages where <name>` lists the files that import a third-party package, with the import line, the component each file belongs to, its declared owner teams, and whether it is reachable. Packages come from the manifests the index already parses (`package.json`, `pyproject.toml`, `requirements*.txt`, `Cargo.toml`, `go.mod`, `.csproj`, `packages.config`, `pom.xml`, Gradle build scripts), and import sites come from the import graph. The same answer is served by `get_context(targets=["package:<name>"])` and `GET /api/repos/{id}/external-systems/{package}/usage`.

## What each field rests on

| Field | Basis |
|---|---|
| `mapping: declared` | The import is linked to the package's manifest declaration: the module is the declared name or starts with it (`requests.adapters`, `lodash/merge`), or it is the module a PyPI distribution is imported under (`Pillow` as `PIL`, `djangorestframework` as `rest_framework`). Each entry in `modules` carries its own mapping. |
| `mapping: inferred` | No declaration is linked. The module only starts with the name asked for, or with the module a PyPI distribution is imported under (asking for `pillow` finds `PIL`). |
| `line` | The first import statement in the file that names the module. Absent when none matches. |
| `owners` | Declared teams only: the catalog `spec.owner` and CODEOWNERS teams. Individual owners and bare `@name` handles (`unresolved`) are counted in `owner_counts` and never named. |
| `reachability` | `reachable`: an entry point, a file a framework loads by convention, or an HTTP route handler's file loads it through imports or resolved dynamic loads. `unreachable`: dead-code analysis has an open `unreachable_file` finding for it. `test`: a test file. `unknown`: neither, since a framework, script or reflection may still load it. |

## Export and import

`repowise packages export --format cyclonedx` writes a CycloneDX 1.6 JSON document: one `library` component per declared package (spellings of the same package, such as `PyYAML` and `pyyaml`, merge), with `evidence.occurrences` (`location`, `line`, `symbol`, `additionalContext`) for each declared import site. It records where packages are used and is not an SBOM. It has no hashes, licenses, transitive dependencies or resolved versions. The manifest's version specifier is kept as the `repowise:declared_version` property.

`repowise packages import <file>` reads a Syft JSON, SPDX 2.x JSON, CycloneDX JSON or OSV JSON file you supply (a record, a list of records, or OSV-Scanner output) and joins its packages to usage by name, and by ecosystem when the file gives one. Repowise never fetches advisory feeds. Each advisory keeps its severity, the affected symbols the record names, and its fixed versions. A record with no severity of its own (a Go vulndb record never has one) takes the highest CVSS score, else the highest label, of the records it names as aliases elsewhere in the same file, so a list of OSV records that includes the CVE records gets Go advisories rated. A record's own GHSA label still outranks an alias's score. A Go module's fix is written with its `v` (`v0.64.0`, ready for `go get`); the Go standard library's stays `1.27.5`. For raw OSV records, affected ranges are checked against each version the manifests pin exactly, and an advisory stays undecided (`affected: null`) when the manifest declares a range. Versions order by their ecosystem's own rules: PEP 440 for PyPI, SemVer for npm and Cargo, Go module versions, Maven's version order (`2.0.0.M1 < 2.0.0.RC1 < 2.0.0.RELEASE`) and NuGet's four-part SemVer. A pin is `==1.2.3` or a bare version in Poetry and Pipenv tables, `1.2.3` or `=1.2.3` for npm, `=1.2.3` for Cargo, and `[1.2.3]` or a bare `1.2.3` in a NuGet project or a `pom.xml`. Gradle resolves to the highest version any dependency path asks for, so a Gradle version is a minimum and stays undecided, like a `go.mod` requirement. Each import replaces the previous one, unless the file names no package. In a CycloneDX file with a `vulnerabilities` section, each vulnerability lands on the components its `affects` refs name, with its ratings and equivalent ids. One whose `analysis.state` is `not_affected`, `false_positive` or `resolved` is left out and counted. One that names no component in the file is kept under the purl or ref it gives. Such an advisory carries no fixed version, since CycloneDX gives the fix as prose, and no range, so `packages check` on another version stays undecided. A Syft, SPDX or CycloneDX file without vulnerabilities only lists packages. It is joined to usage, but nothing is checked against it, and `packages import` says so (`judges: false` in JSON). A plugin can register another `advisory-source` (selected with `REPOWISE_SEAM_ADVISORY_SOURCE`), which receives the repository's declared packages.

A NuGet version comes from the project or, with central package management, from the nearest `Directory.Packages.props`. It stays unknown when a property or a condition leaves it open.

## Advisories and tiers

`repowise packages vulns` lists each stored advisory the version in use is not proven clear of, with one tier, strongest first:

| Tier | Meaning |
|---|---|
| `package_called` | A function production code reaches makes a proven call into the package, at the call site shown. Python and Java code. |
| `imported` | Shipping code imports the package. No call into it is claimed. JavaScript, TypeScript, Go, Kotlin and C# stop here. |
| `unknown` | No shipping import was found. The package may still come through another dependency, or under an import name the index does not link to it, so it ranks with `imported`, never below it. |

What each tier rests on:

- **Production roots:** entry points, files a framework loads by convention, the functions serving stored HTTP routes, and CLI commands, kept only in production code (`code_origin`). Reach walks the reliable call graph from them.
- **Calls into a package:** in Python, a call bound to the package by an import in the caller's file (`from x import y; y()`, `import x; x.y()`). Method calls on a value of a package type are not recorded, so such an advisory stays at `imported`. In Java, a construction, a static call or a call on a variable whose declared type a single-type import names, when that import links to a declared Maven artifact. Imports, annotations and types named without a call are never call evidence. A call counts for every version of the package the repo declares, whichever module makes it, and a call on one of its interfaces counts even when the object is the repo's own class.
- **Placeholder versions:** a version a scanner copied from a template (`@project.version@`, `${spring.version}`) counts as no version, so its advisories stay undecided unless a manifest pins the package.
- **No discounting:** Repowise never says a vulnerable package is unused or test-only, and makes no claim about which function inside a package an advisory affects.

`--fail-on TIER` (default `package_called`) exits 1 when an advisory sits at that tier or stronger, for CI (`imported` also counts `unknown`). It exits 2 when nothing was checked: no document was imported, or the imported one only lists packages. `--format sarif` writes one result per advisory at its first site, for code scanning. An advisory with no import site has no line to point at, so it is left out: the command says how many on stderr, the run's `properties` hold the same number as `advisoriesSkipped`, and `--format json` lists them.

`repowise packages check pypi:requests@2.31.0` answers from the stored document before a package is added: `has_advisories` (with the fix above that version), `ok` (the document names the package and no advisory covers the version), or `unknown_no_source` (no document, one that only lists packages, or one that does not name the package). Repowise does not look the package up anywhere, but an `advisory-source` plugin can supply a feed.

Agents get the same answers. `get_context(targets=["package:pypi:requests"])` adds `advisories` (up to 5: id, tier, severity, fix, sites) to the card, and `package:pypi:requests@2.31.0` adds a `check`, answered even when no document names the package (`unknown_no_source`). `get_risk` adds one `advisory_call` line to a file holding a `package_called` call site. Without a version asked for, a package or file with no stored advisory gets no new key.

In the web UI, the Dependencies view lists a package's advisories, with their tier, in its inspector, read from `GET /api/repos/{id}/external-systems/{package}/advisories` (`imported: false` when no document was imported, or it only lists packages).
