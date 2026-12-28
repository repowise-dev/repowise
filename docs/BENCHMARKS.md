# Repowise benchmarks

**Coding agents find the right code sooner and use less to do it. Your team sees which files are
likely to need fixing next.**

Repowise reads your codebase once and connects the code to its past bugs, related changes, team
decisions and production errors. Coding agents such as Claude Code, Codex and Cursor ask it instead
of searching file by file. We tested it on public code, mostly against answers we did not write:
compilers, published benchmarks and real bug fixes.

| What we tested | Result | Sample |
|---|---|---|
| [Explaining large codebases](#codescalebench) | **53% fewer input tokens, 33% lower cost** | 9 heavy tasks, such as Postgres and Kubernetes |
| [Finding the files a bug fix needs](#1-finding-the-right-files) | **88% found.** Next best tool: 61% | 42 real bugs, sealed until the final run |
| [Work an agent does per question](#2-what-changes-in-a-real-agent-loop) | **31.6% less output.** Next best tool: 24.4% | 44 questions on Django |
| [Time to an answer](#per-model-agent-loop) | **24 seconds instead of 45**, opening up to 99% fewer files | 72 paired runs, Claude Sonnet 4.6 |
| [Spotting files that later need bug fixes](#5-code-health-predicts-defects) | **2.3x as many as CodeScene** in the same review time | 2,770 files, 21 projects |
| [Knowing which function calls which](#accuracy-by-language) | **99% of links correct** | 11 languages, checked against compilers and analyzers |

[Limits](#limits) · [How we measured](BENCHMARKS_METHODS.md) ·
[Raw data](https://github.com/repowise-dev/repowise-bench) ·
[What Repowise does](../README.md)

---

<a id="codescalebench"></a>
<a id="53-fewer-input-tokens-and-33-lower-cost-on-codescalebench"></a>

## Lower agent cost on large codebases

An agent has to read and search before it can answer. CodeScaleBench asks it to explain large
systems, such as how PostgreSQL runs a query or how Envoy routes a request, and grades the answer.

| Per task, 9 heavy tasks | Without Repowise | Free index | With written docs and semantic search |
|---|---:|---:|---:|
| Input tokens | 2.12M | 1.06M | **1.00M (-53%)** |
| Cost | $0.408 | $0.274 | **$0.272 (-33%)** |
| Files read | 16.2 | 12.3 | **9.9 (-39%)** |
| Shell searches | 27.9 | 3.9 | **2.5 (-91%)** |
| Answer score, out of 1 | 0.803 | 0.882 | 0.830 |

**The free index gives almost all of the saving.** It needs no API key.

Bigger tasks save more. Six of the nine were chosen for large savings in a wider run, and three to
cover more big repositories. Across all 31 tasks in that run, the free index cut shell searches by
71%, input tokens by 20% and cost by 10%.

<sub>Claude Code with Haiku 4.5, November 2026. [Method and every task](BENCHMARKS_METHODS.md#method-codescalebench)</sub>

---

<a id="1-finding-the-right-files"></a>
<a id="88-of-the-right-files-in-one-call"></a>

## Finding the right files

An agent that misses a file ships half a fix. For 42 real bugs, we checked whether one call returns
the files the fix changed. Repowise found **88%** of them. Against CodeGraph, the next best tool, it
won 19 cases, lost 1 and tied 22.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../.github/assets/bench/file-coverage-dark.svg" />
  <img src="../.github/assets/bench/file-coverage.svg" alt="File coverage on 42 sealed ContextBench instances: repowise get_answer 0.876, repowise search_codebase 0.742, CodeGraph 0.610, Graphify 0.546, code-review-graph 0.445, cocoindex 0.361" width="100%" />
</picture>
</div>

The 88% comes from the answer tool, which returns about 19 files. The search tool finds 74% from
about 8.

<sub>ContextBench, August 2026. [Method and precision for every tool](BENCHMARKS_METHODS.md#method-retrieval)</sub>

---

<a id="2-what-changes-in-a-real-agent-loop"></a>
<a id="how-it-compares-on-capability"></a>
<a id="against-other-agent-context-tools"></a>
<a id="316-less-output-side-by-side-with-other-context-tools"></a>

## Less work for the agent than with any other tool we tested

We gave Codex the same questions about Django with no tool, then with each of five context tools.
With Repowise it wrote **31.6% less**, made **3.8 tool calls instead of 7.2** and opened **3.0 files
instead of 7.2**. Answer quality stayed the same.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../.github/assets/bench/agent-output-tokens-dark.svg" />
  <img src="../.github/assets/bench/agent-output-tokens.svg" alt="Output tokens an agent writes to reach an answer across 43 django questions on Codex: repowise 1,250, CodeGraph 1,383, Serena 1,550, Graphify 1,658, code-review-graph 1,710, bare agent 1,828 baseline" width="100%" />
</picture>
</div>

<sub>Codex, August 2026. [Method and full table](BENCHMARKS_METHODS.md#method-side-by-side)</sub>

---

<a id="per-model-agent-loop"></a>
<a id="agent-loop"></a>
<a id="up-to-99-fewer-files-opened-on-every-model"></a>

## Fewer files opened on every model

Five Claude models answered 24 questions about three codebases created after the models were trained.
Every model opened fewer files with Repowise.

| Model | Files opened | Output tokens | Correct without | Correct with |
|---|---:|---:|---:|---:|
| **Sonnet 4.6** | 3.3 to **0.0** | **-51%** | 70 of 72 | **71 of 72** |
| Opus 5.5 | 2.2 to **0.4** | -14% | 48 of 48 | **48 of 48** |
| Opus 4.8 | 2.1 to **0.4** | -15% | 47 of 48 | 46 of 48 |
| Haiku 4.5 | 3.7 to **0.3** | -5% | 70 of 72 | 69 of 72 |
| Sonnet 5.5 | 1.5 to **0.9** | -10% | 46 of 48 | **48 of 48** |

<sub>November 2026. [Method, intervals and every slice](BENCHMARKS_METHODS.md#method-agent-loop)</sub>

---

<a id="5-code-health-predicts-defects"></a>
<a id="against-codescene-as-a-code-health-tool"></a>
<a id="code-health-predicts-defects"></a>
<a id="code-health-that-predicts-bugs"></a>

## Knowing which files to review first

We scored files at a past commit, then counted the bug fixes each one needed over the next six months.
With time to review 20% of the code, Repowise's ranking finds **2.3x as many of the files that later
needed fixes** as CodeScene's.

| Same 2,770 files | Repowise | CodeScene |
|---|---:|---:|
| Share of later-buggy files found, reviewing 20% of lines | **17.3%** | 7.4% |
| Share of flagged files that were buggy | 58.0% | **63.6%** |

CodeScene flags a shorter list, about 27 files to our 132. The difference in the first row is
statistically clear (p = 0.003). The second is not (p = 0.64).

<sub>21 projects, 9 languages. [Method and all five tests](BENCHMARKS_METHODS.md#method-health)</sub>

---

<a id="by-language"></a>
<a id="accuracy-by-language"></a>
<a id="call-graph-accuracy-by-language"></a>

## Knowing what a change reaches

Repowise maps which function calls which. That map is how it knows what a change reaches. We check it
against each language's own compiler or analyzer.

**Correct** is the share of our links that are right. **Found** is the share of real calls we link.

| Language | Correct | Found | Checked against |
|---|---:|---:|---|
| PHP | 100% | 99.9% | PHPStan |
| C# | 99.9% | 98.9% | Roslyn |
| Go | 99.9% | 97.7% | Go compiler |
| Java | 99.8% | 99.5% | javac |
| Python | 99.8% | 98.3% | jedi |
| TypeScript, JavaScript | 99.7% | 94.8% | `tsc` |
| Swift | 99.6% | 94.8% | Swift compiler |
| Kotlin | 99.3% | 96.3% | Kotlin compiler |
| C | 98.9% | 96.6% | clang |
| Rust | 98.8% | 97.6% | rust-analyzer |
| C++ | 97.5% | 91.8% | clang |

These are from the main branch on 28 December 2026, which ships as 0.66. We developed on most of these
repositories, so expect a little less on yours. Release 0.65 is at 96%, and its 14 repositories kept
out of all tuning score the same 96%.

<a id="call-graph-against-four-other-tools"></a>
<a id="8-the-same-question-against-an-answer-key-we-do-not-control"></a>
<a id="is-the-call-graph-correct"></a>
<a id="call-graph-against-a-compiler-five-tools"></a>

**Against four other tools:** on seven Go and TypeScript tests, no tool that finds as much of the call
graph gets more of it right.

<sub>[Method, held-out results, every repository and the comparison](BENCHMARKS_METHODS.md#method-graph)</sub>

---

<a id="scale"></a>
<a id="6-indexing-time-the-row-we-lose"></a>
<a id="what-it-costs-to-run"></a>

## Size and cost to run

- **15 million lines on one laptop.** We indexed dotnet/runtime, with 58,924 files, using 11.7 GiB of
  memory and no API key.
- **The lightest call graph we measured.** Building it takes a median of 75 MB, the lowest of five
  tools on all 35 repositories. The next lowest tool takes 361 MB.
- **The fastest median build.** 2.77 seconds against 3.65 for CodeGraph. CodeGraph is fastest on 16 of
  the 35 repositories, and Repowise on 14.
- **Cheap to document.** On the benchmark repositories, an index with written docs cost $0.23 to
  $1.37.

<sub>[Method, large repositories and full index](BENCHMARKS_METHODS.md#method-build)</sub>

---

## Also measured

<a id="test-intelligence"></a>
<a id="which-tests-cover-a-change"></a>
<a id="performance-evidence"></a>
<a id="4-command-output-compression"></a>
<a id="command-output-compression"></a>

| What | Result |
|---|---|
| [Which tests to run for a change](BENCHMARKS_METHODS.md#method-tests) | **97.5%** of picks correct, checked against this repository's own coverage |
| [Linking production timings to code](BENCHMARKS_METHODS.md#method-performance) | Routes, profiles and SQL matched to the function that ran them, with **no wrong matches** |
| [Trimming command output](BENCHMARKS_METHODS.md#method-distill) | **60%** or more off the median test, build or lint run, with every error line kept |

---

<a id="limits"></a>

## Limits

- **Savings depend on the task.** They are largest on big codebases. Across the 31-task run, answers
  took 7% longer, and small tasks cost more.
- **Total tokens.** In the five-model test, agents opened fewer files and wrote less, but total tokens
  including cache did not change by a clear amount.
- **The first index takes longer than a call graph alone.** It also builds git history, code health,
  tests, decisions and docs. You do it once, and updates read only what changed.
- **File size is a strong signal too.** It separates buggy files from clean ones about as well as our
  health score. The score does better at choosing what to review first, and says why.
- **Not measured here:** the PR bot's reviews, and the effect on production incidents.

---

<a id="how-we-measure"></a>
<a id="method-agent-loop"></a>
<a id="method-side-by-side"></a>
<a id="method-codescalebench"></a>
<a id="codescalebench-understand-tasks"></a>
<a id="method-retrieval"></a>
<a id="method-health"></a>
<a id="method-graph"></a>
<a id="method-build"></a>

## How we keep it honest

- **Answers we did not write.** Compilers, published benchmarks and real bug fixes wherever they exist.
- **Tests kept sealed.** Finding files was scored once, on cases set aside before any tuning.
- **Plans fixed first.** The five-model test committed its questions and scoring before the first
  graded run.
- **Losses published.** Results that went against us stay on these pages. Raw data and scoring code
  are in [repowise-bench](https://github.com/repowise-dev/repowise-bench).
  [Check or rerun a number](https://github.com/repowise-dev/repowise-bench/blob/master/repro/README.md) lists where the data for each claim is, and
  which figures have none.

The full method, versions and tables are in [How we measured](BENCHMARKS_METHODS.md).

**Try it on your own code:** [Quickstart](start/QUICKSTART.md) ·
[Evaluation guide for teams](business/EVALUATION.md) · [Live example](https://repowise.dev/repo/repowise-dev/repowise)
