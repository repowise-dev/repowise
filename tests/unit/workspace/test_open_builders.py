"""Following a query to its send through what a reader used to leave open.

A helper's callers count as complete only when every call that may reach it is
read: under an import alias or a ``partial`` too. A classmethod called through
its class, a call of the repo's own method on ``self``, and a model a generic
repository receives from its constructor are followed when nothing else may
run in their place; otherwise the builder keeps its open site.
"""

from __future__ import annotations

from repowise.core.evidence.statement_join import match_statement, statement_shape
from repowise.core.workspace.statement_sites import (
    StatementSite,
    _file_references,
    attach_functions,
    read_python_sites,
)

MODELS = """
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Shop(Base):
    __tablename__ = "shops"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column()


class Offer(Base):
    __tablename__ = "offers"
    id: Mapped[int] = mapped_column(primary_key=True)
    price: Mapped[int] = mapped_column()
"""

OFFER_ID_PRICE = "SELECT offers.id, offers.price FROM offers"
SHOPS = "SELECT shops.id, shops.name FROM shops"
QUERIES = (
    "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
    "def base():\n    return select(Offer.id, Offer.price)\n"
)


def _spans(texts: dict[str, str]) -> dict[str, list[tuple[int, int, str]]]:
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for path, text in texts.items():
        lines = text.splitlines()
        starts = [
            i + 1
            for i, line in enumerate(lines)
            if line.lstrip().startswith(("def ", "async def "))
        ]
        for i, start in enumerate(starts):
            end = (starts[i + 1] - 1) if i + 1 < len(starts) else len(lines)
            name = lines[start - 1].split("def ", 1)[1].split("(", 1)[0]
            spans.setdefault(path, []).append((start, end, f"{path}::{name}"))
    return spans


def _sites(texts: dict[str, str]) -> list[StatementSite]:
    texts = {"app/models.py": MODELS, **texts}
    return attach_functions(read_python_sites(texts), _spans(texts))


def _issuer(texts: dict[str, str], statement: str) -> tuple[str | None, str | None]:
    match = match_statement(statement_shape(statement), _sites(texts))
    return match.issuer, match.symbol_id


# --- a helper's callers under another name (F-HS-3) ---------------------------


