"""The text of a Godot scene: its nodes, what each runs, and its signal connections."""

from __future__ import annotations

import re

# `[ext_resource type="Script" path="res://x.gd" id="1_abc"]`, and Godot 3's
# unquoted `id=1`. Read for the id, since the path itself is already an import.
_EXT_RESOURCE_ID_RE = re.compile(
    r"""^\[ext_resource\b[^\]]*?\bpath\s*=\s*(["'])(?P<path>.+?)\1[^\]]*?"""
    r"""\bid\s*=\s*(?:(["'])(?P<qid>[^"']+)\3|(?P<bid>\d+))""",
    re.MULTILINE,
)

# `[node name="Player" type="Area2D" parent="." instance=ExtResource("3")]`.
# `parent` is absent on exactly one node per scene, the root.
_NODE_RE = re.compile(r"^\[node\s+(?P<attrs>[^\]]*)\]", re.MULTILINE)

# `[connection signal="pressed" from="Btn" to="." method="_on_pressed"]`
_CONNECTION_RE = re.compile(r"^\[connection\s+(?P<attrs>[^\]]*)\]", re.MULTILINE)

_ATTR_RE = re.compile(r"""(\w+)\s*=\s*(?:(["'])(.*?)\2|(\S+))""")

# `script = ExtResource("2")` / Godot 3's `script = ExtResource( 2 )`, as a
# property line under a node header.
_SCRIPT_PROP_RE = re.compile(
    r"""^script\s*=\s*ExtResource\(\s*(?:(["'])([^"']+)\1|(\d+))\s*\)""",
    re.MULTILINE,
)


def _attrs(blob: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _ATTR_RE.finditer(blob):
        out[m.group(1)] = m.group(3) if m.group(3) is not None else (m.group(4) or "")
    return out


class _SceneNode:
    """One ``[node]`` block: where it sits, and what script it runs."""

    __slots__ = ("instance_id", "parent", "script_id")

    def __init__(self, parent: str | None, script_id: str | None, instance_id: str | None):
        self.parent = parent
        self.script_id = script_id
        self.instance_id = instance_id


def parse_scene(text: str) -> tuple[dict[str, str], dict[str, _SceneNode], list[dict[str, str]]]:
    """Return ``(ext_resource id -> path, node path -> node, connections)``.

    Node paths are keyed the way ``[connection]`` writes them: ``"."`` is the
    root, a child of the root is its bare name, and anything deeper is
    slash-joined. That is the same spelling Godot uses, so no translation
    happens at lookup time.
    """
    resources: dict[str, str] = {}
    for m in _EXT_RESOURCE_ID_RE.finditer(text):
        rid = m.group("qid") or m.group("bid")
        if rid:
            resources[rid] = m.group("path")

    nodes: dict[str, _SceneNode] = {}
    # A node's `script =` property sits on its own line *after* the header, so
    # each block runs to the next header (of any kind) rather than to the next
    # blank line: Godot writes other properties in between.
    headers = list(_NODE_RE.finditer(text))
    for i, m in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        body = text[m.end() : end]
        # A `[connection]` or `[sub_resource]` between two node headers ends
        # this node's property block; anything after it belongs to neither.
        cut = body.find("\n[")
        if cut != -1:
            body = body[:cut]
        attrs = _attrs(m.group("attrs"))
        name = attrs.get("name")
        if not name:
            continue
        parent = attrs.get("parent")
        path = "." if parent is None else (name if parent == "." else f"{parent}/{name}")
        script = _SCRIPT_PROP_RE.search(body)
        script_id = (script.group(2) or script.group(3)) if script else None
        instance = attrs.get("instance") or ""
        inst_match = re.search(r"""ExtResource\(\s*["']?([^"')]+)["']?\s*\)""", instance)
        nodes[path] = _SceneNode(parent, script_id, inst_match.group(1) if inst_match else None)

    connections = [_attrs(m.group("attrs")) for m in _CONNECTION_RE.finditer(text)]
    return resources, nodes, connections


def _parent_path(path: str, nodes: dict[str, _SceneNode]) -> str | None:
    """The path of *path*'s parent node, or None once past the root."""
    if path == ".":
        return None
    node = nodes.get(path)
    if node is None or node.parent is None:
        return None
    return "." if node.parent == "." else node.parent


def resolve_handler_node(to: str, nodes: dict[str, _SceneNode]) -> tuple[str | None, str]:
    """Return ``(ext_resource id of what runs *to*, reason)``.

    ``"ok"`` comes with the id of a script, ``"instanced_scene"`` with the id of the
    scene *to* is an instance of, whose root runs the handler. The id is None where the
    handler has no known script, and the reason names the refusal.
    """
    path = "." if to in ("", ".") else to
    if path not in nodes:
        return None, "node_not_found"
    seen: set[str] = set()
    while path is not None and path not in seen:
        seen.add(path)
        node = nodes.get(path)
        if node is None:
            return None, "node_not_found"
        if node.script_id is not None:
            return node.script_id, "ok"
        if node.instance_id is not None:
            # The script lives in the instanced scene. Climbing past it would
            # attribute the handler to an ancestor that does not own it.
            return node.instance_id if path == (to or ".") else None, "instanced_scene"
        path = _parent_path(path, nodes)
    return None, "no_script"


def scene_root(text: str) -> str | None:
    """The path of the script the root node of a scene runs, or of the scene it is an
    instance of, None where it writes neither."""
    first = _NODE_RE.search(text)
    if first is None:
        return None
    second = _NODE_RE.search(text, first.end())
    resources, nodes, _ = parse_scene(text[: second.start()] if second else text)
    root = nodes.get(".")
    if root is None:
        return None
    return resources.get(root.script_id or root.instance_id or "")
