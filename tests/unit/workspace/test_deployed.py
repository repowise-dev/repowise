"""The programs a workspace runs: read from its deploy files, placed on its code."""

from __future__ import annotations

import json
import subprocess
import tracemalloc
from pathlib import Path

from pytest import LogCaptureFixture

from repowise.core.build_units.services import RepoServices
from repowise.core.workspace.deployed import Deployment, declared_ports, deployed_units
from repowise.core.workspace.service_names import (
    DeployedWorkload,
    ServiceNameMap,
    build_service_name_map,
)


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _deployment(root: Path, files: dict[str, str], *services: str) -> Deployment:
    """One repo ``shop`` holding *files*, with a service at each of *services*."""
    _write(root / "shop", files)
    names = build_service_name_map({"shop": root / "shop"})
    assert ServiceNameMap.from_dict(names.to_dict()) == names
    return deployed_units(names, {"shop": RepoServices(services)})


def _units(deployment: Deployment) -> list[tuple[str, str, str]]:
    return [(u.folder, u.name, u.kind) for u in deployment.units]


def test_programs_on_one_folder_are_units_and_copies_of_one_are_not(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "app.py": "x = 1\n",
            "Dockerfile": "FROM python\nCOPY . .\nEXPOSE 5000/tcp\nCMD serve\n",
            "compose.yml": (
                "services:\n"
                "  server: {build: ., command: server, ports: ['8080:5000']}\n"
                "  worker: {build: ., command: worker}\n"
                "  worker-2: {build: ., command: [worker]}\n"
                "  redis: {image: 'redis:7'}\n"
                "  mail: {image: 'axllent/mailpit'}\n"
            ),
            # A second description of the same system adds facts, not programs.
            "compose.prod.yml": "services:\n  worker: {build: ., command: work, expose: [9000]}\n",
        },
    )
    assert _units(found) == [("", "server", "app"), ("", "worker", "app")]
    assert [u.ports for u in found.units] == [(5000,), (5000, 9000)]
    assert [(o.name, o.kind) for o in found.outside] == [("redis", "store")]
    assert [w.name for w in found.not_placed] == ["mail"]
    assert declared_ports(found) == {("shop", None): frozenset({5000, 8080, 9000})}


def test_an_image_is_placed_by_name_in_any_repo(tmp_path: Path) -> None:
    repos = {name: tmp_path / name for name in ("cart", "shop", "deploy")}
    _write(repos["cart"], {"main.go": "package main\n", "Dockerfile": "FROM scratch\nCMD x\n"})
    _write(
        repos["shop"],
        {
            "src/ads/ads.py": "x = 1\n",
            "src/ads/Dockerfile": "FROM python\nCMD ads\n",
            "db/Dockerfile": "FROM postgres:16\nCOPY init.sql /\n",
            "src/pay/pay.py": "x = 1\n",
        },
    )
    kinds = {"cart": "Deployment", "shop-ads": "Deployment", "pay": "CronJob", "db": "StatefulSet"}
    pod = "{template: {spec: {containers: [{name: c, image: 'org/%s:1', ports: [{containerPort: 80}]}]}}}"
    manifests = []
    for image, kind in kinds.items():
        spec = pod % image
        if kind == "CronJob":
            spec = f"{{schedule: '0 1 * * *', jobTemplate: {{spec: {spec}}}}}"
        manifests.append(f"kind: {kind}\nmetadata: {{name: {image}}}\nspec: {spec}\n")
    # ``containers:`` is written in flow style above, which the marker finds too.
    _write(repos["deploy"], {"k8s/all.yaml": "---\n".join(manifests)})
    found = deployed_units(
        build_service_name_map(repos), {"shop": RepoServices(("src/ads", "src/pay"))}
    )
    assert [(u.repo, u.folder, u.kind, u.service) for u in found.units] == [
        ("cart", "", "app", None),
        ("shop", "db", "store", None),
        ("shop", "src/ads", "app", "src/ads"),
        ("shop", "src/pay", "app", "src/pay"),
    ]
    assert {w.repo for u in found.units for w in u.workloads} == {"deploy"}
    assert found.units[3].workloads[0].schedule == "0 1 * * *"
    # A store is no program of ours to call.
    assert set(declared_ports(found)) == {("cart", None), ("shop", "src/ads"), ("shop", "src/pay")}


