"""Jinja's whitespace options read from a repo's own Python, so a template frame maps under the app's settings."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, cast

import jinja2
import pytest

from repowise.core.frame_resolver import FrameLanguage, ProfileFrame, resolve_frames
from repowise.core.jinja_setup import ALL_LAYOUTS, JinjaSetup, read_jinja_setup, run_layouts

APP = "app/__init__.py"
FLASK_RENDER = "/venv/lib/python3.12/site-packages/flask/templating.py"
STARLETTE_RENDER = "/venv/lib/python3.12/site-packages/starlette/templating.py"


def _setup(source: str, path: str = APP) -> JinjaSetup:
    return read_jinja_setup({path: source})


# -- reading the code ----------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "built"),
    [
        ("import jinja2\nenv = jinja2.Environment(loader=x)\n", (False, False)),
        ("from jinja2 import Environment\nenv = Environment(trim_blocks=True)\n", (True, False)),
        (
            "from jinja2.sandbox import SandboxedEnvironment\n"
            "env = SandboxedEnvironment(trim_blocks=True, lstrip_blocks=True)\n",
            (True, True),
        ),
        # Imported under another name.
        ("from jinja2 import Environment as Env\nenv = Env(lstrip_blocks=True)\n", (False, True)),
        # A value the code does not spell is unknown.
        ("import jinja2\nenv = jinja2.Environment(trim_blocks=cfg.trim)\n", (None, False)),
        # A splat may carry either option; one given beside it is known.
        ("import jinja2\nenv = jinja2.Environment(**options)\n", (None, None)),
        ("import jinja2\nenv = jinja2.Environment(trim_blocks=True, **o)\n", (True, None)),
        # Positional: the ninth and tenth arguments.
        (
            "import jinja2\nenv = jinja2.Environment('{%', '%}', '{{', '}}', '{#', '#}', None, None, True)\n",
            (True, False),
        ),
    ],
)
def test_an_environment_built_in_a_file_reads_its_arguments(source: str, built: Any) -> None:
    setup = _setup(source)
    assert setup.environments == {APP: (built,)}
    assert setup.loose == frozenset()


def test_an_environment_class_of_another_library_is_not_jinjas() -> None:
    assert _setup("from gym import Environment\nenv = Environment()\n").environments == {}


@pytest.mark.parametrize(
    ("source", "flask"),
    [
        ("app = Flask(__name__)\n", (False, False)),
        ("app.jinja_env.trim_blocks = True\n", (True, False)),
        ("app.jinja_env.trim_blocks = True\napp.jinja_env.lstrip_blocks = True\n", (True, True)),
        (
            "class App(Flask):\n    jinja_options = dict(Flask.jinja_options, lstrip_blocks=True)\n",
            (False, True),
        ),
        ("app.jinja_options = {**app.jinja_options, 'trim_blocks': True}\n", (True, False)),
        ("app.jinja_options.update(trim_blocks=False)\n", (False, False)),
        # Set two ways, or from something the code does not spell: unknown.
        (
            "app.jinja_env.trim_blocks = True\nother.jinja_env.trim_blocks = False\n",
            (None, False),
        ),
        ("app.jinja_options = load_options()\n", (None, None)),
        ("app.jinja_options = {**settings.JINJA}\n", (None, None)),
    ],
)
def test_flasks_environment_reads_jinja_options_and_jinja_env(source: str, flask: Any) -> None:
    setup = _setup(source)
    assert (setup.flask, setup.loose) == (flask, frozenset())


def test_a_flask_setting_in_a_test_is_unknown_not_the_apps() -> None:
    setup = read_jinja_setup(
        {APP: "app = Flask(__name__)\n", "tests/conftest.py": "app.jinja_env.trim_blocks = True\n"},
        {APP: "production", "tests/conftest.py": "test"},
    )
    assert (setup.flask, setup.loose) == ((False, False), frozenset({"trim_blocks"}))


@pytest.mark.parametrize(
    "source",
    [
        "TEMPLATES = [{'OPTIONS': {'trim_blocks': True}}]\n",
        "setattr(env, 'trim_blocks', True)\n",
        "env.trim_blocks = True\n",
        "# we keep trim_blocks off\n",
        "def broken(:\n    trim_blocks\n",
    ],
)
def test_a_mention_the_reader_cannot_place_makes_the_option_unknown(source: str) -> None:
    assert _setup(source).loose == frozenset({"trim_blocks"})


def test_jinja2templates_reads_its_arguments_unless_handed_an_environment() -> None:
    plain = _setup("templates = Jinja2Templates(directory='t', lstrip_blocks=True)\n")
    handed = _setup("templates = Jinja2Templates(env=env)\n")
    assert (plain.starlette, handed.starlette) == (((False, True),), ((None, None),))


# -- the run's layouts ---------------------------------------------------------


def test_without_a_setup_or_a_known_renderer_every_layout_stays() -> None:
    setup = _setup("import jinja2\nenv = jinja2.Environment()\n")
    assert run_layouts(None, [FLASK_RENDER], []) == ALL_LAYOUTS
    # The file that builds the environment did not run: it says nothing of this run.
    assert run_layouts(setup, ["/work/repo/other.py"], ["other.py"]) == ALL_LAYOUTS


def test_a_run_compiles_under_the_environments_it_shows_rendering() -> None:
    setup = read_jinja_setup(
        {
            APP: "app.jinja_env.trim_blocks = True\n",
            "site/render.py": "import jinja2\nenv = jinja2.Environment(lstrip_blocks=True)\n",
        }
    )
    assert run_layouts(setup, [FLASK_RENDER], []) == ((True, False),)
    assert run_layouts(setup, ["/w/site/render.py"], ["site/render.py"]) == ((False, True),)
    # Both renderers ran: a frame must map alike under both.
    both = run_layouts(setup, [FLASK_RENDER, "/w/site/render.py"], ["site/render.py"])
    assert both == ((True, False), (False, True))


def test_an_unknown_option_takes_both_values() -> None:
    loose = _setup("TEMPLATES = {'OPTIONS': {'lstrip_blocks': True}}\n")
    assert run_layouts(loose, [FLASK_RENDER], []) == ((False, False), (False, True))
    starlette = JinjaSetup()  # Jinja2Templates rendered, but none is built in the repo.
    assert run_layouts(starlette, [STARLETTE_RENDER], []) == ALL_LAYOUTS


# -- the join ------------------------------------------------------------------

ROOT = "/work/repo"
SOURCE = "{% if c %}\n{{ a }}\n{% endif %}\n{{ b }}\n"
TEMPLATE = "app/templates/w.html"
SYNC_RENDER = ProfileFrame(
    "/venv/lib/python3.12/site-packages/jinja2/environment.py",
    1,
    "python",
    function="Template.render",
)


def _compiled(trim: bool) -> dict[int, int]:
    """Template line to the compiled line Jinja writes for it."""
    code = jinja2.Environment(trim_blocks=trim).compile(SOURCE, raw=True)
    pairs = code.rsplit("debug_info = '", 1)[1].split("'")[0].split("&")
    return {int(t): int(c) for t, c in (p.split("=") for p in pairs)}


def _joined(line: int, setup: JinjaSetup | None) -> list[int | None]:
    frame = ProfileFrame(f"{ROOT}/{TEMPLATE}", line, cast("FrameLanguage", "html"), function="root")
    flask = ProfileFrame(FLASK_RENDER, 1, "python", function="_render")
    res = resolve_frames(
        [SYNC_RENDER, flask, frame],
        root=ROOT,
        symbols_by_file={},
        read_lines={TEMPLATE: SOURCE.splitlines()}.get,
        jinja_setup=setup,
    )
    return [r.template_line for r in res.resolved]


def test_a_line_maps_under_the_apps_own_trim_blocks() -> None:
    trimmed, plain = _compiled(True), _compiled(False)
    assert trimmed[2] != plain[2]  # the two settings lay the line out differently
    on = _setup("app.jinja_env.trim_blocks = True\n")
    off = _setup("app = Flask(__name__)\n")
    assert _joined(trimmed[2], on) == [2]
    assert _joined(plain[2], off) == [2]
    # Unknown settings join a line only where every layout agrees.
    assert _joined(trimmed[2], None) in ([], [2])


# -- reading the repo at the commit that ran -----------------------------------


async def test_the_setup_is_read_from_the_commit_that_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.evidence import add, ingest

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    (tmp_path / "app.py").write_text("app.jinja_env.trim_blocks = True\n")
    (tmp_path / "util.py").write_text("x = 1\n")
    git("add", "app.py", "util.py")
    git("commit", "-q", "-m", "one")
    ran = git("rev-parse", "HEAD")
    (tmp_path / "app.py").write_text("app.jinja_env.lstrip_blocks = True\n")

    async def origins(_session: Any, _repo: str, paths: Any) -> dict[str, str]:
        return dict.fromkeys(paths, "production")

    monkeypatch.setattr(ingest, "load_origins", origins)
    frames = [SYNC_RENDER]
    at_commit = await add._jinja_setup(
        None, "r", frames, tmp_path, ran, add._commit_reader(tmp_path, ran, set())
    )
    on_disk = await add._jinja_setup(
        None, "r", frames, tmp_path, None, lambda rel: (tmp_path / rel).read_text().splitlines()
    )
    assert (at_commit.flask, on_disk.flask) == ((True, False), (False, True))
    # A run with no Jinja frame reads nothing.
    assert await add._jinja_setup(None, "r", [], tmp_path, None, None) is None
