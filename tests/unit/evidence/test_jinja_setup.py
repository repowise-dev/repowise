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


def _flask(source: str) -> JinjaSetup:
    """*source* in a production file that imports Flask."""
    return _setup("from flask import Flask\n" + source)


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
        # After a *args no position is known.
        (
            "import jinja2\n"
            "env = jinja2.Environment(*d, '{{', '}}', '{#', '#}', None, None, True, False)\n",
            (None, None),
        ),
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
        # A setting that may not run, or may be another app's: unknown.
        ("if DEBUG:\n    app.jinja_env.trim_blocks = True\n", (None, False)),
        (
            "try:\n    app.jinja_options = {'lstrip_blocks': True}\nexcept E:\n    pass\n",
            (None, None),
        ),
        ("a = Flask('a')\nb = Flask('b')\na.jinja_env.trim_blocks = True\n", (None, False)),
        # New options replace Flask's: what the second omits is off.
        (
            "app.jinja_options = {'trim_blocks': True}\napp.jinja_options = {'autoescape': True}\n",
            (None, False),
        ),
        # A function that does not build the app may never be called.
        ("def configure(app):\n    app.jinja_env.trim_blocks = True\n", (None, False)),
        # A computed key may name either option.
        ("app.jinja_options = {'trim_' + 'blocks': True}\n", (None, None)),
        # Set inside the app factory: it holds whenever the app is built.
        (
            "def create_app():\n    app = Flask(__name__)\n    app.jinja_env.trim_blocks = True\n",
            (True, False),
        ),
    ],
)
def test_flasks_environment_reads_jinja_options_and_jinja_env(source: str, flask: Any) -> None:
    setup = _flask(source)
    assert (setup.flask, setup.loose) == (flask, frozenset())


def test_a_second_app_in_another_file_makes_a_setting_unknown() -> None:
    setup = read_jinja_setup(
        {
            APP: "from flask import Flask\napp = Flask('a')\napp.jinja_env.trim_blocks = True\n",
            "admin/app.py": "from flask import Flask\nadmin = Flask('b')\n",
        }
    )
    assert setup.flask == (None, False)


def test_a_flask_setting_in_a_test_is_unknown_not_the_apps() -> None:
    setup = read_jinja_setup(
        {
            APP: "from flask import Flask\napp = Flask(__name__)\n",
            "tests/conftest.py": "from flask import Flask\napp.jinja_env.trim_blocks = True\n",
        },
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
        # A jinja_env outside a Flask file, or one the file builds itself, may not be Flask's.
        "app.jinja_env.trim_blocks = True\n",
        "from flask import Flask\nimport jinja2\n"
        "self.jinja_env = jinja2.Environment()\nself.jinja_env.trim_blocks = True\n",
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
    flask = "from flask import Flask\napp.jinja_env.trim_blocks = True\n"
    render = "import jinja2\nenv = jinja2.Environment(lstrip_blocks=True)\n"
    assert run_layouts(read_jinja_setup({APP: flask}), [FLASK_RENDER], []) == ((True, False),)
    alone = read_jinja_setup({"site/render.py": render})
    assert run_layouts(alone, ["/w/site/render.py"], ["site/render.py"]) == ((False, True),)
    # A production environment may have rendered too, whichever file the frames
    # sit in: a frame must map alike under both.
    both = read_jinja_setup({APP: flask, "site/render.py": render})
    assert run_layouts(both, [FLASK_RENDER], []) == ((True, False), (False, True))
    # One built in a test counts only for a run of its own file.
    tested = read_jinja_setup({APP: flask, "tests/test_render.py": render})
    assert run_layouts(tested, [FLASK_RENDER], []) == ((True, False),)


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
    on = _flask("app.jinja_env.trim_blocks = True\n")
    off = _flask("app = Flask(__name__)\n")
    assert _joined(trimmed[2], on) == [2]
    assert _joined(plain[2], off) == [2]
    # Unknown settings join a line only where every layout agrees.
    assert _joined(trimmed[2], None) == []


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

    # A non-ASCII name: git grep must not quote it.
    app = "café.py"
    git("init", "-q")
    (tmp_path / app).write_text(
        "from flask import Flask\napp.jinja_env.trim_blocks = True\n", encoding="utf-8"
    )
    (tmp_path / "util.py").write_text("x = 1\n")
    git("add", app, "util.py")
    git("commit", "-q", "-m", "one")
    ran = git("rev-parse", "HEAD")
    (tmp_path / app).write_text(
        "from flask import Flask\napp.jinja_env.lstrip_blocks = True\n", encoding="utf-8"
    )

    async def origins(_session: Any, _repo: str, paths: Any) -> dict[str, str]:
        return dict.fromkeys(paths, "production")

    monkeypatch.setattr(ingest, "load_origins", origins)
    frames = [SYNC_RENDER]
    on_disk = add._CodeState(changed=frozenset())

    def disk(rel: str) -> list[str]:
        return (tmp_path / rel).read_text(encoding="utf-8").splitlines()

    at_commit = await add._jinja_setup(
        None,
        "r",
        frames,
        tmp_path,
        add._CodeState(changed=frozenset({app}), ran_at=ran),
        add._commit_reader(tmp_path, ran, set()),
    )
    assert at_commit.flask == (True, False)
    # Read from disk, a settings file that differs from the commit may not be
    # what ran (an edit made after the profile), nor may one git cannot compare.
    edited = add._CodeState(changed=frozenset({app}))
    assert await add._jinja_setup(None, "r", frames, tmp_path, edited, disk) is None
    unknown = add._CodeState(changed=None)
    assert await add._jinja_setup(None, "r", frames, tmp_path, unknown, disk) is None
    git("add", app)
    git("commit", "-q", "-m", "two")
    assert (await add._jinja_setup(None, "r", frames, tmp_path, on_disk, disk)).flask == (
        False,
        True,
    )
    # A run with no Jinja frame reads nothing.
    assert await add._jinja_setup(None, "r", [], tmp_path, on_disk, disk) is None


def test_the_commit_reader_splits_lines_the_way_each_compiler_counts_them(
    tmp_path: Path,
) -> None:
    # #6976: CPython and Jinja count only CR and LF; V8 also counts U+2028 and U+2029.
    from repowise.core.evidence import add

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    files = {
        "app.py": "import os\n\x0c\n@cache\ndef load():\n    pass\n",
        "t/page.html": "<p>Terms\u2028of use</p>\n{% block content %}{% endblock %}\n",
        "lib/send.js": "/* a\u2028b */\nfunction send() {}\n",
    }
    git("init", "-q")
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8", newline="")
    git("add", *files)
    git("commit", "-q", "-m", "one")
    ran = git("rev-parse", "HEAD")
    for rel in files:  # the reader must use the commit, not the edited checkout
        (tmp_path / rel).write_text("edited\n", encoding="utf-8")

    read = add._commit_reader(tmp_path, ran, set())

    assert read("app.py") == ["import os", "\x0c", "@cache", "def load():", "    pass"]
    assert read("t/page.html") == ["<p>Terms\u2028of use</p>", "{% block content %}{% endblock %}"]
    assert read("lib/send.js") == ["/* a", "b */", "function send() {}"]
