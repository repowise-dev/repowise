"""What ``.gitattributes`` says about diffing a path, where it changes a blame."""

from __future__ import annotations

from collections.abc import Iterable

from ._git import Git, GiveUpError

_DRIVER_KEYS = r"^diff\..*\.(textconv|binary)$"


class DiffAttributes:
    """The ``diff`` attribute of paths, read as ``git blame`` reads it: from the working tree."""

    def __init__(self, git: Git) -> None:
        self._git = git
        self._value: dict[bytes, bytes] = {}
        self._converts: set[bytes] = set()
        self._binary: dict[bytes, str] = {}
        listed = git.run("config", "-z", "--get-regexp", _DRIVER_KEYS, ok=(0, 1))
        for entry in listed.split(b"\0"):
            key, _, value = entry.partition(b"\n")
            driver, _, what = key.removeprefix(b"diff.").rpartition(b".")
            if driver == b"default":
                # Git's name for the driver of every path without one it knows.
                raise GiveUpError("the default diff driver is set")
            if what == b"textconv":
                self._converts.add(driver)
            elif what == b"binary":
                yes = value.strip().lower() in (b"", b"true", b"yes", b"on", b"1")
                self._binary[driver] = "unset" if yes else "set"

    def load(self, paths: Iterable[bytes]) -> None:
        wanted = [p for p in dict.fromkeys(paths) if p not in self._value]
        if not wanted:
            return
        raw = self._git.run(
            "check-attr", "-z", "--stdin", "diff", given=b"".join(p + b"\0" for p in wanted)
        ).split(b"\0")
        self._value.update(zip(raw[0::3], raw[2::3], strict=False))

    def converted(self, path: bytes) -> bool:
        """Whether blame reads *path* through a text converter, not its own bytes."""
        return self._value.get(path) in self._converts

    def text(self, path: bytes) -> str:
        """``unset`` (binary), ``set`` (text) or ``auto``: how git weighs its line endings."""
        driver = self._value.get(path, b"unspecified")
        if driver in (b"set", b"unset"):
            return driver.decode("ascii")
        return self._binary.get(driver, "auto")