def test_a_name_that_fits_two_folders_is_not_placed(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "a/web/x.py": "x = 1\n",
            "b/web/x.py": "x = 1\n",
            "compose.yml": "services:\n  web: {image: 'org/web:1'}\n",
        },
        "a/web",
        "b/web",
    )
    assert found.units == () and [w.name for w in found.not_placed] == ["web"]


def test_a_value_from_a_variable_is_not_known(tmp_path: Path) -> None:
    files = {
        "app.py": "x = 1\n",
        "Dockerfile": "FROM python\nCMD x\n",
        "api/api.py": "x = 1\n",
        "api/Dockerfile": "FROM python\nCMD x\nEXPOSE $PORT\n",
        "compose.yml": (
            "services:\n"
            "  api:\n"
            "    build: {context: ., dockerfile: '${API_FILE}'}\n"
            "    ports: ['${API_PORT}:${API_PORT}', '9001:9000']\n"
            "    command: run --token ${TOKEN}\n"
            "    image: ${API_IMAGE}\n"
        ),
        "charts/web/templates/web.yaml": (
            "kind: Deployment\nmetadata:\n  name: {{ .Release.Name }}-api\nspec:\n  template:\n"
            "    spec:\n      containers:\n        - image: {{ .Values.image }}\n"
        ),
    }
    unset = _deployment(tmp_path / "unset", files)
    assert (unset.units, unset.not_placed, unset.unread) == ((), (), 2)

    # Compose fills these from the .env beside it. A command keeps its variable.
    env = "API_FILE=api/Dockerfile\nAPI_PORT=7000\nAPI_IMAGE=x\nTOKEN=secret\n"
    [api] = _deployment(tmp_path / "set", {**files, ".env": env}).units
    assert (api.folder, api.ports) == ("api", (7000, 9000))
    assert api.workloads[0].command == "run --token ${TOKEN}"


_WEB = {
    "web/web.py": "x = 1\n",
    "web/Dockerfile": "FROM python\nCMD web\n",
}


def _hosts(root: Path, environment: str, env: str) -> dict[str, str]:
    """What the one program ``web`` with *environment* is told, beside a ``.env`` of *env*."""
    compose = f"services:\n  web:\n    build: web\n    environment:\n{environment}"
    [unit] = _deployment(root, {**_WEB, "compose.yml": compose, ".env": env}).units
    return dict(unit.workloads[0].hosts)


