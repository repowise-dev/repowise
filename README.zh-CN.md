[English](README.md) | [简体中文](README.zh-CN.md)

# 智能体读的是文件，Repowise 知道你的代码实际怎么运行。

用上 Repowise，编程智能体打开的文件最多少 99%，输入 token 少 53%。它给智能体一份代码索引：谁调用了每个函数、哪些测试覆盖它、当初为什么这样写、它跑得多快、在生产环境哪里出错。开源，在你自己的机器上运行。

<sub>在五个模型和 35 个以上的公开仓库上做过基准测试。</sub>

一个人在笔记本上免费使用。开源版本包含全部引擎能力，商业层是在此之上、面向整个组织的运行方式。协议是 [AGPL-3.0](LICENSE)。不想在本机跑的话，[repowise.dev](https://www.repowise.dev/?src=oss_readme_section) 可以托管，私有仓库也包括在内。

<a href="https://www.repowise.dev/?src=oss_readme_hero"><img src=".github/assets/hero.webp" alt="编程智能体向 Repowise 提一个问题，一次调用就拿回文件和行号。接着本地仪表盘依次展示架构地图和导入 cn.ts 的所有文件、一次真实提交的变更风险和依赖它的 61 个文件、标出优先处理项的代码健康地图、Production 页面上一次性能剖析里每个函数的实测开销，以及横跨三个仓库的服务工作区地图。" width="100%" /></a>

<p align="center"><sub>智能体查询的是本地索引，仪表盘和 CLI 读的是同一份。没有 API key，也没有上传数据。</sub></p>

## 对编程智能体有什么用

没有索引时，智能体每接到一个任务就重新搜索、打开文件、再读一遍。Repowise 把这些答案提前算好：谁调用谁、改下去会碰到哪里、当初为什么这样写。智能体因此少读文件，自己写出的内容也会变短；动手改之前，就能看到这次改动的影响范围。

项目要的是让人和智能体像长期维护这个仓库的人一样理解它。输出变短是这件事的结果。在五个模型上，智能体用了 Repowise 之后打开的文件最多少了 **99%**，输出最多少了 **51%**，速度最多快了 **47%**（Sonnet 4.6，72 个答案中 71 个正确），每个模型都打开了更少的文件。在 `django/django` 的 43 个问题上，配对的智能体循环里，Repowise 把智能体自己的输出减少了 **31.6%**（p&lt;0.0001），工具调用从 7.2 次降到 3.8 次。同一次实验里，这两项都少于其他上下文工具。42 个答案封存的检索任务上，它找对修复所需文件的比例是 **0.876**，下一名是 **0.610**。在 CodeScaleBench 针对大型仓库的重度理解任务上，Haiku 4.5 配合 Repowise 少用了 **53%** 的输入 token，成本低 **33%**，准确率不变。方法和完整数据见 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

图、变更风险、代码健康、测试和死代码都不调用大模型。同一份 diff，答案相同，计算留在你自己的网络里。曾在一台笔记本上一次性索引 1500 万行代码，之后每次提交增量更新。

## 三种用法

一份索引，三件事。

### 看懂代码

- 这个模块怎么工作：一次调用就能拿到带来源的回答，依据是依赖图和生成的文档。[搜索与文档](docs/layers/WIKI.md)
- 谁调用了这个函数，它又调用了谁：31 种语言解析到 AST。每条边标明怎么解析的、可以信到什么程度，也能从入口追执行路径。[依赖图](docs/layers/GRAPH.md)
- 为什么当初这样写：从 ADR、`# WHY:` 注释、提交、PR 和智能体会话里挖出决策，连到它所约束的代码，过期了会标出来。[决策](docs/layers/DECISIONS.md)
- 文档有没有写错：Markdown 里指向已经不存在的文件或符号会被标出，并给出要改的那一行。[文档漂移](docs/layers/DOC_DRIFT.md)

### 安全地改

- 改这里会碰到什么：符号级的影响范围，包括调用方、历史上会一起改但这次 diff 里没有的文件，以及能覆盖到的测试。[变更风险](docs/layers/CHANGE_RISK.md)
- 这条 PR 有多险：按本仓库自己近期的提交来排位，并给出智能体可以执行的指示。命令是 `repowise risk main..HEAD`。
- 该跑哪些测试：有覆盖率报告就用实测，没有就从依赖图推断。[测试](docs/layers/TEST_INTELLIGENCE.md)

<img src=".github/assets/pr-bot/pr-bot.gif" alt="Repowise PR 机器人在真实 PR 上的工作过程。Repowise review 检查显示 2 个需要看的点，一条汇总评论给出结论、改动文件的健康分、覆盖率和评审人，问题直接标在对应的那一行并附上核对依据，回复修复后机器人确认并关闭讨论，检查随即变为 Safe to merge，最后是 repowise.dev 上这条 PR 的分析页面，列出调用方、测试、健康分和影响范围。" width="100%" />

### 持续改进

- 先修什么：按影响和代价排序。命令是 `repowise next`。[优先修复](docs/layers/CODE_HEALTH.md#fix-first)
- 技术债在哪：59 个确定性检测器给每个文件打 1 到 10 分，分成缺陷风险、可维护性和性能。[代码健康](docs/layers/CODE_HEALTH.md)
- 可以删什么：不可达的文件、未使用的导出和未使用的包，按置信度分档，并附上依据。[死代码](docs/layers/DEAD_CODE.md)
- 怎么拆才安全：给出具体的重构计划，共七类（Extract Method、Extract Class、Extract Helper、Move Method、Split File、Break Cycle 和 Performance Fix），标明要移动的符号，可以直接交给编程智能体。[重构](docs/layers/REFACTORING.md)

## 快速开始

在 Claude Code、Codex、Cursor 或任何支持 MCP 的编程智能体里打开仓库，粘贴下面这句。智能体会自己安装、在不需要 API key 的情况下完成索引，并在花钱之前先问你。

```text
Read https://docs.repowise.dev/setup.md and set up Repowise in this repository.
```

也可以自己装。需要 Python 3.11+。`repowise serve` 还需要 Node.js 20+，第一次运行会下载界面。

```bash
uv tool install repowise          # or: pipx install repowise / pip install repowise
cd /path/to/your/repo
repowise init --yes --no-prose    # graph, git, health, dead code, documentation. No key, no spend.
repowise serve                    # dashboard + MCP server (needs Node 20+; first run downloads the UI)
```

`repowise init --yes --no-prose` 会建依赖图、git 历史、代码健康、死代码和文档，不需要 API key，也不调用模型。`init` 会给本仓库接上 Claude Code，并把全局的 repowise MCP 条目指到这里。重启 Claude Code，或运行 `/mcp`，然后可以让它用 `get_overview` 概括这个仓库，或者问改一个文件会碰到什么。

国内访问官方 PyPI 不便时，可以用清华或阿里云镜像，二选一：

```bash
pip install -i https://pypi.tuna.tsinghua.edu.cn/simple repowise
pip install -i https://mirrors.aliyun.com/pypi/simple/ repowise
```

每种智能体的接法，以及用模型写文档的步骤，见 [英文快速开始](docs/start/QUICKSTART.md)。

## 按需求选

- **少花 token。** 智能体问索引，不再一个个打开文件。打开的文件最多少 99%，输入 token 少 53%。[MCP 工具](docs/agent/MCP_TOOLS.md) · [基准测试](docs/BENCHMARKS.md)
- **看懂不是你写的代码。** 架构地图和调用图、生成的文档、负责人、代码背后的决策、热点和历史。[依赖图](docs/layers/GRAPH.md) · [文档](docs/layers/WIKI.md) · [负责人](docs/layers/OWNERSHIP.md) · [决策](docs/layers/DECISIONS.md) · [缺陷历史](docs/layers/BUG_HISTORY.md)
- **改得更安全。** 带原因的变更风险分、该跑的测试（97.5% 正确）、回归之后的嫌疑变更（43 个真实回归中 67% 排进前 5），以及 PR 机器人。[变更风险](docs/layers/CHANGE_RISK.md) · [测试](docs/layers/TEST_INTELLIGENCE.md) · [嫌疑变更](docs/layers/CHANGES.md#suspects) · [CI](docs/start/CI.md)
- **让代码库保持健康。** 能预测缺陷的健康分（同样的审查预算下，找到的后续出缺陷文件是 CodeScene 的 2.3 倍）、热点、死代码和重构计划。根据实测运行和生产错误，修真正慢或真正出错的地方。[代码健康](docs/layers/CODE_HEALTH.md) · [死代码](docs/layers/DEAD_CODE.md) · [重构](docs/layers/REFACTORING.md)
- **在团队里用。** [工作区](docs/scale/WORKSPACES.md) · [报告](docs/layers/REPORTS.md) · [变更记录](docs/layers/CHANGES.md) · [自托管与企业版](docs/business/COMMERCIAL.md)

## 代码实际怎么运行

Repowise 把一次真实运行测到的东西放到运行它的那个函数上。对不上的行会被跳过并计数，从不猜。

- **速度。** `repowise perf profile -- <command>` 对一次运行做性能剖析，支持 Python、Go、Node、Bun、Java、Rust、C、C++ 和 .NET。实测的热点函数排在优先修复的最前面，`perf measure` 告诉你修改之后是变快、变慢，还是在噪声范围内。在我们自己的代码上，用这种方式找到的修复让 `repowise health` 快了 1.7 倍。
- **生产错误。** 来自 Sentry、OpenTelemetry 或任何错误追踪工具导出的错误，会落到抛出它的函数上，按错误自己的提交来对应。在一个真实的 FastAPI 应用上，60 个 Sentry 错误分组全部落到了函数上。错误消息、用户和请求数据从不保存。

智能体在 `get_answer`、`get_context` 和 `get_health` 里读到这两类信息。[运行时证据](docs/layers/RUNTIME_EVIDENCE.md) · [生产错误](docs/layers/RUNTIME_EVIDENCE.md#production-errors)

## 编程智能体

任何支持 MCP 的编程智能体都能读这份索引，包括 Claude Code、Codex、Cursor，以及 Trae、Qwen Code、Kimi CLI。

Claude Code 和 Codex 是 Full：MCP 工具、skills、斜杠命令、说明文件、工具调用钩子，还有会话记录挖掘。Cursor、VS Code、OpenCode、Hermes、GitHub Copilot CLI 和 Kiro 是 Good：MCP 工具，加上说明文件或 skills，没有会话记录挖掘（钩子仅限矩阵里写明的）。Windsurf 是 Basic：只写 MCP 配置。Trae、Qwen Code、Kimi CLI 以及其他没有单独接入描述的客户端，把下面的输出贴进自己的 MCP 配置。这条命令只打印，不写文件。

```bash
repowise agents print-config claude-code
```

各档位的差别见 [docs/agent/INTEGRATIONS.md](docs/agent/INTEGRATIONS.md)。

默认有十个面向任务的 MCP 工具，一次调用可以带上多个目标，例如 `get_overview`、`get_answer`、`get_context`。另外七个默认关闭，需要时再打开。[工具说明](docs/agent/MCP_TOOLS.md)

## 文档与许可证

英文文档是完整版。

- [文档站](https://docs.repowise.dev)
- [快速开始](docs/start/QUICKSTART.md)
- [仪表盘](docs/start/DASHBOARD.md)
- [五层索引](docs/layers/INTELLIGENCE_LAYERS.md)
- [语言支持](docs/layers/LANGUAGE_SUPPORT.md)（31 种语言解析到 AST，五级阶梯一共 45 种，开源版本全部包含）
- [CLI 参考](docs/reference/CLI_REFERENCE.md)
- [英文 README](README.md)
- 许可证：[AGPL-3.0](LICENSE)
