# How Repowise compares

Feature by feature against CodeGraph and Serena, two context tools for coding agents, and CodeScene, a
code health tool. Rows marked *measured* come from a head-to-head test, linked to its result in
[Benchmarks](BENCHMARKS.md). The other rows say whether a tool has the feature.

## Against other agent context tools

| | repowise | CodeGraph | Serena |
|---|---|---|---|
| Self-hostable, open source | ✅ AGPL-3.0 | ✅ | ✅ |
| Private repo, no cloud | ✅ | ✅ | ✅ |
| MCP tools served | 10 default + 7 opt-in | 1 | 29 |
| **Finds the gold files** *([measured](BENCHMARKS.md#1-finding-the-right-files), 42 sealed cases)* | ✅ **0.876** | 0.610 | not in this run |
| **Output tokens vs a bare agent** *([measured](BENCHMARKS.md#2-what-changes-in-a-real-agent-loop), 43 to 44 questions)* | ✅ **-31.6%** | -24.4% | -14.8% |
| **Memory to build the graph** *([measured](BENCHMARKS.md#what-it-costs-to-run), 5 tools, 35 repos)* | ✅ **75 MB**, lowest on 35 of 35 | 757 MB | not measured |
| **Time to build the graph** *([measured](BENCHMARKS.md#what-it-costs-to-run), same run)* | **2.77s**, fastest on 14 of 35 | **3.65s**, fastest on 16 | not measured |
| **Call-edge precision, judged by a compiler** *([measured](BENCHMARKS.md#8-the-same-question-against-an-answer-key-we-do-not-control), 5 tools, 7 cells)* | ✅ no tool that finds as much gets more of it right, 7 of 7 | lower precision in 7 | not measured |
| Generated documentation | ✅ | ❌ | ❌ |
| Proactive agent hooks | ✅ Claude + Codex | ❌ | ❌ |
| Generated `CLAUDE.md` / `AGENTS.md` | ✅ | ❌ | ❌ |
| Command-output distillation | ✅ reversible | ❌ | ❌ |
| Architectural decision records | ✅ | ❌ | ❌ |
| Multi-repo workspace intelligence | ✅ contracts, co-change, federated MCP | ❌ | ❌ |

Repowise takes longer to build its first index, because it also builds git history, code health, tests,
decisions and docs. Building the call graph alone, it uses the least memory of the five tools tested.

<sub>Competitors measured at CodeGraph 1.5.0, Graphify 0.9.31, Serena 1.6.2.dev0 and
code-review-graph 2.3.7 in August 2026. Repowise compiler-graded figures are repowise 0.65
(December 2026) on zod and hono and October 2026 main on the Go cells. The other
Repowise rows are from `081a59fa`, August 2026.</sub>

## Against CodeScene, as a code health tool

| | repowise | CodeScene |
|---|---|---|
| Self-hostable, open source | ✅ AGPL-3.0 | ⚠️ on-prem Docker, proprietary |
| Code health score (1-10) | ✅ 59 detectors, 22 move the health score ([how they count](layers/CODE_HEALTH.md)) | ✅ 25-30 |
| Brain Method / LCOM4 / god class | ✅ | ✅ |
| **Defects found at a 20% review budget** *([measured](BENCHMARKS.md#5-code-health-predicts-defects), 2,770 files)* | ✅ **0.173** | 0.074 |
| **Effort-aware ranking, Popt** *(measured, p=0.003)* | ✅ **0.607** | 0.462 |
| **Precision at that budget** *(measured)* | 0.580 | ✅ **0.636**, a shorter list |
| **Discrimination, ROC AUC** *(measured, paired)* | 0.731 | 0.705, *p=0.054, not significant* |
| Git intelligence (hotspots, ownership, co-change) | ✅ | ✅ |
| Pre-merge change-risk scoring | ✅ 0-10 + directives | ✅ |
| Concrete cross-file refactoring plans | ✅ graph-aware + blast radius | ⚠️ within-function only |
| Reads test coverage reports | ✅ LCOV, Cobertura, Clover, JaCoCo, Go | ✅ LCOV, Cobertura, JaCoCo and others |
| Dead code detection | ✅ | ❌ |
| Serves it to an AI agent over MCP | ✅ | ✅ |

CodeScene flags about 27 files where Repowise flags 132. It is the only other vendor in this category we
found with a published study of how well its score predicts defects, which is why we tested against it.