def test_compose_fills_the_environment_from_the_env_file_beside_it(tmp_path: Path) -> None:
    env = (
        'PRICE_PORT=80\nPRICE_ADDR=prices:${PRICE_PORT}\nSTOCK="stock"\nEMPTY=\n'
        "LATER_ADDR=${LAST}:80\nLAST=last\nNOT_ASKED_ADDR=other:80\n"
        "LITERAL_ADDR='${STOCK}:80'\nOWN_ADDR=${NOWHERE:-own}:80\n"
        "BROKERS=Web:9092\nEXTRA=extra\n"
    )
    as_list = (
        "      - PRICE_ADDR\n"
        "      - STOCK_URL=http://${STOCK}:9000/v1\n"
        "      - PLAIN_URL=http://$STOCK/v1\n"
        "      - SET_URL=${STOCK:-unused}\n"
        "      - DEFAULT_URL=http://${EMPTY:-spare}\n"
        "      - UNSET_URL=http://${NOWHERE}\n"
        "      - LATER_ADDR\n"
        "      - LITERAL_ADDR\n"
        "      - OWN_ADDR\n"
        "      - NESTED_URL=http://${EXTRA:-${STOCK}}\n"
        "      - QUOTED_URL='http://${STOCK}'\n"
        "      - CACHE=cache:${PRICE_PORT:-6379}\n"
        "      - DOCS_URL=mongodb://${STOCK:-a}@m1:1,m2:2/docs\n"
        "      - BROKERS\n"
        "      - NOWHERE\n"
    )
    expected = {
        "PRICE_ADDR": "prices",
        "STOCK_URL": "stock",
        "PLAIN_URL": "stock",
        "SET_URL": "stock",
        "DEFAULT_URL": "spare",
        "OWN_ADDR": "own",
        "NESTED_URL": "extra",
        "QUOTED_URL": "stock",
        "CACHE": "cache",
        "DOCS_URL": "m1",
        "BROKERS": "web",
    }
    assert _hosts(tmp_path / "list", as_list, env) == expected
    as_map = (
        as_list.replace("- ", "")
        .replace("=", ": ")
        .replace("ADDR\n", "ADDR:\n")
        .replace("BROKERS\n", "BROKERS:\n")
    )
    assert _hosts(tmp_path / "map", as_map.replace("NOWHERE\n", "NOWHERE:\n"), env) == expected
    # What the compose file sets wins over the file beside it.
    assert _hosts(tmp_path / "own", "      PRICE_ADDR: here:80\n", env) == {"PRICE_ADDR": "here"}


def test_compose_fills_a_value_once(tmp_path: Path) -> None:
    # In single quotes a ``$`` is no variable, not even once the value is filled in.
    env = "CART_HOST=cart\nADDR='http://$CART_HOST:8080'\nREST='${NOWHERE:-cart}'\nEMPTY=\n"
    asked = (
        "      - RAW_URL=${ADDR}\n"
        "      - REST_URL=http://${REST}\n"
        "      - SPARE_URL=${NOWHERE:-$ADDR}\n"
        "      - DEEP_URL=http://${NOWHERE:-${EMPTY:-${CART_HOST}}}:80\n"
        "      - SET_URL=http://${CART_HOST:-${EMPTY:-${NOWHERE:-other}}}:80\n"
        "      - UNSET_URL=http://${NOWHERE:-${NOWHERE:-spare}}:80\n"
        "      - EMPTY_URL=http://${EMPTY-other}:80\n"
        "      - DOLLAR_URL=http://$${CART_HOST}:80\n"
    )
    expected = {"DEEP_URL": "cart", "SET_URL": "cart", "UNSET_URL": "spare"}
    assert _hosts(tmp_path, asked, env) == expected


def test_no_secret_of_an_env_file_is_kept(tmp_path: Path) -> None:
    env = (
        "DB_USER=robin\nDB_PASSWORD=hunter\nODD_PASSWORD=hun/ter@x\n"
        "ADMIN_PASSWORD=hunter:2024\nAPI_KEY=hunter:7\n"
        "HOOK_URL=https://robin:hunter@hooks.acme.io/hunter?key=hunter\n"
        "SPLIT_URL=postgres://robin:hun/ter@db:5432/shop\n"
        "AT_URL=postgres://robin:hun@ter@db:5432/shop\n"
        "BASIC_AUTH=robin:12345\nAPIKEY=hunter:1\n"
        "TOKEN_URL=https://hunter/x@db/shop\n"
        'CUT_URL="postgres://robin:hunter #x@db/shop"\nBARE_URL=postgres://robin:hun #x@db\n'
        "SOCKET_URL=postgresql://robin:hunter@/shop?host=/var/run\n"
        "V6_URL=http://robin:hunter@[::1]/\nODD_HOST_URL=http://robin:hunter@_db:1/x\n"
        "UNASKED_URL=http://hunter:80\n"
    )
    asked = (
        "      - DB_PASSWORD\n      - ADMIN_PASSWORD\n      - API_KEY\n"
        "      - HOOK_URL\n      - SPLIT_URL\n      - AT_URL\n"
        "      - BASIC_AUTH\n      - APIKEY\n      - TOKEN_URL\n      - CUT_URL\n      - BARE_URL\n"
        "      - SOCKET_URL\n      - V6_URL\n      - ODD_HOST_URL\n"
        "      - DATABASE_URL=postgres://${DB_USER}:${DB_PASSWORD}@db/shop\n"
        "      - ODD_URL=postgres://${DB_USER}:${ODD_PASSWORD}@db/shop\n"
    )
    assert _hosts(tmp_path, asked, env) == {
        "HOOK_URL": "hooks.acme.io",
        "AT_URL": "db",
        "DATABASE_URL": "db",
    }
    stored = json.dumps(build_service_name_map({"shop": tmp_path / "shop"}).to_dict())
    assert not [word for word in ("hunter", "robin", "hun", "ter@") if word in stored]


