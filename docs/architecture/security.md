# Security signals internals

Contributor reference for the security layer. For what users see and how to read
findings, start with [layers/SECURITY.md](../layers/SECURITY.md). The scanner
lives in `packages/core/src/repowise/core/analysis/security_scan.py` and the CI
gate in `packages/core/src/repowise/core/analysis/security_gate.py`.

## Matching rules

Each kind matches over one view of the source. The view decides whether a
comment or a quoted string can fire it.

| Rule | Detail |
|---|---|
| Python `eval` and `exec` | Found by walking the AST, so a match is a real call to the builtin: a method named `eval` or `exec` (`model.eval()`, a Qt dialog's `exec()`) does not fire. Other languages use source with comments and strings masked out |
| Compiled languages | C, C++, C#, D, F#, Go, Pascal, Rust, Swift, VB.NET and Zig have no `eval` of their own, so only a free or namespace-qualified call fires there (`pybind11::eval(src)`). A member call (`coeff.eval(t)`) or a declaration (`T eval(float t)`) does not, and neither does a `weak_hash` declaration (`static Error md5(...)`), in these or a JVM language |
| Text describing code | `pickle_loads`, `os_system`, `subprocess_shell_true` and `new_function_call` match over masked source, so a comment naming the call does not fire. The keyword secret kinds need the name to be code, so `password = "..."` in a doctest or an XML comment does not fire |
| JVM languages | Java, Kotlin and Scala run source text only through a script engine, so `eval_call` fires there on a member call in a file that uses one (`javax.script`, GraalVM polyglot, BeanShell, Jython) or on a receiver named as one (`script.eval(bindings)`). A declaration does not fire, nor does another type's `eval` in a file with no script engine |
| Java and C# sinks | `concat_sql`, `exec_call`, `unsafe_deserialization` and `tls_verify_false` are read from the syntax tree ([rules](#java-and-c-sinks)), so a comment or a string quoting one does not fire |
| Vendor key shapes | Match anywhere, comments included: a real key in a comment is still a leak |
| Prose, generated and vendored files | `.md`, `.mdx`, `.rst`, `.txt` and `.adoc` files are scanned for the secret kinds only. So are generated and vendored files (a minified or webpack bundle included) and `.d.ts` declarations, since nobody in the repository wrote their calls |
| JavaScript kinds | `unsafe_inner_html`, `template_literal_sql`, `new_function_call`, `reject_unauthorized_false` and `public_env_secret` do not fire in Python files, where such a line can only be quoted text, or in compiled and JVM languages, where `new Function(...)` builds the project's own type |
| Raw source kinds | `concat_sql` (outside Java and C#), `template_literal_sql` and `unsafe_inner_html` run on raw source, comments included |
| Tagged templates | `template_literal_sql` skips a template literal with a tag before its backtick (``sql`...` ``, ``db.sql<Row>`...` ``, ``Prisma.sql`...` ``, ``prisma.$queryRaw`...` ``), since the tag receives the values apart from the text and an SQL tag binds them. `String.raw` joins them back into text, so it still fires, as does a keyword such as `return` before the backtick |
| Code-start kinds | `fstring_sql` and `weak_hash` need their match to start in code, so a comment or a fixture string quoting one does not fire |

### Java and C# sinks

`sinks.py` holds the rules and `sink_specs.py` the syntax and library names of
each language. A file is parsed only when its text names a sink or builds
SQL. Built SQL is reported on the lines that put the value in, not on the call
that sends it, so an ignore marker goes there.

| Kind | Fires on | Stays silent on |
|---|---|---|
| `concat_sql` | A statement handed to JDBC, Spring JDBC, JPA, Hibernate, ADO.NET, Dapper or EF Core's `*Raw` methods whose text has a string value in a value's place: quoted, or after a comparison. A local grown with `+=` is followed | Constants, numbers, dates and enum values, `?` and `@name` parameters, a table or column name, a value passed through an escape function, EF Core's interpolated methods |
| `exec_call` | `sh -c`, `cmd /c` or `powershell -Command` with text that holds a value, and Java's `Runtime.exec` with one built command line | A constant command, a program with separate arguments, a command the file does not show |
| `unsafe_deserialization` | `new ObjectInputStream(...)`, and `Deserialize` on `BinaryFormatter`, `SoapFormatter`, `NetDataContractSerializer`, `LosFormatter` or `ObjectStateFormatter` | A type filter or binder, a subclass written in place, a method that also writes the object, a bundled resource |
| `tls_verify_false` | A lambda, method or class that accepts every certificate or host name, or a library constant that does | A check with any condition in it, or one the file does not show |

### Placeholders

A keyword secret value is skipped when it is elided or templated (`...`,
`<your key>`, `xxx`, `example`, `placeholder`, `dummy`, `fake`, `redacted`,
`changeme`, `{{ }}`, `${}`, a Salesforce `{!merge.field}`, a whole-value `$ENV_NAME`, a XAML `{Binding ...}` markup extension), a message sentence of three or more plain words, a regular expression, shorter than eight characters, a short single-case
word, or a snake_case key name. A value a vendor kind already reports is not
reported twice.

A keyword secret whose value names something is skipped too, in any language:

- A settings path or an identifier made of joined words (`"db.password"`,
  `".data-api"`, `"logout+jwt"`) or a namespaced class
  (`"App\\Query\\Token"`). For a password only a path that ends in the
  setting's name counts, since `correct.horse` can be one.
- A value that repeats the words of the constant it is assigned to
  (`INVALID_PASSWORD = "invalidPasswordMessage"`, `AuthToken = "Twilio.AuthToken"`).
- A URI or URN made of words, with no random part and no credentials.
- A query parameter (`"&client_secret="`), the output of a command (`$(...)`) and
  the character set of a generator.
- A message of six or more words, two of them grammar words (`the`, `or`) or format
  slots. A first word that says what went wrong (`unknown`, `missing`) counts as
  one of the two. Bracketed text such as `[link removed]` or `[GTM_ID]` is skipped too.
- An SQL statement (`UPDATE users SET password = $1`), unless it holds a quoted
  value of its own.
- A value filled in later: a format slot (`"api.%s.access"`, `"{api_token}"`), a
  build marker (`#version#`), a Razor expression (`@Model.Token`), a translation
  lookup (`$t('key')`) or a CSS variable (`var(--accent)`).

When the value reads as a name but could be a weak credential, the finding stays
and rates `low`. The evidence is the assigned name as much as the value, so
`PASSWORD = "correctHorseBattery"` stays `high`.

A shell or CI variable anywhere in the value counts as filled in when it runs
(`"Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN"`, `"$TOKEN_URL&audience=sts"`,
`"$api_token"`) when what is left around it is words and runs of five or fewer
characters. The `$` must open a word and the name must be one case, so a
password holding a `$` (`pa$$w0rd`, `s3cr$tK3y9`) and a key beside a variable
are still reported.

A vendor-shaped value is skipped when its random part, after the vendor's fixed
prefix, is written by hand. That covers a placeholder word (`test`, `mock`,
`invalid`, `fake`, `dummy`, `example`, `xxx`), one character repeated six
times, a counting run of six (`123456`, `abcdef`), lowercase letters only, or
too few distinct characters for its length. An issued key is random over its
alphabet, so none of these happens to one at any useful rate. A real-format key
in a test, docs page or sample is `med` (see below).

## Baseline keys

A baseline entry is keyed on file, kind and masked line, so it survives line
shifts. Vendor shapes also key on a one-way hash of the matched text, so a new key
on an identical line is a new finding. Keyword kinds carry no hash, because a
short password could be guessed back from its hash.

The same key names a finding in `.repowise/security-dismissals.yaml`, in the
stored scan and in the history scan, so a dismissal made from `security check`
output matches everywhere. A dismissal survives code moving within its file. It
stops matching when the flagged line's visible text changes, when a vendor key's
value changes, or when the file is renamed, and each of those is a finding to
look at again. One matcher applies dismissals on every surface, and it reads
expiry on each run.

## Line verification

A stored line number goes stale as the file moves on, so each served finding is
re-checked against the live file using its stored snippet:

| `line_verified` | `line_number` | Meaning |
|---|---|---|
| `true` | a line | The snippet is on that line (possibly after correction) |
| `false` | a line | The snippet occurs more than once, so the line is a guess |
| `false` | `null` | The snippet is gone, so the finding is stale |

When the file cannot be read, the stored line is returned unverified.

Snippets are stored trimmed to 120 characters with every credential value masked
to its first four characters and `****`. The raw value is never stored. The REST
route, `get_risk` and every `check` format give a credential's kind and location
only, never its snippet.

## Precision checks

The five JS/TS kinds are hand-checked on a 17-repository, 1,109-file corpus, with
their rules at their current strictness: `unsafe_inner_html` fires 4 times,
`template_literal_sql` hits are 2 of 2 real, `public_env_secret` hits are 3 of 3
real, and `new_function_call` and `reject_unauthorized_false` do not fire.
`unsafe_inner_html` ships at `med` because it cannot tell a name pointing at a
pinned constant from a dynamic value.

## Severity exceptions

Severity is fixed per kind, with these exceptions, which the user page
summarises.

- **Test, docs and sample material** is decided by the file's code origin, so
  an Apex `@IsTest` class counts wherever it sits, and by the line in Rust,
  where `#[cfg(test)]` code or a `#[test]` function sits beside the code it
  tests. A finding there, in a
  Markdown, reStructuredText or AsciiDoc page, or under a
  directory named `test`, `tests`, `__tests__`, `__test__`, `fixtures`,
  `__fixtures__`, `spec`, `specs`, `mock`, `mocks`, `__mocks__`, `example` or
  `examples`, is recorded at `low`, as is a key file named as a test or demo
  key (`test-auth-1.key.pem`, `example.com-key.pem`). For secrets this covers
  only the heuristic kinds (`hardcoded_password`, `hardcoded_secret`,
  `git_url_credentials`, `private_key_pem`).
- **Provider key formats in tests, docs and samples.** A provider key format
  (`aws_access_key`, `github_token`, `stripe_key` and the other vendor shapes)
  is `med` when the file's code origin is `test` or `docs_example`, or the line
  is Rust test code: such a value
  is usually a fake shaped like a real key, so it is listed without failing a
  gate at the default `high`. No folder name decides, so a key in a root
  README or a bare `fixtures/` folder keeps its severity, as it does in every
  other origin. A Stripe test-mode key is `low` wherever it sits (see below).
- **Heuristic secrets in someone else's text.** The heuristic kinds are `low` in
  vendored and generated code. A keyword secret is also `low` in data code and
  in a JSON, JSONL, NDJSON, CSV, TSV or `.txt` file, which holds records, not
  code. A PEM key there keeps its severity: in a JSON file that is a service
  account's key file.
- **Scripts, tools, build files, benchmarks and migrations.** A non-secret
  finding there is `low`. A secret keeps its severity.
- **Keys named as fakes.** A PEM key is `low` when the name it is assigned to says
  `fake`, `dummy`, `mock`, `example` or `sample`.
- **Constant commands.** An `exec_call` through `child_process` whose command is
  one literal (`execSync("git status")`) is `low`, unless the shell fills in a
  part of it (`$USER`).
- **Values that may be a name.** A keyword secret made of words is `low` when the
  words repeat its own name or name a credential
  (`API_TOKEN = "productionAccessKey"`), or when its name says it holds an
  identifier (`CLAIM_TOKEN`, `OPTION_PASSWORD`).
- **Public client keys and test-mode keys.** A keyword secret or a
  `public_env_secret` whose value is a key a vendor issues for client code is
  `low`: a PostHog project key (`phc_`), a publishable Stripe key (`pk_live_`,
  `pk_test_`), a Mapbox public token (`pk.eyJ`), a Supabase anon key (a JWT
  Supabase issued whose `role` claim is `anon`) and a reCAPTCHA site key (`6L`
  plus 38 characters) assigned to a name that says `captcha` and has no
  `secret`, `priv` or `server` in it, since the secret key has the same shape. A Stripe test-mode key
  (`sk_test_`, `rk_test_`) is `low` too: it opens test data only. A Chrome extension manifest's `"key"`
  is the extension's public key and never fires.
- **Gradle signing blocks.** The password is `low` when its `storeFile` is a
  keystore committed to the repository (on disk and not gitignored).
- **Client-side Google API keys.** A `google_api_key` is `low` in a Firebase
  config (`firebase_options.dart`, `google-services.json`,
  `GoogleService-Info.plist`, or a web config with two of `authDomain`,
  `projectId`, `storageBucket`, `messagingSenderId` and `measurementId` near
  the key), in mobile or page source (Dart, Kotlin, Swift, Objective-C, HTML,
  an Android resource file, any file under `android/` or `ios/`) or in a Maps
  JavaScript URL. Such a key ships to every user of the app by design, so
  restrict it by app or referrer rather than rotating it.

## Per-kind match details

| Kind | Detail beyond the user table |
|---|---|
| `eval_call` | Includes a receiver chain (`vm.eval(`). In Python only the builtin. In compiled languages only a free or namespace-qualified call, in JVM languages only a script engine's |
| `exec_call` | The Python builtin only. Outside Python, only a call through a name bound to `child_process` (`exec`, `execSync`). `execFile` runs no shell and does not fire |
| `hardcoded_password`, `hardcoded_secret` | The type a declaration puts between the name and the `=` may be a text type (`: str`, `: Final[str]`, `: string \| null`, `: &'static str`, Go's `token string`, VB's `As String`) or a bare `Final`. An object or dictionary entry (`token: "..."`) does not fire |
| `pickle_loads` | A round trip of an own object (`pickle.loads(pickle.dumps(x))`) does not fire |
| `subprocess_shell_true` | Also matches across lines |
| `google_api_key` | Not matched from inside a base64 run |
| `gitlab_token` | `glpat-` (classic and routable), `gldt-`, `glrt-`, `glptt-`, `gloas-`, `glimt-`, `glcbt-` and `GR1348941` runner registration tokens |
| `azure_devops_pat` | The 84-char PAT with `AZDO` at offset 76. The legacy 52-char PAT is only caught by `hardcoded_secret` |
| `git_url_credentials` | A GitHub, GitLab, Bitbucket or Azure DevOps host, or a path ending in `.git`. Database URLs, local and `example.*` hosts, `$VAR`/`${VAR}`/`%VAR%`/`<slot>` and word-like passwords do not fire |
| `private_key_pem` | Needs a base64 body line after the header (an escaped `\n` counts) |
| `public_env_secret` | Names containing `_ANON_` do not fire |
| `fstring_sql` | Fires only on a value interpolated after a comparison or `LIKE`. A table, column, fragment or placeholder list cannot be bound, so interpolating one does not fire |
| `tls_verify_false` | Only in a file that imports an HTTP client library (`requests`, `httpx`, `aiohttp`, `urllib3`, boto3). A call through a plain name must go through that import or a value built from it |
| `weak_hash` | A call (`hashlib.md5(`), a type (`MD5.Create()`) or the algorithm named to a hashing call (`createHash("sha1")`) |
| `security_sensitive_symbol` | A bare `session` or `token` is usually a database session or a lexer token and does not fire |

## Other scanners' markers and `.gitleaks.toml`

Allowlist comments from other scanners (`# pragma: allowlist secret`, or
`# pragma: allowlist nextline secret` on the line above, `gitleaks:allow`,
`trufflehog:ignore`, `nosec`, `noqa: S105`/`S106`/`S107`, in `#`, `//` or `/*`
comments) exclude a secret finding from the stored scan and the gate, and it
does not appear in the gate's suppressed count. Non-secret findings on the same
line still report, and a marker inside a string does not silence anything.

From the root `.gitleaks.toml` the scanner reads the `paths` of `[allowlist]`
and `[[allowlists]]` as gitleaks matches them, plus gitleaks' default allowlist
paths under `[extend] useDefault = true`. Entries scoped by `targetRules`, or by
`condition = "AND"` with `regexes`, `stopwords` or `commits`, are not applied.
The file is read from the checked-out tree, so a change's own allowlist entries
apply to it.
