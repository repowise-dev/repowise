"""GORM calls name the table their model's type reaches, as open sites."""

from __future__ import annotations

from pathlib import Path

from repowise.core.workspace.gorm_queries import (
    _collect_models,
    _File,
    _modules,
    _repo,
    read_gorm_sites,
)
from repowise.core.workspace.gorm_queries import (
    _sites as _raw_sites,
)
from repowise.core.workspace.statement_sites import _repo_texts, _touches, read_sites
from repowise.core.workspace.unread_files import UnreadFiles

GO_MOD = "module example.com/shop\n\nrequire gorm.io/gorm v1.25.12\n"

MODELS = """
package models

type User struct{ ID uint }

type AuditLog struct{ ID uint }

func (AuditLog) TableName() string { return "audit_trail" }
"""

STORE = """
package store

import (
	"example.com/shop/models"
	"gorm.io/gorm"
)

func Rename(db *gorm.DB, id uint, name string) error {
	return db.Model(&models.User{}).Where("id = ?", id).Update("name", name).Error
}

func List(db *gorm.DB) ([]models.User, error) {
	var users []models.User
	err := db.Find(&users).Error
	return users, err
}

func Log(db *gorm.DB) error {
	entry := models.AuditLog{}
	return db.Create(&entry).Error
}
"""


def _sites(files: dict[str, str]) -> list[tuple[str, str | None, int]]:
    return [
        (s.verb or "", s.name, s.line)
        for s in read_gorm_sites({"go.mod": GO_MOD, **files}, None, UnreadFiles())
    ]


def test_the_repro_names_each_table_and_verb() -> None:
    assert sorted(_sites({"models/user.go": MODELS, "store/users.go": STORE})) == [
        ("insert", "audit_trail", 21),
        ("select", "users", 15),
        ("update", "users", 10),
    ]
    sites = read_gorm_sites(
        {"go.mod": GO_MOD, "models/user.go": MODELS, "store/users.go": STORE}, None, UnreadFiles()
    )
    assert all(s.via == "open" for s in sites)


def test_model_wins_over_the_variable_type_and_bindings_are_followed() -> None:
    files = {
        "models/user.go": "package models\n\ntype User struct{ ID uint }\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) {\n"
            "\tq := db.Model(&models.User{})\n"
            '\tq.Update("name", 1)\n'
            "\tvar u []models.User\n"
            "\tdb.Find(&u)\n"
            "}\n"
        ),
    }
    assert sorted(_sites(files)) == [("select", "users", 12), ("update", "users", 10)]


def test_each_finisher_verb() -> None:
    files = {
        "models/order.go": "package models\n\ntype Order struct{ ID uint }\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) {\n"
            "\tvar o []models.Order\n"
            "\tdb.Find(&o)\n"
            "\tdb.First(&o)\n"
            "\tdb.Save(&o)\n"
            "\tdb.Delete(&o)\n"
            "}\n"
        ),
    }
    verbs = sorted(verb for verb, _name, _line in _sites(files))
    assert verbs == ["delete", "select", "select", "update"]


def test_a_default_table_is_snake_case_plural() -> None:
    files = {
        "models/user.go": "package models\n\ntype AuditLog struct{ ID uint }\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) { db.Find(&[]models.AuditLog{}) }\n"
        ),
    }
    assert _sites(files) == [("select", "audit_logs", 8)]


def test_a_literal_table_name_wins() -> None:
    files = {
        "models/a.go": (
            "package models\n\ntype AuditLog struct{ ID uint }\n\n"
            'func (AuditLog) TableName() string { return "audit_trail" }\n'
        ),
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) { e := models.AuditLog{}; db.Create(&e) }\n"
        ),
    }
    assert _sites(files) == [("insert", "audit_trail", 8)]


def test_custom_naming_strategy_gives_nothing() -> None:
    files = {
        "db/db.go": (
            'package db\n\nimport "gorm.io/gorm"\n\n'
            "func Open() *gorm.DB { return gorm.Open(nil, &gorm.Config{NamingStrategy: ns}) }\n"
        ),
        "models/user.go": "package models\n\ntype User struct{ ID uint }\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) { db.Find(&[]models.User{}) }\n"
        ),
    }
    assert _sites(files) == []


def test_computed_table_name_and_uncertain_default_give_nothing() -> None:
    computed = {
        "models/user.go": (
            "package models\n\ntype User struct{ ID uint }\n\n"
            "func (User) TableName() string { return prefix() }\n"
        ),
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) { db.Find(&[]models.User{}) }\n"
        ),
    }
    person = {
        "models/p.go": "package models\n\ntype Person struct{ ID uint }\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) { db.Find(&[]models.Person{}) }\n"
        ),
    }
    assert _sites(computed) == []
    assert _sites(person) == []


def test_a_module_without_gorm_gives_nothing() -> None:
    files = {
        "go.mod": "module example.com/shop\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) { db.Find(&[]models.User{}) }\n"
        ),
    }
    assert read_gorm_sites(files, None, UnreadFiles()) == []


def test_read_sites_reads_gorm_and_joins_the_module(tmp_path: Path) -> None:
    (tmp_path / "models").mkdir()
    (tmp_path / "store").mkdir()
    (tmp_path / "go.mod").write_text(GO_MOD)
    (tmp_path / "models/user.go").write_text(MODELS)
    (tmp_path / "store/users.go").write_text(STORE)
    sites = read_sites(_repo_texts(tmp_path))
    assert {(s.name, s.verb, s.via) for s in sites} == {
        ("users", "update", "open"),
        ("users", "select", "open"),
        ("audit_trail", "insert", "open"),
    }


