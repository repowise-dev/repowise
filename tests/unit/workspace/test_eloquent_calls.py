"""Eloquent calls name the table of the model they go through."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.contract_places import PLACES_KEY
from repowise.core.workspace.extractors.data import DataExtractor
from repowise.core.workspace.extractors.data.names import pluralize

_IMPORT = "<?php\nnamespace App\\Models;\nuse Illuminate\\Database\\Eloquent\\Model;\n"
_MODELS = {
    "app/Models/Post.php": _IMPORT
    + """class Post extends Model {
    public function scopePopular($query) { return $query->where('votes', '>', 1); }
    public static function stats() { return Cache::get('stats'); }
}
""",
    "app/Models/User.php": _IMPORT + "class User extends Model { protected $table = 'people'; }\n",
    "app/Models/Admin.php": _IMPORT + "class Admin extends User {}\n",
    "app/Models/Tag.php": _IMPORT + "#[Table(name: 'labels')]\nclass Tag extends Model {}\n",
    "app/Models/Log.php": _IMPORT + "class Log extends Model { protected $table = PREFIX.'x'; }\n",
}
_QUERY_FILE = """<?php
namespace App\\Services;
use App\\Models\\{Admin, Log, Post, Tag};
use App\\Models\\User as Person;
use Vendor\\Package\\Thing;
class Service {
    public function __construct(private Post $held) {}
    public function run(Post $post, $id, $rows, $other) { %s }
}
"""


def _uses(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    found = set()
    for c in DataExtractor().extract(root, "shop", None):
        if c.role == "consumer" and c.meta["client"] == "eloquent":
            found.add((c.meta["table"], c.meta["verb"]))
            found |= {(c.meta["table"], p["verb"]) for p in c.meta.get(PLACES_KEY, ())}
    return found


@pytest.mark.parametrize(
    ("code", "uses"),
    [
        ("return Post::find($id);", {("posts", "select")}),
        ("return Post::where('a', 1)->with('x')->get();", {("posts", "select")}),
        ("return Post::where('a', 1)->delete();", {("posts", "delete")}),
        ("Post::create(['a' => fn () => 1]);", {("posts", "insert")}),
        ("Post::upsert($rows, ['id']);", {("posts", "insert")}),
        ("Person::updateOrCreate(['a' => 1]);", {("people", "update")}),
        ("return Admin::count();", {("people", "select")}),
        ("return Tag::all();", {("labels", "select")}),
        ("return Post::popular()->get();", {("posts", "select")}),
        ("$post->fill($rows)->save();", {("posts", "update")}),
        ("$this->held->delete();", {("posts", "delete")}),
        ("$p = new Post(); $p->a = 1; $p->save();", {("posts", "update")}),
        ("(new Post())->newQuery()->where('a', 1)->update($rows);", {("posts", "update")}),
        ("$q = Post::query(); if ($id) { $q->where('a', 1); } return $q->first();",
         {("posts", "select")}),
        ("$q = Post::where('a', 1); $q->delete();", {("posts", "delete")}),
        ("foreach (Post::all() as $p) { $p->delete(); }", {("posts", "select"), ("posts", "delete")}),
        ("return Post::where('a', 1) // the first\n ->first();", {("posts", "select")}),
    ],
)  # fmt: skip
def test_a_call_names_the_table_of_its_model(
    tmp_path: Path, code: str, uses: set[tuple[str, str]]
) -> None:
    assert _uses(tmp_path, {**_MODELS, "app/Services/S.php": _QUERY_FILE % code}) == uses


@pytest.mark.parametrize(
    "code",
    [
        "return Post::stats();",  # its own method, not a query
        "return Post::class;",
        "Post::withoutEvents(fn () => 1);",
        "return Thing::find($id);",  # a class of a package
        "return Log::find($id);",  # its table is an expression
        "$post = $other; $post->save();",
        "return $other->save();",
        "// Post::find($id);\n return 1;",
        "return Post::make($rows);",
    ],
)
def test_a_call_that_names_no_table_gives_nothing(tmp_path: Path, code: str) -> None:
    assert _uses(tmp_path, {**_MODELS, "app/Services/S.php": _QUERY_FILE % code}) == set()


def test_a_variable_ends_with_its_function(tmp_path: Path) -> None:
    code = "$p = Post::make($rows); } public function next($p) { $p->save();"
    assert _uses(tmp_path, {**_MODELS, "app/Services/S.php": _QUERY_FILE % code}) == set()


def test_a_model_reads_its_own_table_through_this_and_static(tmp_path: Path) -> None:
    model = _IMPORT + (
        "class Order extends Model {\n"
        "    public function close() { $this->update(['a' => 1]); }\n"
        "    public static function open() { return static::where('a', 1)->get(); }\n}\n"
    )
    uses = _uses(tmp_path, {"app/Models/Order.php": model})
    assert uses == {("orders", "update"), ("orders", "select")}


@pytest.mark.parametrize(
    ("attribute", "table"),
    [
        ("#[Table('song_lines')]", "song_lines"),
        ("#[Table(name: 'song_lines')]", "song_lines"),
        ("#[Table(key: 'song_id', name: 'song_lines')]", "song_lines"),
        ("#[Table(key: 'song_id')]", "songs"),
    ],
)
def test_a_model_declares_the_table_its_attribute_names(
    tmp_path: Path, attribute: str, table: str
) -> None:
    (tmp_path / "Song.php").write_text(f"{_IMPORT}{attribute}\nclass Song extends Model {{}}\n")
    (row,) = DataExtractor().extract(tmp_path, "shop", None)
    assert (row.role, row.contract_id) == ("provider", f"data::{table}")


@pytest.mark.parametrize(
    ("word", "plural"),
    [
        ("post", "posts"),
        ("category", "categories"),
        ("day", "days"),
        ("address", "addresses"),
        ("status", "statuses"),
        ("box", "boxes"),
        ("order_person", "order_people"),
        ("settings", "settings"),
        ("news", "news"),
        ("analysis", "analyses"),
        ("shelf", "shelves"),
        ("quiz", "quizzes"),
    ],
)
def test_a_table_is_named_with_the_plural_of_its_model(word: str, plural: str) -> None:
    assert pluralize(word) == plural
