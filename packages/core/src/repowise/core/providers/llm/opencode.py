"""OpenCode CLI provider for repowise.

This provider delegates generation to the local OpenCode CLI via ``opencode run``.
It uses the user's existing OpenCode installation and authentication (``opencode providers``)
without requiring a separate API key. Each page runs as an agent of its own that has
no tools, set through ``OPENCODE_CONFIG_CONTENT``.

Security: uses ``asyncio.create_subprocess_exec`` (no shell), validates model names
against a safe character set, and resolves all paths before passing them to the
subprocess.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from functools import lru_cache, partial
from typing import Any

import structlog

from repowise.core.providers.llm.agent_cli import (
    EXEC_TIMEOUT_SECONDS,
    AgentCliProvider,
    asked_once,
    iter_jsonl,
    model_label,
    normalize_model,
    tail,
    validate_model_name,
)
from repowise.core.providers.llm.base import (
    GeneratedResponse,
    ProviderError,
    ProviderModelOption,
)
from repowise.core.reasoning import REASONING_MODES, ReasoningMode, normalize_reasoning

log = structlog.get_logger(__name__)

_DEFAULT_MODEL_LABEL = "opencode/default"
_EXEC_TIMEOUT_SECONDS = EXEC_TIMEOUT_SECONDS
_CATALOG_TIMEOUT_SECONDS = 10
_SETUP_TIMEOUT_SECONDS = 30
_VARIANT_ATTEMPTS = 3

# A page is plain text generation, so it runs as an agent that has no tools. It is
# an agent of its own, so the settings of the user's agents stay theirs.
_PAGE_AGENT = "repowise-page"
_NO_TOOLS = {"permission": {"*": "deny"}}
# Leaves out the config files of the working folder and the folders above it.
_USER_CONFIG_ONLY = {"OPENCODE_DISABLE_PROJECT_CONFIG": "true"}


_validate_model_name = partial(validate_model_name, "opencode")


def _model_label(model: str) -> str:
    return model_label(normalize_model(model, "opencode", None), "opencode")


def _combine_prompt(system_prompt: str, user_prompt: str) -> str:
    return (
        "System instructions for this task:\n\n"
        f"{system_prompt.strip()}\n\n"
        "---\n\n"
        "User request and context:\n\n"
        f"{user_prompt.strip()}"
    )


def _parse_jsonl(stdout: str) -> tuple[str, dict[str, Any]]:
    content_parts: list[str] = []
    usage: dict[str, Any] = {}

    for event in iter_jsonl(stdout):
        event_type = event.get("type")
        part = event.get("part") or {}
        if event_type == "text":
            text = part.get("text")
            if isinstance(text, str) and text:
                content_parts.append(text)
        elif event_type == "step_finish":
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                _add_token_counts(usage, tokens)

    return "\n".join(content_parts), usage


def _add_token_counts(usage: dict[str, Any], tokens: dict[str, Any]) -> None:
    """Sum one step's token counts into *usage*, one level of nesting deep.

    ``step_finish`` reports flat counts (``input``, ``output``) alongside
    nested ones (``cache: {read, write}``); both accumulate across steps.
    """
    for key, value in tokens.items():
        if isinstance(value, dict):
            existing = usage.get(key, {})
            if not isinstance(existing, dict):
                existing = {}
            for sub_key, sub_value in value.items():
                if isinstance(sub_value, (int, float)):
                    existing[sub_key] = existing.get(sub_key, 0) + int(sub_value)
            usage[key] = existing
        elif isinstance(value, (int, float)):
            usage[key] = usage.get(key, 0) + int(value)


def _error_event_message(stdout: str) -> str | None:
    """Message of the first ``error`` event in *stdout*.

    Stops at the first line that is not JSON: past that point the output is
    not an event stream, so nothing later is trusted.
    """
    try:
        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            event = json.loads(line)
            if event.get("type") == "error":
                err = event.get("error") or {}
                msg = err.get("data", {}).get("message") or err.get("name", "")
                if msg:
                    return str(msg)
    except Exception:
        pass
    return None


_MODEL_LINE_RE = re.compile(r"^\s*([a-zA-Z0-9][a-zA-Z0-9._\-]*)/([a-zA-Z0-9][a-zA-Z0-9._/\-]*)\s*$")


def _parse_models_output(output: str) -> list[str]:
    models: list[str] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _MODEL_LINE_RE.match(line)
        if match:
            provider, model = match.group(1), match.group(2)
            models.append(f"{provider}/{model}")
    return models


def _query_opencode(
    opencode_cmd: str,
    args: list[str],
    timeout: float = _CATALOG_TIMEOUT_SECONDS,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a local ``opencode`` query, from an empty folder.

    The answer is about the user's setup, whatever folder repowise runs in. A v2
    server that the query starts can keep the folder open, so removing it may fail.
    """
    with tempfile.TemporaryDirectory(
        prefix="repowise-opencode-", ignore_cleanup_errors=True
    ) as empty_dir:
        return subprocess.run(
            [opencode_cmd, *args],
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            # Inside a stdio MCP server stdin is the JSON-RPC pipe; never share it.
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            cwd=empty_dir,
            env=env,
        )


