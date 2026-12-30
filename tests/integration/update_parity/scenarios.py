"""Commits that must change something stored for a file they do not touch.

Each scenario starts from one first index of ``BASE`` and updates after each of its commits.
A new scenario is one entry in ``SCENARIOS``: its edits, and in ``moves`` what each must
change in an untouched file, as ``(label, row)``, the row by its file or its whole key.
Labels and keys are those of ``store_compare``, from the fresh index before the commit to
the fresh one after it: ``-row`` went, ``+row`` came. ``pytest tests/integration/test_update_scenarios.py -k <commit name>`` runs one alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .fixture_repo import BEFORE, FILES, Edit, Step, add, append, rename, replace, table


@dataclass(frozen=True)
class Commit:
    """One edit and the update after it.

    ``drops`` removes that many commits first, as a force push does. ``killed_at`` ends a
    first update at that point of ``killed.py``; the update that counts comes after it.
    """

    name: str
    edit: Edit
    moves: tuple[tuple[str, str], ...]
    drops: int = 0
    killed_at: str | None = None


def _all(*edits: Edit) -> Edit:
    def edit(root: Path) -> None:
        for one in edits:
            one(root)

    return edit


def _delete(*paths: str) -> Edit:
    def edit(root: Path) -> None:
        for path in paths:
            (root / path).unlink()

    return edit


def _long(name: str) -> str:
    """A function long and branched enough for a brain method."""
    args = [f"a{i}" for i in range(12)]
    body = "".join(
        f"    if {arg} > {i}:\n" + "".join(f"        total += {arg} * {n}\n" for n in range(6))
        for i, arg in enumerate(args)
    )
    return f"def {name}({', '.join(args)}):\n    total = 0\n{body}    return total\n"


_READ = '    return db.execute("SELECT amount FROM ledger WHERE id = ?", (account,)).fetchone()'
_LEDGER = f'import sqlite3\n\n\ndef balance_of(account):\n    db = sqlite3.connect("shop.db")\n{_READ}\n'
_RULES = [f"rule{i}" for i in range(12)]
# The three users of each rule and of billing.py. No two have the same trio, and the trios
# give each its own PageRank: the last digit of a tie would order the tour.
_TRIOS = ["012", "015", "024", "025", "035", "045", "123", "124", "125", "135", "145", "235", "245"]


def _imports(rules: list[str]) -> str:
    return "".join(f"from rules.{rule} import {rule}\n" for rule in rules)


def _runs(name: str, rules: list[str]) -> str:
    return f"def {name}(row):\n" + "".join(f"    {rule}(row)\n" for rule in rules)


def _rule_user(nth: int) -> str:
    used = [rule for rule, trio in zip(_RULES, _TRIOS, strict=False) if str(nth) in trio]
    bill = "from rules.billing import bill\n\nBILL = bill\n" if str(nth) in _TRIOS[-1] else ""
    return f"{_imports(used)}{bill}\n\n{_runs(f'run{nth}', used)}"


_MORE_FILES = {
    # A loop in statements.py that reaches a query two calls and two files away.
    "shop/ledger.py": _LEDGER,
    "shop/accounts.py": (
        "from shop.ledger import balance_of\n\n\n"
        "def owed(account):\n    return max(balance_of(account)[0], 0)\n"
    ),
    "shop/statements.py": (
        "from shop.accounts import owed\n\n\n"
        "def statement(accounts):\n    lines = []\n    for account in accounts:\n"
        "        lines.append(owed(account))\n    return lines\n"
    ),
    # A loop in tickets.py that loads a relation models.py declares.
    "crm/__init__.py": "",
    "crm/models.py": (
        "from django.db import models\n\n\n"
        "class Customer(models.Model):\n    name = models.CharField(max_length=80)\n\n\n"
        "class Ticket(models.Model):\n"
        "    title = models.CharField(max_length=80)\n"
        "    owner = models.ForeignKey(Customer, on_delete=models.CASCADE)\n"
    ),
    "crm/tickets.py": (
        "from crm.models import Ticket\n\n\n"
        "def owners():\n    names = []\n    for ticket in Ticket.objects.all():\n"
        "        names.append(ticket.owner.name)\n    return names\n"
    ),
    # Names and a module that do not exist yet.
    "shop/tax.py": "RATE = 0.2\n",
    "shop/invoice.py": (
        "from shop.tax import vat\nfrom shop.vouchers import redeem\n\n\n"
        "def invoice(total, voucher):\n    return total + vat(total) - redeem(voucher)\n"
    ),
    "web/src/tax.ts": "export const rate = 0.2;\n",
    "web/src/receipt.ts": (
        'import { taxLine } from "./tax";\n\n'
        "export function receipt(total: number): string {\n  return taxLine(total);\n}\n"
    ),
    # billing.py is imported, and equal_pairs called, as often as each rule. One more user
    # of the rules puts both below the most used fifth of the repository.
    "rules/__init__.py": "",
    **{f"rules/{rule}.py": f"def {rule}(row):\n    return row\n" for rule in _RULES},
    "rules/billing.py": _long("bill"),
    **{f"rules/user{i}.py": _rule_user(i) for i in range(6)},
    # Reaches enough of them for a flow page.
    "rules/nightly.py": (
        "".join(f"from rules.user{i} import run{i}\n" for i in range(6))
        + f"\n\n{_runs('nightly', [f'run{i}' for i in range(6)])}"
    ),
    "rules/pairs.py": (
        "def equal_pairs(rows):\n    found = []\n    for a in rows:\n        for b in rows:\n"
        "            if a == b:\n                found.append((a, b))\n    return found\n"
    ),
    **{
        f"rules/check{i}.py": (
            "from rules.pairs import equal_pairs\n\n\n"
            f"def check{i}(rows):\n    return len(equal_pairs(rows)) > {i}\n"
        )
        for i in range(3)
    },
    "rules/bootstrap.py": "READY = True\n",
}

BUSIER_FILES = tuple(f"shop/rates{i}.py" for i in range(20))

BASE = (Step(BEFORE[0].name, add({**FILES, **_MORE_FILES})), *BEFORE[1:])

_DROP_QUERY = replace("shop/ledger.py", _READ, "    return (len(str(db)), account)")
_LOOP_CLEAN = ("health_findings[io_in_loop].-row", "shop/statements.py")
_LOOP_QUERIES = ("health_findings[io_in_loop].+row", "shop/statements.py")
_QUIET = "bucket = grouped.setdefault"

SCENARIOS: tuple[tuple[Commit, ...], ...] = (
    (
        Commit("remove_a_sink_call", _DROP_QUERY, (_LOOP_CLEAN,)),
        Commit("put_the_sink_call_back", add({"shop/ledger.py": _LEDGER}), (_LOOP_QUERIES,)),
    ),
    (
        Commit(
            "cut_a_call_edge",
            replace("shop/accounts.py", "max(balance_of(account)[0], 0)", "len(account)"),
            (_LOOP_CLEAN,),
        ),
    ),
    (
        Commit(
            "make_a_relation_a_plain_field",
            replace(
                "crm/models.py",
                "models.ForeignKey(Customer, on_delete=models.CASCADE)",
                "models.IntegerField()",
            ),
            (("health_findings[lazy_load_in_loop].-row", "crm/tickets.py"),),
        ),
        Commit(
            "make_it_a_relation_again",
            add({"crm/models.py": _MORE_FILES["crm/models.py"]}),
            (("health_findings[lazy_load_in_loop].+row", "crm/tickets.py"),),
        ),
    ),
    (
        Commit(
            "export_a_name_others_import",
            _all(
                append("shop/tax.py", "\n\ndef vat(total):\n    return total * RATE\n"),
                append(
                    "web/src/tax.ts",
                    "\nexport function taxLine(total: number): string {\n"
                    "  return (total * rate).toFixed(2);\n}\n",
                ),
            ),
            (
                ("graph_edges.+row", "shop/invoice.py::invoice|shop/tax.py::vat|calls"),
                ("graph_edges.+row", "web/src/receipt.ts::receipt|web/src/tax.ts::taxLine|calls"),
            ),
        ),
        Commit(
            "add_a_module_others_import",
            add({"shop/vouchers.py": "def redeem(voucher):\n    return len(voucher)\n"}),
            (
                ("graph_edges.+row", "shop/invoice.py|shop/vouchers.py|imports"),
                ("graph_edges.+row", "shop/invoice.py::invoice|shop/vouchers.py::redeem|calls"),
            ),
        ),
    ),
    (
        Commit(
            "shorten_a_clone",
            replace("shop/refunds.py", _QUIET, f"record = dict(record)\n        {_QUIET}"),
            (("health_findings[dry_violation].*", "shop/sales.py"),),
        ),
        Commit(
            "make_the_clone_whole_again",
            add({"shop/refunds.py": FILES["shop/refunds.py"]}),
            (("health_findings[dry_violation].*", "shop/sales.py"),),
        ),
    ),
    (
        Commit(
            "outrank_untouched_hotspots",
            add(dict.fromkeys(BUSIER_FILES, table("RATES", 310).lstrip())),
            (
                ("git_metadata.is_hotspot", "shop/stock.py"),
                ("git_metadata.is_hotspot", "shop/tables.py"),
            ),
        ),
        Commit(
            "drop_the_busier_files",
            _delete(*BUSIER_FILES),
            (
                ("git_metadata.is_hotspot", "shop/stock.py"),
                ("git_metadata.is_hotspot", "shop/tables.py"),
            ),
        ),
    ),
    (
        Commit(
            "raise_the_bar_for_much_used_code",
            add({"rules/bootstrap.py": f"{_imports(_RULES)}\n\n{_runs('boot', _RULES)}"}),
            (
                ("health_findings[brain_method].-row", "rules/billing.py"),
                ("health_findings[nested_loop_quadratic].-row", "rules/pairs.py"),
            ),
        ),
    ),
    (
        Commit(
            "delete_and_rename",
            _all(_delete("shop/legacy.py"), rename("shop/accounts.py", "shop/owed.py")),
            (_LOOP_CLEAN,),
        ),
    ),
    # The second commit drops the first and one the first index was made at.
    (
        Commit("commit_to_be_dropped", _DROP_QUERY, (_LOOP_CLEAN,)),
        Commit(
            "force_push",
            append("shop/colour.py", "\n\nN = 1\n"),
            (_LOOP_QUERIES,),
            drops=2,
        ),
    ),
    *(
        (Commit(f"killed_at_{point}", _DROP_QUERY, (_LOOP_CLEAN,), killed_at=point),)
        for point in ("writing_rows", "rows_committed", "writing_state")
    ),
)
