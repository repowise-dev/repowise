"""SQLAlchemy queries as statement sites (``workspace.orm_queries``).

A query is read where it is sent, with what its statement will say; anything
the reader cannot follow keeps an open site, so a statement it may send stays
ambiguous and is never named for another function.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.evidence.statement_join import match_statement, statement_shape
from repowise.core.workspace.statement_sites import (
    _touches,
    attach_functions,
    graph_calls,
    read_python_sites,
)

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
OFFER_ID_PRICE_ONLY = "SELECT offers.id, offers.price FROM offers"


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


def _sites(texts: dict[str, str], graph=None):
    return attach_functions(read_python_sites(texts, graph=graph), _spans(texts))


def _issuer(texts: dict[str, str], statement: str, graph=None) -> tuple[str | None, str | None]:
    sites = _sites({"app/models.py": MODELS, **texts}, graph)
    match = match_statement(statement_shape(statement), sites)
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
    where = " WHERE offers.price > $1"
    assert _issuer(texts, OFFER_ID_PRICE_ONLY + where) == ("function", "app/views.py::prices")
    assert _issuer(texts, OFFER_TAGS + where) == ("function", "app/views.py::tags")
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
    statement = OFFER_ID_PRICE_ONLY + " ORDER BY offers.id"
    assert _issuer(texts, statement) == ("function", "app/views.py::_run")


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


def test_get_sends_what_a_refresh_sends_so_it_stays_ambiguous() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def one(db, offer_id):\n    return db.get(Offer, offer_id)\n\n\n"
            "def tags(db):\n    return db.scalars(select(Offer.tags)).all()\n"
        ),
    }
    sites = _sites({"app/models.py": MODELS, **texts})
    match = match_statement(statement_shape(OFFER_ALL), sites)
    # An expired instance's refresh sends the same text from no function.
    assert match.issuer == "ambiguous"
    assert {s.symbol_id for s in match.sites} == {"app/views.py::one", None}
    one = next(s for s in sites if s.symbol_id == "app/views.py::one")
    assert one.columns is not None and one.columns.closed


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
    assert _issuer(texts, OFFER_ID_PRICE_ONLY) == ("function", "app/views.py::prices")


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


def _paginated(reexport: str) -> dict[str, str]:
    return {
        "app/db/__init__.py": reexport,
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


#: What ``paginate`` sends for ``listing``'s query.
PAGINATED_COUNT = (
    "SELECT count(*) AS count_1 FROM (SELECT offers.id AS id, offers.shop_id AS shop_id, "
    "offers.price AS price, offers.tags AS tags FROM offers ORDER BY offers.price) AS anon_1"
)


def test_a_query_sent_by_a_helper_the_reader_cannot_place_names_no_builder() -> None:
    # ``paginate`` reached through a star re-export: the call is not placed, so
    # the builder's open site is the only candidate. It is built in ``listing``
    # but sent in ``paginate``: never named for the builder.
    texts = _paginated("from app.db.meta import *\n")
    assert _issuer(texts, PAGINATED_COUNT) == ("ambiguous", None)


def test_a_helper_the_code_graph_resolves_through_a_reexport_is_placed() -> None:
    # ``from app.db import paginate`` where ``app/db/__init__.py`` re-exports it
    # from ``meta``: the module's own imports do not place the call, the stored
    # code graph does (an import-scoped edge), so the send is named where it runs.
    texts = _paginated("from app.db.meta import paginate\n")
    edge = ("app/views.py::listing", "app/db/meta.py::paginate", 0.9, "[7]")
    assert _issuer(texts, PAGINATED_COUNT, graph_calls([edge])) == (
        "function",
        "app/db/meta.py::paginate",
    )
    # A repo-wide name match (0.75) never places it.
    weak = graph_calls([(*edge[:2], 0.75, edge[3])])
    assert _issuer(texts, PAGINATED_COUNT, weak) == ("ambiguous", None)
    # Nor does an edge with several call lines (its confidence is its best call's).
    several = graph_calls([(*edge[:3], "[7, 9]")])
    assert _issuer(texts, PAGINATED_COUNT, several) == ("ambiguous", None)
    # Nor a line holding a second call of that name (the edge may be the other's).
    same_line = dict(texts)
    same_line["app/views.py"] = texts["app/views.py"].replace(
        "order_by(Offer.price))", "order_by(Offer.price)), pager.paginate(1)"
    )
    assert _issuer(same_line, PAGINATED_COUNT, graph_calls([edge]))[0] == "ambiguous"
    # Nor an edge the graph draws to two functions of that name on the line.
    two = graph_calls([edge, ("app/views.py::listing", "app/db/alt.py::paginate", 0.9, "[7]")])
    texts["app/db/alt.py"] = texts["app/db/meta.py"]
    assert _issuer(texts, PAGINATED_COUNT, two) == ("ambiguous", None)


#: ``Shop`` with listings, for the join reads.
JOINED = """
from sqlalchemy import ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Shop(Base):
    __tablename__ = "shops"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column()
    listings: Mapped[list["Listing"]] = relationship(back_populates="shop")