def _setup_output(opencode_cmd: str, args: list[str]) -> str:
    """What a query that every page depends on prints; raise when it fails.

    It reads the same config files as the page. The model lists do not get the
    setting: on v2 they can start the background server, which would keep it for
    the user's own sessions.
    """
    label = f"`opencode {' '.join(args)}`"
    try:
        completed = _query_opencode(
            opencode_cmd, args, _SETUP_TIMEOUT_SECONDS, {**os.environ, **_USER_CONFIG_ONLY}
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProviderError("opencode", f"{label} did not run: {type(exc).__name__}.") from exc
    if completed.returncode != 0:
        raise ProviderError("opencode", f"{label} failed: {tail(completed.stderr, max_chars=500)}")
    return completed.stdout


@asked_once("opencode")
def _private_server_args(opencode_cmd: str) -> tuple[str, ...]:
    """The flag that gives a v2 run a server of its own.

    A server reads its settings when it starts, and a page brings its own. v1 has
    no shared server and rejects the flag.
    """
    version = re.search(r"(\d+)\.\d+", _setup_output(opencode_cmd, ["--version"]))
    if version is None:
        raise ProviderError("opencode", "`opencode --version` did not print a version.")
    return () if int(version.group(1)) < 2 else ("--standalone",)


def _user_configs(opencode_cmd: str) -> list[dict[str, Any]]:
    """The user's OpenCode config: merged into one on v1, one per file on v2.

    Empty on early v2, which cannot print it from a private server.
    """
    args = ["debug", "config", *_private_server_args(opencode_cmd)]
    try:
        found = json.loads(_setup_output(opencode_cmd, args))
        if isinstance(found, dict):
            return [found]
        return [source["info"] for source in found if isinstance(source.get("info"), dict)]
    except ProviderError as exc:
        if "Unrecognized flag: --standalone" in str(exc):
            return []
        raise
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProviderError("opencode", "could not read `opencode debug config`.") from exc


@asked_once("opencode")
def _page_config(opencode_cmd: str) -> str:
    """The config a page run adds to the user's: one agent, without tools.

    The agent keeps the model and variant of the user's default agent. Their MCP servers are
    switched off by name so that none starts for a page. When the names are not
    known they do start, and the agent still cannot call them.
    """
    v2 = bool(_private_server_args(opencode_cmd))
    # v2 drops an entry that is not complete; v1 merges this into the user's.
    off = {"type": "local", "command": ["disabled"], "enabled": False} if v2 else {"enabled": False}
    default_agent = "build"
    agents: dict[str, Any] = {}
    servers: set[str] = set()
    for config in _user_configs(opencode_cmd):
        default_agent = config.get("default_agent") or default_agent
        agents.update(config.get("agents" if v2 else "agent") or {})
        mcp = config.get("mcp") or {}
        servers.update((mcp.get("servers") or {}) if v2 else mcp)

    page_agent: dict[str, Any] = {"mode": "primary", **_NO_TOOLS}
    users_agent = agents.get(default_agent) or {}
    if users_agent.get("variant"):  # v1; v2 has it in the model
        page_agent["variant"] = users_agent["variant"]
    model = users_agent.get("model")
    if isinstance(model, dict):  # v2
        variant = f"#{model['variant']}" if model.get("variant") else ""
        model = f"{model.get('providerID')}/{model.get('model')}{variant}"
    if model:
        page_agent["model"] = model
    return json.dumps(
        {
            **_NO_TOOLS,
            "agent": {_PAGE_AGENT: page_agent},
            "mcp": dict.fromkeys(sorted(servers), off),
        }
    )


@lru_cache(maxsize=4)
def _load_opencode_model_catalog(opencode_cmd: str) -> list[str] | None:
    try:
        completed = _query_opencode(opencode_cmd, ["models"])
    except (OSError, subprocess.SubprocessError):
        return None

    if completed.returncode != 0:
        return None

    return _parse_models_output(completed.stdout) or None


def _parse_model_variants(output: str) -> dict[str, tuple[str, ...]]:
    """``provider/model`` -> variant ids, from OpenCode v2's ``GET /api/model``."""
    try:
        rows = json.loads(output).get("data")
    except (ValueError, AttributeError):
        return {}
    variants: dict[str, tuple[str, ...]] = {}
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, dict) and row.get("providerID") and row.get("id"):
            variants[f"{row['providerID']}/{row['id']}"] = tuple(
                v["id"]
                for v in row.get("variants") or ()
                if isinstance(v, dict) and isinstance(v.get("id"), str)
            )
    return variants


