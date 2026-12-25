"""Extract Class by responsibility: a connected god class split where moving a
group keeps the code compiling and behaving the same."""

from __future__ import annotations

import pytest

from repowise.core.analysis.health.complexity import walk_file
from repowise.core.analysis.health.refactoring.responsibilities import (
    separable_responsibilities,
)

SERVICE = """
public class CatalogService : ICatalogService
{
    private readonly IRepository<Product> _products;
    private readonly ICache _cache;
    private readonly IRepository<Picture> _pictures;
    private readonly IRepository<Price> _prices;
    private int _hits;

    public CatalogService(IRepository<Product> p, ICache c, IRepository<Picture> pi, IRepository<Price> pr)
    { _products = p; _cache = c; _pictures = pi; _prices = pr; }

    public Product Get(int id) { return _cache.Get(id, () => _products.Find(id)); }
    public void Insert(Product p) { _products.Insert(p); _cache.Clear(); }
    public void Update(Product p) { _products.Update(p); _cache.Clear(); }
    public void Delete(Product p) { _products.Delete(p); _cache.Clear(); }
    public int Count() { return _products.Count(); }
    public Picture GetPicture(int id) { return _pictures.Find(id); }
    public void InsertPicture(Picture p) { _pictures.Insert(p); }
    public void DeletePicture(Picture p) { _pictures.Delete(p); }
    public void UpdatePicture(Picture p) { _pictures.Update(p); }
    public Price GetPrice(int id) { return _cache.Get(id, () => _prices.Find(id)); }
    public void InsertPrice(Price p) { _prices.Insert(p); _cache.Clear(); }
    public void DeletePrice(Price p) { _prices.Delete(p); _cache.Clear(); }
    public decimal Total(int id) { return GetPrice(id).Amount * Count(); }
}
"""


def _service(source: str = SERVICE):
    fcx = walk_file("CatalogService.cs", "csharp", source.encode())
    if not fcx.classes:
        pytest.skip("tree-sitter grammar missing for csharp")
    return fcx.classes[0]


def test_connected_service_splits_into_its_responsibilities():
    cls = _service()
    assert cls.lcom4 == 1  # the cache ties products and prices together
    modularity, found = separable_responsibilities(cls)
    assert modularity >= 0.3
    by_field = {tuple(r.fields): r for r in found}
    pictures = by_field[("_pictures",)]
    assert pictures.methods == ["GetPicture", "InsertPicture", "DeletePicture", "UpdatePicture"]
    assert pictures.shared == [] and pictures.callers == []


def test_shared_dependency_must_be_fixed_after_construction():
    # The cache is readonly, so prices may take it along; made mutable, it may not.
    _mod, found = separable_responsibilities(_service())
    prices = [r for r in found if "_prices" in r.fields]
    mutable = SERVICE.replace("private readonly ICache _cache;", "private ICache _cache;")
    _mod, found_mutable = separable_responsibilities(_service(mutable))
    assert all("_cache" not in r.shared for r in found_mutable)
    if prices:
        assert prices[0].shared == ["_cache"]
        assert prices[0].callers == ["Total"]


def test_a_moved_group_calls_nothing_that_stays():
    # ``DeletePicture`` now reaches ``Total``, which needs prices and the
    # product count: pictures can no longer leave without a back reference.
    source = SERVICE.replace(
        "public void DeletePicture(Picture p) { _pictures.Delete(p); }",
        "public void DeletePicture(Picture p) { _pictures.Delete(p); Total(1); }",
    )
    cls = _service(source)
    _mod, found = separable_responsibilities(cls)
    calls = {u.name: u.calls for u in cls.member_use}
    for r in found:
        assert all(calls[m] <= set(r.methods) for m in r.methods)
    assert all("_pictures" not in r.fields for r in found)


