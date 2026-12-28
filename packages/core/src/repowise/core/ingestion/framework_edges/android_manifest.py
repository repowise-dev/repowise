"""Android manifest reference edges.

``AndroidManifest.xml`` registers Activities, Services, Receivers,
Providers, and the Application class by fully-qualified name. The
manifest is the runtime's hand-off into source — none of those class
references appear in any ``import`` statement, so the dead-code pass
would otherwise flag every Activity that has no in-source caller.

Strategy: read every ``AndroidManifest.xml`` on disk (the traverser does
not index XML), pull the component ``android:name`` attributes, and link
the named class's source file from the ``framework:android`` anchor. A
relative name (``.MainActivity``) is completed with the manifest
``package``, or with the module's Gradle ``namespace`` when the manifest
has none (AGP 7+). A class a ``<meta-data>`` value names, which a library
loads by reflection (Google Cast's options provider), gets the same edge
without the entry-point stamp.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.fs_walk import glob_via

from ..framework_facts import ANDROID
from ..resolvers import ResolverContext
from .base import (
    DetectionContext,
    FrameworkHandler,
    anchor_edge,
)

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers.jvm_workspace import JvmWorkspaceIndex


# XML allows either quote and spaces around ``=``.
_ANDROID_NAME_RE = re.compile(r"""android:name\s*=\s*['"]([\w.$]+)['"]""")
_APPLICATION_CLASS_ATTR_RE = re.compile(
    r"""(?:android:backupAgent|android:manageSpaceActivity|android:appComponentFactory)\s*=\s*['"]([\w.$]+)['"]"""
)
_ANDROID_COMPONENT_TAGS = ("<activity", "<service", "<receiver", "<provider", "<application")
_APPLICATION_BODY_RE = re.compile(r"<application\b[^>]*>(.*?)</application\s*>", re.DOTALL)
# Components whose metadata is not read: what remains of the application body
# is its own metadata and that of its activities and services.
_UNREAD_COMPONENT_RE = re.compile(
    r"<(receiver|provider|activity-alias)\b[^>]*?(?:/>|>.*?</\1\s*>)", re.DOTALL
)
# ``android:value`` is a plain string: only a fully-qualified name can be a
# class, a ``@string/...`` reference or a number never is.
_META_DATA_CLASS_RE = re.compile(
    r"""<meta-data\b[^>]*?\bandroid:value\s*=\s*['"]([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)['"]"""
)


_MANIFEST_PACKAGE_RE = re.compile(r"""<manifest\b[^>]*?\bpackage\s*=\s*['"]([\w.]+)['"]""")
_GRADLE_NAMESPACE_RE = re.compile(r"""\bnamespace\s*=?\s*['"]([\w.]+)['"]""")


def _has_jvm_sources(parsed_files: dict[str, Any]) -> bool:
    return any(p.endswith((".java", ".kt")) for p in parsed_files)


def _add_android_edges(graph: nx.DiGraph, path_set: set[str], ctx: ResolverContext) -> int:
    if ctx.repo_path is None:
        return 0
    try:
        from ..resolvers.jvm_workspace import get_or_build_jvm_index

        jvm_index = get_or_build_jvm_index(ctx)
    except Exception:
        return 0

    count = 0
    root = ctx.repo_path.resolve()
    names = set(_registered_class_names(root, ctx)) | set(
        _resource_and_proguard_class_names(root, ctx)
    )
    for name in names:
        for target in jvm_index.files_for_fqn(name):
            if target not in path_set:
                continue
            count += anchor_edge(graph, ANDROID, target)
            node = graph.nodes.get(target)
            if node is not None:
                node["is_entry_point"] = True

    return count + _add_meta_data_edges(graph, path_set, root, ctx, jvm_index)