def test_a_call_through_an_import_alias_is_read_as_a_caller() -> None:
    texts = {
        "app/queries.py": QUERIES,
        "app/views.py": (
            "from app.queries import base as offers_query\n\n\n"
            "def prices(db):\n    return db.execute(offers_query()).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/views.py::prices")


def test_a_helper_called_under_an_alias_has_that_caller_too() -> None:
    texts = {
        "app/helpers.py": (
            "def fetch(client, table):\n    return client.table(table).select('*').execute()\n"
        ),
        "app/views.py": (
            "from app.helpers import fetch\n\n\ndef load(client):\n    return fetch(client, 'alpha')\n"
        ),
        "app/jobs.py": (
            "from app.helpers import fetch as grab\n\n\n"
            "def nightly(client):\n"
            "    client.table('other').select('*').execute()\n"
            "    return grab(client, 'alpha')\n"
        ),
    }
    alpha = [(s.file_path, s.line) for s in read_python_sites(texts) if s.name == "alpha"]
    # ``grab`` sends it too: ``load`` alone would name a statement ``nightly`` sends.
    assert sorted(alpha) == [("app/jobs.py", 6), ("app/views.py", 5)]


def test_a_comment_naming_a_helper_does_not_make_its_callers_incomplete() -> None:
    texts = {
        "app/queries.py": QUERIES,
        "app/views.py": (
            "from app.queries import base\n\n\n"
            "def prices(db):\n    return db.execute(base()).all()\n"
        ),
        "app/notes.py": '"""The base of every page."""\n# base, again\nX = 1\n',
    }
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/views.py::prices")


def test_code_that_names_a_helper_without_calling_it_still_does() -> None:
    texts = {
        "app/queries.py": QUERIES,
        "app/views.py": (
            "from app.queries import base\n\n\n"
            "def prices(db):\n    return db.execute(base()).all()\n"
        ),
        "app/registry.py": "from app.queries import base\n\nHANDLERS = {'offers': base}\n",
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


def test_file_references_read_code_and_names_in_strings_not_prose() -> None:
    text = (
        '"""All rows."""\n'
        "import operator\n"
        "from app.rows import rows as r\n"
        "x = all(y)  # all of them\n"
        "fn = getattr(m, 'fetch')\n"
        "task = 'app.jobs.nightly'\n"
        "m.replace = handler\n"
        "label = 'all'\n"
    )
    found = _file_references(text)
    assert found is not None
    assert {"rows", "fetch", "nightly", "replace"} <= found
    assert "all" not in found  # called, in a comment, a docstring and a plain label


def test_a_string_that_names_a_helper_keeps_its_callers_open() -> None:
    texts = {
        "app/queries.py": QUERIES,
        "app/views.py": (
            "from app.queries import base\n\n\n"
            "def prices(db):\n    return db.execute(base()).all()\n"
        ),
        "app/dispatch.py": "import app.queries as q\n\nRUN = getattr(q, 'base')\n",
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


# --- a call whose arguments cannot bind -------------------------------------


def test_a_call_the_helper_cannot_take_is_not_its_caller() -> None:
    texts = {
        "app/queries.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def listing(shop_id):\n    return select(Offer.id, Offer.price)\n"
        ),
        "app/views.py": (
            "from app.queries import listing\n\n\n"
            "def prices(db, shop_id):\n    return db.execute(listing(shop_id)).all()\n\n\n"
            "def other(rows):\n    return rows.listing()\n"
        ),
    }
    # ``rows.listing()`` passes no ``shop_id``: Python would refuse it for ``listing``.
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/views.py::prices")


def test_a_call_the_helper_may_take_still_counts() -> None:
    texts = {
        "app/queries.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def listing(shop_id):\n    return select(Offer.id, Offer.price)\n"
        ),
        "app/views.py": (
            "from app.queries import listing\n\n\n"
            "def prices(db, shop_id):\n    return db.execute(listing(shop_id)).all()\n\n\n"
            "def other(rows, shop_id):\n    return rows.listing(shop_id)\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


# --- a classmethod through its class (F-HS-4) ---------------------------------

CLASS_QUERIES = (
    "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
    "class Queries:\n"
    "    @classmethod\n"
    "    def base(cls):\n        return select(Offer.id, Offer.price)\n"
)


def test_a_classmethod_called_through_its_class_is_followed() -> None:
    texts = {
        "app/queries.py": CLASS_QUERIES,
        "app/views.py": (
            "from app.queries import Queries\n\n\n"
            "def prices(db):\n    return db.execute(Queries.base()).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/views.py::prices")


def test_an_inherited_classmethod_is_not_placed() -> None:
    texts = {
        "app/queries.py": CLASS_QUERIES + "\n\nclass Cheap(Queries):\n    pass\n",
        "app/views.py": (
            "from app.queries import Cheap, Queries\n\n\n"
            "def prices(db):\n    return db.execute(Queries.base()).all()\n\n\n"
            "def cheap(db):\n    return db.execute(Cheap.base()).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


# --- a query handed through partial (F-HS-2) ----------------------------------

ORDERING = (
    "{imp}\nfrom sqlalchemy import select\nfrom app.models import Offer\n\n\n"
    "def _ordered(query, default):\n    return query.order_by(Offer.id)\n\n\n"
    "ordered = partial(_ordered, default='id')\n\n\n"
    "def prices(db):\n    return db.execute(ordered(select(Offer.id, Offer.price))).all()\n"
)


def test_a_functools_or_funcy_partial_is_a_call_of_what_it_wraps() -> None:
    for imp in ("from functools import partial", "from funcy import partial"):
        texts = {"app/views.py": ORDERING.format(imp=imp)}
        assert _issuer(texts, OFFER_ID_PRICE + " ORDER BY offers.id") == (
            "function",
            "app/views.py::prices",
        ), imp


def test_another_librarys_partial_is_not_followed() -> None:
    texts = {"app/views.py": ORDERING.format(imp="from toolz import partial")}
    assert _issuer(texts, OFFER_ID_PRICE + " ORDER BY offers.id")[0] == "ambiguous"


def test_a_parameter_the_partial_sets_is_not_read_as_its_default() -> None:
    texts = {
        "app/rows.py": (
            "from functools import partial\n\n\n"
            "def rows(client, table='alpha'):\n"
            "    return client.table(table).select('*').execute()\n\n\n"
            "beta_rows = partial(rows, table='beta')\n\n\n"
            "def load(client):\n    return beta_rows(client)\n"
        ),
    }
    names = {s.name for s in read_python_sites(texts) if s.verb == "select"}
    assert "alpha" not in names


# --- a model the constructor receives (F-HS-5) --------------------------------

REPOS = """
from sqlalchemy import select
from app.models import Offer, Shop


class Repo:
    def __init__(self, session, model):
        self.session = session
        self.model = model

    def page(self):
        return self.session.execute(self._base()).scalars().all()

    def _base(self):
        return select(self.model)


class OfferRepo(Repo):
    def __init__(self, session):
        super().__init__(session, Offer)


def repos(session):
    return Repo(session, Shop), OfferRepo(session)
"""


def test_a_generic_repository_reads_the_model_each_construction_passes() -> None:
    texts = {"app/repos.py": REPOS}
    assert _issuer(texts, SHOPS) == ("function", "app/repos.py::page")
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/repos.py::page")


def test_a_construction_with_an_unread_model_leaves_the_model_unread() -> None:
    texts = {
        "app/repos.py": REPOS
        + "\n\ndef any_repo(session, model):\n    return Repo(session, model)\n"
    }
    assert _issuer(texts, SHOPS) != ("function", "app/repos.py::page")


def test_a_repository_class_handed_around_leaves_the_model_unread() -> None:
    texts = {"app/repos.py": REPOS + "\n\nFACTORIES = [Repo]\n"}
    assert _issuer(texts, SHOPS) != ("function", "app/repos.py::page")


def test_an_overridden_self_method_is_not_followed() -> None:
    override = "\n\nclass ShopRepo(Repo):\n    def _base(self):\n        return select(Shop.id)\n"
    texts = {"app/repos.py": REPOS + override}
    assert _issuer(texts, SHOPS) != ("function", "app/repos.py::page")


def test_a_subclass_method_reads_the_models_its_own_constructions_pass() -> None:
    cheap = (
        "\n\nclass CheapOffers(OfferRepo):\n"
        "    def cheap(self):\n        return self.session.execute(self._base()).scalars().all()\n"
        "\n\ndef cheap_repo(session):\n    return CheapOffers(session)\n"
    )
    texts = {"app/repos.py": REPOS + cheap}
    sites = _sites(texts)
    lines = (REPOS + cheap).splitlines()
    line = max(i for i, text in enumerate(lines, 1) if "execute(self._base())" in text)
    # ``cheap`` runs on CheapOffers only, whose construction passes Offer.
    assert {s.name for s in sites if s.line == line} == {"offers"}


ROWS = (
    "def rows(client, table='alpha', schema='x'):\n"
    "    return client.table(table).select('*').execute()\n"
)


def test_a_partial_of_another_partial_is_not_followed() -> None:
    texts = {
        "app/rows.py": (
            "from functools import partial\n\n\n" + ROWS + "\n\n"
            "b = partial(a, schema='y')\n"
            "a = partial(rows, table='beta')\n\n\n"
            "def load(client):\n    return b(client)\n"
        ),
    }
    names = {s.name for s in read_python_sites(texts) if s.verb == "select"}
    assert "alpha" not in names


def test_a_partial_called_through_its_module_is_not_read_with_defaults() -> None:
    texts = {
        "app/rows.py": "from functools import partial\n\n\n"
        + ROWS
        + "\n\nbeta_rows = partial(rows, table='beta')\n",
        "app/jobs.py": (
            "import app.rows as rowmod\n\n\n"
            "def load(client):\n"
            "    client.table('other').select('*').execute()\n"
            "    return rowmod.beta_rows(client)\n"
        ),
    }
    names = {s.name for s in read_python_sites(texts) if s.verb == "select"}
    assert "alpha" not in names


def test_a_class_name_bound_again_is_not_placed() -> None:
    texts = {
        "app/queries.py": CLASS_QUERIES + "\n\nclass Other:\n    pass\n\n\nQueries = Other\n",
        "app/views.py": (
            "from app.queries import Queries\n\n\n"
            "def prices(db):\n    return db.execute(Queries.base()).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


def test_a_repository_method_run_on_another_object_leaves_the_model_unread() -> None:
    texts = {"app/repos.py": REPOS + "\n\ndef borrowed(thing):\n    return Repo.page(thing)\n"}
    assert _issuer(texts, SHOPS) != ("function", "app/repos.py::page")


def test_a_subclass_mixin_with_an_attribute_hook_leaves_the_model_unread() -> None:
    mixin = (
        "\n\nclass Hooked:\n"
        "    def __setattr__(self, name, value):\n        object.__setattr__(self, name, value)\n"
        "\n\nclass HookedRepo(Hooked, Repo):\n    pass\n"
        "\n\ndef hooked(session):\n    return HookedRepo(session, Offer)\n"
    )
    texts = {"app/repos.py": REPOS + mixin}
    assert _issuer(texts, SHOPS) != ("function", "app/repos.py::page")


def test_a_parameter_named_like_an_alias_is_not_the_helper() -> None:
    texts = {
        "app/queries.py": QUERIES,
        "app/views.py": (
            "from app.queries import base as pg\n\n\n"
            "def prices(db, pg):\n    return db.execute(pg()).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE) != ("function", "app/views.py::prices")


def test_a_name_assigned_somewhere_keeps_calls_that_cannot_bind_it() -> None:
    texts = {
        "app/queries.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def listing(shop_id):\n    return select(Offer.id, Offer.price)\n"
        ),
        "app/views.py": (
            "from app.queries import listing\n\n\n"
            "def prices(db, shop_id):\n    return db.execute(listing(shop_id)).all()\n"
        ),
        "app/presets.py": (
            "from functools import partial\nfrom app.queries import listing as raw\n\n"
            "listing = partial(raw, shop_id=1)\n"
        ),
        "app/jobs.py": (
            "import app.presets as presets\nfrom sqlalchemy import select\n\n\n"
            "def keep(holder):\n    holder.q = presets.listing()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


def test_a_classmethod_replaced_on_its_class_is_not_followed() -> None:
    texts = {
        "app/queries.py": CLASS_QUERIES,
        "app/views.py": (
            "from app.queries import Queries\n\n\n"
            "def prices(db):\n    return db.execute(Queries.base()).all()\n"
        ),
        "app/patch.py": "from app.queries import Queries\n\nQueries.base = classmethod(lambda cls: None)\n",
    }
    assert _issuer(texts, OFFER_ID_PRICE) != ("function", "app/views.py::prices")


def test_a_method_bound_twice_in_its_class_is_not_followed() -> None:
    twice = REPOS.replace(
        "    def _base(self):\n        return select(self.model)\n",
        "    def _base(self):\n        return select(self.model)\n\n    _base = _base\n",
    )
    texts = {"app/repos.py": twice}
    assert _issuer(texts, SHOPS) != ("function", "app/repos.py::page")


def test_a_model_name_assigned_in_the_constructing_module_is_not_read() -> None:
    texts = {
        "app/repos.py": REPOS.replace(
            "def repos(session):", "Shop = Offer\n\n\ndef repos(session):"
        )
    }
    assert _issuer(texts, SHOPS) != ("function", "app/repos.py::page")


def test_a_comprehension_variable_does_not_hide_a_call() -> None:
    texts = {
        "app/queries.py": QUERIES
        + "\n\ndef again(db):\n    db.execute(base())\n    return [0 for base in ()]\n",
        "app/views.py": (
            "from app.queries import base\n\n\n"
            "def prices(db):\n    return db.execute(base()).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


def test_a_classmethod_rebound_in_its_class_body_is_not_placed() -> None:
    rebound = CLASS_QUERIES + "\n    base = classmethod(lambda cls: None)\n"
    texts = {
        "app/queries.py": rebound,
        "app/views.py": (
            "from app.queries import Queries\n\n\n"
            "def prices(db):\n    return db.execute(Queries.base()).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE) != ("function", "app/views.py::prices")


def test_a_model_rebound_where_it_is_defined_is_not_read() -> None:
    texts = {
        "app/models.py": MODELS + "\n\nShop = Offer\n",
        "app/repos.py": REPOS,
    }
    sites = attach_functions(read_python_sites(texts), _spans(texts))
    match = match_statement(statement_shape(SHOPS), sites)
    assert (match.issuer, match.symbol_id) != ("function", "app/repos.py::page")


def test_type_checking_declarations_on_a_mixin_bind_nothing() -> None:
    mixin = (
        "\n\nfrom typing import TYPE_CHECKING\n\n\nclass Typed:\n"
        "    if TYPE_CHECKING:\n        model: type\n\n"
        "    def cheap(self):\n        return self.session.execute(self._base()).scalars().all()\n"
        "\n\nclass TypedRepo(Typed, Repo):\n    pass\n"
        "\n\ndef typed(session):\n    return TypedRepo(session, Offer)\n"
    )
    texts = {"app/repos.py": REPOS + mixin}
    # ``page`` is still read once per model: the mixin's declarations are no attribute.
    assert {s.name for s in _sites(texts) if s.line == 12} == {"shops", "offers"}
