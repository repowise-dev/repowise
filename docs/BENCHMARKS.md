# Benchmarks

Repowise reads a codebase once, on your machine, and gives developers and their
AI coding agents the answers they would otherwise dig for. Measured on public
code, against answer keys we did not write, with every sample published in
**[repowise-bench](https://github.com/repowise-dev/repowise-bench)**.

| Result | What it means |
|---|---|
| **Up to 99% fewer files opened** | Sonnet 4.6 went from 3.28 files per question to 0.00, wrote 51% less, answered 47% faster and made 28% fewer tool calls, with 71 of 72 answers right. Every model we tested opened fewer files, and Opus 5.5 kept all 48 answers right. [Details](#per-model-agent-loop) |
| **31.6% less output** | Side by side with four other context tools, repowise saved the agent the most work: 3.8 tool calls instead of 7.2. [Details](#2-what-changes-in-a-real-agent-loop) |
| **53% fewer input tokens** | On CodeScaleBench's heavy "understand" tasks over large repositories, Haiku 4.5 with repowise docs and semantic search made 42% fewer file reads and 2.5 shell searches instead of 27.9, at 33% lower cost and the same accuracy. [Details](#codescalebench) |
| **88% of the right files** | Found in one call for a real bug fix, on cases sealed until the final run. The next tool finds 61%. [Details](#1-finding-the-right-files) |
| **2.3x the later bugs** | Its health score finds 2.3 times as many files that later need bug fixes as CodeScene, in the same review budget, across 21 projects. [Details](#5-code-health-predicts-defects) |
| **0 wrong joins of measured time** | Route latency, profiles and production SQL join the exact function that ran them, 0 wrong on every gate. On Repowise's own code, measured runs led to fixes that read faster, `repowise health` 1.7x and a production query about 6x. [Details](#performance-evidence) |
| **Up to 99.5% less noise** | Test, install and git output trimmed before the agent reads it, with every error line kept. [Details](#4-command-output-compression) |
| **15 million lines on a laptop** | dotnet/runtime indexed on one laptop with no API key, building the map with 10x less memory than the next tool. [Details](#scale) |

Also measured: **99%** of the call links it draws are correct, the median across
ten languages checked against compilers and language analyzers
([by language](#accuracy-by-language)), and **97.5%**
correct on which tests to run for a change ([tests](#test-intelligence)).

Compare it with other tools: [CodeGraph, Graphify, Serena and code-review-graph in an
agent](#2-what-changes-in-a-real-agent-loop), [their call
graphs](#call-graph-against-four-other-tools), [their features](#against-other-agent-context-tools)
and [CodeScene](#against-codescene-as-a-code-health-tool).

---

<a id="per-model-agent-loop"></a>
<a id="agent-loop"></a>

## Up to 99% fewer files opened, on every model

**What we asked.** We gave an AI coding agent 24 questions about real code, the
kind a developer asks before changing it: where something lives, how a request
flows, what breaks if a function changes. Each question ran with repowise and
without it, on five models in Claude Code, over three codebases (Python, Go and
Rust) created after every model's training cutoff.

**What we found.** Every model opened fewer files with repowise. At the current
build, Sonnet 4.6 answered in all 72 runs without opening a source file, wrote
51% less and was 47% faster. Opus 5.5 got all 48 answers right.

### Sonnet 4.6, current build

| Per question | Without repowise | With repowise | Change |
|---|---:|---:|---:|
| Files opened | 3.28 | **0.00** | **-100%** |
| Output tokens | 2,298 | **1,120** | **-51.2%** |
| Wall clock | 45 s | **24 s** | **-47.2%** |
| Tool calls | 6.5 | **4.7** | **-28%** |
| Answers right | 70 of 72 | **71 of 72** | |

### Opus 5.5

| Per question | Without repowise | With repowise | Change |
|---|---:|---:|---:|
| Files opened | 2.25 | **0.38** | **-83%** |
| Answers right | 48 of 48 | **48 of 48** | |

### Every model

| Model | Files opened | Output tokens | Tool calls | Wrote less on | Answers right, without / with |
|---|---:|---:|---:|---:|---:|
| **Sonnet 4.6** | 3.3 to **0.0** (**-100%**) | **-51.2%** | 6.5 to **4.7** | **19 of 24** | 70 / **71** of 72 |
| Sonnet 4.6, first build | 3.5 to **0.0** (**-99%**) | **-51.2%** | 7.1 to **5.3** | 18 of 24 | 70 / 67 of 72 |
| Haiku 4.5 | 3.7 to **0.3** (**-91%**) | -5.3% | 9.0 to 9.7 | 14 of 24 | 70 / 69 of 72 |
| Opus 5.5 | 2.2 to **0.4** (**-83%**) | -14.1% | 5.1 to **4.2** | **20 of 24** | 48 / **48** of 48 |
| Opus 4.8 | 2.1 to **0.4** (**-83%**) | -14.5% | 5.2 to **4.8** | 12 of 24 | 47 / 46 of 48 |
| Sonnet 5.5 | 1.5 to **0.9** (**-40%**) | -9.6% | 4.2 to **4.0** | **19 of 24** | 46 / **48** of 48 |

Files opened fall on every model, in every language and on every kind of
question. Intervals, wall clock and per-language slices are in
[How we measure](#method-agent-loop).

---

<a id="2-what-changes-in-a-real-agent-loop"></a>

## 31.6% less output, side by side with other context tools

**What we asked.** The same real questions about `django/django`, once with no
tool and once with each of five context tools. Which one saves the agent the
most work?

**What we found.** Repowise. The agent made **3.8 tool calls instead of 7.2**,
opened **3.0 files instead of 7.2** and wrote **31.6% less**, with answers just
as good. The saving grows on harder questions (34.3%), and on a small local
model it reaches **47.9% less output and 41.5% less time**.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../.github/assets/bench/agent-output-tokens-dark.svg" />
  <img src="../.github/assets/bench/agent-output-tokens.svg" alt="Output tokens an agent writes to reach an answer across 43 django questions on Codex: repowise 1,250, CodeGraph 1,383, Serena 1,550, Graphify 1,658, code-review-graph 1,710, bare agent 1,828 baseline" width="100%" />
</picture>
</div>

| Tool | Agent used it | Output tokens | vs bare agent | Tool calls | Leaner on | p |
|---|---:|---:|---:|---:|---:|---:|
| **repowise** | **44 / 44** | **1,250** | **-31.6%** | **3.8** | **37 of 44** | **<0.0001** |
| CodeGraph | 44 / 44 | 1,383 | -24.4% | 4.0 | 37 of 44 | <0.0001 |
| Serena | 43 / 43 | 1,550 | -14.8% | 10.1 | 35 of 43 | <0.0001 |
| Graphify | 43 / 43 | 1,658 | -8.9% | 7.4 | 31 of 43 | 0.003 |
| code-review-graph | 43 / 43 | 1,710 | -6.0% | 7.2 | 26 of 43 | 0.046 |
| *bare agent (control)* | 0 / 44 | 1,828 | baseline | 7.2 | n/a | n/a |

Codex (`gpt-5.6-sol`), August 2026. With `qwen3:8b` under Ollama, repowise cuts
output by 40.8% with every tool on and by 47.9% with its local tools only.
[Method](#method-side-by-side).

---

<a id="codescalebench"></a>

## 53% fewer input tokens and 33% lower cost on CodeScaleBench

**What we asked.** CodeScaleBench's "understand" tasks ask an agent to explain
real, large codebases: how PostgreSQL executes a query, how Envoy routes a
request, how a Kubernetes CRD moves through its lifecycle. The task's own
checks grade every answer. How much reading and searching does repowise save,
and does the answer stay as good?

**What we found.** On 9 heavy tasks over large repositories, Claude Code with
Haiku 4.5 and a repowise index with written docs and semantic search used
**53% fewer input tokens**, made **42% fewer file reads** and ran **2.5 shell
searches instead of 27.9**, at **33% lower cost**. Accuracy held: the
grader-fixed score went from 0.803 to 0.830 (paired delta **+0.027**, 95% CI
[-0.028, +0.082]), non-inferior at the -0.05 margin set before the run.

| Per task, 9 heavy tasks | Without repowise | Repowise, keyless | Repowise, docs + semantic search | Docs + semantic vs without |
|---|---:|---:|---:|---:|
| Input tokens incl. cache | 2.12M | 1.06M | **1.00M** | **-53%** |
| Read calls | 20.7 | 15.5 | **12.0** | **-42%** |
| Distinct files read | 16.2 | 12.3 | **9.9** | **-39%** |
| Shell searches (grep, find, ls) | 27.9 | 3.9 | **2.5** | **-91%** |
| Turns | 51.3 | 36.0 | **33.4** | **-35%** |
| Tool calls, repowise included | 54.9 | 35.0 | **32.4** | **-41%** |
| Output tokens | 15.4k | 12.3k | **11.7k** | **-24%** |
| Cost (API-equivalent) | $0.408 | $0.274 | **$0.272** | **-33%** |
| Wall time (agent) | 171 s | 159 s | **160 s** | **-7%** |
| Accuracy, grader-fixed | 0.803 | 0.882 | 0.830 | **+0.027** |

Against no repowise, cost and input tokens are lower on all 9 tasks. Docs and semantic search add
to what keyless already saves: against keyless on the same tasks, Read calls
fall a further 23% (per task -27%, 95% CI [-46%, -2%]) at the same cost.

Across all 31 understand tasks we ran, with a keyless index, the agent ran
**71% fewer shell searches** (16.6 to 4.8 per task, lower on 29 of 31), made 21%
fewer reads, used 20% fewer input tokens and cost 10% less pooled (17% less on
the median task), with accuracy level (-0.010, 95% CI [-0.068, +0.049]). Every
valid trial, 61 of 61, called repowise. [Method](#method-codescalebench).

---

<a id="1-finding-the-right-files"></a>

## 88% of the right files, in one call

**What we asked.** For a real bug, the benchmark (ContextBench) lists the files
the fix actually changed. Does the tool return them?

**What we found.** Repowise's answer tool found **88% of the needed files**. The
next best tool found 61%. Case by case it won 19 times and lost once. No AI judge
is involved, and every figure comes from 42 cases that stayed sealed until the
final run (August 2026).

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../.github/assets/bench/file-coverage-dark.svg" />
  <img src="../.github/assets/bench/file-coverage.svg" alt="File coverage on 42 sealed ContextBench instances: repowise get_answer 0.876, repowise search_codebase 0.742, CodeGraph 0.610, Graphify 0.546, code-review-graph 0.445, cocoindex 0.361" width="100%" />
</picture>
</div>

| Tool | File coverage | n | Precision | Files served |
|---|---:|---:|---:|---:|
| **repowise** (`get_answer`) | **0.876** | 42 | 0.087 | 19.2 |
| **repowise** (`search_codebase`) | **0.742** | 42 | 0.168 | 8.2 |
| CodeGraph | 0.610 | 42 | 0.093 | 14.0 |
| Graphify | 0.546 | 42 | 0.033 | 34.5 |
| code-review-graph | 0.445 | 42 | **0.240** | 5.4 |
| cocoindex | 0.361 | 41 | 0.092 | 7.1 |

Against CodeGraph, `get_answer` **won 19, lost 1, tied 22, sign test p = 0.00004**.
`search_codebase` gives the best coverage per file served. [Method](#method-retrieval).

---

<a id="5-code-health-predicts-defects"></a>
<a id="code-health-predicts-defects"></a>

## Code health that predicts bugs

**What we asked.** Do the files a health score flags turn out to be the files
that later need bug fixes? Each file was scored at a past commit, and its bug
fixes over the next six months were counted.

**What we found.** Across **21 projects, 9 languages and 2,826 files**, the score
separates buggy from clean files well (**ROC AUC 0.737**), and beats recent churn
and past bugs as predictors (DeLong p < 1e-9). Against **CodeScene** on the same
**2,770 files**, ranking by repowise finds **2.3x the later-buggy files** in the
same review budget.

| Paired test | repowise | CodeScene | |
|---|---:|---:|---|
| Recall at a 20%-of-lines review budget | **0.173** | 0.074 | p = 0.003 |
| Effort-aware ranking (Popt) | **0.607** | 0.462 | p = 0.003 |
| Defect density, size-normalized | **2.18x** | 0.56x | p = 0.003 |
| Discrimination (ROC AUC) | 0.731 | 0.705 | p = 0.054 |
| Precision at a 20%-of-lines review budget | 0.580 | **0.636** | p = 0.64 |

[Method](#method-health).

---

<a id="4-command-output-compression"></a>
<a id="command-output-compression"></a>

## Up to 99.5% less command noise

`repowise distill` trims test, install and git output before the agent reads it,
keeps every error line, and restores anything it cut with `repowise expand`.

| Command | Before | After | Saved |
|---|---:|---:|---|
| `npm ci` (1,344 packages) | full log | trimmed | **99.5%** |
| `git log -50` | 3,064 tokens | 331 | **89%** |
| `git diff` (30 commits of history) | 62,833 tokens | 8,635 | **86%** |
| `terraform plan` | full log | trimmed | **80.2%** |
| `pytest -q` (11 failures) | 3,374 tokens | 1,317 | **61%**, all 11 `FAILED` lines kept |

The median saving on test, build and lint output is at least 60%, with no error
line lost, checked in CI on every change. Small output passes through untouched.
Guide: [docs/agent/DISTILL.md](agent/DISTILL.md).

---

<a id="by-language"></a>
<a id="accuracy-by-language"></a>

## Call graph accuracy by language

When repowise says "function A calls function B", the language's own compiler or
analyzer checks it. **Precision** is the share of our links that are right.
**Recall** is the share of real calls we link.

**99% of the links are correct**, the median across these ten languages. Measured
on 23 December 2026 on the main branch, which ships as 0.66. It resolves calls by
type in C#, TypeScript, JavaScript, Python, Rust, Kotlin and PHP.

| Language | Checked against | Precision / recall | On held-out repositories |
|---|---|---:|---|
| Go | Go compiler | 1.000 / 0.973 | included |
| PHP | PHPStan | 1.000 / 0.999 | monica 1.000 / 0.997, wallabag 1.000 / 0.980 |
| C# | Roslyn | 0.999 / 0.985 | 0.999 / 0.991 and 0.998 / 0.958 |
| TypeScript, JavaScript | `tsc` | 0.997 / 0.948 | not run on the final version |
| Python | jedi | 0.996 / 0.983 | 1.000 / 0.971, 4 repositories |
| Kotlin | Kotlin K2 compiler | 0.993 / 0.963 | ktlint 0.957 / 0.939 \* |
| C | clang | 0.989 / 0.963 | tmux 0.959 / 0.959. git is in the pooled number |
| Rust | rust-analyzer | 0.988 / 0.976 | starship 0.973 / 0.979, lldap 0.994 / 0.947 |
| Java | javac | 0.979 / 0.924 | not run on this answer key |
| C++ | clang | 0.956 / 0.790 | not run on this answer key |

Medians over the repositories the rules were developed on. PHP is one repository,
and C and C++ are pooled over all links. Held-out repositories were never used to
pick a rule. The keys judge calls written in the code, not reflection or calls by
string name.

\* ktlint's key leaves out safe calls (`x?.f()`), which count as wrong links here.

### Release 0.65, repository by repository

On 0.65, median precision is **0.963** at **0.844** recall, across the 39
compiler-checked repositories in 10 languages.

- Go, TypeScript, Dart, C and Python: **0.942 to 1.000** precision.
- Java: **0.901 to 1.000**.
- Kotlin, C#, C++ and Rust: **0.887 to 0.978**.

Held-out repositories, never used to pick a fix, sit beside the ones accuracy
work is developed against. Measured December 2026 on repowise 0.65.

| Language | Repository | Set | Answer key | Precision | Recall | Edges |
|---|---|---|---|---:|---:|---:|
| Go | gitleaks | dev | scip-go (Go compiler) | **1.000** | 0.991 | 1,596 |
| Go | goldmark | held out | scip-go (Go compiler) | **0.996** | 0.824 | 1,712 |
| TypeScript | zod | dev | `tsc` | **0.997** | 0.797 | 1,269 |
| TypeScript | hono | dev | `tsc` | **0.981** | 0.823 | 706 |
| Dart | pub ¹ | dev | Dart analyzer | **0.994** | 0.885 | 2,311 |
| Dart | dart_style | held out | Dart analyzer | **0.998** | 0.868 | 2,571 |
| Python | httpx | dev | jedi | **0.995** | 0.844 | 1,752 |
| Python | click | dev | jedi | **0.959** | 0.748 | 2,246 |
| Python | attrs | dev | jedi | **0.966** | 0.759 | 1,472 |
| Python | typer | held out | jedi | **0.965** | 0.850 | 2,099 |
| Python | alembic | held out | jedi | **0.991** | 0.704 | 1,319 |
| C | redis | dev | scip-clang (clang) | **0.942** | 0.835 | 32,787 |
| C | git | held out | scip-clang (clang) | **0.975** | 0.921 | 27,797 |
| C++ | fmt | dev | scip-clang (clang) | **0.907** | 0.813 | 1,348 |
| C++ | ninja | dev | scip-clang (clang) | **0.978** | 0.964 | 1,059 |
| C++ | leveldb | dev | scip-clang (clang) | **0.963** | 0.910 | 1,861 |
| C++ | recast | dev | scip-clang (clang) | **0.962** | 0.961 | 1,765 |
| C++ | Jolt | dev | scip-clang (clang) | **0.915** | 0.802 | 12,637 |
| C++ | yaml-cpp | held out | scip-clang (clang) | **0.887** | 0.736 | 1,360 |
| C++ | jsoncpp 1.9.6 | held out | scip-clang (clang) | **0.942** | 0.797 | 1,136 |
| C++ | SFML 3.1.0 | held out | scip-clang (clang) | **0.913** | 0.860 | 6,856 |
| Java | jsoup | dev | scip-java (javac) | **0.981** | 0.954 | 4,332 |
| Java | gson | dev | scip-java (javac) | **0.966** | 0.951 | 1,760 |
| Java | eclipse-hawkbit (Spring Boot application) | dev | scip-java (javac) | **0.944** | 0.860 | 5,977 |
| Java | spring-petclinic-rest | dev | scip-java (javac) | **1.000** | 0.972 | 355 |
| Java | javapoet | held out | scip-java (javac) | **0.953** | 0.930 | 698 |
| Java | jackson-core | held out | scip-java (javac) | **0.963** | 0.936 | 4,832 |
| Java | joda-time | held out | scip-java (javac) | **0.901** | 0.884 | 8,164 |
| Kotlin | nowinandroid | dev | Kotlin K2 compiler | **0.976** | 0.816 | 643 |
| Kotlin | ktor-samples | dev | Kotlin K2 compiler | **0.977** | 0.844 | 347 |
| Kotlin | okio (JVM) | dev | Kotlin K2 compiler | **0.910** | 0.699 | 1,468 |
| C# | FluentValidation | dev | scip-dotnet (Roslyn) | **0.978** | 0.851 | 572 |
| C# | Polly (4 projects) | dev | scip-dotnet (Roslyn) | **0.919** | 0.810 | 895 |
| C# | eShopOnWeb (ASP.NET Core application) | dev | scip-dotnet (Roslyn) | **0.965** | 0.892 | 185 |
| C# | AutoMapper | held out | scip-dotnet (Roslyn) | **0.887** | 0.429 | 3,057 |
| C# | Stateless 5.21.0 | held out | scip-dotnet (Roslyn) | **0.962** | 0.674 | 595 |
| Rust | fd | dev | rust-analyzer | **0.942** | 0.691 | 233 |
| Rust | ripgrep | dev | rust-analyzer | **0.908** | 0.628 | 4,567 |
| Rust | just 1.58.0 | held out | rust-analyzer | **0.908** | 0.527 | 1,695 |
| Apex ¹ | 7 public Salesforce repositories | dev | census of literal references, 90 hand-graded edges | **90/90** | 0.999 | 40,907 |

¹ Measured October 2026.

The graph declines to guess a call it cannot prove, such as dynamic dispatch,
instead of drawing several edges where one is right. [Method](#method-graph).

---

<a id="8-the-same-question-against-an-answer-key-we-do-not-control"></a>
<a id="is-the-call-graph-correct"></a>
<a id="call-graph-against-a-compiler-five-tools"></a>

## Call graph against four other tools

The same compiler check, run on every tool: the **Go team's own call graph**
(`golang.org/x/tools`, RTA) and, on TypeScript, **`tsc`'s own resolution** of
every call site. Each cell is precision / recall.

| Cell | repowise | CodeGraph 1.5.0 | codebase-memory-mcp 0.10.8 | Graphify 0.9.31 | code-review-graph 2.3.7 |
|---|---|---|---|---|---|
| cobra (with tests) | **0.995** / 0.705 | 0.929 / 0.763 | 0.912 / 0.743 | 0.971 / 0.433 | 0.997 / 0.174 |
| gitleaks (no tests) | **0.991** / **0.971** | 0.972 / 0.920 | 0.934 / 0.967 | 0.997 / 0.886 | 0.759 / 0.026 |
| gitleaks (with tests) | **0.989** / 0.939 | 0.971 / 0.895 | 0.922 / 0.945 | 0.995 / 0.832 | 0.800 / 0.032 |
| syft (no tests) | **0.979** / 0.539 | 0.872 / 0.508 | 0.635 / 0.542 | 0.771 / 0.447 | 0.968 / 0.201 |
| syft (with tests) | **0.982** / 0.341 | 0.864 / 0.338 | 0.673 / 0.361 | 0.802 / 0.273 | 0.966 / 0.086 |
| zod (no tests) | **0.997** / **0.797** | 0.729 / 0.373 | 0.987 / 0.694 | 0.825 / 0.248 | 0.932 / 0.652 |
| hono (no tests) | **0.981** / **0.823** | 0.805 / 0.684 | 0.949 / 0.686 | 0.980 / 0.688 | 0.966 / 0.691 |

> **In all seven cells, no tool that finds as much of the call graph as we do
> gets more of it right.**

Repowise leads recall outright on both TypeScript cells and on gitleaks without
tests. [Method](#method-graph).

---

<a id="test-intelligence"></a>

## Which tests cover a change

Repowise links tests to the code they exercise from the call graph, with no
coverage run. Checked against this repository's own coverage: the whole unit
suite's line coverage, and real per-test coverage on a slice with complete
per-test attribution (37 test files, 159 production files):

| Question | Precision | Sample |
|---|---:|---|
| Which tests reach this file (whole unit suite, a function body ran) | **97.7%** | 1,515 claims |
| Which tests reach this file (per-test slice) | **95.7%** | 44 of 46 claims |
| Which tests to run for a change (per-test slice) | **97.5%** | 47 targets, all answered |

Details: [Test intelligence](layers/TEST_INTELLIGENCE.md#accuracy-and-limits).

---

<a id="performance-evidence"></a>

## Performance evidence

Repowise joins profiles, route latency and production SQL to the function that
ran them, and `repowise perf measure` checks the fix.

| Claim | Result | Sample |
|---|---|---|
| Measured time on the exact function | **0 wrong joins** on every gate, 3,061 of 3,066 routes on their handler | routes, Java and C/C++ profiles, production SQL |
| Profiles from another commit | **0 wrong** of 903 rows, against 190 of 937 without the commit check | 9 commit pairs, 5 repositories |
| Next steps | **43 of 43** right, 4 of 4 on held-out repositories | 30 profiles, 5 languages |
| `perf measure` on a busy laptop | unchanged **20 of 20** `noise`, planted 1.3x **20 of 20** `slower`, **0 false verdicts** | 20 paired sessions per case |
| Repowise's own `repowise health` | **1.7x** faster, 11.3 s to 6.6 s | 8 paired rounds with an A/A control |
| Our own production database | the query holding **53%** of database time runs **about 6x** faster | same `EXPLAIN ANALYZE` before and after |

Method and samples: [Runtime evidence](architecture/runtime-evidence.md#measured-accuracy).

---

<a id="scale"></a>

## Scale

Large public repositories, indexed end to end on one Windows laptop (31 GB RAM),
keyless (`repowise init --no-prose`), limited to 8 CPUs and 2 parse workers.
October 2026.

| Repository | Tracked files | Lines of code | First index | Peak memory | Index on disk |
|---|---:|---:|---:|---:|---:|
| dotnet/aspnetcore v8.0.31 | 15,510 | 1.5M | 20 min | 4.0 GiB | 1.4 GiB |
| elastic/elasticsearch v8.19.22 | 34,315 | 4.0M | 52 min | 7.8 GiB | 4.2 GiB |
| dotnet/runtime v8.0.31 | **58,924** | **15.0M** | **120 min** | **11.7 GiB** | 7.7 GiB |

ClickHouse (93,604 tracked files, 4.29M lines) was indexed with PostgreSQL as the
store and `--commit-limit 22000`: 62,167 files into a 756,434-edge graph, 10.6 GiB
peak memory and 3.4 GiB on disk.

The first index builds the call graph, git history, health, tests, dead code and
docs together, once. After that, each update re-analyses only what changed: on
aspnetcore, an update with no changes takes about 4 seconds.

<a id="6-indexing-time-the-row-we-lose"></a>
<a id="what-it-costs-to-run"></a>

### What it costs to run

Building the call graph, 35 repositories, five tools: 175 cells, none failed.

| Tool | Median build | Median peak memory | Fastest on |
|---|---:|---:|---:|
| **repowise** | **2.77 s** | **75 MB** | 14 of 35 |
| CodeGraph | 3.65 s | 757 MB | **16 of 35** |
| codebase-memory-mcp | 6.21 s | 1,113 MB | 5 of 35 |
| code-review-graph | 9.97 s | 361 MB | 0 |
| Graphify | 12.23 s | 860 MB | 0 |

**Memory: lowest on 35 of 35 repositories**, about 10x below CodeGraph and 5x
below the next-lowest tool, which leaves more room for the rest of a CI job.
Speed is level with CodeGraph. The full-index build times are in
[How we measure](#method-build).

---

<a id="how-it-compares-on-capability"></a>

## How it compares on capability

No single product competes with all of this, so there is no single table. Rows marked
*measured* are head-to-head numbers that link to
the sections above, with the sample sizes, the tests and every
row. Unmarked rows are capability presence, not measurements.

### Against other agent context tools

| | repowise | CodeGraph | Serena |
|---|---|---|---|
| Self-hostable, open source | ✅ AGPL-3.0 | ✅ | ✅ |
| Private repo, no cloud | ✅ | ✅ | ✅ |
| MCP tools served | 10 default + 7 opt-in | 1 | 29 |
| **Finds the gold files** *([measured](#1-finding-the-right-files), n=42 sealed)* | ✅ **0.876** | 0.610 | not in this run |
| **Output tokens vs a bare agent** *([measured](#2-what-changes-in-a-real-agent-loop), n=43)* | ✅ **-31.6%** | -24.4% | -14.8% |
| **Memory to build the graph** *([measured](#what-it-costs-to-run), 5 tools, 35 repos)* | ✅ **75 MB**, lowest on 35 of 35 | 757 MB | not measured |
| **Time to build the graph** *([measured](#what-it-costs-to-run), same run)* | **2.77s**, fastest on 14 of 35 | **3.65s**, fastest on 16 | not measured |
| **Time to build the full index, django** *([measured](#what-it-costs-to-run))* | ⚠️ **366.8s**, slowest here | ✅ **16.4s** | not measured |
| **Call-edge precision, judged by a compiler** *([measured](#8-the-same-question-against-an-answer-key-we-do-not-control), 5 tools, 7 cells)* | ✅ **nothing that finds as much gets more of it right**, 7 of 7 | lower precision in 7 | not measured |
| Generated documentation | ✅ | ❌ | ❌ |
| Proactive agent hooks | ✅ Claude + Codex | ❌ | ❌ |
| Generated `CLAUDE.md` / `AGENTS.md` | ✅ | ❌ | ❌ |
| Command-output distillation | ✅ reversible | ❌ | ❌ |
| Architectural decision records | ✅ | ❌ | ❌ |
| Multi-repo workspace intelligence | ✅ contracts, co-change, federated MCP | ❌ | ❌ |

**The two cost rows answer different questions.** Building the call graph, we are the
lightest tool measured, about ten times lighter than the next, and roughly as fast as
the fastest. Building the *whole* index, CodeGraph is **22x faster than we are**,
because by then we have also built the git-history layer, the wiki, the decisions and
the health pass. With model-written prose on, it is **135x**.

<sub>Competitors measured at CodeGraph 1.5.0, Graphify 0.9.31, Serena 1.6.2.dev0 and
code-review-graph 2.3.7 in August 2026. Repowise compiler-graded figures are repowise 0.65
(December 2026) on zod and hono and October 2026 main on the Go cells. The other
Repowise rows are from `081a59fa`, August 2026.</sub>

### Against CodeScene, as a code health tool

| | repowise | CodeScene |
|---|---|---|
| Self-hostable, open source | ✅ AGPL-3.0 | ⚠️ on-prem Docker, proprietary |
| Code health score (1-10) | ✅ 59 detectors, 22 move the health score ([how they count](layers/CODE_HEALTH.md)) | ✅ 25-30 |
| Brain Method / LCOM4 / god class | ✅ | ✅ |
| **Defects found at a 20% review budget** *([measured](#5-code-health-predicts-defects), 2,770 files)* | ✅ **0.173** | 0.074 |
| **Effort-aware ranking, Popt** *(measured, p=0.003)* | ✅ **0.607** | 0.462 |
| **Precision at that budget** *(measured)* | 0.580 | ✅ **0.636**, a shorter list |
| **Discrimination, ROC AUC** *(measured, paired)* | 0.731 | 0.705, *p=0.054, not significant* |
| Git intelligence (hotspots, ownership, co-change) | ✅ | ✅ |
| Pre-merge change-risk scoring | ✅ 0-10 + directives | ✅ |
| Concrete cross-file refactoring plans | ✅ graph-aware + blast radius | ⚠️ within-function only |
| Test-coverage intelligence | ✅ LCOV/Cobertura/Clover/JaCoCo/Go | ❌ |
| Dead code detection | ✅ | ❌ |
| Serves it to an AI agent over MCP | ✅ | ✅ |

CodeScene is the only other vendor in this category with a published empirical defect
study, which is why it is the one we ran head to head. It flags about 27 files where
we flag 132.

---

## How we measure

- **Pre-register before running**, as its own commit, so a good result cannot
  become a different question afterwards.
- **Seal a held-out set**, split before any work begins and evaluated once.
- **Show precision and recall together**, and files served beside coverage.
- **Prove a tool was running before recording a zero.**
- **Use code the models have not seen**: repositories created after every
  tested model's training cutoff.
- **Use answer keys we did not write**: compilers, published benchmarks and
  real defect history.
- **Publish output tokens, not dollars.** Prompt caching makes whichever arm runs
  first look cheaper. Output tokens are never cached.

The method end to end:
**[THE\_LOOP.md](https://github.com/repowise-dev/repowise-bench/blob/master/head-to-head/THE_LOOP.md)**.

### Words used on this page

| Term | Plain meaning |
|---|---|
| Agent | An AI coding assistant such as Claude Code, Codex or Cursor |
| Call graph | A map of which function calls which. It is how a tool can say what breaks when code changes |
| Precision | Of the things a tool reports, the share that are correct |
| Recall | Of everything that is really there, the share the tool found |
| Held out, sealed | Test cases set aside before any tuning, so they show what you will see on your own code |
| Files opened | Distinct source files the agent read while answering, by opening them or printing them in a shell |
| Output tokens | The text the agent writes while it works: its reasoning, its tool requests and its answer. A token is about three quarters of a word |
| Non-inferior | The accuracy difference's 95% interval stays above a margin fixed before the run, so the cheaper setup is shown to be no worse |
| p-value | The chance a difference this size is luck. Below 0.05 is the usual bar, and most results here are far below it |

<a id="method-agent-loop"></a>

### Per-model agent loop

- **Pre-registered.** Questions, gold answers, both setups, metrics and the
  analysis were committed before the first graded run. Six dated amendments are
  in the published pre-registration: A1 set the 24-question grid by a fixed rule,
  A2 the model order and concurrency, A3 and A4 the rows not run, A5 one gold
  regex (LEV-02 accepts `Settings::half_life` written without parentheses),
  applied to both sides for every model, and A6 the Sonnet 4.6 rerun at the
  current build.
- **Unseen code.** thruwire/foreman (Python, 16.3k lines),
  okf-memory/okf-agent-memory (Go, 27.4k) and elstongun/leviathan (Rust, 16.9k),
  at pinned commits, all created after every tested model's training cutoff.
  Asked about them with no tools, the models named 0 of 21 distinctive
  identifiers.
- **Deterministic grading, no judge.** Each question has gold regexes, each
  verified at a cited line of the code. An answer is right when every regex
  matches its final answer section.
- **Fresh sessions.** Claude Code 2.1.288 headless, model default effort, a new
  session per run, project settings only, read-only permissions, 60 turns and
  900 s per run. Which side runs first is drawn from a fixed seed.
- **The two sides.** Without: built-in tools only, no MCP server. With: the same
  built-ins plus `get_answer`, `get_context`, `search_codebase` and `get_symbol`
  from a keyless index (`repowise init --no-prose`), with `mcp.always_load: true`
  and one prompt sentence naming those tools. The first build is repowise at
  `061b2bc79`. The current build (A6) is `a5ee180fb`, with indexes rebuilt at
  that commit, three runs per side.
- **Sample.** Haiku 4.5 and Sonnet 4.6: 3 runs per side, 72 pairs. Opus 4.8,
  Sonnet 5.5 and Opus 5.5: 2 runs per side, 48 pairs (A4). 576 graded sessions
  in the first grid, plus 144 in the A6 rerun.
- **Total tokens.** Input, cache and output were also recorded. No model shows a
  significant difference in the total, and every 95% interval spans zero.
- **Rows not run.** Fable 5.1 and Opus 4.6 (subscription capacity, A4), and a
  `gpt-5.6-terra` row, whose CLI did not expose the repowise server's tools to
  the model (A3).

Change is the mean paired difference per question as a share of the
without-repowise mean, with a 95% bootstrap interval over questions.

| Model | Runs per side | Output tokens, without / with | Change [95% CI] | Wall clock (s), without / with |
|---|---:|---:|---:|---:|
| Sonnet 4.6 | 72 | 2,298 / 1,120 | -51.2% [-74.2, -29.3] | 45 / 24, -47.2% [-69.0, -26.2] |
| Sonnet 4.6, first build | 72 | 2,348 / 1,146 | -51.2% [-73.8, -29.0] | 45 / 24, -47.1% [-68.9, -25.6] |
| Haiku 4.5 | 72 | 2,907 / 2,754 | -5.3% [-15.9, +4.9] | 30 / 29 |
| Opus 5.5 | 48 | 1,617 / 1,388 | -14.1% [-22.7, -7.0] | 18 / 17 |
| Opus 4.8 | 48 | 1,676 / 1,432 | -14.5% [-42.3, +5.7] | 22 / 22 |
| Sonnet 5.5 | 48 | 1,388 / 1,254 | -9.6% [-15.5, -3.5] | 12 / 11 |

Opus 5.5 by language and by kind of question:

| Slice | Files opened, without / with | Output tokens change [95% CI] | Wrote less on | Answers right |
|---|---:|---:|---:|---:|
| Python (foreman) | 3.3 / 0.5 | **-21.1%** [-35.2, -8.8] | 7 of 8 | 16 / 16 of 16 |
| Go (okf-agent-memory) | 2.1 / 0.1 | **-14.4%** [-25.4, -4.7] | 7 of 8 | 16 / 16 of 16 |
| Rust (leviathan) | 1.4 / 0.5 | -3.5% [-11.1, +4.6] | 6 of 8 | 16 / 16 of 16 |
| Locate | 1.3 / 0.3 | **-16.2%** [-31.0, -3.1] | 7 of 9 | 18 / 18 of 18 |
| Flow | 3.3 / 0.6 | -10.6% [-23.7, +0.2] | 7 of 9 | 18 / 18 of 18 |
| Impact | 2.1 / 0.1 | **-20.5%** [-29.6, -12.4] | 6 of 6 | 12 / 12 of 12 |

Across all five models, output falls on Python (-12.5% to -53.8%) and on Go
(-8.9% to -63.2%). Every slice for every model is in
[RESULTS.md](https://github.com/repowise-dev/repowise-bench/blob/master/results/per_model_2026_11/RESULTS.md).
Raw data, every session, transcript and graded answer:
**[results/per\_model\_2026\_11](https://github.com/repowise-dev/repowise-bench/tree/master/results/per_model_2026_11)**.

<a id="method-side-by-side"></a>

### Side by side with other context tools

- **Same setup for every tool.** Same prompt, each tool's full advertised
  surface, a fresh index on the same pinned commit. Codex (`gpt-5.6-sol`),
  August 2026, the 43 questions all six arms completed. After correcting for five
  simultaneous comparisons, repowise's reduction remains clearly significant.
- **Work saved, quality unchanged.** Blind-judge scores sit within 0.04 to 0.25
  points of the bare agent on a 10-point scale, inside the 0.69-point rerun noise.
- **Local model.** `qwen3:8b` under Ollama, 15 questions: output -40.8% and wall
  clock -27.5% with every tool on; -47.9% and -41.5% with only the local tools
  (`get_answer` off), at about the same answer quality as the bare agent.
- **Claude Code** (`claude-sonnet-5`, 15 questions, one run): output down 15.9%
  (p = 0.035) when the agent calls repowise.

Raw data, every cell:
**[rung9](https://github.com/repowise-dev/repowise-bench/tree/master/results/bakeoff_2026_08/rung9)**
(Codex) and
**[rung6](https://github.com/repowise-dev/repowise-bench/tree/master/results/bakeoff_2026_08/rung6)**
(15-question runs). Per-tool setup notes:
[head-to-head](https://github.com/repowise-dev/repowise-bench/tree/master/head-to-head).

<a id="method-codescalebench"></a>

### CodeScaleBench understand tasks

- **Harness.** [CodeScaleBench](https://github.com/sourcegraph/CodeScaleBench)
  at `21f6e82`, Harbor 0.1.45, Claude Code 2.1.330 headless,
  `claude-haiku-4-5-20251001`, the task's own `instruction.md`, no tool
  restrictions in any arm. 2 trials per task per arm, paired per task.
  November 2026, repowise at `4575e7a`.
- **The arms.** Without repowise: our own run of the benchmark's baseline
  config, no MCP server. Repowise keyless: a `repowise init --no-prose` index,
  the `.claude/CLAUDE.md` that `repowise init` writes, and a preamble saying the
  agent must call repowise tools first. The full local source stays in place,
  so the agent can still grep and read everything. Repowise docs + semantic
  search: the same, plus documentation written by `gpt-6-luna`
  (`repowise generate`), OpenAI embeddings and synthesized `get_answer` replies.
  The benchmark's published Sourcegraph arm also carries a must-use preamble and
  removes the local source, so read the two as different experiments.
- **Tasks.** 31 of the 44 understand tasks. The other 13 sit in LLVM/gcc,
  Firefox, the JDK, Chromium, Android frameworks, ArangoDB with its third-party
  tree, and ClickHouse (which clones an unpinned HEAD). The 9 heavy tasks are
  postgres-query-exec-arch, envoy-request-routing-qa, cilium-project-orient,
  cilium-ebpf-fault-qa, argocd-arch-orient, grafana-platform-orient,
  django-composite-field-recover, k8s-crd-lifecycle-arch and
  camel-routing-arch: six tasks with large keyless savings in the 31-task run,
  plus argocd, k8s-crd and camel to cover more big repositories.
- **Accuracy.** Non-inferiority at a margin of -0.05 on the mean paired reward
  delta, fixed before the run, with a 95% t-interval over tasks. Raw scores are
  reported beside the grader-fixed ones.
- **Grader fixes.** Every hit was read by hand, and each fix applies to every
  arm. Three ccx-domain tasks (155, 156, 157) whose oracle drifted from the
  curator's ground-truth file are scored by file F1 against that ground
  truth. Negative checks that match correct text are reversed: envoy n2, which
  fires on "`newStream(response_decoder, ...)`"; cilium-ebpf n1 and n2, which
  ignore negation; kafka-contributor-workflow's `Maven|pom\.xml`, which matches
  any mention.
- **Cost.** API-equivalent dollars from each session's own token counts at list
  price, plus the OpenAI query-time synthesis in the docs arm ($0.0025 per
  session). Input tokens, the driver, are shown beside it.

| 31 understand tasks, keyless | Without repowise | With repowise | Pooled change | Per-task geo-mean [95% CI] | Tasks lower |
|---|---:|---:|---:|---:|---:|
| Shell searches (grep, find, ls) | 16.6 | 4.8 | **-71%** | -75% [-85%, -58%] | **29 of 31** |
| Read calls | 14.3 | 11.3 | **-21%** | -26% [-39%, -12%] | 22 of 31 |
| Distinct files read | 10.3 | 8.2 | **-20%** | -22% [-34%, -8%] | 21 of 31 |
| Input tokens incl. cache | 1.47M | 1.18M | **-20%** | -18% [-33%, +1%] | 22 of 31 |
| Cost (API-equivalent) | $0.303 | $0.272 | **-10%** | -9% [-21%, +5%] | 22 of 31 |
| Cost per correct point | $0.361 | $0.318 | **-12%** | | 20 of 31 |
| Tool calls, repowise included | 37.3 | 31.0 | -17% | -12% [-26%, +5%] | 19 of 31 |
| Output tokens | 12,828 | 12,788 | 0% | -1% [-7%, +7%] | 16 of 31 |
| Wall time (agent) | 140 s | 150 s | +7% | +8% [-1%, +18%] | 11 of 31 |

Median per-task change: cost -17%, input tokens -24%, Read calls -24%. The
largest savings come on architecture and orientation questions over big
repositories: postgres -54% cost, envoy -38%, grafana-platform -35%,
cilium-ebpf -35%, cilium-project -34%, flink -33%. Small tasks the agent
finishes in 6 to 15 turns cost more, since the repowise calls add turns there.
Accuracy, grader-fixed: 0.839 without, 0.829 with, paired delta -0.010 (95% CI
[-0.068, +0.049]); raw: -0.007 [-0.066, +0.052].

Docs + semantic search against keyless, same 9 tasks:

| Per task | Keyless | Docs + semantic search | Pooled change | Per-task geo-mean [95% CI] |
|---|---:|---:|---:|---:|
| Read calls | 15.5 | 12.0 | **-23%** | **-27% [-46%, -2%]** |
| Distinct files read | 12.3 | 9.9 | -20% | -20% [-41%, +7%] |
| Shell searches | 3.9 | 2.5 | -36% | -9% [-78%, +280%] |
| Input tokens incl. cache | 1.06M | 1.00M | -6% | -10% [-27%, +12%] |
| Turns | 36.0 | 33.4 | -7% | -9% [-24%, +8%] |
| Cost (API-equivalent) | $0.274 | $0.272 | -1% | -1% [-12%, +11%] |

Accuracy against keyless is +0.004 [-0.040, +0.049] on 8 of the 9 tasks. On
the ninth, django-composite-field-recover, the task names a class
`CompositFieldValidator` and the grader requires that spelling; both docs trials
wrote `CompositeFieldValidator`, which brings the 9-task delta to -0.052
[-0.187, +0.083]. Docs against without repowise, raw: +0.024 [-0.035, +0.083].

Per task, 9 heavy tasks (mean of 2 trials; without / keyless / docs + semantic):

| Task | Accuracy, grader-fixed | Cost | Read calls |
|---|---|---|---|
| postgres-query-exec-arch-001 | 0.875 / 0.865 / 0.890 | $0.540 / $0.248 / $0.235 | 23.0 / 10.5 / 5.5 |
| envoy-request-routing-qa-001 | 0.960 / 0.935 / 0.865 | $0.435 / $0.270 / $0.285 | 19.0 / 13.0 / 11.0 |
| cilium-project-orient-001 | 0.965 / 0.945 / 0.975 | $0.360 / $0.238 / $0.205 | 22.0 / 19.5 / 6.5 |
| cilium-ebpf-fault-qa-001 | 0.950 / 0.900 / 0.970 | $0.336 / $0.219 / $0.296 | 21.0 / 19.0 / 21.0 |
| argocd-arch-orient-001 | 0.770 / 0.810 / 0.810 | $0.327 / $0.271 / $0.258 | 15.5 / 12.5 / 14.0 |
| grafana-platform-orient-001 | 0.985 / 0.950 / 0.970 | $0.337 / $0.221 / $0.228 | 24.0 / 17.5 / 12.5 |
| django-composite-field-recover-001 | 0.400 / 0.900 / 0.400 | $0.640 / $0.455 / $0.471 | 20.0 / 17.5 / 17.5 |
| k8s-crd-lifecycle-arch-001 | 0.670 / 0.745 / 0.785 | $0.331 / $0.256 / $0.239 | 21.0 / 15.0 / 9.5 |
| camel-routing-arch-001 | 0.655 / 0.885 / 0.805 | $0.364 / $0.290 / $0.231 | 21.0 / 15.0 / 10.5 |

**Index cost.** An index is built once per commit and reused by every session.
A keyless index costs $0.008 to $0.62 per repository in cloud compute at list
price. A full docs + semantic index costs $0.23 to $1.37 per repository, documentation generation
included:

| Repository | Wiki pages | Items embedded | Index cost |
|---|---:|---:|---:|
| argocd | 55 | 832 | $0.23 |
| django | 60 | 1,366 | $0.26 |
| cilium (project task) | 120 | 2,801 | $0.50 |
| postgres | 97 | 3,770 | $0.50 |
| cilium (ebpf task) | 123 | 2,915 | $0.51 |
| envoy | 118 | 5,731 | $0.54 |
| grafana | 143 | 6,203 | $0.73 |
| kubernetes (CRD task) | 136 | 7,079 | $1.00 |
| camel | 146 | 8,026 | $1.37 |

<a id="method-retrieval"></a>

### Finding the right files

The 112 ContextBench cases were split before any work started. Overfitting makes
the unseen half score worse. Ours scores better on it, and CodeGraph, which
nobody tuned against either half, scores the same on both, so the halves are
equally hard.

| | Other half (n=70) | **Sealed half (n=42)** |
|---|---:|---:|
| repowise (`get_answer`) | 0.810 | **0.876** |
| repowise (`search_codebase`) | 0.684 | 0.742 |
| CodeGraph | 0.6093 | 0.6095 |

File coverage compares returned paths with the gold files and nothing else.
`get_answer` finds the most from about 19 files; `search_codebase` finds 0.742
from 8.2. Against CodeGraph, `search_codebase` won 13, lost 3, tied 26
(p = 0.021). cocoindex's n is 41 because one instance returned no answer; its
placing was
[pre-registered before its index existed](https://github.com/repowise-dev/repowise-bench/tree/master/configs).
Raw cells:
**[rung8](https://github.com/repowise-dev/repowise-bench/tree/master/results/bakeoff_2026_08/rung8)**.

<a id="method-health"></a>

### Code health

The score's 95% CI is 0.683 to 0.787. It beats recent churn by +0.100 AUC and
past bugs by +0.117, and holds at 0.76 to 0.78 on PROMISE/jEdit, a dataset it
never saw. File size alone discriminates about as well (AUC 0.742); the score's
advantage is effort-aware ranking, Popt +0.134 (95% CI +0.080 to +0.198), and
that it says why a file is at risk.

Weights are fitted, not hand-set: a size-controlled logistic fit on files scored
before their bug window, so a detector earns weight only for defect lift beyond
being large. Of the 59 detectors, 22 move the defect score
([how they count](layers/CODE_HEALTH.md#what-moves-the-score)); the others feed the
maintainability or performance score, or are advisory. CodeScene flags about 27
files where repowise flags 132.

Reports:
**[BENCHMARK\_REPORT.md](https://github.com/repowise-dev/repowise-bench/blob/master/health-defect/BENCHMARK_REPORT.md)** ·
**[COMPARISON\_REPORT.md](https://github.com/repowise-dev/repowise-bench/blob/master/health-defect/COMPARISON_REPORT.md)**

<a id="method-graph"></a>

### Call graph

- **Scoring.** An edge matches when the caller and the callee land on the same
  declaration line the compiler names. Python's reference is jedi, which follows
  re-exports and type stubs to the real definition. Where clang or Roslyn's index
  cannot tell which overload an unresolved call names, that call is left
  ungraded. On C and C++, each edge is checked against the function scip-clang,
  clang's own index, records at that call site. On C++, constructing an object
  counts as a call to its constructor. Scoring is strict: an edge to any other
  function, a sibling overload included, counts as wrong. A call where clang
  names no function, such as a call through a function-pointer field, is left
  ungraded. Java's reference places Lombok-generated members where javac
  does. Apex has no public compiler index, so its recall is read against a census
  of literal `new X(` and `X.m(` references and its precision from 30
  hand-graded edges on each of three repositories. Every cell carries a 95%
  confidence interval in the published artifacts.
- **Constructors and ungraded sites.** On Kotlin and Dart, a constructor counts
  at its class. On Rust and C#, a call at a site the answer key does not examine
  is not graded.
- **Held out means never tuned on.** Held-out repositories are chosen in advance
  and never used to pick a fix, and every held-out row is published.
- **Recall depends on entry points** (4 on gitleaks, 268 on syft with tests), so
  compare it within a language or a row. On syft without tests, 44% of missed
  edges are dynamic dispatch, at 6.5 possible targets per call site.
- **Two methods agree.** On Go, a hand-graded audit read 29/30 for repowise and
  29/30 for CodeGraph; the compiler, over about 1,600 edges on the same
  repository, read 97.6% and 97.2%.
- **Four-tool check.** Edges the compiler cannot judge are charged to nobody.
  TypeScript is scored without tests because the pinned corpus installs no
  dependencies. cobra, a library, is analysed through its test binaries.
  Graphify tags 93% of its call edges `INFERRED` and all are scored;
  code-review-graph is scored on resolved rows only. Competitor columns are
  August 2026 runs at the pinned versions. The repowise column is repowise 0.65
  (December 2026) on zod and hono, and October 2026 main on the Go cells.

Reference versions: scip-go 0.2.7, scip-java 0.13.1, scip-dotnet 0.2.14,
scip-clang 0.3.1, rust-analyzer 1.96.0, jedi 0.20.0, Dart analyzer 14.5.0,
kotlinc 2.4.21. Per-repository scores and the scoring code:
**[graph/](https://github.com/repowise-dev/repowise-bench/tree/master/graph)** ·
four-tool method and pre-registration:
**[g4-oracle-anchored](https://github.com/repowise-dev/repowise-bench/tree/master/graph/experiments/g4-oracle-anchored)**.

<a id="method-build"></a>

### Build cost and the full index

Graph build: three timed runs per cell after a discarded warmup, nothing
restored from cache. Repowise's graph is built in memory while CodeGraph writes a
SQLite index; memory is read from a subprocess arm so peak RSS is measured the
same way for every tool. Repowise leads speed under 1,000 files and CodeGraph
above, where repowise does more resolution work per file.

A full `repowise init` builds five layers, not one. On `django/django`:

| Tool | Index time | What it builds |
|---|---:|---|
| CodeGraph | 16.4 s | call graph |
| code-review-graph | 44.8 s | call graph |
| Graphify | 141.5 s | call graph, communities |
| **repowise** (`--no-prose`) | **366.8 s** | graph, git history, search index, decisions, health |
| **repowise** (default, prose on) | **1,058 s** | the same, plus generated documentation |

The call graph itself takes about 3 seconds. The rest builds a 90,477-edge graph
with communities and flow tracing, git history across 2,630 files, 3,392 wiki
pages embedded for search, architectural decisions and 5,317 health findings.
Updates after the first index are incremental. Per-repository tables:
**[g6-build-cost](https://github.com/repowise-dev/repowise-bench/tree/master/graph/experiments/g6-build-cost)**.

<a id="3-loading-one-commits-context-the-easy-number"></a>
<a id="loading-one-commits-context-the-easy-number"></a>

### Loading a commit's context

Over the 30 most recent non-merge commits of `pallets/flask` (`tiktoken`,
`cl100k_base`), `get_context` on the changed files costs 2,586 tokens per
commit, 5.4x less than reading the changed files in full (13,984), and returns
every symbol with its signature and location, which the raw diff (1,412) does
not.

### Where the depth is

| Start here | For |
|---|---|
| **[results/per\_model\_2026\_11](https://github.com/repowise-dev/repowise-bench/tree/master/results/per_model_2026_11)** | The per-model agent loop: every session, transcript and graded answer, and the harness |
| **[head-to-head](https://github.com/repowise-dev/repowise-bench/tree/master/head-to-head)** | Retrieval and side-by-side agent-loop results, per-tool setup notes |
| **[results/bakeoff\_2026\_08](https://github.com/repowise-dev/repowise-bench/tree/master/results/bakeoff_2026_08)** | Every graded cell and every verbatim response |
| **[graph/](https://github.com/repowise-dev/repowise-bench/tree/master/graph)** | Graph accuracy, the four-tool comparison, build cost |
| **[health-defect](https://github.com/repowise-dev/repowise-bench/tree/master/health-defect)** | The defect-prediction study and the CodeScene comparison |
| **[repro/README.md](https://github.com/repowise-dev/repowise-bench/blob/master/repro/README.md)** | Per claim: what it costs to reproduce |

Want your tool in the field? Adding a competitor is a YAML block. See
[CONTRIBUTING.md](https://github.com/repowise-dev/repowise-bench/blob/master/CONTRIBUTING.md).

<sub>Tool versions as measured: CodeGraph 1.5.0, Graphify 0.9.31, Serena 1.6.2.dev0,
code-review-graph 2.3.7, cocoindex as of 2026-08-09, codebase-memory-mcp 0.10.8.</sub>

## See also

- [Intelligence layers](layers/INTELLIGENCE_LAYERS.md): one index doing the
  work of a code health tool, an agent code graph, test impact, dead code, docs,
  decision records and multi-repo contracts
- [Code health](layers/CODE_HEALTH.md)
- [Test intelligence](layers/TEST_INTELLIGENCE.md)
- [MCP tool reference](agent/MCP_TOOLS.md)
- [Roadmap](../ROADMAP.md)