def _add_meta_data_edges(
    graph: nx.DiGraph,
    path_set: set[str],
    root: Path,
    ctx: ResolverContext,
    jvm_index: JvmWorkspaceIndex,
) -> int:
    """Link each class a ``<meta-data>`` value names.

    A library loads that class, the runtime does not start it: it gets the
    edge only, and only when its name resolves to exactly one file.
    """
    count = 0
    for name in set(_meta_data_class_names(root, ctx)):
        targets = jvm_index.files_for_fqn(name)
        if len(targets) == 1 and targets[0] in path_set:
            count += anchor_edge(graph, ANDROID, targets[0])
    return count


def _manifests(root: Path, ctx: ResolverContext) -> Iterator[tuple[Path, str]]:
    """Every readable ``AndroidManifest.xml`` under *root*, with its text."""
    for manifest in glob_via(
        ctx.walk_snapshot, root, "AndroidManifest.xml", prune_nested_git=ctx.prune_nested_git
    ):
        try:
            yield manifest, manifest.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue


def _registered_class_names(root: Path, ctx: ResolverContext) -> Iterator[str]:
    """Fully-qualified component class names from every manifest under *root*."""
    for manifest, text in _manifests(root, ctx):
        package = _manifest_package(manifest, text)
        for name in _component_class_names(text):
            yield _qualify(name, package)


def _meta_data_class_names(root: Path, ctx: ResolverContext) -> Iterator[str]:
    """Class names in ``<meta-data>`` values of every manifest under *root*
    outside a test source set."""
    from repowise.core.code_origin import path_origin

    for manifest, text in _manifests(root, ctx):
        try:
            rel = manifest.relative_to(root).as_posix()
        except ValueError:
            continue
        if path_origin(rel) != "test":
            yield from _meta_data_classes(text)


def _meta_data_classes(text: str) -> Iterator[str]:
    """Fully-qualified class names a ``<meta-data android:value>`` gives.

    Read from metadata the ``<application>``, an ``<activity>`` or a
    ``<service>`` declares; metadata inside an XML comment is switched off.
    """
    for app in _APPLICATION_BODY_RE.finditer(_XML_COMMENT_RE.sub("", text)):
        for m in _META_DATA_CLASS_RE.finditer(_UNREAD_COMPONENT_RE.sub("", app.group(1))):
            yield m.group(1)


def _manifest_package(manifest: Path, text: str) -> str:
    """The package relative component names complete against.

    The manifest ``package`` attribute, else the ``namespace`` of the module
    whose ``src/<set>/`` holds the manifest (or of the manifest's own folder,
    the pre-``src`` layout).
    """
    if m := _MANIFEST_PACKAGE_RE.search(text):
        return m.group(1)
    module = (
        manifest.parent.parent.parent if manifest.parent.parent.name == "src" else manifest.parent
    )
    for build_name in ("build.gradle.kts", "build.gradle"):
        try:
            build_text = (module / build_name).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if m := _GRADLE_NAMESPACE_RE.search(build_text):
            return m.group(1)
    return ""


def _qualify(name: str, package: str) -> str:
    """Android's rule: ``.Foo`` and a bare ``Foo`` live in *package*."""
    if name.startswith(".") or "." not in name:
        return f"{package}.{name.lstrip('.')}" if package else name.lstrip(".")
    return name


def _component_class_names(text: str) -> Iterator[str]:
    """Class names registered by component tags, in document order per tag.

    Only names inside component tags count: the name regex is generous and
    this gate cuts manifest-permission lines.
    """
    for tag in _ANDROID_COMPONENT_TAGS:
        for chunk in text.split(tag)[1:]:
            head = chunk.split(">", 1)[0]
            for m in _ANDROID_NAME_RE.finditer(head):
                if m.group(1).strip("."):
                    yield m.group(1)
            if tag == "<application":
                for m in _APPLICATION_CLASS_ATTR_RE.finditer(head):
                    if m.group(1).strip("."):
                        yield m.group(1)