def test_values_made_of_each_other_do_not_grow_without_end(tmp_path: Path) -> None:
    rows = ["A0=xxxxxxxxxx", *(f"A{n}=$A{n - 1}$A{n - 1}" for n in range(1, 60))]
    asked = "      - A_URL=http://web/$A59\n"
    assert _hosts(tmp_path, asked, "\n".join(rows)) == {"A_URL": "web"}
    rows = [f"A={'x' * 100_000}", f"A59={'$A' * 50_000}"]
    tracemalloc.start()
    assert _hosts(tmp_path, asked, "\n".join(rows)) == {"A_URL": "web"}
    assert tracemalloc.get_traced_memory()[1] < 20_000_000
    tracemalloc.stop()


def test_only_a_committed_env_file_gives_hosts(tmp_path: Path, caplog: LogCaptureFixture) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path / "shop", check=True, capture_output=True)

    def web(env: str) -> DeployedWorkload:
        [unit] = _deployment(tmp_path, {**_WEB, "compose.yml": compose, ".env": env}).units
        return unit.workloads[0]

    compose = (
        "services:\n  web:\n    build: web\n    image: 'org/web:${TAG}'\n    ports: ['${PORT}:80']\n"
        "    environment: [PRICE_ADDR, DB_PASSWORD, 'DB_URL=postgres://robin:${DB_PASSWORD}@db/x']\n"
    )
    env = "TAG=7\nPORT=9000\nPRICE_ADDR=prices:80\nDB_PASSWORD=hunter\nUNUSED_ADDR=unused:1\n"
    (tmp_path / "shop").mkdir()
    git("init", "-q")
    caplog.set_level("DEBUG")
    # Not tracked: its ports and image as ever, and nothing else of it.
    found = web(env)
    assert (found.image, found.host_ports) == ("org/web:7", (9000,))
    assert found.hosts == ()
    stored = json.dumps(build_service_name_map({"shop": tmp_path / "shop"}).to_dict())
    for word in ("hunter", "prices", "unused", "robin"):
        assert word not in stored + caplog.text

    git("add", ".env")
    git("-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-qm", "env")
    # An edit gives its port at once, its host when it is committed.
    found = web(env.replace("prices", "mine").replace("9000", "9001"))
    assert found.host_ports == (9001,)
    assert dict(found.hosts) == {"PRICE_ADDR": "prices", "DB_URL": "db"}
    # Missing here only, it gives its hosts as in any other checkout.
    (tmp_path / "shop/.env").rename(tmp_path / "moved")
    [unit] = _deployment(tmp_path, {}).units
    assert unit.workloads[0].host_ports == ()
    assert unit.workloads[0].hosts == found.hosts