class Listing(Base):
    __tablename__ = "listings"
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"))
    shop: Mapped["Shop"] = relationship(back_populates="listings")


class Offer(Base):
    __tablename__ = "offers"
    id: Mapped[int] = mapped_column(primary_key=True)
    price: Mapped[int] = mapped_column()
"""

PARENTS = """
from sqlalchemy import Column, ForeignKey, Integer
from sqlalchemy.orm import DeclarativeBase, backref, relationship


class Base(DeclarativeBase):
    pass


class Parent(Base):
    __tablename__ = "parents"
    id = Column(Integer, primary_key=True)
    children = relationship("Child", backref=backref("parent", lazy="joined"), lazy="raise")


class Child(Base):
    __tablename__ = "children"
    id = Column(Integer, primary_key=True)
    parent_id = Column(Integer, ForeignKey("parents.id"))
"""


def _match(texts: dict[str, str], statement: str):
    return match_statement(statement_shape(statement), _sites(texts))


def _named(texts: dict[str, str], statement: str) -> tuple[str | None, str | None]:
    match = _match(texts, statement)
    return match.issuer, match.symbol_id


def test_a_join_starts_from_the_table_its_onclause_names_not_the_first_column() -> None:
    texts = {
        "app/models.py": JOINED,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Listing, Offer, Shop\n\n\n"
            "def joined(db):\n"
            "    stmt = select(Offer.id, Shop.name).join(Listing, Listing.shop_id == Shop.id)\n"
            "    return db.execute(stmt).all()\n\n\n"
            "def names(db):\n    return db.execute(select(Shop.name, Shop.id)).all()\n\n\n"
            "def from_shop(db):\n"
            "    stmt = select(Shop.name).join(Listing, Listing.shop_id == Shop.id)\n"
            "    return db.execute(stmt).all()\n"
        ),
    }
    # What SQLAlchemy 2.0 sends for ``joined``: its FROM is shops, not offers.
    joined = (
        "SELECT offers.id, shops.name FROM shops "
        "JOIN listings ON listings.shop_id = shops.id, offers"
    )
    match = _match(texts, joined)
    assert match.issuer == "ambiguous"
    assert "app/views.py::names" in {s.symbol_id for s in match.sites}
    one = "SELECT shops.name FROM shops JOIN listings ON listings.shop_id = shops.id"
    assert _named(texts, one) == ("function", "app/views.py::from_shop")


def test_a_join_on_a_relationship_starts_from_its_owner() -> None:
    texts = {
        "app/models.py": JOINED,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Listing, Offer, Shop\n\n\n"
            "def shop_names(db):\n"
            "    return db.execute(select(Shop.name).join(Shop.listings)).all()\n\n\n"
            "def offers(db):\n    return db.scalars(select(Offer).join(Shop.listings)).all()\n\n\n"
            "def inferred(db):\n    return db.execute(select(Offer.id).join(Listing)).all()\n"
        ),
    }
    names = "SELECT shops.name FROM shops JOIN listings ON shops.id = listings.shop_id"
    assert _named(texts, names) == ("function", "app/views.py::shop_names")
    rows = (
        "SELECT offers.id, offers.price FROM shops "
        "JOIN listings ON shops.id = listings.shop_id, offers"
    )
    assert _match(texts, rows).issuer != "function"
    # ``join(Listing)`` infers its left side from foreign keys: unread, never named.
    sites = [s for s in _sites(texts) if s.symbol_id == "app/views.py::inferred"]
    assert sites and all(s.via == "open" for s in sites)


def test_a_backref_that_joins_adds_to_the_targets_select() -> None:
    texts = {
        "app/models.py": PARENTS,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Child\n\n\n"
            "def children(db):\n    return db.scalars(select(Child)).all()\n\n\n"
            "def legacy(db):\n    return db.session.execute(db.select(Child)).scalars().all()\n"
        ),
    }
    statement = (
        "SELECT children.id, children.parent_id, parents_1.id AS id_1 FROM children "
        "LEFT OUTER JOIN parents AS parents_1 ON parents_1.id = children.parent_id"
    )
    match = _match(texts, statement)
    assert match.issuer == "ambiguous"
    assert {"app/views.py::children", "app/views.py::legacy"} <= {s.symbol_id for s in match.sites}


def test_a_joined_load_leaves_the_columns_and_form_unread() -> None:
    models = PARENTS.replace(
        'relationship("Child", backref=backref("parent", lazy="joined"), lazy="raise")',
        'relationship("Child")',
    )
    head = (
        "from sqlalchemy import select\nfrom sqlalchemy.orm import joinedload\n"
        "from app.models import Parent\n\n\n"
    )
    page = (
        "def page(db):\n"
        "    stmt = select(Parent).options(joinedload(Parent.children)).limit(10)\n"
        "    return db.scalars(stmt).unique().all()\n"
    )
    counted = (
        "def counted(session):\n"
        "    return session.query(Parent).options(joinedload(Parent.children)).count()\n"
    )
    # A limited joined load wraps the parents in a subquery: never "not derived".
    limited = (
        "SELECT anon_1.id, children_1.id AS id_1, children_1.parent_id FROM (SELECT "
        "parents.id AS id FROM parents LIMIT $1) AS anon_1 LEFT OUTER JOIN children AS "
        "children_1 ON anon_1.id = children_1.parent_id"
    )
    match = _match({"app/models.py": models, "app/views.py": head + page}, limited)
    assert match.issuer == "ambiguous"
    assert "app/views.py::page" in {s.symbol_id for s in match.sites}
    # Its count drops the joined load; the inner list is not read, the count is.
    count = (
        "SELECT count(*) AS count_1 FROM (SELECT parents.id AS parents_id FROM parents) AS anon_1"
    )
    texts = {"app/models.py": models, "app/views.py": head + counted}
    assert _named(texts, count) == ("function", "app/views.py::counted")


_COUNTED_PARENT = """
from sqlalchemy import Column, ForeignKey, Integer, func, select
from sqlalchemy.orm import DeclarativeBase, column_property, declared_attr


