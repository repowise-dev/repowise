"""The programs a workspace runs: read from its deploy files, placed on its code."""

from __future__ import annotations

from pathlib import Path

from repowise.core.build_units.services import RepoServices
from repowise.core.workspace.deployed import Deployment, declared_ports, deployed_units
from repowise.core.workspace.service_names import ServiceNameMap, build_service_name_map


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
                "  mail: {image: 'org/mail-catcher'}\n"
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


def test_a_folder_with_no_code_builds_the_code_above_it(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "app.py": "x = 1\n",
            "docker/server/Dockerfile": "FROM java\nCMD x\nEXPOSE 8080\n",
            "src/cart/cart.py": "x = 1\n",
            "src/images/Dockerfile": "FROM httpd\nCMD x\n",
            "src/proxy/Dockerfile": "FROM envoyproxy/envoy:v1\nCMD x\n",
            "web/Dockerfile": "FROM java\nCMD y\n",
            "backup/Dockerfile": "FROM alpine\nCMD ./run.sh\n",
            "backup/run.sh": "x\n",
            "compose.yml": (
                "services:\n"
                "  server: {build: {context: ., dockerfile: docker/server/Dockerfile}, ports: ['8000:8080']}\n"
                "  images: {build: src/images}\n"
                "  proxy: {build: src/proxy}\n"
                "  web: {build: web}\n"
                "  backup: {build: backup}\n"
            ),
        },
        "src/cart",
    )
    assert _units(found) == [
        ("", "server", "app"),
        ("", "web", "app"),
        ("backup", "backup", "app"),
        ("src/images", "images", "app"),
        ("src/proxy", "proxy", "tool"),
    ]
    assert [i.file for i in found.units[0].images] == ["docker/server/Dockerfile"]
    assert declared_ports(found) == {("shop", None): frozenset({8000, 8080})}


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


def test_an_image_is_the_code_it_copies(tmp_path: Path) -> None:
    code = {"package.json": "{}", "index.js": "x\n"}
    found = _deployment(
        tmp_path,
        {
            "README.md": "x\n",
            **{f"{at}/{name}": text for at in ("api", "ui", "libs") for name, text in code.items()},
            # The last stage's own copies say what the program is, not the page built into it.
            "Dockerfile": (
                "FROM node AS page\nCOPY ui /ui\n"
                "FROM node AS runtime\nCOPY api /app\nCOPY README.md /app/\n"
                "FROM runtime\nCOPY --from=page /ui/dist /app/static\nCMD serve\n"
            ),
            "proxy/nginx.conf": "x\n",
            "proxy/Dockerfile": (
                'FROM node AS page\nCOPY ["ui/package.json", "./"]\nCOPY ui/ .\n'
                "FROM nginx\nCOPY --from=page /dist /html\nCOPY proxy/nginx.conf /etc/\n"
            ),
            "both/Dockerfile": "FROM node\nCOPY api /a\nCOPY libs /b\nCMD x\n",
            "compose.yml": (
                "services:\n"
                "  shop: {build: ., image: shop}\n"
                "  worker: {image: shop, command: work}\n"
                "  proxy: {build: {context: ., dockerfile: proxy/Dockerfile}}\n"
                "  both: {build: {context: ., dockerfile: both/Dockerfile}}\n"
            ),
        },
        "api",
        "ui",
        "libs",
    )
    assert _units(found) == [
        ("", "both", "app"),
        ("api", "shop", "app"),
        ("api", "worker", "app"),
        ("ui", "proxy", "app"),
    ]