def test_a_folder_with_no_code_builds_the_code_above_it(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "app.py": "x = 1\n",
            "docker/server/Dockerfile": "FROM java\nCMD x\nEXPOSE 8080\n",
            "src/cart/cart.py": "x = 1\n",
            "src/images/Dockerfile": "FROM caddy\nCMD x\n",
            "src/proxy/Dockerfile": "FROM envoyproxy/envoy:v1\nCMD x\n",
            "compose.yml": (
                "services:\n"
                "  server: {build: {context: ., dockerfile: docker/server/Dockerfile}, ports: ['8000:8080']}\n"
                "  images: {build: src/images}\n"
                "  proxy: {build: src/proxy}\n"
            ),
        },
        "src/cart",
    )
    assert _units(found) == [
        ("", "server", "app"),
        ("src/images", "images", "app"),
        ("src/proxy", "proxy", "tool"),
    ]
    assert [i.file for i in found.units[0].images] == ["docker/server/Dockerfile"]
    assert declared_ports(found) == {("shop", None): frozenset({8000, 8080})}


def test_a_maven_module_is_the_program_of_its_dockerfiles(tmp_path: Path) -> None:
    java = "FROM eclipse-temurin\nCMD java -jar app.jar\n"
    docker = {"Dockerfile": java, "run.sh": "x\n"}
    code = {"src/main/java/App.java": "class App {}\n"}
    files = {
        **{f"{at}/{name}": text for at in ("chat", "mail") for name, text in code.items()},
        **{f"{at}/src/main/docker/{n}": x for at in ("chat", "mail") for n, x in docker.items()},
        # Beside it a program of its own.
        "mail/src/main/docker/relay/Dockerfile": "FROM alpine\nCMD relay\n",
        "mail/src/main/docker/relay/relay.sh": "x\n",
    }
    assert _units(_deployment(tmp_path / "modules", files, "chat", "mail")) == [
        ("chat", "chat", "app"),
        ("mail", "mail", "app"),
        ("mail/src/main/docker/relay", "relay", "app"),
    ]
    root = {**code, **{f"src/main/docker/{name}": text for name, text in docker.items()}}
    assert _units(_deployment(tmp_path / "root", root)) == [("", "shop", "app")]
    # A module without code packages the code above it.
    packaging = {"app/main.py": "x = 1\n", "image/src/main/docker/Dockerfile": java}
    assert _units(_deployment(tmp_path / "packaging", packaging)) == [("", "shop", "app")]


def test_a_dockerfile_counts_alone_only_without_deploy_files(tmp_path: Path) -> None:
    files = {
        "a/a.py": "x = 1\n",
        "a/Dockerfile": "FROM python\nCMD x\n",
        "b/b.py": "x = 1\n",
        "b/Dockerfile": "FROM python\nCMD x\n",
        "tests/Dockerfile": "FROM python\nCMD x\n",
        ".devcontainer/Dockerfile": "FROM python\nCMD x\n",
    }
    assert _units(_deployment(tmp_path / "bare", files)) == [("a", "a", "app"), ("b", "b", "app")]
    with_compose = {**files, "compose.yml": "services:\n  a: {build: a}\n"}
    assert _units(_deployment(tmp_path / "composed", with_compose)) == [("a", "a", "app")]


def test_platform_files_and_a_job_that_ends(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "app.py": "x = 1\n",
            "Procfile": "web: serve\nrelease: migrate\n",
            "edge/worker.ts": "export {}\n",
            "edge/wrangler.toml": "name = 'edge'\n",
            "fn/a.py": "x = 1\n",
            "fn/template.yaml": "Resources:\n  A:\n    Type: AWS::Serverless::Function\n",
        },
        "edge",
    )
    assert [(u.folder, u.name, u.once) for u in found.units] == [
        ("", "release", True),
        ("", "web", False),
        ("edge", "edge", False),
        ("fn", "fn", False),
    ]


