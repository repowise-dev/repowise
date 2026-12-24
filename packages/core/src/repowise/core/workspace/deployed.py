"""The programs a workspace runs, and the code each one is built from.

The deploy files name what runs (:class:`.service_names.DeployedWorkload`) and
the Dockerfiles say what an image is built from. Joined, over every repo of the
workspace, a program is one :class:`DeployedUnit`:

- A workload is placed by the folder or Dockerfile it builds, else by its image:
  the last part of the name is one a build gives its result, else a repo, else a
  Dockerfile's folder or a service's.
- Several programs of one file on one folder (a server and its worker) are several
  units. Copies that start the same command of the same image are one.
- A Dockerfile no deploy file starts is a unit only in a repo with no deploy file, or with
  ECS tasks alone that start no program that is known.
- A name that fits two places is not placed, and an image from elsewhere is not ours.
- A workload whose image is a variable or a template is one more start of the unit or
  store with its name, or is only counted.

Read from the stored map and the stored services: no file is opened.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace

from repowise.core.build_units.services import NO_SERVICES, RepoServices

from .service_names import BuiltImage, DeployedWorkload, ServiceNameMap
from .service_names.base import image_name, known_image_name
from .service_names.code_folders import folder_in
from .service_names.ecs import ECS_SOURCES, own_image
from .service_names.images import IMAGE_KINDS, RUNTIMES, WEB_SERVERS

#: A unit that is code of the workspace; the other kinds are those of ``IMAGE_KINDS``.
APP = "app"

_PROGRAM_PATH_RE = re.compile(r"[\w./-]*/([\w-]+)")
#: ``shop-prod`` and ``shop-staging`` are one image.
_STAGE_RE = re.compile(
    r"[-_](?:dev|development|prod|production|qa|release|stage|staging|test|uat)$"
)
#: Folders that say nothing about the program in them.
_PLAIN_FOLDERS = frozenset({"", "docker"})


@dataclass(frozen=True)
class DeployedUnit:
    """One program that runs: its code is *folder* of *repo* (``""`` for the repo root)."""

    repo: str
    folder: str
    name: str
    kind: str
    #: The service of the repo the folder is in, None for the repo itself.
    service: str | None
    workloads: tuple[DeployedWorkload, ...] = ()
    images: tuple[BuiltImage, ...] = ()

    @property
    def once(self) -> bool:
        """Whether it runs and ends (a migration job) rather than staying up."""
        return bool(self.workloads) and all(w.once for w in self.workloads)

    @property
    def ports(self) -> tuple[int, ...]:
        """The ports it listens on, as its deploy files and Dockerfiles declare them."""
        rows: tuple[DeployedWorkload | BuiltImage, ...] = (*self.workloads, *self.images)
        return tuple(sorted({p for row in rows for p in row.ports}))


@dataclass(frozen=True)
class OutsideImage:
    """A store, broker or tool the workspace starts from someone else's image."""

    name: str
    kind: str
    workloads: tuple[DeployedWorkload, ...]


@dataclass(frozen=True)
class Deployment:
    units: tuple[DeployedUnit, ...] = ()
    outside: tuple[OutsideImage, ...] = ()
    #: Workloads that are neither code of the workspace nor a known store or tool.
    not_placed: tuple[DeployedWorkload, ...] = ()
    #: Workloads on the code of several units that do not say which one they start.
    unmatched: tuple[DeployedWorkload, ...] = ()
    #: How many workloads have an image nobody can read and no name that is known here.
    unread: int = 0


@dataclass(frozen=True)
class _Place:
    repo: str
    folder: str
    kind: str = APP
    image: BuiltImage | None = field(default=None, compare=False)


def _image_place(image: BuiltImage) -> _Place:
    own_folder = posixpath.dirname(image.file)
    base = image_name(image.base)
    kind = IMAGE_KINDS.get(base, APP)
    if kind == APP or (base in WEB_SERVERS and image.own_code):
        # Static files served by nginx are code of the workspace, a configured nginx is not.
        return _Place(image.repo, image.folder, APP, image)
    return _Place(image.repo, own_folder, kind, image)


def _image_names(image: BuiltImage, folder: str) -> Iterator[str]:
    """What an image built from this Dockerfile is likely called."""
    own_folder, file = posixpath.split(image.file.lower())
    parent, last = posixpath.split(own_folder)
    if (
        own := image.repo.lower()
        if not own_folder or (not folder and last in _PLAIN_FOLDERS)
        else last
    ):
        yield own
    if last == "src":
        yield posixpath.basename(parent)
    if program := _PROGRAM_PATH_RE.search(image.command.lower()):
        yield program[1]
    if file.startswith("dockerfile."):
        yield file.partition(".")[2]