# Launcher detection. The home screen (or a TV's) starts an activity whose
# intent filter pairs the MAIN action with a LAUNCHER category: only an
# application declares one, a library module never does.
_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_ACTIVITY_ELEMENT_RE = re.compile(
    r"<(activity(?:-alias)?)\b([^>]*?)(?:/>|>(.*?)</\1\s*>)", re.DOTALL
)
_INTENT_FILTER_RE = re.compile(r"<intent-filter\b[^>]*>(.*?)</intent-filter\s*>", re.DOTALL)
_MAIN_ACTION_RE = re.compile(r"""android:name\s*=\s*['"]android\.intent\.action\.MAIN['"]""")
_LAUNCHER_CATEGORY_RE = re.compile(
    r"""android:name\s*=\s*['"]android\.intent\.category\.(?:LEANBACK_)?LAUNCHER['"]"""
)
_TARGET_ACTIVITY_RE = re.compile(r"""android:targetActivity\s*=\s*['"]([\w.$]+)['"]""")
# ``<module>/src/main/java|kotlin/<package path>/<Class>.java|kt``.
_JVM_MAIN_SOURCE_RE = re.compile(r"^(?:(.+)/)?src/main/(?:java|kotlin)/(.+)\.(?:java|kt)$")


def launcher_activity_names(text: str) -> list[str]:
    """Activity names a launcher starts, as the manifest writes them.

    An ``<activity-alias>`` launches its ``targetActivity``. A filter inside an
    XML comment is switched off.
    """
    names: list[str] = []
    for m in _ACTIVITY_ELEMENT_RE.finditer(_XML_COMMENT_RE.sub("", text)):
        kind, attrs, body = m.group(1), m.group(2), m.group(3) or ""
        if not any(
            _MAIN_ACTION_RE.search(f) and _LAUNCHER_CATEGORY_RE.search(f)
            for f in _INTENT_FILTER_RE.findall(body)
        ):
            continue
        attr_re = _TARGET_ACTIVITY_RE if kind == "activity-alias" else _ANDROID_NAME_RE
        if (name := attr_re.search(attrs)) and name.group(1).strip("."):
            names.append(name.group(1))
    return names


def launcher_application_mains(repo_root: Path, paths: list[str]) -> set[str]:
    """Source files of the launcher activities production Android modules declare.

    A module is the folder above ``src/main/java`` or ``src/main/kotlin``; its
    main manifest is ``<module>/src/main/AndroidManifest.xml``. A module whose
    manifest is not production code (a sample, a test fixture) by
    :func:`~repowise.core.code_origin.path_origin` never counts. A launcher
    activity's class resolves to the source at its package path in the same
    module, else to the module's only source file of that class name (Kotlin
    does not tie the folder to the package).
    """
    modules: dict[str, dict[str, str]] = {}
    for path in paths:
        if m := _JVM_MAIN_SOURCE_RE.match(path):
            modules.setdefault(m.group(1) or "", {})[m.group(2)] = path
    return {
        found
        for module, sources in modules.items()
        for found in _module_launcher_sources(repo_root, module, sources)
    }


def _module_launcher_sources(
    repo_root: Path, module: str, sources: dict[str, str]
) -> Iterator[str]:
    """The launcher activity sources of one module, *sources* keyed by class path."""
    from repowise.core.code_origin import path_origin

    manifest_rel = f"{module}/src/main/AndroidManifest.xml".lstrip("/")
    if path_origin(manifest_rel) != "production":
        return
    manifest = repo_root / manifest_rel
    try:
        text = manifest.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return
    names = launcher_activity_names(text)
    package = _manifest_package(manifest, text) if names else ""
    for name in names:
        class_path = _qualify(name, package).split("$", 1)[0].replace(".", "/")
        found = sources.get(class_path)
        if found is None:
            stem = class_path.rpartition("/")[2]
            same_name = [p for rel, p in sources.items() if rel.rpartition("/")[2] == stem]
            found = same_name[0] if len(same_name) == 1 else None
        if found is not None and not _is_flutter_host(repo_root / found, class_path):
            yield found