def _god_ctx(cls):
    from types import SimpleNamespace

    from repowise.core.analysis.health.refactoring import RefactoringContext

    god = SimpleNamespace(
        biomarker_type="god_class", function_name=cls.name, details={},
        health_impact=1.0, severity="high", file_path="CatalogService.cs",
    )
    return RefactoringContext(
        file_path="CatalogService.cs", language="csharp", nloc=40, classes=[cls], findings=[god]
    )


@pytest.fixture
def no_size_bar(monkeypatch):
    from repowise.core.analysis.health.refactoring import extract_class

    monkeypatch.setattr(extract_class, "_MIN_CLASS_NLOC", 0)
    monkeypatch.setattr(extract_class, "_MIN_MOVED_NLOC", 0)


# The prices job owns two fields, so it is a class of its own.
PRICED = SERVICE.replace(
    "private int _hits;", "private int _hits;\n    private readonly IRepository<Tier> _tiers;"
).replace(
    "public void DeletePrice(Price p) { _prices.Delete(p); _cache.Clear(); }",
    "public void DeletePrice(Price p) { _prices.Delete(p); _tiers.Delete(p.Tier); _cache.Clear(); }",
)


def test_class_that_extends_another_is_not_split(no_size_bar):
    from repowise.core.analysis.health.refactoring.extract_class import ExtractClassDetector

    assert ExtractClassDetector().detect(_god_ctx(_service(PRICED)))
    source = PRICED.replace("CatalogService : ICatalogService", "CatalogService : BaseService")
    cls = _service(source)
    assert cls.extends_class
    assert ExtractClassDetector().detect(_god_ctx(cls)) == []


def test_a_bound_method_keeps_its_group_in_place(no_size_bar):
    from repowise.core.analysis.health.refactoring.extract_class import ExtractClassDetector

    source = PRICED.replace("public void InsertPrice(", "public virtual void InsertPrice(")
    cls = _service(source)
    assert "InsertPrice" in cls.pinned_methods
    plans = ExtractClassDetector().detect(_god_ctx(cls))
    assert all("InsertPrice" not in g["methods"] for p in plans for g in p.plan["groups"])


def test_fixed_fields_and_member_use_are_recorded():
    cls = _service()
    assert cls.fixed_fields == frozenset({"_products", "_cache", "_pictures", "_prices"})
    total = next(u for u in cls.member_use if u.name == "Total")
    assert total.calls == frozenset({"GetPrice", "Count"})
    # The constructor sets every field, so it is no method's neighbour.
    assert all(u.name != "CatalogService" for u in cls.member_use)


def test_detector_splits_a_flagged_god_class_and_the_recipe_names_the_ties(no_size_bar):
    from repowise.core.analysis.health.refactoring import RefactoringContext
    from repowise.core.analysis.health.refactoring.extract_class import ExtractClassDetector
    from repowise.core.analysis.health.refactoring.recipe import build_recipe

    cls = _service(PRICED)
    [plan] = ExtractClassDetector().detect(_god_ctx(cls))
    assert [g["fields"] for g in plan.plan["groups"]] == [["_prices", "_tiers"]]
    assert plan.plan["groups"][0]["name"] == "PriceService"
    assert plan.plan["split"] == "responsibility"
    assert plan.evidence["modularity"] >= 0.3 and plan.evidence["lcom4"] == 1
    recipe = build_recipe(
        {
            "id": "x",
            "refactoring_type": "extract_class",
            "file_path": "CatalogService.cs",
            "target_symbol": "CatalogService",
            "plan": plan.plan,
            "evidence": plan.evidence,
        }
    )
    texts = [s["text"] for s in recipe["steps"]]
    prices = next(t for t in texts if "`_prices`" in t)
    assert "`_cache`" in prices and "set once at construction" in prices
    assert "`Total` stay and call them through the new class" in prices
    assert any(s["action"] == "keep" for s in recipe["steps"])
    # Not flagged god_class: a connected class is left alone.
    assert ExtractClassDetector().detect(
        RefactoringContext(file_path="CatalogService.cs", language="csharp", nloc=40, classes=[cls])
    ) == []