def _built_programs(images: Mapping[tuple[str, str], _Place]) -> dict[str, dict[str, _Place]]:
    """Per repo, the programs its Dockerfiles build, by folder."""
    found: dict[str, dict[str, _Place]] = defaultdict(dict)
    for (repo, _), place in images.items():
        if place.kind == APP:
            found[repo].setdefault(place.folder, place)
    return found


def _own_images(names: ServiceNameMap) -> tuple[dict[str, set[str]], Counter[str]]:
    """The account's own images the ECS tasks of each repo start, and how many containers
    of each file start one of those or one that is not known."""
    by_repo: dict[str, set[str]] = defaultdict(set)
    in_file: Counter[str] = Counter()
    for w in names.workloads:
        if w.source not in ECS_SOURCES or not own_image(w.image):
            continue
        in_file[w.file] += 1
        name = _STAGE_RE.sub("", known_image_name(w.image))
        if w.repo and name and name not in IMAGE_KINDS:
            by_repo[w.repo].add(name)
    return by_repo, in_file


class _Places:
    """Where a workload's program is, from what it builds or what its image is called."""

    def __init__(self, names: ServiceNameMap, services: Mapping[str, RepoServices]) -> None:
        self._repos = {alias.lower(): alias for alias in names.repos}
        self._services = services
        self._by_file = {(i.repo, i.file): _image_place(i) for i in names.images}
        #: What a Compose service's ``image`` names beside its ``build``.
        self._built_as = self._named_builds(names)
        for image in names.images:
            if (base := self._built_base(image)) is not None:
                self._by_file[(image.repo, image.file)] = replace(base, image=image)
        self._built_as = self._named_builds(names)
        #: By name, then by repo and folder: two of those and the name says neither.
        self._by_name: dict[str, dict[tuple[str, str], _Place]] = defaultdict(dict)
        for image in names.images:
            place = self._by_file[(image.repo, image.file)]
            for name in _image_names(image, place.folder):
                self._by_name[name].setdefault((place.repo, place.folder), place)
        for repo, found in services.items():
            for path in found.paths:
                self._by_name[posixpath.basename(path).lower()].setdefault(
                    (repo, path), _Place(repo, path)
                )

        self._programs = _built_programs(self._by_file)
        self._own_images, self._own_in_file = _own_images(names)

    def _named_builds(self, names: ServiceNameMap) -> dict[str, dict[tuple[str, str], _Place]]:
        found: dict[str, dict[tuple[str, str], _Place]] = defaultdict(dict)
        for workload in names.workloads:
            place = self.of(workload) if workload.folder is not None else None
            if place is not None and (name := known_image_name(workload.image)):
                found[name][(place.repo, place.folder)] = place
        return found

    def _built_base(self, image: BuiltImage) -> _Place | None:
        """The program *image* starts from: ``FROM shop:dev``, itself built in this repo."""
        name = known_image_name(image.base)
        found = {
            place.folder: place
            for place in self._built_as.get(name, {}).values()
            if place.repo == image.repo
            and place.image is not None
            and known_image_name(place.image.base) != name
        }
        return next(iter(found.values())) if len(found) == 1 else None

    def of(self, workload: DeployedWorkload) -> _Place | None:
        place = self._place(workload)
        if place is None or place.folder or place.kind != APP:
            return place
        # ``node apps/worker/main.js`` of an image of the whole repo.
        paths = self._services.get(place.repo, NO_SERVICES).paths
        return replace(place, folder=folder_in(workload.command, paths) or "")

    def _place(self, workload: DeployedWorkload) -> _Place | None:
        if workload.code_repo is not None and workload.folder is not None:
            return self._built(workload.code_repo, workload.folder, workload.dockerfile)
        name = known_image_name(workload.image)
        if workload.source in ECS_SOURCES and own_image(workload.image):
            return self._called(name or workload.name) or self._only_image(workload)
        return self._called(name) if name else None

    def _only_image(self, workload: DeployedWorkload) -> _Place | None:
        """The one program its repo has a Dockerfile for, where its tasks start one image.

        An image that is not known may be a sidecar's, unless the file starts no other.
        """
        name = known_image_name(workload.image)
        if (name or workload.name) in IMAGE_KINDS:
            return None
        if not name and self._own_in_file[workload.file] > 1:
            return None
        built = self._programs.get(workload.repo or "", {})
        started = self._own_images.get(workload.repo or "", set())
        return next(iter(built.values())) if len(built) == 1 and len(started) <= 1 else None

    def _called(self, name: str) -> _Place | None:
        # ``shop-cart`` is ``cart`` of ``shop`` only when nothing is called ``shop-cart``.
        found = self._named(name) or {
            key: place
            for repo in self._repos
            if name.startswith(f"{repo}-")
            for key, place in self._named(name[len(repo) + 1 :]).items()
        }
        return next(iter(found.values())) if len(found) == 1 else None

    def _built(self, repo: str, folder: str, dockerfile: str | None) -> _Place | None:
        """None for a Dockerfile that was not read: one of a test or a docs folder."""
        file = dockerfile or posixpath.join(folder, "Dockerfile")
        built = self._by_file.get((repo, file))
        return built or (None if dockerfile else _Place(repo, folder))

    def _named(self, name: str) -> dict[tuple[str, str], _Place]:
        if name in self._built_as:
            return self._built_as[name]
        if len(self._repos) > 1 and name in self._repos:
            repo = self._repos[name]
            return {(repo, ""): self._by_file.get((repo, "Dockerfile")) or _Place(repo, "")}
        return self._by_name.get(name, {})