class _VariantsUnavailableError(Exception):
    """The variants could not be read this time, which says nothing about a model."""


def _load_opencode_variants(opencode_cmd: str) -> dict[str, tuple[str, ...]] | None:
    """Each model's variants, or None when they could not be read."""
    try:
        return _read_opencode_variants(opencode_cmd)
    except _VariantsUnavailableError:
        return None


@lru_cache(maxsize=4)
def _read_opencode_variants(opencode_cmd: str) -> dict[str, tuple[str, ...]]:
    """Each model's variants; empty on OpenCode v1, which has none to select.

    A server that has just started answers with an empty list until its
    providers load, so an empty answer is asked for again. A failed read
    raises, which keeps it out of the cache: the next page reads again.
    """
    for attempt in range(_VARIANT_ATTEMPTS):
        if attempt:
            time.sleep(1)
        try:
            completed = _query_opencode(opencode_cmd, ["api", "GET", "/api/model"])
        except (OSError, subprocess.SubprocessError) as exc:
            raise _VariantsUnavailableError from exc
        if completed.returncode != 0:
            with contextlib.suppress(ProviderError):
                if not _private_server_args(opencode_cmd):  # v1
                    return {}
            raise _VariantsUnavailableError
        if variants := _parse_model_variants(completed.stdout):
            return variants
    raise _VariantsUnavailableError


def _variant_modes(variants: tuple[str, ...]) -> tuple[ReasoningMode, ...]:
    """The reasoning modes a model's variants cover; ``off`` is its ``none``."""
    return tuple(
        mode
        for mode in REASONING_MODES
        if mode != "auto" and ("none" if mode == "off" else mode) in variants
    )


def _opencode_model_options(
    opencode_cmd: str,
) -> tuple[ProviderModelOption, ...]:
    catalog = _load_opencode_model_catalog(opencode_cmd)
    if catalog is None:
        return (
            ProviderModelOption(
                model=_DEFAULT_MODEL_LABEL,
                label="OpenCode default",
                reasoning_modes=("auto",),
                recommended=True,
                source="fallback",
                notes="uses opencode config",
            ),
        )

    options: list[ProviderModelOption] = [
        ProviderModelOption(
            model=_DEFAULT_MODEL_LABEL,
            label="OpenCode default",
            reasoning_modes=("auto",),
            recommended=True,
            source="local",
            notes="uses opencode config",
        )
    ]
    variants = _load_opencode_variants(opencode_cmd) or {}
    for model in sorted(catalog):
        options.append(
            ProviderModelOption(
                model=_model_label(model),
                label=model,
                reasoning_modes=("auto", *_variant_modes(variants.get(model, ()))),
                recommended=False,
                source="local",
                notes="",
            )
        )
    return tuple(options)