def test_a_compose_service_another_waits_for_to_finish_runs_once(tmp_path: Path) -> None:
    waits = (
        "{migrate: {condition: service_completed_successfully}, db: {condition: service_healthy}}"
    )
    found = _deployment(
        tmp_path,
        {
            "app.py": "x = 1\n",
            "Dockerfile": "FROM python\nCMD serve\n",
            "compose.yml": (
                "services:\n"
                "  migrate: {build: ., command: migrate, depends_on: [db]}\n"
                f"  api: {{build: ., depends_on: {waits}}}\n"
                "  worker: {build: ., command: work, depends_on: [api]}\n"
                "  db: {image: postgres}\n"
                "  odd: null\n"
            ),
        },
    )
    assert [(u.name, u.once) for u in found.units] == [
        ("api", False),
        ("migrate", True),
        ("worker", False),
    ]


def test_a_job_and_a_start_nobody_matches_are_kept(tmp_path: Path) -> None:
    pod = "spec: {containers: [{name: c, image: org/shop, args: [clean]}]}"
    found = _deployment(
        tmp_path,
        {
            "app.py": "x = 1\n",
            "Dockerfile": "FROM python\nCMD x\n",
            "compose.yml": (
                "services:\n  server: {build: ., command: a}\n  worker: {build: ., command: b}\n"
            ),
            "compose.dev.yml": "services:\n  shell: {build: ., command: sh}\n",
            "k8s/clean.yaml": (
                "kind: CronJob\nmetadata: {name: clean}\n"
                f"spec: {{schedule: '@daily', jobTemplate: {{spec: {{template: {{{pod}}}}}}}}}\n"
            ),
        },
        "shop",
    )
    assert [w.name for w in found.unmatched] == ["shell"]
    # The image ``shop`` is the folder ``shop`` and the root's Dockerfile, so it is neither.
    assert [w.name for w in found.not_placed] == ["clean"]
    names = build_service_name_map({"shop": tmp_path / "shop"})
    units = deployed_units(names, {}).units
    assert [(u.name, u.workloads[0].schedule) for u in units] == [
        ("clean", "@daily"),
        ("server", ""),
        ("worker", ""),
    ]


def test_an_image_is_what_its_last_stage_is_built_from(tmp_path: Path) -> None:
    text = (
        "FROM node AS dev\nEXPOSE 9229\nCMD npm run dev\n"
        "FROM python:3 AS base\nEXPOSE 8000\nCMD base\n"
        "FROM base\nCOPY --from=dev /app /app\nENTRYPOINT ['serve', '--fast']\n"
    ).replace("'", '"')
    _write(tmp_path / "shop", {"Dockerfile": text})
    [image] = build_service_name_map({"shop": tmp_path / "shop"}).images
    assert (image.base, image.command, image.ports) == ("python:3", "serve --fast", (8000,))


def test_odd_values_are_left_out(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            ".env": "PASSWORD=hunter2\nPORT=\n",
            "x.py": "x = 1\n",
            "compose.yml": (
                "services:\n"
                "  a: {build: ., command: 5, ports: ['²:80', '3000-3001:3000-3001', null, '${PORT:-70}:71']}\n"
                "  b: {image: 'x/y:$$PASSWORD', expose: 5}\n"
                "  c: {build: &b {context: ., args: *b}}\n"
                "  d: {build: 5, image: 7}\n"
            ),
            "k8s/odd.yaml": (
                "kind: Deployment\nspec: {containers: 5}\n---\nkind: [a]\n---\n5\n---\n"
                "kind: CronJob\nspec: {jobTemplate: 1}\n"
            ),
            "k8s/date.yaml": "kind: Deployment\ncontainers: 2020-13-45\n",
        },
    )
    [unit] = found.units
    assert (unit.name, unit.ports, unit.workloads[0].host_ports) == ("a", (71, 80), (70,))
    assert [w.image for w in found.not_placed] == ["x/y:$$PASSWORD"]