class Base(DeclarativeBase):
    pass


class Child(Base):
    __tablename__ = "children"
    id = Column(Integer, primary_key=True)
    parent_id = Column(Integer, ForeignKey("parents.id"))


class Counted:
    @declared_attr
    def n_children(cls):
        return column_property(select(func.count(Child.id)).scalar_subquery())


class Parent(Counted, Base):
    __tablename__ = "parents"
    id = Column(Integer, primary_key=True)
"""


def test_a_model_not_read_whole_says_nothing_of_its_select_lists_form() -> None:
    texts = {
        "app/models.py": _COUNTED_PARENT,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Parent\n\n\n"
            "def parents(db):\n    return db.scalars(select(Parent)).all()\n\n\n"
            "def legacy(db):\n    return db.session.execute(db.select(Parent)).scalars().all()\n"
        ),
    }
    statement = (
        "SELECT (SELECT count(children.id) AS count_1 FROM children WHERE children.parent_id = "
        "parents.id) AS anon_1, parents.id FROM parents"
    )
    match = _match(texts, statement)
    assert match.issuer == "ambiguous"
    site = next(s for s in match.sites if s.symbol_id == "app/views.py::parents")
    assert site.clauses is not None
    assert (site.clauses.computed, site.clauses.derived) == (None, None)


def test_a_send_waiting_on_a_caller_that_is_not_read_keeps_its_builders_open() -> None:
    texts = {
        "app/queries.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def base():\n    return select(Offer.id, Offer.price)\n"
        ),
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer, Shop\n"
            "from app.queries import base\n\n\n"
            "def plain(db):\n    return db.execute(base()).all()\n\n\n"
            "class Svc:\n"
            "    def joined(self, db, sub):\n"
            "        return db.execute(base().join(sub, sub.c.id == Offer.shop_id)).all()\n\n\n"
            "def handler(db, svc):\n"
            '    sub = select(Shop.id).where(Shop.name == "x").subquery()\n'
            "    return svc.joined(db, sub)\n"
        ),
    }
    # ``svc.joined`` is not placed: what ``joined`` sends is never ``plain``'s alone.
    statement = (
        "SELECT offers.id, offers.price FROM offers JOIN (SELECT shops.id AS id FROM shops "
        "WHERE shops.name = $1) AS anon_1 ON anon_1.id = offers.shop_id"
    )
    assert _issuer(texts, statement)[0] == "ambiguous"


def test_a_query_distinct_on_one_column_is_named() -> None:
    texts = {
        "app/views.py": (
            "from app.models import Offer\n\n\n"
            "def ids(session):\n"
            "    return session.query(Offer.id).distinct().order_by(Offer.price).all()\n"
        ),
    }
    statement = "SELECT DISTINCT offers.id AS offers_id FROM offers ORDER BY offers.price"
    assert _issuer(texts, statement) == ("function", "app/views.py::ids")


def test_a_model_passed_as_an_argument_is_read_where_it_is_selected() -> None:
    texts = {
        "app/models.py": MODELS,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def run(db, model):\n    return db.execute(select(model.id, model.price)).all()\n\n\n"
            "def caller(db):\n    return run(db, Offer)\n\n\n"
            "def prices(db):\n    return db.execute(select(Offer.id, Offer.price)).all()\n"
        ),
    }
    match = _match(texts, "SELECT offers.id, offers.price FROM offers")
    assert match.issuer == "ambiguous"
    assert {"app/views.py::run", "app/views.py::prices"} <= {s.symbol_id for s in match.sites}


def test_a_columns_name_keyword_and_deferred_groups_are_read() -> None:
    models = MODELS.replace(
        "price: Mapped[int] = mapped_column()",
        'price: Mapped[int] = mapped_column(name="price_cents")',
    ).replace(
        "tags: Mapped[list[str]] = mapped_column()",
        'tags: Mapped[list[str]] = mapped_column(deferred_group="extra")',
    )
    texts = {
        "app/models.py": models,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def prices(db):\n    return db.execute(select(Offer.id, Offer.price)).all()\n\n\n"
            "def rows(db):\n    return db.scalars(select(Offer)).all()\n"
        ),
    }
    assert _named(texts, "SELECT offers.id, offers.price_cents FROM offers") == (
        "function",
        "app/views.py::prices",
    )
    rows = next(s for s in _sites(texts) if s.symbol_id == "app/views.py::rows")
    # A deferred column is left out of the entity's select.
    assert rows.columns is not None
    assert rows.columns.required == {"id", "shop_id", "price_cents"}


def test_a_repo_wrapper_named_like_a_send_is_not_read_as_one() -> None:
    texts = {
        "app/store.py": (
            "from app.models import Offer\n\n\n"
            "class Store:\n"
            "    def execute(self, stmt):\n"
            "        return self.session.execute(stmt.with_only_columns(Offer.tags))\n"
        ),
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "class Service:\n"
            "    def listed(self):\n"
            "        return self.store.execute(select(Offer.id, Offer.price))\n\n\n"
            "def tags(db):\n    return db.scalars(select(Offer.tags)).all()\n"
        ),
    }
    # ``Store.execute`` sends ``offers.tags`` for ``listed`` too: never ``tags`` alone.
    assert _issuer(texts, OFFER_TAGS)[0] == "ambiguous"


def test_get_is_a_wrapper_only_when_a_repo_get_takes_two_arguments() -> None:
    view = (
        "from app.models import Offer\n\n\n"
        "class Service:\n"
        "    def one(self, offer_id):\n"
        "        return self.store.get(Offer, offer_id)\n"
    )

    def sent(store: str) -> bool:
        texts = {"app/models.py": MODELS, "app/store.py": store, "app/views.py": view}
        return any(s.file_path == "app/views.py" and s.via == "model" for s in _sites(texts))

    assert not sent("class Store:\n    def get(self, model, key):\n        return None\n")
    assert sent("class Cache:\n    def get(self, key):\n        return None\n")


def test_a_session_named_receiver_sends_unless_a_session_subclass_wraps_the_send() -> None:
    view = (
        "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
        "def one(session, offer_id):\n"
        "    with session.begin():\n"
        "        return db.session.get(Offer, offer_id)\n\n\n"
        "def listed(maker):\n"
        "    with maker() as session:\n"
        "        return session.execute(select(Offer.id, Offer.price)).all()\n"
    )

    def sent(wrapper: str) -> set[int]:
        texts = {"app/models.py": MODELS, "app/store.py": wrapper, "app/views.py": view}
        return {s.line for s in _sites(texts) if s.file_path == "app/views.py" and s.via == "model"}

    methods = (
        "    def get(self, model, key):\n        return self.cache[model, key]\n\n"
        "    def execute(self, stmt):\n        return self.cache[stmt]\n"
    )
    assert sent("class Store:\n" + methods) == {7, 12}
    # A wrapper that passes its parameter on may hold a session (``db.session = Store()``).
    forwards = (
        "    def get(self, model, key):\n        return self.db.get(model, key)\n\n"
        "    def execute(self, stmt):\n        return self.db.execute(stmt.where(True))\n"
    )
    assert sent("class Store:\n" + forwards) == set()
    # A route handler that uses its key inside a query of its own wraps nothing.
    handler = (
        "from sqlalchemy import select\nfrom app.models import Shop\n\n\n"
        "class ShopApi:\n"
        "    def get(self, shop_id, page):\n"
        "        return db.session.execute(select(Shop).where(Shop.id == shop_id))\n"
    )
    assert sent(handler) == {7, 12}
    session = "from sqlalchemy.orm import Session\n\n\nclass TenantSession(Session):\n"
    assert sent(session + methods) == set()
    # Through the file's own base class too.
    base = "from sqlalchemy.orm import Session\n\n\nclass Base(Session):\n    pass\n\n\n"
    assert sent(base + "class Tenant(Base):\n" + methods) == set()


def test_version_mapper_args_leave_a_models_filters_read() -> None:
    def filters(mapper_args: str):
        models = MODELS.replace(
            '    __tablename__ = "shops"\n',
            f'    __tablename__ = "shops"\n    __mapper_args__ = {mapper_args}\n',
        )
        texts = {
            "app/models.py": models,
            "app/views.py": (
                "from sqlalchemy import select\nfrom app.models import Shop\n\n\n"
                "def named(db, name):\n"
                "    return db.execute(select(Shop.id).where(Shop.name == name)).all()\n"
            ),
        }
        site = next(s for s in _sites(texts) if s.file_path == "app/views.py")
        return site.filters

    assert filters('{"version_id_col": "id", "eager_defaults": True}') is not None
    assert filters('{"polymorphic_on": "name"}') is None
    assert filters("make_args()") is None


def test_a_relationship_or_refresh_load_never_sends_an_aggregate() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import func, select\nfrom app.models import Offer\n\n\n"
            "def priced(db, shop):\n"
            "    return db.scalar(select(func.count(Offer.id)).where(Offer.shop_id == shop))\n"
        ),
    }
    models = MODELS + (
        "\n\nclass Store(Base):\n"
        '    __tablename__ = "stores"\n'
        "    id: Mapped[int] = mapped_column(primary_key=True)\n"
        '    offers = relationship("Offer")\n'
    )
    count = "SELECT count(offers.id) AS count_1 FROM offers WHERE offers.shop_id = $1"
    sites = _sites({**texts, "app/models.py": models})
    match = match_statement(statement_shape(count), sites)
    assert (match.issuer, match.symbol_id) == ("function", "app/views.py::priced")
    # The relationship's own load still agrees with the plain select it sends.
    load = "SELECT offers.id, offers.shop_id, offers.price, offers.tags FROM offers WHERE $1 = offers.shop_id"
    assert match_statement(statement_shape(load), sites).issuer != "function"
    # A column_property set after the class may make any load an expression.
    late = (
        models + "\n\nOffer.n = column_property(select(func.count(Offer.id)).scalar_subquery())\n"
    )
    sites = _sites({**texts, "app/models.py": late})
    assert match_statement(statement_shape(count), sites).issuer == "ambiguous"


def test_a_select_over_a_module_list_of_columns_is_read() -> None:
    texts = {
        "app/cols.py": "from app.models import Offer\n\nCOLUMNS = (Offer.id, Offer.price)\n",
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n"
            "from app.cols import COLUMNS\n\n\n"
            "LOCAL = [Offer.tags]\n\n\n"
            "def listed(db, shop):\n"
            "    return db.execute(select(*COLUMNS).where(Offer.shop_id == shop)).all()\n\n\n"
            "def tags(db):\n    return db.scalars(select(*LOCAL)).all()\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE) == ("function", "app/views.py::listed")
    assert _issuer(texts, OFFER_TAGS) == ("function", "app/views.py::tags")


def test_an_unplaced_send_alone_is_never_named() -> None:
    texts = {
        "app/models.py": MODELS,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n"
            "from app.cols import COLS\n\n\n"
            "def listed(db):\n    return db.execute(select(*COLS).where(Offer.price > 0)).all()\n"
        ),
    }
    statement = "SELECT offers.id, offers.price FROM offers WHERE offers.price > $1"
    assert _match(texts, statement).issuer == "ambiguous"
    sites = [s for s in _sites(texts) if s.file_path == "app/views.py"]
    assert sites and all(s.via == "open" for s in sites)


def test_an_escaped_query_keeps_an_open_site_on_the_from_it_had_when_it_went() -> None:
    texts = {
        "app/models.py": MODELS,
        "app/views.py": (
            "import pandas\nfrom sqlalchemy import func, select\nfrom app.models import Offer\n\n\n"
            "def frame(db):\n"
            "    stmt = select(func.count()).select_from(Offer)\n"
            "    return pandas.read_sql(stmt, db)\n\n\n"
            "def count_offers(db):\n"
            "    return db.scalar(select(func.count()).select_from(Offer))\n"
        ),
    }
    match = _match(texts, "SELECT count(*) AS count_1 FROM offers")
    assert match.issuer == "ambiguous"
    assert any(s.via == "open" and s.symbol_id == "app/views.py::frame" for s in match.sites)


def test_a_deferred_columns_load_and_a_refresh_come_from_no_function() -> None:
    models = MODELS.replace(
        "tags: Mapped[list[str]] = mapped_column()",
        "tags: Mapped[list[str]] = mapped_column(deferred=True)",
    )
    texts = {
        "app/models.py": models,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def show(db):\n"
            "    offer = db.scalars(select(Offer).where(Offer.price > 0)).first()\n"
            "    return offer.tags\n\n\n"
            "def tags_of(db, offer_id):\n"
            "    return db.scalars(select(Offer.tags).where(Offer.id == offer_id)).all()\n\n\n"
            "def by_id(db, offer_id):\n"
            "    stmt = select(Offer.id, Offer.shop_id, Offer.price).where(Offer.id == offer_id)\n"
            "    return db.execute(stmt).all()\n\n\n"
            "def all_tags(db):\n    return db.scalars(select(Offer.tags)).all()\n"
        ),
    }
    # ``offer.tags`` loads the deferred column by key: never ``tags_of`` alone.
    deferred = "SELECT offers.tags FROM offers WHERE offers.id = $1"
    assert _named(texts, deferred)[0] == "ambiguous"
    # An expired instance's refresh sends the entity's columns by key.
    refresh = "SELECT offers.id, offers.shop_id, offers.price FROM offers WHERE offers.id = $1"
    assert _named(texts, refresh)[0] == "ambiguous"
    # Neither loads without the key, nor does ``tags_of``, which tests it.
    match = _match(texts, OFFER_TAGS)
    assert {s.symbol_id for s in match.sites} == {"app/views.py::all_tags"}


def test_reading_many_calling_functions_stays_fast() -> None:
    import random
    import time

    rng = random.Random(1)
    lines = ["from sqlalchemy import select", ""]
    for i in range(100):
        lines.append(f"def f{i}(x):")
        lines.extend(f"    f{j}(x)" for j in rng.sample(range(100), 5))
        lines.append("")
    started = time.perf_counter()
    read_python_sites({"app/m.py": "\n".join(lines)})
    # Each function is read once per depth budget, not once per path (83 s before).
    assert time.perf_counter() - started < 30


_RELATED = """
from sqlalchemy import ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Shop(Base):
    __tablename__ = "shops"
    id: Mapped[int] = mapped_column(primary_key=True)
    offers: Mapped[list["Offer"]] = relationship(back_populates="shop", lazy="raise")


