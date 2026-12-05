"""SQLAlchemy queries as statement sites (``workspace.orm_queries``).

A query is read where it is sent, with what its statement will say; anything
the reader cannot follow keeps an open site, so a statement it may send stays
ambiguous and is never named for another function.
"""

from __future__ import annotations

from repowise.core.evidence.statement_join import match_statement, statement_shape
from repowise.core.workspace.statement_sites import attach_functions, read_python_sites

MODELS = """
from sqlalchemy import ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Shop(Base):
    __tablename__ = "shops"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column()


class Offer(Base):
    __tablename__ = "offers"
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"))
    price: Mapped[int] = mapped_column()
    tags: Mapped[list[str]] = mapped_column()
"""

#: What SQLAlchemy sends for ``select(Offer.id, Offer.price)`` and the like.
OFFER_ID_PRICE = "SELECT offers.id, offers.price FROM offers WHERE offers.shop_id = $1"
OFFER_ALL = (
    "SELECT offers.id, offers.shop_id, offers.price, offers.tags FROM offers WHERE offers.id = $1"
)
OFFER_TAGS = "SELECT offers.tags FROM offers"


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


def _sites(texts: dict[str, str]):
    return attach_functions(read_python_sites(texts), _spans(texts))


def _issuer(texts: dict[str, str], statement: str) -> tuple[str | None, str | None]:
    match = match_statement(statement_shape(statement), _sites({"app/models.py": MODELS, **texts}))
    return match.issuer, match.symbol_id


def test_a_query_built_in_a_helper_is_named_where_it_is_sent() -> None:
    texts = {
        "app/queries.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def base():\n    return select(Offer).where(Offer.price > 0)\n"
        ),
        "app/views.py": (
            "from app.models import Offer\nfrom app.queries import base\n\n\n"
            "def prices(db, shop):\n"
            "    return db.execute(base().with_only_columns(Offer.id, Offer.price)).all()\n\n\n"
            "def tags(db):\n"
            "    return db.scalars(base().with_only_columns(Offer.tags)).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/views.py::prices")
    assert _issuer(texts, OFFER_TAGS) == ("function", "app/views.py::tags")
    # The helper sends nothing itself: no site of its own is left.
    sites = _sites({"app/models.py": MODELS, **texts})
    assert not [s for s in sites if s.file_path == "app/queries.py"]


def test_a_query_passed_to_a_helper_that_sends_it_is_read_with_the_callers_value() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def _run(db, stmt):\n    return db.execute(stmt.order_by(Offer.id)).all()\n\n\n"
            "def prices(db):\n    return _run(db, select(Offer.id, Offer.price))\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/views.py::_run")


def test_a_query_stored_on_an_object_keeps_its_open_site() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def prices(db):\n    return db.execute(select(Offer.id, Offer.price)).all()\n\n\n"
            "def remember(holder):\n    holder.query = select(Offer.id, Offer.price)\n"
        ),
    }
    # ``remember`` may send it from anywhere: ambiguous, never ``prices``.
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


def test_a_query_handed_to_code_outside_the_repo_keeps_its_open_site() -> None:
    texts = {
        "app/views.py": (
            "import pandas\nfrom sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def prices(db):\n    return db.execute(select(Offer.id, Offer.price)).all()\n\n\n"
            "def frame(db):\n    return pandas.read_sql(select(Offer.id, Offer.price), db)\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


def test_a_helper_whose_callers_are_not_all_placed_keeps_its_open_site() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def base():\n    return select(Offer.id, Offer.price)\n\n\n"
            "def prices(db):\n    return db.execute(base()).all()\n\n\n"
            "HANDLERS = [base]\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


def test_a_count_reads_as_a_select_through_its_subquery() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import func, select\nfrom app.models import Offer\n\n\n"
            "def count_tags(db):\n"
            "    sub = select(Offer.tags).subquery()\n"
            "    return db.scalar(select(func.count()).select_from(sub))\n\n\n"
            "def count_ids(db):\n"
            "    sub = select(Offer.id).subquery()\n"
            "    return db.scalar(select(func.count()).select_from(sub))\n"
        ),
    }
    tags = "SELECT count(*) AS count_1 FROM (SELECT offers.tags AS tags FROM offers) AS anon_1"
    ids = "SELECT count(*) AS count_1 FROM (SELECT offers.id AS id FROM offers) AS anon_1"
    assert _issuer(texts, tags) == ("function", "app/views.py::count_tags")
    assert _issuer(texts, ids) == ("function", "app/views.py::count_ids")
    # A plain select of the same table is no count.
    assert _issuer(texts, OFFER_TAGS)[0] is None


def test_a_legacy_query_and_its_count() -> None:
    texts = {
        "app/views.py": (
            "from app.models import Offer\n\n\n"
            "def listing(session):\n"
            "    q = session.query(Offer).filter(Offer.price > 0)\n"
            "    return q.count(), q.all()\n"
        ),
    }
    count = (
        "SELECT count(*) AS count_1 FROM (SELECT offers.id AS offers_id, offers.shop_id AS "
        "offers_shop_id, offers.price AS offers_price, offers.tags AS offers_tags FROM offers "
        "WHERE offers.price > $1) AS anon_1"
    )
    rows = (
        "SELECT offers.id AS offers_id, offers.shop_id AS offers_shop_id, offers.price AS "
        "offers_price, offers.tags AS offers_tags FROM offers WHERE offers.price > $1"
    )
    assert _issuer(texts, count) == ("function", "app/views.py::listing")
    assert _issuer(texts, rows) == ("function", "app/views.py::listing")


