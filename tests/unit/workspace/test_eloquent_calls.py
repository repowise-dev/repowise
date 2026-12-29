"""Eloquent calls name the table of the model they go through."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from repowise.core.workspace.contract_places import PLACES_KEY
from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.data import DataExtractor
from repowise.core.workspace.extractors.data.eloquent_calls import EloquentCallsDialect
from repowise.core.workspace.extractors.data.laravel_names import conventional_table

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
        ("$p = new Post(); $p->a = 1; $p->save();", {("posts", "insert")}),
        ("(new Post)->fill($rows)->save();", {("posts", "insert")}),
        ("$p = Post::make($rows); $p->save(); $p->delete();",
         {("posts", "insert"), ("posts", "delete")}),
        ("$p = Post::find($id); $p->save();", {("posts", "select"), ("posts", "update")}),
        ("$post->from->save(); $post->delete();", {("posts", "delete")}),
        ("$p = Post::find($id); if (!$p) { $p = new Post; } $p->save();",
         {("posts", "select"), ("posts", "insert"), ("posts", "update")}),
        ("$p = Post::find($id); $p ??= new Post; $p->save();",
         {("posts", "select"), ("posts", "insert"), ("posts", "update")}),
        ("$p = Post::find($id); if (!$p) $p = new Post; $p->save();",
         {("posts", "select"), ("posts", "insert"), ("posts", "update")}),
        ("if ($id) { $p = Post::find($id); } else { $p = new Post; } $p->save();",
         {("posts", "select"), ("posts", "insert"), ("posts", "update")}),
        ("if ($id) { $p = Post::find($id); $p->save(); } else { $p = new Post; $p->delete(); }",
         {("posts", "select"), ("posts", "update"), ("posts", "delete")}),
        ("if ($id) { $p = $post; } else { $p = Person::first(); $p->delete(); }",
         {("people", "select"), ("people", "delete")}),
        ("$post = new Post; $post->save();", {("posts", "insert")}),
        ("$p = Post::find($id); $q = 1; $p = new Post; $p->save();",
         {("posts", "select"), ("posts", "insert")}),
        ("$p = Post::find($id) ?? new Post; $p->save();",
         {("posts", "select"), ("posts", "insert"), ("posts", "update")}),
        ("$p = Post::find($id) ?: new Post(); $p->delete();",
         {("posts", "select"), ("posts", "delete")}),
        ("Post::firstOrNew($rows)->save();",
         {("posts", "select"), ("posts", "insert"), ("posts", "update")}),
        ("$this->held = new Post; $this->held->save();", {("posts", "insert"), ("posts", "update")}),
        ("$x = new class { function g() { $this->delete(); } }; $post->delete();",
         {("posts", "delete")}),
        ("(new Post())->newQuery()->where('a', 1)->update($rows);", {("posts", "update")}),
        ("$q = Post::query(); if ($id) { $q->where('a', 1); } return $q->first();",
         {("posts", "select")}),
        ("$q = Post::where('a', 1); $q->delete();", {("posts", "delete")}),
        ("foreach (Post::all() as $p) { $p->delete(); }", {("posts", "select"), ("posts", "delete")}),
        ("return Post::where('a', 1) // the first\n ->first();", {("posts", "select")}),
        ("// old: Person $post\n $post->delete();", {("posts", "delete")}),
        ("log('Person $post'); $post->delete();", {("posts", "delete")}),
        ("$other->each(function (Person $post) {}); $post->delete();", {("posts", "delete")}),
        ("$other->each(fn (Person $post) => $post->delete());", {("people", "delete")}),
        ("$other->each(function () use ($post) { $post->delete(); });", {("posts", "delete")}),
        ("$other->map(fn ($p) => $post->delete());", {("posts", "delete")}),
        ("foreach (Post::all() as $k => $p) { $p->delete(); }",
         {("posts", "select"), ("posts", "delete")}),
        ("return Post::where('a', ')')->delete();", {("posts", "delete")}),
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
        "Post::from('old_posts')->delete();",
        "Post::query()->from('old_posts')->delete();",
        "$q = Post::query(); $q->from('old_posts'); $q->delete();",
        "$post->setTable('old_posts'); $post->save();",
        "$s = 'Post::find(1)->delete()';",
        "$s = <<<EOT\nit's Post::create([])\nEOT;",
        "# it's Post::find($id)\n return 1;",
        "/* Post::find($id) */ return 1;",
        "foreach ($other as $post) { $post->delete(); }",
        "foreach ($other as $key => $post) { $post->delete(); }",
        "foreach ($other as [$post, $b]) { $post->delete(); }",
        "[$post, $b] = $other; $post->delete();",
        "['a' => $post] = $other; $post->delete();",
        "list($b, $post) = $other; $post->delete();",
        "$post ??= $other; $post->delete();",
        "$post = $x = $other; $post->delete();",
        "$post = $x = 1; $post->delete();",
        "$post = retry(3, fn () => $other); $post->delete();",
        "$post = function () { return 1; }; $post->delete();",
        "Post::query()->getConnection()->table('x')->delete();",
        "$post = $other ? $id : $rows; $post->delete();",
        "$other->each(function ($post) { $post->delete(); });",
        "$other->each(fn ($post) => $post->delete());",
        "$other->each(function () { $post->delete(); });",
    ],
)
def test_a_call_that_names_no_table_gives_nothing(tmp_path: Path, code: str) -> None:
    assert _uses(tmp_path, {**_MODELS, "app/Services/S.php": _QUERY_FILE % code}) == set()


@pytest.mark.parametrize(
    ("code", "uses"),
    [
        ("return Post::query()->join('genres', 'a', '=', 'b')->get();",
         {("posts", "select"), ("genres", "join")}),
        ("return Post::join('genres', 'a', '=', 'b')->get();",
         {("posts", "select"), ("genres", "join")}),
        ("return Post::where('a', 1)->leftJoin(\"genres\", 'a', '=', 'b')->count();",
         {("posts", "select"), ("genres", "join")}),
        ("return Post::query()->rightJoin('genres', 'a', '=', 'b')->first();",
         {("posts", "select"), ("genres", "join")}),
        ("return Post::query()->crossJoin('genres')->get();",
         {("posts", "select"), ("genres", "join")}),
        ("return Post::query()->join('genre_song as gs', 'a', '=', 'b')->get();",
         {("posts", "select"), ("genre_song", "join")}),
        ("return Post::query()->join('genre_song AS gs', 'a', '=', 'b')->get();",
         {("posts", "select"), ("genre_song", "join")}),
        ("return Post::query()->join('music.genres', 'a', '=', 'b')->get();",
         {("posts", "select"), ("music.genres", "join")}),
        ("return Post::query()->join('genres', function ($j) { $j->on('a', 'b'); })->get();",
         {("posts", "select"), ("genres", "join")}),
        ("return Post::join('genres', 'a', 'b')->leftJoin('labels', 'c', 'd')->get();",
         {("posts", "select"), ("genres", "join"), ("labels", "join")}),
        ("return Post::join('posts as parent', 'a', '=', 'b')->get();",
         {("posts", "select"), ("posts", "join")}),
        ("Post::query()->join('genres', 'a', '=', 'b')->update($rows);",
         {("posts", "update"), ("genres", "join")}),
        ("Post::query()->join('genres', 'a', '=', 'b')->delete();",
         {("posts", "delete"), ("genres", "join")}),
        ("return Post::popular()->join('genres', 'a', '=', 'b')->get();",
         {("posts", "select"), ("genres", "join")}),
        ("$q = Post::query(); $q->join('genres', 'a', '=', 'b'); $q->delete();",
         {("posts", "delete"), ("genres", "join")}),
        ("$q = Post::join('genres', 'a', '=', 'b'); return $q->get();",
         {("posts", "select"), ("genres", "join")}),
    ],
)  # fmt: skip
def test_a_query_joins_the_tables_it_names(
    tmp_path: Path, code: str, uses: set[tuple[str, str]]
) -> None:
    assert _uses(tmp_path, {**_MODELS, "app/Services/S.php": _QUERY_FILE % code}) == uses


@pytest.mark.parametrize(
    "call",
    [
        "join($table, 'a', '=', 'b')->get()",
        "join(\"genres_$id\", 'a', '=', 'b')->get()",
        "join(\"{$table}\", 'a', '=', 'b')->get()",
        "join('genres_' . $id, 'a', '=', 'b')->get()",
        "join(DB::raw('genres'), 'a', '=', 'b')->get()",
        "join($id ? 'genres' : 'labels', 'a', '=', 'b')->get()",
        "joinSub($rows, 'genres', 'a', '=', 'b')->get()",
        "joinSub('select 1', 'genres', 'a', '=', 'b')->get()",
        "leftJoinSub($rows, 'genres', 'a', '=', 'b')->get()",
        "get()->join(', ')",
        "get()->join('genres')",
        "get()->join('genres', 'labels')",
        "pluck('name')->join('genres', 'labels')",
        "where('a', \"->join('genres', 'b')\")->get()",
        "where('a', 1) /* ->join('genres', 'b') */ ->get()",
    ],
)
def test_a_join_that_names_no_table_gives_nothing(tmp_path: Path, call: str) -> None:
    code = _QUERY_FILE % f"return Post::query()->{call};"
    assert _uses(tmp_path, {**_MODELS, "app/Services/S.php": code}) == {("posts", "select")}


@pytest.mark.parametrize(
    "code",
    [
        "return Thing::query()->join('genres', 'a', '=', 'b')->get();",
        "return Post::stats()->join('genres', 'labels');",
        "return $post->join('genres', 'a', '=', 'b');",
        "return $other->join('genres', 'a', '=', 'b')->get();",
    ],
)
def test_a_join_outside_a_models_query_gives_nothing(tmp_path: Path, code: str) -> None:
    assert _uses(tmp_path, {**_MODELS, "app/Services/S.php": _QUERY_FILE % code}) == set()


def test_a_join_is_found_on_its_own_line(tmp_path: Path) -> None:
    code = "return Post::query()\n->join('genres', 'a', '=', 'b')\n->get();"
    for path, text in {**_MODELS, "app/Services/S.php": _QUERY_FILE % code}.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    lines = {
        c.contract_id: c.line
        for c in DataExtractor().extract(tmp_path, "shop", None)
        if c.role == "consumer"
    }
    assert lines == {"data::posts": 8, "data::genres": 9}


def test_a_table_named_in_a_comment_is_not_the_models(tmp_path: Path) -> None:
    model = _IMPORT + "class Song extends Model {\n    // protected $table = 'old_songs';\n"
    model += "    # protected $table = 'old_songs';\n}\n"
    code = _QUERY_FILE.replace("Admin,", "Song,") % "return Song::count();"
    files = {"app/Models/Song.php": model, "app/Services/S.php": code}
    assert _uses(tmp_path, files) == {("songs", "select")}
    tables = {c.contract_id for c in DataExtractor().extract(tmp_path, "shop", None)}
    assert tables == {"data::songs"}


def test_an_unnamed_class_is_not_the_model_around_it(tmp_path: Path) -> None:
    body = "function f() { $x = new class(1) extends B { function g() { $this->delete(); } }; "
    model = _IMPORT + "class Song extends Model { " + body + "$this->update([]); } }\n"
    assert _uses(tmp_path, {"app/Models/Song.php": model}) == {("songs", "update")}


def test_a_class_two_apps_declare_names_a_table_only_when_they_agree(tmp_path: Path) -> None:
    code = _QUERY_FILE % "Tag::count(); Post::count();"
    files = {f"{app}/{path}": text for app in "ab" for path, text in _MODELS.items()}
    files |= {
        "b/app/Models/Tag.php": _IMPORT + "class Tag extends Model {}\n",
        "a/app/Services/S.php": code,
        "b/app/Services/S.php": code,
    }
    assert _uses(tmp_path, files) == {("posts", "select")}


def test_a_model_name_another_app_gives_a_plain_class_names_no_table(tmp_path: Path) -> None:
    files = {
        "a/app/Models/Tag.php": _IMPORT + "class Tag extends Model {}\n",
        "b/app/Models/Tag.php": "<?php\nnamespace App\\Models;\nclass Tag { function name() { return $this->n; } }\n",
        "b/app/run.php": "<?php\nApp\\Models\\Tag::where('a', 1)->delete();\n",
    }
    assert _uses(tmp_path, files) == set()


def test_a_variable_that_may_hold_two_models_names_neither(tmp_path: Path) -> None:
    for i, code in enumerate(
        [
            "$p = Post::find($id) ?? new Person; $p->delete();",
            "if ($id) { $p = Post::first(); } else { $p = Person::first(); } $p->delete();",
            "$p = Post::first(); if ($id) $p = Person::first(); $p->delete();",
            "$p = Post::first(); $p ??= Person::first(); $p->delete();",
        ]
    ):
        found = _uses(tmp_path / str(i), {**_MODELS, "app/S.php": _QUERY_FILE % code})
        assert {verb for _, verb in found} == {"select"}


def test_a_pivot_is_named_in_the_singular(tmp_path: Path) -> None:
    pivot = _IMPORT.replace("\\Model;", "\\Relations\\Pivot;") + "class {} extends Pivot {{}}\n"
    files = {
        "app/Models/PostTag.php": pivot.format("PostTag"),
        "app/Models/PostTags.php": pivot.format("PostTags"),
        "app/run.php": "<?php\nuse App\\Models\\{PostTag, PostTags};\n"
        "PostTag::count();\nPostTags::where('a', 1)->delete();\n",
    }
    assert _uses(tmp_path, files) == {("post_tag", "select")}


@pytest.mark.parametrize(
    "text",
    [
        "P::find(",
        "\n",
        "use A\\{\n",
        "$q=P::query();$q->get();",
        "[",
        '"',
        '"\\',
        "class A implements ",
        "\nfinal ",
        "fn " + " " * 5000,
        "$a=new P;fn()=>1;",
        "/*",
        "<<<A\n",
        "function($a){",
        "fn($a)=>",
        "$a=",
        "class A ",
        "P::join('a',1)->",
        "->join('a',1)",
    ],
)
def test_a_hostile_file_is_read_in_time(text: str) -> None:
    content = "<?php\n" + text * (100_000 // len(text)) + "\nPost::find(1);"
    started = time.process_time()
    EloquentCallsDialect().extract(ScanContext("shop", "x.php", ".php", content))
    assert time.process_time() - started < 5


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
        ("// #[Table('old_songs')]", "songs"),
    ],
)
def test_a_model_declares_the_table_its_attribute_names(
    tmp_path: Path, attribute: str, table: str
) -> None:
    (tmp_path / "Song.php").write_text(f"{_IMPORT}{attribute}\nclass Song extends Model {{}}\n")
    (row,) = DataExtractor().extract(tmp_path, "shop", None)
    assert (row.role, row.contract_id) == ("provider", f"data::{table}")


@pytest.mark.parametrize(
    ("cls", "table"),
    [
        ("Post", "posts"),
        ("GuestlistEntry", "guestlist_entries"),
        ("APIKey", "a_p_i_keys"),
        ("OrderStatus", "order_statuses"),
        ("Person", "people"),
        ("Salesperson", "salespeople"),
        ("Chairman", "chairmen"),
        ("Stadium", "stadiums"),
        ("Cafe", "cafes"),
        ("Axis", "axes"),
        ("Shelf", "shelves"),
        ("Campus", "campuses"),
        ("Bonus", "bonuses"),
        ("Canvas", "canvases"),
        ("Gas", "gases"),
        ("SocialMedia", "social_media"),
        ("UserFeedback", "user_feedback"),
        ("Settings", "settings"),
        ("OrderAddress", "order_addresses"),
        ("Human", "humans"),
        ("Focus", "foci"),
    ],
)
def test_laravel_has_plurals_of_its_own(cls: str, table: str) -> None:
    assert conventional_table(cls) == table