# The activity a Flutter app's template generates: it only hosts the Dart
# engine, and the app starts in ``lib/main.dart``.
_FLUTTER_HOST_BASE = r"\s*(?:\([^)]*\))?\s*(?::|\bextends)\s*Flutter(?:Fragment)?Activity\b"


def _is_flutter_host(source: Path, class_path: str) -> bool:
    """Whether the launcher class at *source* is a Flutter engine host: the
    launched class itself extends ``FlutterActivity``, not some other class in
    the file."""
    try:
        text = source.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    name = re.escape(class_path.rpartition("/")[2])
    return re.search(rf"\bclass\s+{name}\b" + _FLUTTER_HOST_BASE, text) is not None


class _AndroidManifestHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return _has_jvm_sources(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_android_edges(graph, path_set, ctx)


HANDLERS: list[FrameworkHandler] = [_AndroidManifestHandler()]

_XML_CLASS_ATTR_RE = re.compile(
    r"""(?:android:name|class|app:actionViewClass|app:layout_behavior|android:backupAgent|android:manageSpaceActivity|android:appComponentFactory)\s*=\s*['"]([\w.$]+)['"]"""
)
_XML_DOTTED_TAG_RE = re.compile(r"""<([a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)+)""")
_PROGUARD_KEEP_RE = re.compile(
    r"-(?:keep|keepnames|keepclassmembers|keepclasseswithmembers)\b[^{;]*\b(?:class|interface|enum)\s+([a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)+)"
)


def _res_module_package(res_dir: Path) -> str:
    """The package or namespace for resources under *res_dir* (the ``res`` folder)."""
    parent = res_dir.parent
    module = (
        parent.parent
        if parent.name == "src" or (parent.parent and parent.parent.name == "src")
        else parent
    )
    for mpath in (
        parent / "AndroidManifest.xml",
        module / "src" / "main" / "AndroidManifest.xml",
        module / "AndroidManifest.xml",
    ):
        try:
            mtext = mpath.read_text(encoding="utf-8", errors="ignore")
            if pkg := _manifest_package(mpath, mtext):
                return pkg
        except OSError:
            pass
    for build_name in ("build.gradle.kts", "build.gradle"):
        try:
            build_text = (module / build_name).read_text(encoding="utf-8", errors="ignore")
            if m := _GRADLE_NAMESPACE_RE.search(build_text):
                return m.group(1)
        except OSError:
            pass
    return ""


def _resource_and_proguard_class_names(root: Path, ctx: ResolverContext) -> Iterator[str]:
    """Class names from res/layout*, res/xml*, res/menu*, res/navigation*, and proguard rules."""
    from repowise.core.fs_walk import glob_via

    pkg_cache: dict[Path, str] = {}

    # 1. XML resources
    for res_xml in glob_via(
        ctx.walk_snapshot, root, "*.xml", prune_nested_git=ctx.prune_nested_git
    ):
        parent = res_xml.parent
        # Require parent directory to be layout*, xml*, menu*, or navigation* under a "res" parent
        if parent.parent.name != "res" or not parent.name.startswith(
            ("layout", "xml", "menu", "navigation")
        ):
            continue
        try:
            content = res_xml.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        res_dir = parent.parent
        if res_dir not in pkg_cache:
            pkg_cache[res_dir] = _res_module_package(res_dir)
        pkg = pkg_cache[res_dir]

        for m in _XML_DOTTED_TAG_RE.finditer(content):
            tag = m.group(1)
            yield tag
        for m in _XML_CLASS_ATTR_RE.finditer(content):
            val = m.group(1).strip()
            if val.startswith("."):
                if pkg:
                    yield _qualify(val, pkg)
            elif "." in val:
                yield val

    # 2. ProGuard / R8 rules
    for pro in glob_via(ctx.walk_snapshot, root, "*.pro", prune_nested_git=ctx.prune_nested_git):
        try:
            content = pro.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in _PROGUARD_KEEP_RE.finditer(content):
            cls = m.group(1).strip()
            if "*" not in cls and "?" not in cls:
                yield cls