def test_an_image_of_the_whole_repo_stays_on_the_repo(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "package.json": "{}",
            "main.js": "x\n",
            "apps/worker/package.json": "{}",
            "apps/worker/main.js": "x\n",
            "apps/site/package.json": "{}",
            "apps/site/main.js": "x\n",
            "docker/entry.py": "x = 1\n",
            "docker/Dockerfile": "FROM node\nCOPY package.json ./\nCOPY . .\nCMD node main.js\n",
            "docker/site.Dockerfile": (
                "FROM node\nCOPY package.json ./\nCOPY . .\nWORKDIR /srv/apps/site\nCMD npm start\n"
            ),
            "compose.yml": (
                "services:\n"
                "  web: {build: {context: ., dockerfile: docker/Dockerfile}}\n"
                "  site: {build: {context: ., dockerfile: docker/site.Dockerfile}}\n"
                "  worker:\n"
                "    build: {context: ., dockerfile: docker/Dockerfile}\n"
                "    command: node apps/worker/main.js\n"
            ),
        },
        "apps/worker",
        "apps/site",
        "docker",
    )
    assert _units(found) == [
        ("", "web", "app"),
        ("apps/site", "site", "app"),
        ("apps/worker", "worker", "app"),
    ]


def test_what_only_builds_ends_or_tests_is_no_running_program(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "app.rb": "x = 1\n",
            "Dockerfile": "FROM ruby\nCOPY . .\nEXPOSE 80\n",
            "docker/web.Dockerfile": "FROM shop:dev\nCMD serve\n",
            "grafana/plugin.js": "x\n",
            "grafana/Dockerfile": "FROM grafana/grafana\nCOPY plugin.js /\n",
            "compose.yml": (
                "services:\n"
                "  base: {build: ., image: 'shop:dev'}\n"
                "  web:\n"
                "    build: {context: ., dockerfile: docker/web.Dockerfile}\n"
                "    entrypoint: [run]\n"
                "    depends_on: {tables: {condition: service_completed_successfully}}\n"
                "  tables: {image: 'shop:dev', command: make tables}\n"
                "  db-migrate: {image: 'shop:dev', command: migrate}\n"
                "  setup-worker: {image: 'shop:dev', command: work}\n"
                "  server-migrate: {image: 'shop:dev', command: migrate server}\n"
                "  setup: {image: 'shop:dev', command: wizard, ports: ['80']}\n"
                "  api-tests: {image: 'shop:dev', command: rspec}\n"
                "  graphs: {build: grafana}\n"
            ),
            "docker-compose.test.yml": "services:\n  fake: {build: ., command: fake}\n",
            # Only describes the stack; the other one ships the function beside it.
            "aws/stack/cdk.json": "{}",
            "aws/stack/app.py": "x = 1\n",
            "aws/resize/cdk.json": "{}",
            "aws/resize/src/main.py": "x = 1\n",
        },
    )
    assert [(u.folder, u.name, u.once) for u in found.units if u.kind == "app"] == [
        ("", "db-migrate", True),
        ("", "server-migrate", True),
        ("", "setup", False),
        ("", "setup-worker", False),
        ("", "tables", True),
        ("", "web", False),
        ("aws/resize", "resize", False),
    ]
    assert [(u.name, u.kind) for u in found.units if u.kind != "app"] == [("graphs", "tool")]
    assert [w.name for w in found.unmatched] == ["base"]


def test_only_a_path_in_a_command_names_a_folder(tmp_path: Path) -> None:
    commands = {
        "gateway": "node server.js --upstream=http://api:3000",
        "web": "uvicorn app:main",
        "rooted": "python /app/main.py",
        "jobs": "python /srv/api/jobs.py",
        "flag": "run --config=api/run.yml",
    }
    found = _deployment(
        tmp_path,
        {
            "main.py": "x = 1\n",
            "api/jobs.py": "x = 1\n",
            "app/main.py": "x = 1\n",
            "Dockerfile": "FROM python\nCOPY . .\nCMD x\n",
            "compose.yml": "services:\n"
            + "".join(f"  {n}: {{build: ., command: '{c}'}}\n" for n, c in commands.items()),
        },
        "api",
        "app",
    )
    assert sorted((u.name, u.folder) for u in found.units) == [
        ("flag", "api"),
        ("gateway", ""),
        ("jobs", "api"),
        ("rooted", ""),
        ("web", ""),
    ]


