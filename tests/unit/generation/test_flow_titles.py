"""What a walkthrough is called."""

from __future__ import annotations

import networkx as nx
import pytest

from repowise.core.entries.model import CLI, FUNCTION, ROUTE, Entry
from repowise.core.generation.flow_pages import FlowPlan, FlowStep
from repowise.core.generation.flow_titles import flow_titles, in_markdown, joined_route
from repowise.core.generation.page_generator.flow_material import _phrases


def _titles(*flows: tuple[str, str, str, str, str]) -> list[str]:
    """One ``(symbol id, shown name, kind, public name, docstring)`` per flow."""
    graph = nx.DiGraph()
    entries, heads = [], []
    for node, name, kind, public, doc in flows:
        path = node.split("::", 1)[0]
        graph.add_node(node, name=name.rsplit(".", 1)[-1], docstring=doc)
        entries.append(Entry(node, kind, public))
        heads.append(FlowStep(node, name, path, 1, 2, 0, -1, None))
    return flow_titles(entries, heads, graph)


def _title(name: str, doc: str = "") -> str:
    return _titles(("app/orders.py::x", name, FUNCTION, "", doc))[0]


@pytest.mark.parametrize(
    ("name", "doc", "title"),
    [
        ("edit", "Apply one edit to a file.\n\nLonger text.", "Apply one edit to a file (edit)"),
        ("Orders.create", "Place an order.", "Place an order (Orders.create)"),
        # A Go comment opens with the name.
        ("API.CreateUser", "CreateUser creates a user", "Creates a user (API.CreateUser)"),
        # The name is the verb, or the verb needs it.
        ("Orders.send", "send an email.", "Send an email (Orders.send)"),
        ("Mailer.Send", "Send emails to all.", "Send emails to all (Mailer.Send)"),
        ("Conn.Close", "Close is a no-op.", "Close is a no-op (Conn.Close)"),
        ("run", "Run ``build`` on *every* file.", "How run in orders.py works"),
        ("run", "Use _FAST_ mode.", "How run in orders.py works"),
        ("run", "Runs.", "How run in orders.py works"),
        ("run", "Args:\n    x: the value", "How run in orders.py works"),
        ("run", "Deprecated: use Serve.", "How run in orders.py works"),
        ("run", "Load files, e.g. from disk. More.", "Load files, e.g. from disk (run)"),
        ("run", "word " * 40, "How run in orders.py works"),
        ("run", "", "How run in orders.py works"),
        ("Orders.create", "", "How Orders.create works"),
    ],
)
def test_a_title_says_what_is_done_or_where(name: str, doc: str, title: str) -> None:
    assert _title(name, doc) == title


@pytest.mark.parametrize(
    ("names", "joined"),
    [
        (["GET /orders"], "GET /orders"),
        (["GET /orders", "POST /orders"], "GET or POST /orders"),
        (["GET /orders", "POST /orders", "PUT /orders"], "GET, POST or PUT /orders"),
        # Registered for every method as well.
        (["/orders", "POST /orders"], "/orders"),
    ],
)
def test_a_route_is_named_with_every_method_it_serves(names: list[str], joined: str) -> None:
    assert joined_route(names) == joined


def test_a_declared_entry_keeps_the_name_a_person_types() -> None:
    assert _titles(
        ("cli.py::init_cmd", "init_cmd", CLI, "app init", "Build the index."),
        ("web.py::show", "show", ROUTE, "/orders", "Show orders."),
    ) == ["How app init works", "How a request to /orders is handled"]


def test_titles_that_would_read_the_same_name_the_place() -> None:
    assert _titles(
        ("a/web.py::show", "show", ROUTE, "/", ""),
        ("b/web.py::index", "index", ROUTE, "/", ""),
        ("a/run.py::run", "run", FUNCTION, "", ""),
        ("b/run.py::run", "run", FUNCTION, "", ""),
        ("a/job.py::go", "go", FUNCTION, "", "Send the mail."),
        ("b/job.py::go", "go", FUNCTION, "", "Send the mail."),
    ) == [
        "How a request to / is handled (show in a/web.py)",
        "How a request to / is handled (index in b/web.py)",
        "How run in a/run.py works",
        "How run in b/run.py works",
        "Send the mail (go in a/job.py)",
        "Send the mail (go in b/job.py)",
    ]


def test_a_title_keeps_its_stars_and_underscores_in_markdown() -> None:
    assert in_markdown("How a request to /files/* is handled") == (
        "How a request to `/files/*` is handled"
    )
    assert in_markdown("How run in a/__main__.py works") == "How run in `a/__main__.py` works"
    assert in_markdown("Send it (send_mail)") == "Send it (send_mail)"


