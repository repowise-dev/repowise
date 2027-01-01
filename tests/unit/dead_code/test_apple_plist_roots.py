"""iOS and macOS classes started by name from Info.plist, storyboards, or xibs.

Constructs ``ParsedFile`` objects directly so tests do not depend on optional
``tree_sitter_swift`` / ``tree_sitter_objc`` grammars being installed.
"""

from __future__ import annotations

import plistlib
from datetime import datetime, timezone
from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.ingestion import GraphBuilder
from repowise.core.ingestion.framework_facts import APPLE
from repowise.core.ingestion.models import FileInfo, ParsedFile, Symbol


def _swift_or_objc_file(
    root: Path,
    rel: str,
    class_names: list[str],
    *,
    is_entry_point: bool = False,
) -> tuple[ParsedFile, bytes]:
    abs_path = root / rel
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    lang = "objectivec" if rel.endswith((".m", ".mm", ".h")) else "swift"
    lines = [f"class {name}: UIViewController {{}}" for name in class_names]
    text = "\n".join(lines) + "\n"
    abs_path.write_text(text, encoding="utf-8")
    raw = text.encode("utf-8")
    fi = FileInfo(
        path=rel,
        abs_path=str(abs_path),
        language=lang,
        size_bytes=len(raw),
        git_hash="",
        last_modified=datetime.now(timezone.utc),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=is_entry_point,
    )
    symbols = [
        Symbol(
            id=f"{rel}::{name}",
            name=name,
            qualified_name=name,
            kind="class",
            signature=f"class {name}",
            start_line=i + 1,
            end_line=i + 1,
            docstring=None,
            language=lang,
        )
        for i, name in enumerate(class_names)
    ]
    return ParsedFile(file_info=fi, symbols=symbols, imports=[], exports=list(class_names)), raw


def _analyze(
    root: Path,
    sources: dict[str, list[str]],
    resources: dict[str, str | bytes],
):
    for rel, content in resources.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")

    builder = GraphBuilder(repo_path=root)
    source_map: dict[str, bytes] = {}
    for rel, classes in sources.items():
        parsed, raw = _swift_or_objc_file(root, rel, classes)
        source_map[rel] = raw
        builder.add_file(parsed)
    builder.set_source_map(source_map)
    graph = builder.build()
    builder.add_framework_edges([])
    analyzer = DeadCodeAnalyzer(graph, git_meta_map={}, source_map=source_map, repo_root=root)
    return graph, analyzer.analyze({"min_confidence": 0.0})


def _unreachable_paths(report) -> set[str]:
    return {f.file_path for f in report.findings if f.kind is DeadCodeKind.UNREACHABLE_FILE}


def test_plist_and_storyboard_classes_are_roots_and_unused_vc_is_reported(tmp_path: Path):
    plist_xml = plistlib.dumps(
        {
            "NSExtension": {
                "NSExtensionPrincipalClass": "$(PRODUCT_MODULE_NAME).ShareViewController",
            }
        }
    )
    storyboard = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<document type="com.apple.InterfaceBuilder3.CocoaTouch.Storyboard.XIB">\n'
        "  <scenes>\n"
        '    <viewController customClass="SettingsViewController" />\n'
        "  </scenes>\n"
        "</document>\n"
    )
    graph, report = _analyze(
        tmp_path,
        sources={
            "ShareExtension/ShareViewController.swift": ["ShareViewController"],
            "App/SettingsViewController.swift": ["SettingsViewController"],
            "App/UnusedViewController.swift": ["UnusedViewController"],
        },
        resources={
            "ShareExtension/Info.plist": plist_xml,
            "App/Base.lproj/Main.storyboard": storyboard,
        },
    )
    unreachable = _unreachable_paths(report)
    assert "ShareExtension/ShareViewController.swift" not in unreachable
    assert "App/SettingsViewController.swift" not in unreachable
    assert "App/UnusedViewController.swift" in unreachable

    assert graph.has_edge(APPLE.anchor, "ShareExtension/ShareViewController.swift")
    assert graph.has_edge(APPLE.anchor, "App/SettingsViewController.swift")
    assert graph.nodes["ShareExtension/ShareViewController.swift"]["is_entry_point"] is True
    assert graph.nodes["App/SettingsViewController.swift"]["is_entry_point"] is True
    assert not graph.has_edge(APPLE.anchor, "App/UnusedViewController.swift")


def test_same_class_name_prefers_target_folder_and_ambiguous_roots_none(tmp_path: Path):
    target_a_plist = plistlib.dumps({"NSPrincipalClass": "AppCore.SharedController"})
    root_plist = plistlib.dumps({"NSExtensionClass": "AmbiguousController"})
    xib = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<document>\n"
        '  <objects><view customClass="BannerView" customModule="DesignKit" /></objects>\n'
        "</document>\n"
    )
    graph, report = _analyze(
        tmp_path,
        sources={
            "TargetA/SharedController.swift": ["SharedController"],
            "TargetB/SharedController.swift": ["SharedController"],
            "TargetA/AmbiguousController.swift": ["AmbiguousController"],
            "TargetB/AmbiguousController.swift": ["AmbiguousController"],
            "DesignKit/BannerView.swift": ["BannerView"],
            "LegacyKit/BannerView.swift": ["BannerView"],
        },
        resources={
            "TargetA/Info.plist": target_a_plist,
            "Info.plist": root_plist,
            "App/Banner.xib": xib,
        },
    )
    unreachable = _unreachable_paths(report)
    assert "TargetA/SharedController.swift" not in unreachable
    assert "TargetB/SharedController.swift" in unreachable
    assert "DesignKit/BannerView.swift" not in unreachable
    assert "LegacyKit/BannerView.swift" in unreachable
    assert "TargetA/AmbiguousController.swift" in unreachable
    assert "TargetB/AmbiguousController.swift" in unreachable
    assert not graph.has_edge(APPLE.anchor, "TargetA/AmbiguousController.swift")
    assert not graph.has_edge(APPLE.anchor, "TargetB/AmbiguousController.swift")


def test_binary_plist_is_skipped_and_dash_info_plist_scene_delegate_resolved(tmp_path: Path):
    binary_plist = plistlib.dumps({"NSPrincipalClass": "BinaryVC"}, fmt=plistlib.FMT_BINARY)
    scene_plist = plistlib.dumps(
        {
            "UIApplicationSceneManifest": {
                "UISceneConfigurations": {
                    "UIWindowSceneSessionRoleApplication": [
                        {"UISceneDelegateClassName": "$(PRODUCT_MODULE_NAME).SceneDelegate"}
                    ]
                }
            }
        }
    )
    _, report = _analyze(
        tmp_path,
        sources={
            "App/BinaryVC.swift": ["BinaryVC"],
            "App/SceneDelegate.swift": ["SceneDelegate"],
        },
        resources={
            "App/Info.plist": binary_plist,
            "App/App-Info.plist": scene_plist,
        },
    )
    unreachable = _unreachable_paths(report)
    assert "App/SceneDelegate.swift" not in unreachable
    assert "App/BinaryVC.swift" in unreachable