def test_a_server_its_base_image_starts_is_a_program(tmp_path: Path) -> None:
    found = _deployment(
        tmp_path,
        {
            "index.php": "x\n",
            "Dockerfile": "FROM php:8-fpm\nCOPY . .\n",
            "ui/index.js": "x\n",
            "deploy/web.Dockerfile": (
                "FROM node\nCOPY ui/ .\nFROM nginx\nCOPY --from=0 /dist /usr/share/nginx/html\n"
            ),
            "compose.yml": (
                "services:\n"
                "  app: {build: ., image: shop}\n"
                "  queue: {image: shop, command: php artisan queue:work}\n"
                "  web: {build: {context: ., dockerfile: deploy/web.Dockerfile}}\n"
            ),
        },
    )
    assert _units(found) == [("", "app", "app"), ("", "queue", "app"), ("ui", "web", "app")]


def test_a_file_nested_too_deep_is_left_out(tmp_path: Path) -> None:
    deep = "[" * 20000
    found = _deployment(tmp_path, {"k8s/a.yaml": f"kind: Deployment\ncontainers: {deep}\n"})
    assert found == Deployment()


_ECR = "1.dkr.ecr.eu-west-1.amazonaws.com"
_BUILT = {"a.py": "x = 1\n", "Dockerfile": "FROM python\nCMD x\n"}


def _task(*containers: tuple[str, str], command: str = "") -> str:
    rows = ", ".join(
        f'{{"name": "{name}", "image": "{image}", "command": ["{command}"]}}'
        for name, image in containers
    )
    return f'{{"containerDefinitions": [{rows}]}}'


def test_ecs_tasks_are_read_in_each_way_they_are_written(tmp_path: Path) -> None:
    places = ("api", "jobs", "site", "mail", "billing")
    found = _deployment(
        tmp_path,
        {
            **{f"{at}/{name}": text for at in places for name, text in _BUILT.items()},
            # A migration, a store, a tool and an unquoted variable.
            "aws/task-definition.json": """{"family": "api", "containerDefinitions": [
              {"name": "web", "image": "ACCOUNT/shop/api:${TAG}", "command": ["serve"],
               "portMappings": [{"containerPort": 8000}], "cpu": ${CPU},
               "dependsOn": [{"containerName": "tables", "condition": "SUCCESS"}],
               "environment": [{"name": "MAIL_URL", "value": "http://mail:80"}]},
              {"name": "tables", "image": "ACCOUNT/shop/api:1", "command": ["make"]},
              {"name": "cache", "image": "redis:7"},
              {"name": "xray", "image": "public.ecr.aws/xray/daemon"}]}""".replace("ACCOUNT", _ECR),
            # The deploy job fills the image in.
            "aws/worker-task.json": '{"containerDefinitions": [{"name": "shop-api", "command": ["work"]}]}',
            "aws/site-stack.yaml": """
Parameters:
  SiteImage: {Type: String, Default: 'org/site:2'}
  Password: {Type: String, NoEcho: true, Default: hunter2}
Resources:
  Task:
    Type: AWS::ECS::TaskDefinition
    Properties:
      Family: !Sub "${AWS::StackName}"
      ContainerDefinitions:
        - Name: front
          Image: !Ref SiteImage
          Command: [serve, --password, !Ref Password]
          PortMappings: [{ContainerPort: 80}]
""",
            "infra/ecs.tf": """
resource "aws_ecs_task_definition" "this" {
  container_definitions = jsonencode([
    {
      name    = local.name
      image   = "${aws_ecr_repository.jobs[0].repository_url}:latest"
      command = ["run", "--all"]
      portMappings = [
        {
          containerPort = 9000
        }
      ]
    },
    { "name" : "bills", "image" : "${aws_ecr_repository.all["billing"].repository_url}:1" }
  ])
}
resource "aws_ecs_task_definition" "mail" {
  container_definitions = <<EOF
[{"name": "mail", "image": "${var.image}", "portMappings": [{"containerPort": ${var.port}}]}]
EOF
}
/* resource "aws_ecs_task_definition" "gone" {
  container_definitions = <<EOF
[{"name": "gone", "image": "mysql"}]
EOF
} */
""",
        },
        *places,
    )
    assert [(u.folder, u.name, u.once, u.ports) for u in found.units] == [
        ("api", "tables", True, ()),
        ("api", "web", False, (8000,)),
        ("billing", "bills", False, ()),
        ("jobs", "jobs", False, (9000,)),
        ("mail", "mail", False, ()),
        ("site", "front", False, (80,)),
    ]
    [web] = [u for u in found.units if u.name == "web"]
    assert {w.name for w in web.workloads} == {"web", "shop-api"}
    assert ("MAIL_URL", "mail") in [h for w in web.workloads for h in w.hosts]
    [front] = [u for u in found.units if u.name == "front"]
    assert front.workloads[0].command == "serve --password ${Password}"
    assert [o.name for o in found.outside] == ["redis"]
    assert [w.name for w in found.not_placed] == ["xray"]


