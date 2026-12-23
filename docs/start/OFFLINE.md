# Offline, CI and benchmarks

Repowise builds its whole index on your machine with no API key and no model
calls. That makes it free to run in CI, in an air-gapped network, and in a
benchmark harness that indexes many repositories.

## Free by default

```bash
repowise init --yes --no-prose
```

`--no-prose` builds the dependency graph, git history (hotspots, ownership,
co-change), code health, dead code, change risk, documentation built from
code, decisions from markers and ADRs, and full-text and symbol search. It
makes zero model calls, even when an API key is set in the environment.

A keyless index of envoy, about 1M lines of C++, built in about 10 minutes
for $0.07 of cloud compute.

Every MCP tool works on a keyless index. `get_answer` returns ranked, cited
evidence from the index (marked `"degraded": "no-llm-provider"`); a model
adds a written answer on top. See [Modes and
upgrades](MODES.md#modes-and-upgrades).

## Local semantic search with Ollama

Semantic search matches by meaning as well as by words. With
[Ollama](https://ollama.com) it runs on the same machine, with no key:

```bash
ollama pull embeddinggemma
repowise reindex --embedder ollama
```

`reindex` makes embedding calls only and records the embedder in
`.repowise/config.yaml`, so `repowise update` and the MCP server keep using
it. `repowise status --format json` then shows
`index_scope.search.semantic: "available"`.

To use another Ollama model, pull it and put the name in `.repowise/.env`
before `reindex`, so the MCP server reads it too:

```bash
ollama pull nomic-embed-text
echo "OLLAMA_EMBEDDING_MODEL=nomic-embed-text" >> .repowise/.env
repowise reindex --embedder ollama
```

`OLLAMA_BASE_URL` points at an Ollama server other than
`http://localhost:11434`. An `ollama.base_url` on another host in the repo's
`.repowise/config.yaml` is used once you confirm it on each machine by
running `repowise config set ollama.base_url <url>` in a terminal.
Ollama also serves as the documentation model:
`repowise generate --provider ollama`.

## Local semantic search without a service

The `local-embed` extra embeds inside the repowise process with
[fastembed](https://github.com/qdrant/fastembed) (ONNX, `BAAI/bge-small-en-v1.5`).
There is no server to run and no key. Both it and Ollama are supported; pick
this one when you would rather not keep Ollama running:

```bash
pip install "repowise[local-embed]"
repowise reindex --embedder fastembed
```

The extra adds about 65 MB of packages, and the model (about 65 MB) downloads
once to `~/.repowise/models` (set `FASTEMBED_CACHE_PATH` to move it). A query
embeds in a few milliseconds on a laptop CPU. `reindex` records the embedder
in `.repowise/config.yaml` like any other, so the MCP server and
`repowise update` use it; install the extra wherever they run. The extra
covers Python 3.11 and 3.12; on 3.13 and newer, run `pip install fastembed`
instead.

## Air-gapped networks

1. Install from your internal package mirror: point pip or uv at it with
   `PIP_INDEX_URL` or `UV_INDEX_URL` and install `repowise` as usual
   (`repowise[local-embed]` for semantic search). With no mirror, use the
   wheelhouse from step 2 and run
   `python -m pip install --no-index --find-links bundle/wheels "repowise[local-embed]"`.
   On Linux (glibc), macOS 15 or newer and Windows this brings the COBOL,
   Apex, Perl, Tcl, SOQL and SOSL grammars too, in the `repowise-grammars`
   wheel. On another platform they come from the bundle. `repowise doctor`
   reports where each grammar the repo needs loads from.
2. On a machine with network access (or the mirror), stage the rest in one
   folder:

   ```bash
   repowise offline bundle ./bundle --wheels --extras local-embed --platform manylinux_2_34_x86_64 --python-version 3.12
   ```

   It holds the COBOL, Apex, Perl, Tcl, SOQL and SOSL grammars, the fastembed
   model when the `local-embed` extra is installed, the web
   UI, the wheels, and a `MANIFEST` of sha256 sums (`sha256sum -c MANIFEST`). Leave out `--wheels`
   when the mirror serves packages. Run it on a machine with the target's
   operating system, architecture and Python version, since pip reads
   dependency markers for the machine it runs on. On Linux x86_64 and ARM64
   the wheels need glibc 2.34 or newer (RHEL 9, Debian 12, Ubuntu 22.04). `--platform` names the target's glibc, and older
   `manylinux` wheels are picked up too.
3. Copy the folder across and set the variables the command prints, for
   example:

   ```bash
   export REPOWISE_OFFLINE=1
   export REPOWISE_GRAMMAR_DIR=/opt/bundle/grammars
   export FASTEMBED_CACHE_PATH=/opt/bundle/models
   export REPOWISE_WEB_BUNDLE=/opt/bundle/web
   ```

   `REPOWISE_OFFLINE=1` turns off every network path repowise owns:
   telemetry, update and release checks, plan status, agent sign-in checks,
   decision sync, repowise.dev account calls, dashboard feedback, the web UI
   download and runtime grammar downloads. It also keeps fastembed, litellm
   and Next.js from fetching anything. A grammar that is not staged is
   reported with the fix, and its files are indexed without symbols. If the
   `repowise-grammars` wheel and the installed `tree-sitter-language-pack`
   are different releases, the report and `repowise doctor` name both and
   the install command that matches them.

   With `REPOWISE_OFFLINE` set, `REPOWISE_WEB_BUNDLE` has to be a local file
   or folder. Without it, the variable also takes the tarball's URL on an
   internal mirror, which must serve the tarball for the installed version.
   A token in that URL (user info or query) is left out of what `serve` and
   `offline bundle` print.
   A bundle folder names its version in `web/VERSION`, and `serve` refuses
   a bundle made for another version.
4. Index keyless with `repowise init --yes --no-prose`. For semantic search,
   run `repowise reindex --embedder fastembed` after it. For Ollama instead,
   run `ollama pull embeddinggemma` on a connected machine and copy Ollama's
   model folder (`~/.ollama/models`, or the path in `OLLAMA_MODELS`).
   An install that reaches an internal embedding endpoint (a LiteLLM gateway,
   or Bedrock or Azure over a private link) can use the `litellm` embedder
   instead (see
   [Config](../reference/CONFIG.md#embeddings-from-your-cloud-bedrock-azure-vertex)).
5. `repowise serve` installs the web UI from `REPOWISE_WEB_BUNDLE` on first
   run (it needs Node 20 or newer). With no bundle and no cached UI, it
   starts the API only and says why.

The [Docker image](../../docker/README.md) carries the grammars and the web
UI. Build it with `--build-arg OFFLINE=1` to set `REPOWISE_OFFLINE=1` too.
That build fails if a grammar does not load, so no language is left to
download on the offline host.

Every variable: [Config](../reference/CONFIG.md).

### Verify zero egress

Run repowise in a Linux network namespace that has only loopback, so any
outbound call fails loudly:

```bash
export REPOWISE_OFFLINE=1
unshare -rn sh -c 'ip link set lo up
  repowise init --yes --no-prose && repowise update
  timeout 30 repowise serve --no-open'
```

`init` and `update` finish, and `serve` starts on the cached UI (or the API
alone) until `timeout` stops it. `ip` comes from iproute2. The test suite runs `init`, `update`, a `serve` startup and an
MCP tool call under a socket guard that fails on any non-loopback connect or
DNS lookup (`tests/integration/test_offline_zero_egress.py`), on Linux and
Windows in CI.

## CI

The gates (`repowise coverage check`, `doc-drift --check`, `security check`,
`health check`, `risk`) need only git: no index, database, model or key. See
[Repowise in CI](CI.md), and [Air-gapped CI](CI.md#air-gapped-ci) for a
package mirror and committed templates.

A job that builds an index:

```bash
REPOWISE_NO_SAVE_KEY=1 repowise init --yes --no-prose --no-editor-setup
```

`--no-editor-setup` writes only `.repowise/`: no agent config files, editor
files or git hooks. `REPOWISE_NO_SAVE_KEY` keeps a key from the job's
environment out of `.repowise/.env`.

## Benchmarks and evaluations

To run Repowise as one arm of a benchmark:

1. Use a full clone. Hotspots, ownership, co-change and change risk come from
   git history, and a shallow clone has almost none. Bound the history read
   with `--commit-limit N` (default 5000) instead.
2. Index each task repository at its pinned commit before the agent starts,
   so the timed run measures the agent, not indexing:

   ```bash
   repowise init --yes --no-prose --no-editor-setup --commit-limit 5000
   ```

3. Add local semantic search with the [Ollama steps](#local-semantic-search-with-ollama).
   `repowise status --format json` should show
   `index_scope.search.semantic: "available"`, and `search_codebase` results
   list `vector` in their `sources`.
4. Give the agent the stdio server. `repowise mcp /path/to/repo` serves that
   index; `repowise agents print-config claude-code` prints a ready
   `mcpServers` entry for the current repository.
   Pin the tool list with `--tools` (for example `--tools standard`) so every
   trial sees the same tools.
5. A model run is optional. Price it first with
   `repowise generate --provider <id> --dry-run`; a signed-in Claude Code,
   Codex or Copilot (`claude_cli`, `codex_cli`, `copilot_cli`) runs on plan
   quota.

For the benchmark's logs, `repowise status --format json` records each run's
mode and search legs (`index_scope`) and the indexed commit
(`state.last_sync_commit`).