def _runs(workload: DeployedWorkload, place: _Place) -> tuple[str, str]:
    """What a workload starts: the image and the command. Copies of a program share it."""
    image = place.image.file if place.image is not None else image_name(workload.image)
    return image, " ".join(workload.command.split())


def _only_builds(
    row: tuple[DeployedWorkload, _Place], placed: list[tuple[DeployedWorkload, _Place]]
) -> bool:
    """Whether *row* starts nothing and builds the image its file's other programs start from."""
    workload, place = row
    image, name = place.image, known_image_name(workload.image)
    if not name or image is None or image_name(image.base) not in RUNTIMES:
        return False
    if workload.command or image.command or workload.ports:
        return False
    return any(
        other.file == workload.file
        and other is not workload
        and (
            (known_image_name(other.image) == name and other.command)
            or (at.image is not None and known_image_name(at.image.base) == name)
        )
        for other, at in placed
    )


def _programs(
    placed: list[tuple[DeployedWorkload, _Place]],
) -> tuple[list[list[tuple[DeployedWorkload, _Place]]], list[DeployedWorkload]]:
    """The workloads on one folder, a list per program, and those that fit none.

    Deploy files describe one system several times (a dev and a production compose
    file), so the file that starts the most programs says how many there are, and a
    workload of another file joins the one it shares a name or a start with. Where
    there is one program, a workload under another name (``app`` in one file, ``shop``
    in the next) is that program.
    """
    unmatched = [row[0] for row in placed if _only_builds(row, placed)]
    placed = [row for row in placed if row[0] not in unmatched]
    by_file: dict[str, dict[tuple[str, str], list[tuple[DeployedWorkload, _Place]]]] = {}
    for row in placed:
        by_file.setdefault(row[0].file, {}).setdefault(_runs(*row), []).append(row)
    fullest = max(by_file, key=lambda f: (len(by_file[f]), f))
    programs = by_file.pop(fullest)
    names = {w.name: runs for runs, rows in programs.items() for w, _ in rows}
    for others in by_file.values():
        for runs, rows in others.items():
            for row in rows:
                same = names.get(row[0].name) or (runs if runs in programs else None)
                if same is None and len(programs) == 1:
                    [same] = programs
                if same is not None:
                    programs[same].append(row)
                else:
                    unmatched.append(row[0])
    return list(programs.values()), unmatched


def _unit(
    place: _Place,
    name: str,
    services: Mapping[str, RepoServices],
    rows: Iterable[tuple[DeployedWorkload, _Place]] = (),
    images: Iterable[BuiltImage] = (),
) -> DeployedUnit:
    rows = list(rows)
    built = {p.image.file: p.image for _, p in rows if p.image is not None}
    built.update({i.file: i for i in images})
    # Any file directly in the folder is in the folder's service.
    inside = posixpath.join(place.folder, "Dockerfile")
    return DeployedUnit(
        repo=place.repo,
        folder=place.folder,
        name=name,
        kind=place.kind,
        service=services.get(place.repo, NO_SERVICES).service_of(inside),
        workloads=tuple(w for w, _ in rows),
        images=tuple(built.values()),
    )


def _undeployed(
    names: ServiceNameMap, repos_with_deploys: set[str]
) -> Iterator[tuple[_Place, str, list[BuiltImage]]]:
    """``(place, name, images)`` of the Dockerfiles in repos no deploy file speaks for."""
    by_place: dict[_Place, dict[str, list[BuiltImage]]] = defaultdict(lambda: defaultdict(list))
    for image in names.images:
        if image.command and image.repo not in repos_with_deploys:
            by_place[_image_place(image)][image.command.split()[0]].append(image)
    for place, by_program in by_place.items():
        folder_name = posixpath.basename(place.folder) or place.repo
        for program, images in by_program.items():
            yield (
                place,
                folder_name if len(by_program) == 1 else posixpath.basename(program),
                images,
            )


