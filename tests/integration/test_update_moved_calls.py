"""A loop nobody edited follows its call to where a re-export in another file sends it now."""

from __future__ import annotations

import pytest

from .test_update_moved_bars import _BASE, _Repo, _shown

_PYTHON = {
    "shop/network.py": "import requests\n\n\ndef send(url):\n    return requests.get(url).text\n",
    "shop/offline.py": "def send(url):\n    return url.strip()\n",
    "shop/hub.py": "from shop.{} import send\n\n__all__ = ['send']\n",
    "shop/digest.py": (
        "from shop.hub import send\n\n\ndef digest(urls):\n    out = []\n"
        "    for url in urls:\n        out.append(send(url))\n    return out\n"
    ),
}
_TYPESCRIPT = {
    "web/network.ts": (
        "export async function send(url: string): Promise<string> {\n"
        "  const got = await fetch(url);\n  return got.text();\n}\n"
    ),
    "web/offline.ts": (
        "export async function send(url: string): Promise<string> {\n  return url.trim();\n}\n"
    ),
    "web/hub.ts": 'export {{ send }} from "./{}";\n',
    "web/digest.ts": (
        'import { send } from "./hub";\n\n'
        "export async function digest(urls: string[]): Promise<string[]> {\n"
        "  const out: string[] = [];\n  for (const url of urls) {\n"
        "    out.push(await send(url));\n  }\n  return out;\n}\n"
    ),
}


@pytest.mark.parametrize(
    ("files", "hub", "loop"),
    [(_PYTHON, "shop/hub.py", "shop/digest.py"), (_TYPESCRIPT, "web/hub.ts", "web/digest.ts")],
    ids=["python", "typescript"],
)
def test_a_loop_follows_a_reexport(tmp_path, monkeypatch, files, hub, loop) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({**_BASE, **files, hub: files[hub].format("network")})
    repo.init()
    for target, requests in (("offline", False), ("network", True)):
        different, findings = repo.follow({hub: files[hub].format(target)})
        assert (("io_in_loop", loop) in findings) is requests
        assert not different, _shown(different)
