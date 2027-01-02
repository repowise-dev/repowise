"""A small Python and TypeScript repository, and the commits an update must follow."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Git windows end at the HEAD commit, so fixed dates give the same rows on any day.
_START = datetime(2026, 1, 5, 9, tzinfo=UTC)

_ORDERS = '''\
"""Orders: price them and store them."""

import sqlite3

from fastapi import APIRouter

from shop.money import round_cents
from shop.stock import reserve

router = APIRouter()


@router.get("/orders/{order_id}")
def read_order(order_id):
    db = sqlite3.connect("shop.db")
    return db.execute("SELECT id, total FROM orders WHERE id = ?", (order_id,)).fetchone()


@router.post("/orders")
def create_order(lines, customer, coupon=None):
    total = 0
    for line in lines:
        if line["count"] <= 0:
            continue
        if reserve(line["sku"], line["count"]):
            total += line["price"] * line["count"]
        elif customer.get("backorder"):
            total += line["price"]
        else:
            return None
    if coupon and total > 100:
        total -= coupon["value"]
    elif coupon and customer.get("vip"):
        total -= coupon["value"] / 2
    return round_cents(total)
'''

_STOCK = '''\
"""Stock levels."""

LEVELS = {}


def reserve(sku, count):
    left = LEVELS.get(sku, 0)
    if left < count:
        return False
    LEVELS[sku] = left - count
    return True


def report(rows, limit):
    seen = {}
    for row in rows:
        if row["sku"] in seen and row["count"] > 0:
            seen[row["sku"]] += row["count"]
        elif row["count"] > 0:
            seen[row["sku"]] = row["count"]
        elif row.get("returned"):
            for part in row["parts"]:
                if part["ok"]:
                    seen[part["sku"]] = seen.get(part["sku"], 0) + 1
    return sorted(seen.items())[:limit]
'''

# The body two files share. Long enough for the clone scan to report the pair.
SHARED = """\
def summarize_{name}(records, currency, minimum):
    grouped = {{}}
    skipped = 0
    for record in records:
        amount = record["amount"] * record["quantity"]
        if amount < minimum:
            skipped += 1
            continue
        bucket = grouped.setdefault(record["region"], {{"total": 0, "lines": 0}})
        bucket["total"] += amount
        bucket["lines"] += 1
    ordered = sorted(grouped.items(), key=lambda pair: pair[1]["total"], reverse=True)
    header = f"{{currency}} regions={{len(ordered)}} skipped={{skipped}}"
    body = [f"{{region}}: {{data['total']}} in {{data['lines']}}" for region, data in ordered]
    return "\\n".join([header, *body])
"""

_CART = """\
import { formatPrice } from "./format";

export interface Line {
  sku: string;
  price: number;
  count: number;
}