def test_get_sends_the_models_columns() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def one(db, offer_id):\n    return db.get(Offer, offer_id)\n\n\n"
            "def tags(db):\n    return db.scalars(select(Offer.tags)).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ALL) == ("function", "app/views.py::one")


def test_a_model_with_an_unread_base_reads_its_own_columns_as_a_floor() -> None:
    models = MODELS.replace("class Offer(Base):", "class Offer(Base, ExternalMixin):")
    texts = {
        "app/models.py": "from vendor_lib import ExternalMixin\n" + models,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def one(db, offer_id):\n    return db.scalars(select(Offer)).all()\n"
        ),
    }
    sites = [s for s in _sites(texts) if s.file_path == "app/views.py"]
    assert len(sites) == 1 and sites[0].columns is not None
    assert not sites[0].columns.closed
    assert {"id", "price"} <= sites[0].columns.required


def test_a_relationship_loads_from_no_function() -> None:
    models = (
        MODELS
        + """

class Listing(Base):
    __tablename__ = "listings"
    id: Mapped[int] = mapped_column(primary_key=True)
    offers: Mapped[list[Offer]] = relationship()
"""
    )
    texts = {
        "app/models.py": models,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def one(db, offer_id):\n    return db.get(Offer, offer_id)\n"
        ),
    }
    lazy = (
        "SELECT offers.id, offers.shop_id, offers.price, offers.tags FROM offers "
        "WHERE $1::INTEGER = offers.listing_id"
    )
    # A lazy load of ``Listing.offers`` selects the same columns: never ``one``.
    match = match_statement(statement_shape(lazy), _sites(texts))
    assert match.issuer == "ambiguous"
    assert any(s.via == "lazy" and s.symbol_id is None for s in match.sites)


def test_a_send_whose_from_is_unread_stays_open_on_the_tables_it_names() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\nfrom app.cols import COLS\n\n\n"
            "def listed(db):\n    return db.execute(select(*COLS).where(Offer.price > 0)).all()\n\n\n"
            "def prices(db):\n    return db.execute(select(Offer.id, Offer.price)).all()\n"
        ),
    }
    # ``listed`` may send ``offers.id, offers.price``: ambiguous, never ``prices``.
    assert _issuer(texts, OFFER_ID_PRICE)[0] == "ambiguous"


def test_select_and_helpers_imported_inside_the_function_are_read() -> None:
    texts = {
        "app/queries.py": (
            "def base():\n    from sqlalchemy import select\n    from app.models import Offer\n"
            "    return select(Offer.id, Offer.price)\n"
        ),
        "app/views.py": (
            "def prices(db):\n    from app.queries import base\n    return db.execute(base()).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/views.py::prices")


def test_a_select_inside_an_update_is_part_of_that_statement() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select, update\nfrom app.models import Offer, Shop\n\n\n"
            "def close(db):\n"
            "    ids = select(Shop.id).where(Shop.name == 'x')\n"
            "    db.execute(update(Offer).where(Offer.shop_id.in_(ids)).values(price=0))\n\n\n"
            "def shop_ids(db):\n    return db.scalars(select(Shop.id)).all()\n"
        ),
    }
    assert _issuer(texts, "SELECT shops.id FROM shops") == ("function", "app/views.py::shop_ids")


def test_load_only_keeps_the_primary_key() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom sqlalchemy.orm import load_only\n"
            "from app.models import Offer\n\n\n"
            "def light(db):\n"
            "    return db.scalars(select(Offer).options(load_only(Offer.price))).all()\n"
        ),
    }
    assert _issuer(texts, "SELECT offers.id, offers.price FROM offers") == (
        "function",
        "app/views.py::light",
    )


def test_a_query_sent_by_a_helper_the_reader_cannot_place_names_no_builder() -> None:
    # ``paginate`` reached through a package re-export: the call is not placed, so
    # the builder's open site is the only candidate. It is built in ``listing``
    # but sent in ``paginate``: never named for the builder.
    texts = {
        "app/db/__init__.py": "from app.db.meta import paginate\n",
        "app/db/meta.py": (
            "from sqlalchemy import func, select\n\n\n"
            "def paginate(session, query):\n"
            "    return session.scalar(select(func.count()).select_from(query.subquery()))\n"
        ),
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.db import paginate\nfrom app.models import Offer\n\n\n"
            "def listing(session):\n    return paginate(session, select(Offer).order_by(Offer.price))\n"
        ),
    }
    count = (
        "SELECT count(*) AS count_1 FROM (SELECT offers.id AS id, offers.shop_id AS shop_id, "
        "offers.price AS price, offers.tags AS tags FROM offers ORDER BY offers.price) AS anon_1"
    )
    assert _issuer(texts, count) == ("ambiguous", None)
