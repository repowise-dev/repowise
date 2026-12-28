# Docker

Two images are provided:

- **`Dockerfile`** runs the full repowise stack (API + Web UI) in a single container.
- **`Dockerfile.mcp`** runs only the MCP server over stdio, for MCP hosts and
  directories (see [MCP server image](#mcp-server-image) below).

Run the full repowise stack (API + Web UI) in a single container.

## Prerequisites

- Docker installed
- A repository already indexed with `repowise init` (the `.repowise/` directory exists)

## Quick Start

```bash
# Run from the project root
docker build -t repowise -f docker/Dockerfile .

# Run with a mounted .repowise directory
docker run -p 127.0.0.1:7337:7337 -p 127.0.0.1:3000:3000 \
  -v /path/to/your-repo/.repowise:/data \
  -e REPOWISE_API_KEY=choose-a-long-random-key \
  -e GEMINI_API_KEY=your-key \
  -e REPOWISE_EMBEDDER=gemini \
  repowise
```

Open http://localhost:3000 for the Web UI and paste the same key under
Settings, Connection. The API is at http://localhost:7337 and takes the key as
`Authorization: Bearer <key>`.

The container needs `REPOWISE_API_KEY`. A request through a published port
comes from outside the container, and without a key the server answers only
requests made inside it, so the web UI then listens inside the container only.
The `127.0.0.1:` prefix keeps the ports on this machine. Publish them wider only
on a network you trust: anyone who can reach port 3000 sees the pages the UI
renders with the key.

## Air-gapped deployments

The image carries the web UI and the grammars that would otherwise download on
first use (from the `repowise-grammars` wheel), so a running container fetches
none of them. Build with `--build-arg OFFLINE=1` to also set `REPOWISE_OFFLINE=1`,
which blocks telemetry, update checks, plan status, agent sign-in checks and
decision sync. That build fails if a grammar does not load:

```bash
docker build --build-arg OFFLINE=1 -t repowise-offline -f docker/Dockerfile .
```

On the default image, `docker run -e REPOWISE_OFFLINE=1` sets the same switch.
LLM and embedding calls go to the provider you configure, so point them at one
inside your network.

## Docker Compose

```bash
# Set the path to your .repowise directory
export REPOWISE_DATA=/path/to/your-repo/.repowise
export GEMINI_API_KEY=your-key

docker compose up
```

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `REPOWISE_DB_URL` | `sqlite+aiosqlite:////data/wiki.db` | Database URL |
| `REPOWISE_EMBEDDER` | `mock` | Embedder: `gemini`, `openai`, `mock` |
| `ANTHROPIC_API_KEY` | — | Anthropic API key (for chat) |
| `OPENAI_API_KEY` | — | OpenAI API key (for chat) |
| `GEMINI_API_KEY` | — | Gemini API key (for chat + embeddings) |
| `PORT_BACKEND` | `7337` | API server port |
| `PORT_FRONTEND` | `3000` | Web UI port |
| `REPOWISE_GRAMMAR_DIR` | unset | Folder of grammars to use in place of the image's own |
| `REPOWISE_OFFLINE` | `0` (`1` with `--build-arg OFFLINE=1`) | Block telemetry, update checks and other calls repowise makes on its own |

## MCP server image

`Dockerfile.mcp` is a lean image that runs only the MCP server, speaking
JSON-RPC over stdio. It carries no Web UI and exposes no ports. This is the
image to point MCP hosts and directories at.

```bash
# Build
docker build -t repowise-mcp -f docker/Dockerfile.mcp .

# Run against a repo (mount it and set it as the working dir).
# tools/list works without an index; the query tools serve a mounted .repowise.
docker run --rm -i -v /path/to/your/repo:/repo -w /repo repowise-mcp
```

The container communicates over stdin/stdout, so run it with `-i` and no `-t`.