class OpenCodeProvider(AgentCliProvider):
    """LLM provider backed by ``opencode run``.

    Uses the local opencode CLI for generation. Does not require an API key —
    opencode manages its own authentication via ``opencode providers``.

    Args:
        model:     Optional model identifier in ``provider/model`` format
                   (e.g. ``deepseek/deepseek-v4-pro``). If omitted or
                   ``opencode/default``, opencode uses its configured default.
        repo_path: Working directory the CLI runs in (the subprocess cwd).
        rate_limiter: Accepted for interface consistency; the provider also
            bounds its own subprocess fan-out.
    """

    provider_name = "opencode"
    agent_slug = "opencode"
    command_label = "opencode run"
    concurrency_env = "REPOWISE_OPENCODE_CONCURRENCY"
    error_tail_chars = 1_000

    def exec_timeout_seconds(self) -> float:
        return _EXEC_TIMEOUT_SECONDS  # a module global, so tests can patch it

    def available_model_options(self) -> tuple[ProviderModelOption, ...]:
        return _opencode_model_options(self._executable)

    # Short prose keeps OpenCode's own setting: asking for the variants starts
    # OpenCode, which async callers must not wait for.
    auto_reasoning_is_lightest = True

    def _cli_model(self) -> str | None:
        """The model as OpenCode names it, always ``provider/model``.

        A name without a provider is one of OpenCode's own models: the
        ``opencode/`` of ``opencode/big-pickle`` was taken for our prefix.
        """
        if self._model and "/" not in self._model:
            return f"opencode/{self._model}"
        return self._model

    def supported_reasoning_modes(self) -> tuple[ReasoningMode, ...]:
        model = self._cli_model()
        if not model:
            return ("auto",)
        variants = _load_opencode_variants(self._executable) or {}
        return ("auto", *_variant_modes(variants.get(model, ())))

    def _model_selector(self, reasoning: ReasoningMode) -> str | None:
        """``provider/model``, plus ``#variant`` for a mode the model has.

        A mode it lacks is warned about and left out, as the Claude CLI
        provider does. So is any mode on ``opencode/default``: a variant
        belongs to a named model. When the variants could not be read the mode
        is sent, since only OpenCode's own list can rule it out.
        """
        model = self._cli_model()
        mode = normalize_reasoning(reasoning)
        if mode == "auto":
            return model
        variants = _load_opencode_variants(self._executable) if model else {}
        if variants is None or mode in _variant_modes(variants.get(model or "", ())):
            return f"{model}#{'none' if mode == 'off' else mode}"
        log.warning(
            "opencode.reasoning.unsupported", model=self.model_name, requested=mode, using="auto"
        )
        return model

    @contextlib.contextmanager
    def working_dir(self) -> Iterator[str]:
        # The repo is the subprocess cwd. OpenCode CLI v2 removed ``--dir``
        # (it fails the run with "Unrecognized flag"), and both v1 and v2
        # resolve the project from the working directory.
        yield str(self._repo_path)

    def build_command(self, system_prompt: str, reasoning: ReasoningMode) -> list[str]:
        cmd = [
            self._executable,
            "run",
            "--format",
            "json",
            "--title",
            f"repowise_auto_{uuid.uuid4().hex}",
            "--agent",
            _PAGE_AGENT,
            *_private_server_args(self._executable),
        ]
        # Asked here for subprocess_env, which runs on the event loop.
        _page_config(self._executable)
        selector = self._model_selector(reasoning)
        if selector:
            cmd.extend(["--model", selector])
        return cmd

    def build_stdin(self, system_prompt: str, user_prompt: str) -> str:
        return _combine_prompt(system_prompt, user_prompt)

    def subprocess_env(self) -> dict[str, str]:
        return {
            **os.environ,
            "OPENCODE_CONFIG_CONTENT": _page_config(self._executable),
            **_USER_CONFIG_ONLY,
        }

    def stdout_error(self, stdout: str) -> str | None:
        return _error_event_message(stdout)

    def parse_output(self, stdout: str, stderr: str) -> GeneratedResponse:
        content, usage = _parse_jsonl(stdout)
        if not content:
            raise ProviderError(
                "opencode",
                "opencode run completed but no text was found in JSONL output.",
            )

        usage_payload = {
            **usage,
            "source": "opencode_run",
            "model": self.model_name,
            "stderr": tail(stderr, 1_000),
        }
        if not usage:
            usage_payload["estimated"] = True

        return GeneratedResponse(
            content=content,
            input_tokens=int(usage.get("input", 0) or 0),
            output_tokens=int(usage.get("output", 0) or 0),
            cached_tokens=int((usage.get("cache") or {}).get("read", 0) or 0),
            usage=usage_payload,
        )