export function cartTotal(lines: Line[], discount: number): string {
  let total = 0;
  for (const line of lines) {
    if (line.count > 0) {
      total += line.price * line.count;
    }
  }
  if (discount > 0 && total > discount) {
    total -= discount;
  }
  return formatPrice(total);
}
"""

_WHOLE = "\nexport const whole = (v: number) => v.toFixed(0);\n"

FILES = {
    "README.md": "# Shop\n\nTakes orders. Levels are in `docs/stock.md`.\n\n## Prices\n\n`round_cents` rounds every price.\n",
    "docs/stock.md": "# Stock\n\n`reserve` lowers a level.\n",
    "pyproject.toml": "[project]\nname = 'shop'\ndependencies = ['fastapi']\n",
    ".gitignore": ".repowise/\n",
    "shop/__init__.py": "",
    "shop/orders.py": _ORDERS,
    "shop/stock.py": _STOCK,
    "shop/money.py": "def round_cents(value):\n    return round(value, 2)\n",
    "shop/rates.py": "def round_cents(value):\n    return int(value * 100) / 100\n",
    "shop/legacy.py": "from shop.money import round_cents\n\n\ndef old_total(v):\n    return round_cents(v)\n",
    "shop/sales.py": SHARED.format(name="sales"),
    "shop/refunds.py": SHARED.format(name="refunds"),
    "shop/tables.py": "CODES = {'a': 1, 'b': 2}\n\n\ndef code(name):\n    return CODES[name]\n",
    # Four dependents, or no finding calls tables.py an untested hotspot.
    **{
        f"shop/{name}.py": f"from shop.tables import code\n\n\ndef {name}(row):\n    return code(row['{name}'])\n"
        for name in ("colour", "region", "size", "unit")
    },
    "tests/conftest.py": (
        "import pytest\n\nfrom shop.stock import LEVELS\n\n\n"
        "@pytest.fixture\ndef levels():\n    LEVELS['a'] = 3\n    return LEVELS\n"
    ),
    "tests/api/test_orders.py": (
        "from shop.orders import create_order\n\n\n"
        "def test_create(levels):\n"
        "    line = {'sku': 'a', 'count': 1, 'price': 2}\n"
        "    assert create_order([line], {}) == 2\n"
    ),
    "web/package.json": '{"name": "web", "dependencies": {"react": "^18.0.0"}}\n',
    "web/src/format.ts": (
        "export function formatPrice(value: number): string {\n  return value.toFixed(2);\n}\n"
    ),
    "web/src/cart.ts": _CART,
    "web/src/cart.test.ts": (
        'import { cartTotal } from "./cart";\n\n'
        'test("empty", () => {\n  expect(cartTotal([], 0)).toBe("0.00");\n});\n'
    ),
    "web/src/labels.ts": 'export const label = (name: string): string => name + "!";\n',
}


Edit = Callable[[Path], None]


@dataclass(frozen=True)
class Step:
    """One commit: its name, how long after the last one, and its edit."""

    name: str
    edit: Edit
    days: float = 1


def write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def add(files: dict[str, str]) -> Edit:
    return lambda root: write(root, files)


def replace(rel: str, old: str, new: str) -> Edit:
    def edit(root: Path) -> None:
        text = (root / rel).read_text(encoding="utf-8")
        assert text.count(old) == 1, (rel, old)
        write(root, {rel: text.replace(old, new)})

    return edit


def append(rel: str, text: str) -> Edit:
    def edit(root: Path) -> None:
        write(root, {rel: (root / rel).read_text(encoding="utf-8") + text})

    return edit


def rename(old: str, new: str) -> Edit:
    return lambda root: (root / old).rename(root / new)


def table(name: str, rows: int) -> str:
    return f"\n\n{name} = {{\n" + "".join(f"    'sku-{n}': {n},\n" for n in range(rows)) + "}\n"


# History before the first index. stock.py and tables.py change often enough, by enough
# lines, to be hotspots, and nothing tests either. Two people commit.
BEFORE = (
    Step("seed", add(FILES)),
    Step("feat: shelf numbers", append("shop/stock.py", table("SHELVES", 60))),
    Step("feat: bin numbers", append("shop/tables.py", table("BINS", 60))),
    Step("feat: weights", append("shop/stock.py", table("WEIGHTS", 60))),
    Step("feat: colours", append("shop/tables.py", table("COLOURS", 60))),
    Step("fix: unknown sku", replace("shop/stock.py", "left < count", "left < max(count, 0)")),
    Step("fix: unknown code", replace("shop/tables.py", "CODES[name]", "CODES.get(name, 0)")),
    Step("feat: whole prices", append("web/src/format.ts", _WHOLE)),
    Step("fix: whole prices", replace("web/src/format.ts", "v.toFixed", "Math.round(v).toFixed")),
)

STEPS = (
    Step("edit_a_body", replace("shop/money.py", "round(value, 2)", "round(value + 0.0001, 2)")),
    Step("edit_an_untested_hotspot", replace("shop/tables.py", "'a': 1", "'a': 3")),
    Step("change_an_import", replace("shop/orders.py", "shop.money", "shop.rates")),
    Step(
        "add_files",
        add(
            {
                "shop/labels.py": "from shop.tables import code\n\n\ndef tag(n):\n    return code(n)\n",
                "web/src/tag.ts": 'import { label } from "./labels";\n\nexport const tag = label("t");\n',
            }
        ),
    ),
    Step("delete_a_file", lambda root: (root / "shop/legacy.py").unlink()),
    Step("rename_a_file", rename("web/src/labels.ts", "web/src/names.ts")),
    Step(
        "test_an_untouched_file",
        add(
            {
                "tests/test_sales.py": (
                    "from shop.sales import summarize_sales\n\n\n"
                    "def test_no_records():\n"
                    "    assert summarize_sales([], 'EUR', 0) == 'EUR regions=0 skipped=0'\n"
                )
            }
        ),
    ),
    Step("edit_a_conftest", replace("tests/conftest.py", "= 3", "= 4")),
    Step(
        "add_a_conftest_above_untouched_tests",
        add(
            {
                "tests/api/conftest.py": (
                    "import pytest\n\nfrom shop.tables import CODES\n\n\n"
                    "@pytest.fixture(autouse=True)\ndef codes():\n    return CODES\n"
                )
            }
        ),
    ),
    Step("mark_a_file_generated", add({".gitattributes": "shop/tables.py linguist-generated\n"})),
    # A path the page names already, so nothing about dead code is read again.
    Step("edit_docs_only", append("README.md", "\n## Stock\n\nSee `docs/stock.md`.\n")),
    Step("edit_one_side_of_a_clone", replace("shop/refunds.py", '"lines": 0', '"lines": 1')),
    Step(
        "break_a_clone",
        add({"shop/refunds.py": "def summarize_refunds(records):\n    return len(records)\n"}),
    ),
    # 86 days on, the busy files' commits leave the 90-day window without an edit to them.
    Step("cool_untouched_hotspots", append("shop/rates.py", "\n\nRATE = 1\n"), days=86),
)


LAST_COMMIT_AT = _START + timedelta(days=sum(step.days for step in (*BEFORE, *STEPS)))


def _git(root: Path, *args: str, author: str = "Ada", when: datetime = _START) -> str:
    stamp = when.isoformat()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": author,
        "GIT_AUTHOR_EMAIL": f"{author.lower()}@example.invalid",
        "GIT_AUTHOR_DATE": stamp,
        "GIT_COMMITTER_NAME": author,
        "GIT_COMMITTER_EMAIL": f"{author.lower()}@example.invalid",
        "GIT_COMMITTER_DATE": stamp,
    }
    done = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, env=env
    )
    return done.stdout.strip()


def _commit(root: Path, message: str, nth: int, when: datetime) -> str:
    author = "Ada" if nth % 3 else "Grace"
    _git(root, "add", "-A", author=author, when=when)
    _git(root, "commit", "-q", "-m", message, author=author, when=when)
    return _git(root, "rev-parse", "HEAD")


def build(root: Path, steps: tuple[Step, ...]) -> list[str]:
    """Commit *steps* one after the other into a new repository. Returns their commits."""
    # The comparison takes every date after the last commit for the time of a run.
    assert datetime.now(UTC) > LAST_COMMIT_AT
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "core.autocrlf", "false")
    when, commits = _START, []
    for i, step in enumerate(steps):
        step.edit(root)
        when += timedelta(days=step.days)
        commits.append(_commit(root, step.name, i, when))
    return commits


def branch(root: Path, start: str, edits: list[tuple[Edit, int]]) -> list[str]:
    """Commit *edits* on top of *start*, each after dropping its number of commits first.
    Equal edits on equal parents are the same commit."""
    _git(root, "checkout", "-q", "--detach", start)
    commits: list[str] = []
    for i, (edit, dropped) in enumerate(edits, 1):
        if dropped:
            _git(root, "reset", "-q", "--hard", f"HEAD~{dropped}")
        edit(root)
        # Dropped commits took their day too.
        when = _START + timedelta(days=len(BEFORE) + i)
        commits.append(_commit(root, f"chore: change {i}", i, when))
    _git(root, "checkout", "-q", "main")
    return commits


def changed_files(root: Path, before: str, after: str) -> frozenset[str]:
    return frozenset(_git(root, "diff", "--name-only", "--no-renames", before, after).splitlines())