def test_a_name_with_an_unknown_part_is_not_placed(tmp_path: Path) -> None:
    chart = (
        "kind: Deployment\nmetadata:\n  name: x-{{ .Release.Name }}\nspec:\n  template:\n    spec:\n"
        "      containers:\n        - image: org/shop{{ .Values.suffix }}\n"
        "          args: [--port={{ .Values.port }}]\n"
    )
    files = {"api/a.py": "x = 1\n", "charts/x/templates/x.yaml": chart}
    found = _deployment(tmp_path, files, "shop")
    assert (found.units, found.not_placed, found.unread) == ((), (), 1)
    [left] = build_service_name_map({"shop": tmp_path / "shop"}).workloads
    assert (left.name, left.command) == ("x", "--port=$value")


def test_an_image_a_build_names_is_that_build(tmp_path: Path) -> None:
    def started(image: str) -> str:
        return (
            f"kind: Deployment\nmetadata: {{name: {image}}}\n"
            f"spec: {{template: {{spec: {{containers: [{{name: c, image: 'org/rs-{image}:2'}}]}}}}}}\n"
        )

    found = _deployment(
        tmp_path,
        {
            "cart/x.py": "x = 1\n",
            "pay/x.py": "x = 1\n",
            "refund/x.py": "x = 1\n",
            "compose.yml": (
                "services:\n"
                "  cart: {build: cart, image: 'org/rs-cart:1'}\n"
                "  pay: {build: pay, image: org/rs-pay}\n"
                "  refund: {build: refund, image: org/rs-pay}\n"
            ),
            "k8s/cart.yaml": started("cart"),
            "k8s/pay.yaml": started("pay"),
        },
    )
    assert [(u.folder, len(u.workloads)) for u in found.units] == [
        ("cart", 2),
        ("pay", 1),
        ("refund", 1),
    ]
    # Two builds give their result this name, so it says neither.
    assert [w.name for w in found.not_placed] == ["pay"]


def _chart(name: str, image: str = "{{ .Values.image }}") -> str:
    return (
        f"kind: Deployment\nmetadata:\n  name: {name}\nspec:\n  template:\n    spec:\n"
        f"      containers:\n        - name: main\n          image: {image}\n"
        "          ports: [{containerPort: 9100}]\n"
    )


def test_a_templated_image_joins_the_one_unit_or_store_with_its_name(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "cart/x.py": "x = 1\n",
            "a/x.py": "x = 1\n",
            "b/x.py": "x = 1\n",
            "compose.yml": (
                "services:\n"
                "  cart: {build: cart, ports: ['80']}\n"
                "  cart-db: {image: 'mongo:7'}\n"
                "  twin: {build: a}\n"
            ),
            "compose.b.yml": "services:\n  twin: {build: b}\n",
            "charts/x/templates/cart.yaml": _chart("cart"),
            "charts/x/templates/db.yaml": _chart("cart-db"),
            "charts/x/templates/twin.yaml": _chart("twin"),
            "charts/x/templates/new.yaml": _chart("new"),
            "charts/x/templates/mysql.yaml": _chart("mysql"),
            "charts/x/templates/none.yaml": _chart("{{ .Values.name }}"),
        },
    )
    assert [(u.folder, len(u.workloads), u.ports) for u in found.units] == [
        ("a", 1, ()),
        ("b", 1, ()),
        ("cart", 2, (80, 9100)),
    ]
    assert [(o.name, [w.name for w in o.workloads]) for o in found.outside] == [
        ("mongo", ["cart-db", "cart-db"]),
        ("mysql", ["mysql"]),
    ]
    # ``twin`` names two units, ``new`` none, and the last has no name.
    assert (found.not_placed, found.unread) == ((), 3)


def test_a_templated_registry_or_tag_leaves_the_image_name(tmp_path: Path) -> None:
    files = {
        "charts/x/templates/b.yaml": _chart("b", '"{{ .Values.repo }}/rs-b:{{ .Values.tag }}"'),
        # Only the container has a written name here.
        "charts/x/templates/d.yaml": _chart("{{ .Values.name }}", "org/rs-d:1"),
    }
    found = _deployment(tmp_path, files)
    assert [(w.name, w.image) for w in found.not_placed] == [
        ("b", "rs-b"),
        ("main", "org/rs-d:1"),
    ]
