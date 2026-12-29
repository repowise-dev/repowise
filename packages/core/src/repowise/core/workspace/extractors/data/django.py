"""Django model provider dialect: default ``<app_label>_<model_name>`` tables.

Explicit ``Meta.db_table`` declarations are already emitted at
:attr:`ContractOrigin.EXPLICIT_TABLE` by :class:`.orm_models.SqlAlchemyDjangoDialect`.
This dialect covers concrete Django models that rely on Django's default table
name, reusing :func:`repowise.core.analysis.health.perf.orm_models.read_django_models`
in a :class:`..dialect.RepoPass` so ``AppConfig.label`` in ``apps.py`` and
abstract bases in other modules are resolved across the repo.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.analysis.health.perf.orm_models import read_django_models
from repowise.core.workspace.origins import ContractOrigin

from ..langs import PYTHON
from .dialect import build_table_provider

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext


class _DjangoModelPass:
    def __init__(self, framework: str) -> None:
        self._framework = framework
        self._ctxs: dict[str, ScanContext] = {}

    def scan(self, ctx: ScanContext) -> None:
        self._ctxs[ctx.rel_path] = ctx

    def finish(self) -> list[Contract]:
        if not self._ctxs:
            return []
        texts = {path: ctx.content for path, ctx in self._ctxs.items()}
        django = read_django_models(texts)
        out: list[Contract] = []
        seen: set[tuple[str, str]] = set()
        for model in django.models.values():
            if model.proxy or model.table is None:
                continue
            cls = django.classes[model.key]
            if "db_table" in cls.meta:
                continue
            ctx = self._ctxs.get(model.path)
            if ctx is None:
                continue
            key = (model.path, model.table)
            if key in seen:
                continue
            seen.add(key)
            contract = build_table_provider(
                ctx,
                table_raw=model.table,
                framework=self._framework,
                line=model.line,
                origin=ContractOrigin.NAME_CONVENTION,
            )
            if contract is not None:
                out.append(contract)
        return out


class DjangoModelDialect:
    """Django models without ``Meta.db_table``: ``<app_label>_<model_name>``."""

    name = "django-models"
    extensions = PYTHON
    requires = ("django",)

    def file_gate(self, ctx: ScanContext) -> bool:
        return (
            ctx.rel_path == "apps.py"
            or ctx.rel_path.endswith("/apps.py")
            or ctx.has_any(self.requires)
        )

    def repo_pass(self) -> _DjangoModelPass:
        return _DjangoModelPass(self.name)

    def extract(self, ctx: ScanContext) -> list[Contract]:
        """One file on its own (the extractor uses :meth:`repo_pass` instead)."""
        repo_pass = self.repo_pass()
        repo_pass.scan(ctx)
        return repo_pass.finish()


__all__ = ["DjangoModelDialect"]