def test_an_own_image_with_another_name_is_the_one_program_of_the_repo(tmp_path: Path) -> None:
    def units(name: str, **tasks: str) -> tuple[list[tuple[str, str]], int]:
        files = {f"{task}-task.json": text for task, text in tasks.items()}
        found = _deployment(tmp_path / name, {**_BUILT, **files})
        started = [(u.name, w.name) for u in found.units for w in u.workloads]
        return started, len(found.not_placed) + found.unread

    own = f"{_ECR}/acme-prod:1"
    assert units("one", a=_task(("web", own), ("agent", "org/agent"))) == ([("web", "web")], 1)
    # Another stage of the program, with other arguments.
    stages = {
        "dev": _task(("web", f"{_ECR}/acme-dev"), command="dev"),
        "prod": _task(("web", own), command="prod"),
    }
    assert units("stages", **stages) == ([("web", "web")] * 2, 0)
    ends = _task(("web", f"{_ECR}/x-test-runner"), ("b", f"{_ECR}/x-runner"))
    assert units("inside", a=ends) == ([], 2)
    # Two images of the account say not which is this one, nor does a cache of someone else's.
    assert units("two", a=_task(("web", own), ("b", f"{_ECR}/other"))) == ([], 2)
    assert units("cached", a=_task(("web", f"{_ECR}/ecr-public/org/agent"))) == ([], 1)
    # An image that is not known is a sidecar's as well as the program's.
    assert units("filled", a=_task(("web", ""))) == ([("web", "web")], 0)
    assert units("sidecar", a=_task(("web", own), ("logs", "${LOGS}"))) == ([("web", "web")], 1)
    assert units("unknown", a=_task(("web", "${WEB}"), ("logs", "${LOGS}"))) == ([], 2)


def test_odd_ecs_files_are_left_out(tmp_path: Path) -> None:
    rule = 'resource "aws_ecs_task_definition" "x" {\n container_definitions = %s\n}\n'
    stack = "Resources: {T: {Type: AWS::ECS::TaskDefinition, Properties: %s}}\n"
    found = _deployment(
        tmp_path,
        {
            "a/task.json": '{"containerDefinitions": 3, "family": ["x"]}',
            "b/task.json": '{"containerDefinitions": [4, {"name": 5, "image": null, "command": "x"}',
            "c/tasks.json": '[{"image": "cat.png"}, "x"]',
            "d/task.json": '{"image": 1, "name": ' + "[" * 100000,
            "e/stack.yaml": "Resources: [AWS::ECS::TaskDefinition]\n",
            "f/stack.yaml": stack % "!Ref X",
            "g/stack.yaml": stack % "{ContainerDefinitions: !If [A, !Ref B, C]}",
            "h/stack.yaml": stack % ("[" * 5000),
            "i/ecs.tf": rule % "var.x",
            "j/ecs.tf": rule % "<<EOF\n[{\nEOF",
        },
    )
    assert found == Deployment()
    # An alias inside itself, and one that repeats many times over.
    many = "".join(f"x{i}: &x{i} [{', '.join([f'*x{i - 1}'] * 9)}]\n" for i in range(1, 12))
    names = _deployment(
        tmp_path / "aliases",
        {
            "stack.yaml": "x0: &x0 [a]\n"
            + many
            + stack % "{ContainerDefinitions: [{Name: a, Command: &c [*c], EntryPoint: *x11}]}"
        },
    )
    assert names.unread == 1