class Offer(Base):
    __tablename__ = "offers"
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"))
    shop: Mapped[Shop] = relationship(back_populates="offers")
"""


def test_contains_eager_of_one_row_adds_its_columns_to_a_known_list() -> None:
    texts = {
        "app/models.py": _RELATED,
        "app/views.py": (
            "from sqlalchemy import select\nfrom sqlalchemy.orm import contains_eager\n"
            "from app.models import Offer, Shop\n\n\n"
            "def with_shop(db):\n"
            "    stmt = select(Offer).join(Shop, Offer.shop_id == Shop.id)\n"
            "    return db.scalars(stmt.options(contains_eager(Offer.shop))).all()\n"
        ),
    }
    sites = [s for s in _sites(texts) if s.file_path == "app/views.py"]
    assert len(sites) == 1 and sites[0].clauses is not None
    assert sites[0].clauses.width == 3  # offers.id, offers.shop_id, shops.id AS id_1
    assert sites[0].columns is not None and sites[0].columns.required == {"id", "shop_id"}


def test_a_joined_collection_leaves_the_list_unread() -> None:
    texts = {
        "app/models.py": _RELATED,
        "app/views.py": (
            "from sqlalchemy import select\nfrom sqlalchemy.orm import joinedload\n"
            "from app.models import Shop\n\n\n"
            "def shops(db):\n"
            "    return db.scalars(select(Shop).options(joinedload(Shop.offers)).limit(5)).all()\n"
        ),
    }
    sites = [s for s in _sites(texts) if s.file_path == "app/views.py"]
    # A limited joined collection is wrapped in a subquery: no form is claimed.
    assert len(sites) == 1 and sites[0].clauses is None and sites[0].columns is None


def test_a_relationship_declared_lazy_raise_still_has_its_own_load_site() -> None:
    sites = attach_functions(read_python_sites({"app/models.py": _RELATED}), {})
    assert any(s.via == "lazy" and s.name == "offers" and s.symbol_id is None for s in sites)


def _by(where: str) -> str:
    return f"SELECT offers.id, offers.price FROM offers WHERE {where}"


def test_selects_that_differ_only_in_their_where_name_their_own_function() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import and_, func, or_, select\nfrom app.models import Offer\n\n\n"
            "def by_shop(db, shop):\n"
            "    return db.execute(select(Offer.id, Offer.price).where(Offer.shop_id == shop)).all()\n\n\n"
            "def cheap(db):\n"
            "    q = select(Offer.id, Offer.price).filter(or_(Offer.price < 5, Offer.price.is_(None)))\n"
            "    return db.execute(q).all()\n\n\n"
            "def by_shop_tagged(db, shop, tag):\n"
            "    q = select(Offer.id, Offer.price).filter_by(shop_id=shop)\n"
            "    if tag:\n        q = q.where(Offer.tags.ilike(tag, escape='\\\\'))\n"
            "    return db.execute(q).all()\n"
        ),
    }
    # ``by_shop`` and ``by_shop_tagged`` (no tag) both send this one: never one alone.
    assert _issuer(texts, _by("offers.shop_id = $1"))[0] == "ambiguous"
    assert _issuer(texts, _by("offers.shop_id = $1 AND offers.tags ILIKE $2 ESCAPE '\\'")) == (
        "function",
        "app/views.py::by_shop_tagged",
    )
    assert _issuer(texts, _by("offers.price < $1 OR offers.price IS NULL")) == (
        "function",
        "app/views.py::cheap",
    )
    # A site that tests exactly ``shop_id`` never sends a statement testing more.
    assert _issuer(texts, _by("offers.shop_id = $1 AND lower(offers.tags) = $2")) == (None, None)


def test_a_condition_the_reader_cannot_read_keeps_its_site_open() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import func, select\nfrom app.models import Offer\n\n\n"
            "def by_shop(db, shop):\n"
            "    return db.execute(select(Offer.id, Offer.price).where(Offer.shop_id == shop)).all()\n\n\n"
            "def by_name(db, shop, name):\n"
            "    q = select(Offer.id, Offer.price).where(Offer.shop_id == shop)\n"
            "    return db.execute(q.where(func.lower(Offer.tags) == name)).all()\n"
        ),
    }
    statement = _by("offers.shop_id = $1 AND lower(offers.tags) = $2")
    assert _issuer(texts, statement) == ("function", "app/views.py::by_name")
    # Open, but what it reads stays required: ``by_name`` tests ``shop_id``.
    assert _issuer(texts, _by("lower(offers.tags) = $1")) == (None, None)


def test_a_count_carries_the_where_of_the_query_it_counts() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import func, select\nfrom app.models import Offer\n\n\n"
            "def count_all(session):\n    return session.query(Offer).count()\n\n\n"
            "def listing(session):\n    return session.query(Offer).filter(Offer.shop_id == 1).count()\n"
        ),
    }
    inner = (
        "SELECT offers.id AS id, offers.shop_id AS shop_id, offers.price AS price, "
        "offers.tags AS tags FROM offers WHERE offers.{} AS anon_1"
    )
    count = "SELECT count(*) AS count_1 FROM (" + inner
    assert _issuer(texts, count.format("shop_id = $1)")) == ("function", "app/views.py::listing")
    every = count.split(" WHERE ")[0] + ") AS anon_1"
    assert _issuer(texts, every) == ("function", "app/views.py::count_all")


def test_conditions_sqlalchemy_adds_itself_make_no_filter_claim() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def one(db, offer_id):\n    return db.get(Offer, offer_id)\n\n\n"
            "def legacy(session, offer_id):\n    return session.query(Offer).get(offer_id)\n\n\n"
            "def all_offers(db):\n    return db.scalars(select(Offer)).all()\n"
        ),
    }
    statement = OFFER_ALL  # ``WHERE offers.id = $1``: either get, never ``all_offers``
    match = _match({"app/models.py": MODELS, **texts}, statement)
    assert match.issuer == "ambiguous"
    assert {"app/views.py::one", "app/views.py::legacy"} <= {s.symbol_id for s in match.sites}
    assert "app/views.py::all_offers" not in {s.symbol_id for s in match.sites}


def test_a_repo_that_adds_global_criteria_keeps_every_filter_open() -> None:
    texts = {
        "app/hooks.py": (
            "from sqlalchemy import event\nfrom sqlalchemy.orm import Session, with_loader_criteria\n\n\n"
            "@event.listens_for(Session, 'do_orm_execute')\n"
            "def soft_delete(state):\n    state.statement = state.statement.options(with_loader_criteria(...))\n"
        ),
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def by_shop(db, shop):\n"
            "    return db.execute(select(Offer.id, Offer.price).where(Offer.shop_id == shop)).all()\n"
        ),
    }
    # The hook may add a condition: the site still sends this statement.
    statement = _by("offers.shop_id = $1 AND offers.tags IS NULL")
    assert _issuer(texts, statement) == ("function", "app/views.py::by_shop")


def test_an_unplaced_send_says_what_its_where_tests() -> None:
    # ``join(Shop)`` leaves the first FROM to SQLAlchemy, so the send keeps open
    # sites; its WHERE is read all the same, so a statement testing other
    # columns is not one it can send.
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer, Shop\n\n\n"
            "def kmdian(db):\n"
            "    return db.scalar(select(Offer.id).join(Shop).where(Shop.name == 'k').limit(1))\n\n\n"
            "def cheap_ids(db):\n"
            "    return db.scalars(select(Offer.id).where(Offer.price < 5)).all()\n"
        ),
    }
    cheap = "SELECT offers.id FROM offers WHERE offers.price < $1"
    assert _issuer(texts, cheap) == ("function", "app/views.py::cheap_ids")
    by_name = (
        "SELECT offers.id FROM offers JOIN shops ON shops.id = offers.shop_id "
        "WHERE shops.name = $1 LIMIT $2"
    )
    assert _issuer(texts, by_name)[0] == "ambiguous"


def test_a_polymorphic_model_makes_no_filter_claim() -> None:
    # Polymorphic loading may add ``WHERE kind IN (...)`` no query shows.
    models = MODELS.replace(
        '    __tablename__ = "shops"\n',
        '    __tablename__ = "shops"\n    __mapper_args__ = {"polymorphic_on": "name"}\n',
    )
    texts = {
        "app/models.py": models,
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Shop\n\n\n"
            "def shops(db):\n    return db.execute(select(Shop.id, Shop.name)).all()\n"
        ),
    }
    statement = "SELECT shops.id, shops.name FROM shops WHERE shops.name IN ($1, $2)"
    assert _named(texts, statement) == ("function", "app/views.py::shops")


def test_a_constant_sqlalchemy_may_fold_leaves_no_column_required() -> None:
    # ``or_(x, cond)`` folds to ``true`` when ``cond`` is ``true()``: its columns
    # are not required. A top-level part stays required.
    texts = {
        "app/views.py": (
            "from sqlalchemy import or_, select\nfrom app.models import Offer\n\n\n"
            "def listing(db, cond):\n"
            "    q = select(Offer.id, Offer.price).where(or_(Offer.price < 5, cond))\n"
            "    return db.execute(q.where(Offer.shop_id == 1)).all()\n"
        ),
    }
    assert _issuer(texts, _by("offers.shop_id = $1")) == ("function", "app/views.py::listing")


def test_session_get_filters_by_the_primary_key() -> None:
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def one(db, pk):\n    return db.get(Offer, pk)\n\n\n"
            "def cheap(db, pk):\n"
            "    return db.scalar(select(Offer).where(Offer.id == pk, Offer.price < 5))\n"
        )
    }
    get = next(s for s in _sites({"app/models.py": MODELS, **texts}) if s.line == 6)
    assert get.filters is not None and get.filters.required == {"id"} and get.filters.closed
    # Only ``cheap`` can send a WHERE that also tests the price.
    statement = OFFER_ALL + " AND offers.price < $2"
    assert _issuer(texts, statement) == ("function", "app/views.py::cheap")
    # A key the reader may not have read whole is a floor: ``one`` stays a candidate.
    unread = MODELS.replace(
        "class Offer(Base):\n",
        "class Offer(Base):\n    __table_args__ = (PrimaryKeyConstraint('id'),)\n",
    )
    sites = _sites({"app/models.py": unread, **texts})
    assert match_statement(statement_shape(statement), sites).issuer == "ambiguous"


def test_a_joined_load_keeps_the_queries_where_columns() -> None:
    joined = MODELS.replace(
        "    tags: Mapped[list[str]] = mapped_column()\n",
        "    tags: Mapped[list[str]] = mapped_column()\n"
        '    shop: Mapped["Shop"] = relationship(lazy="joined")\n',
    )
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "def by_shop(db, shop):\n"
            "    return db.scalars(select(Offer).where(Offer.shop_id == shop).limit(3)).all()\n"
        )
    }
    site = next(s for s in _sites({"app/models.py": joined, **texts}) if s.line == 6)
    assert site.filters is not None and site.filters.required == {"shop_id"}


def test_a_change_of_a_file_that_only_stores_a_method_reads_the_sites_again(
    tmp_path: Path,
) -> None:
    texts = {
        "app/models.py": MODELS,
        "app/repo.py": (
            "from sqlalchemy import select\nfrom app.models import Offer\n\n\n"
            "class Offers:\n    def listing(self, db, shop):\n"
            "        stmt = select(Offer.id, Offer.price).where(Offer.shop_id == shop)\n"
            "        self.check(stmt)\n        return db.execute(stmt).all()\n\n"
            "    def check(self, stmt):\n        return stmt is not None\n"
        ),
        "app/other.py": "def ship(crate, make):\n    crate.check = make\n",
    }
    inputs: dict[str, list[str]] = {}
    read_python_sites(texts, inputs)
    (tmp_path / "app").mkdir()
    (tmp_path / "app/other.py").write_text("def ship(crate, make):\n    return make\n")
    assert _touches(tmp_path, ["app/other.py"], inputs)


def test_one_call_reached_with_different_queries_sends_each_of_them() -> None:
    """Where ``finish`` goes is answered once; what it is given is read for each caller."""
    texts = {
        "app/sends.py": (
            "def finish(db, stmt):\n    return db.execute(stmt).all()\n\n\n"
            "def page(db, stmt):\n    return finish(db, stmt)\n"
        ),
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer, Shop\n"
            "from app.sends import page\n\n\n"
            "def offers(db):\n    return page(db, select(Offer.id, Offer.price))\n\n\n"
            "def shops(db):\n    return page(db, select(Shop.name))\n"
        ),
    }
    assert _issuer(texts, OFFER_ID_PRICE_ONLY) == ("function", "app/sends.py::finish")
    shops = "SELECT shops.name FROM shops"
    assert _issuer(texts, shops) == ("function", "app/sends.py::finish")


def test_a_call_of_a_parameter_is_not_the_function_of_that_name() -> None:
    """``build`` in ``run`` is what each caller passes, whatever the module defines."""
    texts = {
        "app/views.py": (
            "from sqlalchemy import select\nfrom app.models import Offer, Shop\n\n\n"
            "def build():\n    return select(Offer.id, Offer.price)\n\n\n"
            "def names():\n    return select(Shop.name)\n\n\n"
            "def run(db, build):\n    return db.execute(build()).all()\n\n\n"
            "def offers(db):\n    return run(db, build)\n\n\n"
            "def shops(db):\n    return run(db, names)\n\n\n"
            "def direct(db):\n    return db.execute(build()).all()\n"
        )
    }
    found = {
        (s.line, s.via, s.name)
        for s in _sites({"app/models.py": MODELS, **texts})
        if s.file_path == "app/views.py"
    }
    assert found == {(6, "open", "offers"), (10, "open", "shops"), (26, "model", "offers")}