@pytest.mark.parametrize(
    ("doc", "shown"),
    [
        ("Send it with :meth:`__call__` of :class:`.AppContext`.", "Send it with `__call__` of `AppContext`"),
        ("Load the app\n@param name the name", "Load the app"),
        ("Load the app\n:param environ: the environment", "Load the app"),
        ("Checks {@link UserStore#find} and {@code null}.", "Checks `UserStore.find` and `null`"),
        ("See {@link Store the store}. More.", "See the store"),
        ("Calls {@link Map#get(Object, int)} first.", "Calls `Map.get` first"),
        ("See {@link #add(int, int) the sum}.", "See the sum"),
        ("Use {@code if (a) { b(); }} here.", "Use `if (a) { b(); }` here"),
        ("Reads :file:`.env` once.", "Reads `.env` once"),
        ("Calls :meth:`app.url_for <flask.Flask.url_for>`.", "Calls `app.url_for`"),
        ("@internal\nLoads it.", "Loads it"),
        ("@remarks The thing does X.", "The thing does X"),
        ("\\brief Opens it.\n\\param x a file", "Opens it"),
        ("Do it\n@inheritDoc", "Do it"),
        ("GetUser godoc\n@Summary Get a user\n@Router /users [get]", "GetUser godoc"),
        ("One line.<p>Another one.", "One line"),
        ("Writes `<br>` into it.", "Writes `<br>` into it"),
        ("Use {@code <p>} to split.", "Use `<p>` to split"),
        ("<p>Returns the `id`</p>", "Returns the `id`"),
        ("@public-api clients call this.", "@public-api clients call this"),
        ("Save it\nArgs:\n    key: The key.", "Save it"),
        ("@property-read string $name", ""),
        ("{@inheritdoc}", ""),
        ("swagger:operation GET /cb oidc cb\n\nHandle the callback. More.", "Handle the callback"),
        ("Runs the task: go:generate is not used.", "Runs the task: go:generate is not used"),
        ("@property methods are read, not called.", "@property methods are read, not called"),
        ("@deprecated Use Store.save instead. It locks.", "Deprecated: Use Store.save instead"),
        ("@deprecated\n@param x a file", ""),
        ("Saves it.\n@deprecated Use Store.save instead.", "Saves it"),
        ("@returns {Promise<(Date|null)>} Expiry date", "Returns: Expiry date"),
        ("@return array<string, int> plays by song", "Returns: plays by song"),
        ("@return list<string> those where a > b", "Returns: those where a > b"),
        ("@deprecated List<A> is slow, use Set<A> now", "Deprecated: List<A> is slow, use Set<A> now"),
        ("@return null|array<array-key, Event>|list<int>", ""),
        ("@return array{\nid: string,\n}", ""),
        ("@return string", ""),
        ("@return array{id: int, tags: array{a: int}} the row, see {@link Store}", "Returns: the row, see `Store`"),
        ("@return null|array{token: string, id: int}", ""),
        ("@deprecated obsolete.", "Deprecated: obsolete"),
        ("@throws BusyError if the slot is taken", "Throws: BusyError if the slot is taken"),
    ],
)
def test_the_first_sentence_reads_as_prose(doc: str, shown: str) -> None:
    from repowise.core.generation.page_generator.file_facts import first_sentence

    assert first_sentence(doc).rstrip(".") == shown


def test_a_long_first_sentence_is_cut_at_a_word() -> None:
    from repowise.core.generation.page_generator.file_facts import first_sentence

    assert first_sentence("Runs the postprocessing functions", 22) == "Runs the…"
    assert first_sentence("Runs the postprocessing functions", 25) == "Runs the postprocessing…"
    assert first_sentence("Runs, the postprocessing", 9) == "Runs…"
    assert first_sentence("postprocessing", 6) == "postp…"


@pytest.mark.parametrize("doc", ["@deprecated Use Store.save instead.", "@returns the path to go to."])
def test_the_message_of_a_tag_is_no_title(doc: str) -> None:
    from repowise.core.generation.flow_titles import doc_line

    assert doc_line({"name": "save", "docstring": doc}) == ""


def test_docs_are_searched_for_each_method_of_a_route():
    step = FlowStep("a.py::spec", "spec", "a.py", 1, 2, 0, -1, None)
    names = ("GET /openapi.json", "POST /openapi.json")
    plan = FlowPlan(
        "a.py::spec", "", (step,), 1, 1.0, kind=ROUTE, public="GET or POST /openapi.json", names=names
    )
    assert _phrases(plan)[0] == list(names)


def test_changed_route_pages_compares_all_methods_on_the_same_path():
    from repowise.core.generation.flow_titles import changed_route_pages

    node = "views.py::orders"
    pid = f"flow_page:{node}"
    kept = {pid: "How a request to GET or POST /orders is handled"}
    entries = [Entry(node, ROUTE, f"{method} /orders") for method in ("GET", "POST")]
    assert changed_route_pages(entries, kept) == set()
    assert changed_route_pages(entries[:1], kept) == {pid}


def test_changed_route_pages_keeps_a_matching_alias_and_flags_removed_routes():
    from repowise.core.generation.flow_titles import changed_route_pages

    node = "views.py::orders"
    kept = {
        f"flow_page:{node}": "How a request to GET /orders is handled (views.py)",
        "flow_page:removed": "How a request to GET /old is handled",
        "flow_page:other": "How other works",
    }
    entries = [Entry(node, ROUTE, f"GET /{path}") for path in ("orders", "orders", "alias")]
    assert changed_route_pages(entries, kept) == {"flow_page:removed"}