def test_touches_follows_a_changed_model_and_a_new_file(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text(GO_MOD)
    (tmp_path / "models").mkdir()
    (tmp_path / "models/user.go").write_text("package models\n\ntype User struct{ ID uint }\n")
    (tmp_path / "store").mkdir()
    (tmp_path / "store/q.go").write_text(
        'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
        "func L(db *gorm.DB) { db.Find(&[]models.User{}) }\n"
    )
    inputs: dict[str, list[str]] = {}
    assert read_sites(_repo_texts(tmp_path), inputs)
    # A changed model the read used, and a new file that now names a GORM call.
    assert _touches(tmp_path, ["models/user.go"], inputs)
    (tmp_path / "store/new.go").write_text("package store\n\nfunc X() {}\n")
    assert _touches(tmp_path, ["store/new.go"], inputs) is False
    (tmp_path / "store/new.go").write_text(
        'package store\n\nimport "gorm.io/gorm"\n\nfunc Y(db *gorm.DB) { db.Find(nil) }\n'
    )
    assert _touches(tmp_path, ["store/new.go"], inputs)


def test_a_call_in_a_closure_is_read_once() -> None:
    files = {
        "go.mod": GO_MOD,
        "models/user.go": "package models\n\ntype User struct{ ID uint }\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) {\n"
            "\treturn db.Transaction(func(tx *gorm.DB) error {\n"
            "\t\ttx.Create(&models.User{})\n"
            "\t\treturn nil\n"
            "\t})\n"
            "}\n"
        ),
    }
    # read_gorm_sites dedups; read the raw reader so a double emit would show.
    modules = _modules(files)
    repo = _repo(files, modules)
    files_read = [
        _File(path, text, repo) for path, text in sorted(files.items()) if path.endswith(".go")
    ]
    tables = _collect_models(files_read, False)
    store = next(f for f in files_read if f.path == "store/q.go")
    sites = [(s.verb, s.name, s.line) for s in _raw_sites(store, tables)]
    assert sites == [("insert", "users", 10)]


def test_model_with_a_variable_does_not_fall_back_to_the_finisher_type() -> None:
    # `Model(&u)` (u a variable of a model type) names users; the Scan target
    # `stats` (a different struct) must not be used instead.
    files = {
        "models/m.go": (
            "package models\n\ntype User struct{ ID uint }\n\ntype UserStats struct{ Total int }\n"
        ),
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) {\n"
            "\tvar u models.User\n"
            "\tvar stats models.UserStats\n"
            "\tdb.Model(&u).Scan(&stats)\n"
            "}\n"
        ),
    }
    assert _sites(files) == [("select", "users", 11)]


def test_a_range_variable_drops_an_earlier_type_of_the_same_name() -> None:
    files = {
        "models/m.go": (
            "package models\n\ntype User struct{ ID uint }\n\ntype Order struct{ ID uint }\n"
        ),
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB, orders []models.Order) {\n"
            "\tu := models.User{}\n"
            "\tfor _, u := range orders {\n"
            "\t\tdb.Create(&u)\n"
            "\t}\n"
            "\t_ = u\n"
            "}\n"
        ),
    }
    # `u` is a range variable of Order here, not the earlier User: no users row.
    assert _sites(files) == []


def test_a_table_override_gives_no_model_site() -> None:
    # `Table("name")` replaces the table the model names, so the model's table
    # is not the one the statement reaches.
    files = {
        "models/user.go": "package models\n\ntype User struct{ ID uint }\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "func L(db *gorm.DB) {\n"
            '\tdb.Table("audit_trail").Find(&[]models.User{})\n'
            '\tdb.Model(&models.User{}).Table("audit_trail").Update("name", 1)\n'
            '\tq := db.Table("audit_trail")\n'
            "\tq.Find(&[]models.User{})\n"
            "}\n"
        ),
    }
    assert _sites(files) == []


def test_a_non_gorm_receiver_gives_no_site() -> None:
    # `cache.Save(...)` is not a GORM statement even though its argument is a model.
    files = {
        "models/user.go": "package models\n\ntype User struct{ ID uint }\n",
        "store/q.go": (
            'package store\n\nimport (\n\t"example.com/shop/models"\n\t"gorm.io/gorm"\n)\n\n'
            "type Cache struct{}\n\n"
            "func (Cache) Save(u models.User) error { return nil }\n\n"
            "func L(db *gorm.DB, cache Cache) {\n"
            "\tuser := models.User{}\n"
            "\tcache.Save(user)\n"
            "\tdb.Save(&user)\n"
            "}\n"
        ),
    }
    assert _sites(files) == [("update", "users", 15)]


def test_a_gorm_module_with_no_sites_still_records_what_it_read(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text(GO_MOD)
    (tmp_path / "models").mkdir()
    (tmp_path / "models/user.go").write_text("package models\n\ntype User struct{ ID uint }\n")
    (tmp_path / "store").mkdir()
    (tmp_path / "store/q.go").write_text("package store\n\nfunc X() {}\n")
    inputs: dict[str, list[str]] = {}
    assert read_sites(_repo_texts(tmp_path), inputs) == []
    # The module requires GORM and its files were read, even with no site yet.
    assert "models/user.go" in inputs.get("files", [])
    assert inputs.get("gorm")
    # Edits to those files, and a new GORM call, are read again.
    assert _touches(tmp_path, ["models/user.go"], inputs)
    (tmp_path / "store/new.go").write_text(
        'package store\n\nimport "gorm.io/gorm"\n\nfunc Y(db *gorm.DB) { db.Find(nil) }\n'
    )
    assert _touches(tmp_path, ["store/new.go"], inputs)
