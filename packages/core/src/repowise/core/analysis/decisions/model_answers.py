"""Turning a model's JSON answer into decisions, and counting batches that fail."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

import structlog

from .records import (
    DecisionSourceError,
    EmptyModelResponseError,
    ExtractedDecision,
    TruncatedModelResponseError,
)

logger = structlog.get_logger(__name__)


def _coerce_line(value: object) -> int | None:
    """Read an LLM-reported line number, or ``None`` if it isn't one.

    Models answer ``12``, ``"12"`` and ``"line 12"`` interchangeably; anything
    that isn't a positive integer is no attribution at all and must not be
    guessed at.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        digits = re.search(r"\d+", value)
        if digits:
            line = int(digits.group())
            return line if line > 0 else None
    return None


def _coerce_paths(value: object) -> list[str] | None:
    """A list of path-ish strings out of whatever the model returned.

    ``None`` for an absent *or malformed* key, which falls back to the
    commit's file list; ``[]`` is a real answer that binds the record to
    nothing, so a shape error must never read as one. A bare string is taken
    as a one-element list.
    """
    if value is None:
        return None
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return None
    kept = [v.strip() for v in value if isinstance(v, str) and v.strip()]
    if value and not kept:
        return None
    return kept


def _collect_batches(
    source: str,
    results: list[Any],
) -> list[ExtractedDecision]:
    """Flatten ``asyncio.gather(..., return_exceptions=True)`` output.

    Exceptions are logged per batch. If nothing survived and there was work
    to do, the source failed outright and says so instead of returning a
    zero that reads like an empty repository.
    """
    decisions: list[ExtractedDecision] = []
    errors: list[str] = []
    for result in results:
        if isinstance(result, list):
            decisions.extend(result)
        else:
            errors.append(f"{type(result).__name__}: {result}")
            logger.warning(
                "decision_extractor.batch_failed",
                source=source,
                error=str(result),
            )
    if errors and len(errors) == len(results):
        raise DecisionSourceError(f"all {len(errors)} batch(es) failed — {errors[0]}")
    return decisions


async def _run_batches(
    source: str,
    items: Sequence[Any],
    size: int,
    process: Any,
    failed_calls: Counter[str],
) -> list[ExtractedDecision]:
    """Run *process* over *items* in batches of *size*, concurrently.

    Each batch's failure is contained and counted, here in *failed_calls* and by
    :func:`_collect_batches`, which raises only when every batch failed.
    """
    batches = [items[i : i + size] for i in range(0, len(items), size)]
    results = await asyncio.gather(*[process(b) for b in batches], return_exceptions=True)
    failed_calls[source] += sum(1 for r in results if not isinstance(r, list))
    return _collect_batches(source, list(results))


def _load_json_payload(content: str) -> Any | None:
    """Decode a model's JSON answer, tolerating code fences and surrounding prose."""
    if content.startswith("```"):
        # Remove markdown code fences
        lines = content.split("\n")
        content = "\n".join(line for line in lines if not line.strip().startswith("```"))
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return _embedded_json_array(content)


def _embedded_json_array(content: str) -> Any | None:
    """The outermost ``[...]`` span inside surrounding prose, decoded, else None."""
    match = re.search(r"\[.*\]", content, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group())
    except json.JSONDecodeError:
        return None


def _decision_from_item(item: dict) -> ExtractedDecision:
    """One decision from one object of a model's JSON answer."""
    return ExtractedDecision(
        title=item.get("title", ""),
        context=item.get("context", ""),
        decision=item.get("decision", ""),
        rationale=item.get("rationale", ""),
        alternatives=item.get("alternatives", []),
        consequences=item.get("consequences", []),
        tags=item.get("tags", []),
        # Only the two commit prompts ask for this; elsewhere it stays None.
        proposed_files=_coerce_paths(item.get("affected_files")),
        evidence_commits=[item["commit_sha"]] if "commit_sha" in item else [],
        # The marker this came from, for inline-marker attribution; None elsewhere.
        evidence_line=_coerce_line(item.get("marker_line")),
        source_quote=item.get("source_quote", ""),
    )


def parse_decisions_json(content: str) -> list[ExtractedDecision]:
    """Parse LLM response as JSON array of decisions.

    A blank body raises :class:`EmptyModelResponseError`; every caller
    sits inside a gather or a fallback that counts that as a lost batch.
    """
    content = content.strip()
    if not content:
        raise EmptyModelResponseError(
            "the model returned no content for this batch"
        )
    data = _load_json_payload(content)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    return [
        _decision_from_item(item)
        for item in data
        if isinstance(item, dict) and item.get("title", "")
    ]


def parse_decisions_reply(response: Any) -> list[ExtractedDecision]:
    """Parse a batch reply, which must not have been cut off.

    A reply that stopped at ``max_tokens`` raises
    :class:`TruncatedModelResponseError`: its text would otherwise read as
    ``[]`` and the batch as one with nothing in it.
    """
    if getattr(response, "stop_reason", None) == "max_tokens":
        raise TruncatedModelResponseError(
            "the model's reply for this batch hit max_tokens "
            f"({getattr(response, 'output_tokens', '?')} output tokens)"
        )
    return parse_decisions_json(response.content)