def _joined_by_name(
    units: list[DeployedUnit], outside: list[OutsideImage], templated: list[DeployedWorkload]
) -> tuple[list[DeployedUnit], list[OutsideImage], int]:
    """*units* and *outside* with the *templated* workloads that name one of them, and how
    many name none or several."""
    known: list[DeployedUnit | OutsideImage] = [*units, *outside]
    by_name: dict[str, set[int]] = defaultdict(set)
    for at, found in enumerate(known):
        for name in {found.name, *(w.name for w in found.workloads)}:
            by_name[name].add(at)
    joined: dict[int, list[DeployedWorkload]] = defaultdict(list)
    for workload in templated:
        if len(match := by_name.get(workload.name, set())) == 1:
            joined[min(match)].append(workload)
    rows = [replace(k, workloads=(*k.workloads, *joined[at])) for at, k in enumerate(known)]
    return (
        [r for r in rows if isinstance(r, DeployedUnit)],
        [r for r in rows if isinstance(r, OutsideImage)],
        len(templated) - sum(map(len, joined.values())),
    )


def deployed_units(
    names: ServiceNameMap, services_by_repo: Mapping[str, RepoServices]
) -> Deployment:
    """What the workspace *names* was built over runs."""
    places = _Places(names, services_by_repo)
    # A job that ends, or runs on a schedule, is never another file's name for a server.
    placed: dict[tuple[_Place, bool, bool], list[tuple[DeployedWorkload, _Place]]] = defaultdict(
        list
    )
    outside: dict[str, list[DeployedWorkload]] = defaultdict(list)
    not_placed: list[DeployedWorkload] = []
    templated: list[DeployedWorkload] = []
    for workload in names.workloads:
        place = places.of(workload)
        name = known_image_name(workload.image)
        if place is None and not name and workload.folder is None:
            templated.append(workload)
        elif place is not None:
            placed[(place, workload.once, bool(workload.schedule))].append((workload, place))
        elif name in IMAGE_KINDS:
            outside[name].append(workload)
        else:
            not_placed.append(workload)

    units: list[DeployedUnit] = []
    unmatched: list[DeployedWorkload] = []
    for (place, *_), on_folder in placed.items():
        programs, others = _programs(on_folder)
        unmatched += others
        for rows in programs:
            called = {w.name for w, _ in rows if w.name} or {posixpath.basename(place.folder)}
            name = min(called, key=lambda n: (len(n), n)) or place.repo
            units.append(_unit(place, name, services_by_repo, rows))
    # An ECS task whose image is not known here says nothing of the Dockerfiles beside it.
    with_deploys = {w.repo for w in names.workloads if w.repo and w.source not in ECS_SOURCES}
    with_deploys |= {unit.repo for unit in units}
    units += [
        _unit(place, name, services_by_repo, images=images)
        for place, name, images in _undeployed(names, with_deploys)
    ]
    # A chart's ``mysql`` is that store, unless something here is called so already.
    called = {w.name for found in outside.values() for w in found}
    called |= {name for u in units for name in (u.name, *(w.name for w in u.workloads))}
    for name in {w.name for w in templated} & IMAGE_KINDS.keys() - called:
        outside.setdefault(name, [])
    stores = [OutsideImage(n, IMAGE_KINDS[n], tuple(w)) for n, w in sorted(outside.items())]
    units, stores, unread = _joined_by_name(units, stores, templated)
    return Deployment(
        units=tuple(sorted(units, key=lambda u: (u.repo, u.folder, u.name))),
        outside=tuple(stores),
        not_placed=tuple(not_placed),
        unmatched=tuple(unmatched),
        unread=unread,
    )


def declared_ports(deployment: Deployment) -> dict[tuple[str, str | None], frozenset[int]]:
    """The ports each ``(repo, service)`` can be called at, in its network or on the machine."""
    ports: dict[tuple[str, str | None], set[int]] = defaultdict(set)
    for unit in deployment.units:
        if unit.kind == APP:
            ports[(unit.repo, unit.service)].update(
                unit.ports, *(w.host_ports for w in unit.workloads)
            )
    return {key: frozenset(found) for key, found in ports.items() if found}


__all__ = [
    "APP",
    "DeployedUnit",
    "Deployment",
    "OutsideImage",
    "declared_ports",
    "deployed_units",
]
