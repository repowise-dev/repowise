"""Which code starts which Celery task (``celery_jobs``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.pipeline.incremental import build_repo_graph

_TASKS = """\
from celery import shared_task


@shared_task
def send_email(to):
    return to


@shared_task(bind=True)
def sync(self):
    send_email.delay(1)


def plain(to):
    return to
"""


def _jobs(tmp_path: Path, files: dict[str, str], edge_type: str = "starts_job") -> set[tuple]:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    graph = build_repo_graph(tmp_path, [], collect_sources=True)[2].graph()
    return {
        (source.rpartition("/")[2], target.rpartition("/")[2])
        for source, target, attrs in graph.edges(data=True)
        if attrs["edge_type"] == edge_type and attrs.get("hint_source") == "celery"
    }


@pytest.mark.parametrize(
    "sender",
    [
        "from app.tasks import send_email\ndef view():\n    send_email.delay(1)\n",
        "from app.tasks import send_email as mail\ndef view():\n    mail.apply_async(args=[1])\n",
        "from app import tasks\ndef view():\n    tasks.send_email.delay(1)\n",
        "import app.tasks\ndef view():\n    app.tasks.send_email.delay(1)\n",
        "from .tasks import *\ndef view():\n    send_email.delay(1)\n",
        "def view():\n    from app.tasks import send_email\n    send_email.delay(1)\n",
        "from app.jobs import send_email\ndef view():\n    on_commit(lambda: send_email.delay(1))\n",
        # Handed over uncalled.
        "from app.tasks import send_email\ndef view():\n    on_commit(send_email.delay)\n",
        "from app.tasks import send_email\ndef view():\n    partial(send_email.apply_async, [1])\n",
        "from app import tasks\ndef view():\n"
        "    transaction.on_commit(functools.partial(tasks.send_email.delay, 1))\n",
        "import app.tasks\ndef view():\n"
        "    transaction.on_commit(\n        func=app.tasks.send_email.delay,\n    )\n",
    ],
)
def test_a_send_is_bound_through_its_import(tmp_path: Path, sender: str) -> None:
    files = {
        "app/__init__.py": "",
        "app/tasks.py": _TASKS,
        "app/jobs.py": "from app.tasks import send_email\n",
        "app/views.py": sender,
    }

    assert _jobs(tmp_path, files) == {
        ("views.py::view", "tasks.py::send_email"),
        ("tasks.py::sync", "tasks.py::send_email"),
    }


@pytest.mark.parametrize(
    "sender",
    [
        # A parameter, a local and an unknown name are not the module's task.
        "from tasks import send_email\ndef view(send_email):\n    send_email.delay(1)\n",
        "from tasks import send_email\ndef view(x):\n    send_email = pick(x)\n    send_email.delay()\n",
        "def view():\n    send_email.delay(1)\n",
        # A name bound in another function only.
        "def other():\n    from tasks import send_email\ndef view():\n    send_email.delay(1)\n",
        # No task.
        "from tasks import plain\ndef view():\n    plain.delay(1)\n",
        "from tasks import send_email\ndef view():\n    send_email.retry()\n",
        # A method named like the task, on an object of its module.
        "from tasks import box\ndef view():\n    box.send_email.delay(1)\n",
        # A name given to something else after the import.
        "from tasks import send_email\nfrom other import send_email\nsend_email.delay(1)\n",
        "from tasks import send_email\nsend_email = other\ndef view():\n    send_email.delay(1)\n",
        "from tasks import *\nfrom other import *\nsend_email.delay(1)\n",
        "from tasks import send_email\n[send_email.delay(1) for send_email in jobs]\n",
        "from tasks import send_email\nclass V:\n    send_email = other\n    send_email.delay(1)\n",
        # Handed over, but the name is hidden or is no task.
        "from tasks import send_email\ndef view(send_email):\n    on_commit(send_email.delay)\n",
        "from tasks import send_email\ndef view(x):\n"
        "    send_email = pick(x)\n    partial(send_email.delay, 1)\n",
        "from tasks import plain\ndef view():\n    on_commit(partial(plain.delay, 1))\n",
        # Not the function ``partial`` is given, or not a call that sends.
        "from tasks import send_email\ndef view():\n    partial(run, send_email.delay)\n",
        "from tasks import send_email\ndef view():\n    register(send_email.delay)\n",
        "from tasks import send_email\ndef view():\n    on_commit(send_email.s)\n",
        "from tasks import send_email\ndef view():\n    on_commit(send_email().delay)\n",
    ],
)
def test_a_send_with_no_proven_task_gives_nothing(tmp_path: Path, sender: str) -> None:
    files = {
        "tasks.py": _TASKS.replace("    send_email.delay(1)", "    pass")
        + "\nclass Box:\n    def send_email(self):\n        pass\n\nbox = Box()\n",
        "other.py": "def send_email():\n    pass\n",
        "views.py": sender,
    }

    assert _jobs(tmp_path, files) == set()


@pytest.mark.parametrize(
    ("sender", "name"),
    [
        # A script has no function of its own.
        ("from tasks import send_email\nsend_email.delay(1)\n", "__module__"),
        # An inner function's parameter is not the outer one's name.
        (
            "from tasks import send_email\ndef view():\n    send_email.delay(1)\n"
            "    def inner(send_email):\n        pass\n",
            "view",
        ),
        # A comprehension keeps its own names.
        (
            "from tasks import send_email\ndef view(jobs):\n"
            "    [send_email for send_email in jobs]\n    send_email.delay(1)\n",
            "view",
        ),
        # A fallback for a failed import.
        (
            "try:\n    from tasks import send_email\nexcept ImportError:\n    send_email = None\n"
            "def view():\n    send_email.delay(1)\n",
            "view",
        ),
        # A class body's names are not seen from its methods.
        (
            "from tasks import send_email\nclass V:\n    send_email = 1\n"
            "    def view(self):\n        send_email.delay(1)\n",
            "V::view",
        ),
        # A script that only hands the send over.
        ("from tasks import send_email\non_commit(send_email.delay)\n", "__module__"),
    ],
)
def test_a_send_keeps_the_names_of_its_own_scope(tmp_path: Path, sender: str, name: str) -> None:
    tasks = _TASKS.replace("    send_email.delay(1)", "    pass")
    for rel, text in {"tasks.py": tasks, "views.py": sender}.items():
        (tmp_path / rel).write_text(text)
    graph = build_repo_graph(tmp_path, [], collect_sources=True)[2].graph()

    assert {
        source
        for source, _, attrs in graph.in_edges("tasks.py::send_email", data=True)
        if attrs["edge_type"] == "starts_job"
    } == {f"views.py::{name}"}


def test_a_project_with_its_own_celery_py_still_reads_the_package(tmp_path: Path) -> None:
    files = {
        "shop/celery.py": "from celery import Celery\napp = Celery('shop')\n",
        "shop/work.py": "from celery import shared_task\n@shared_task\ndef run():\n    pass\n",
        "shop/views.py": "from shop.work import run\ndef view():\n    run.delay()\n",
    }

    assert _jobs(tmp_path, files) == {("views.py::view", "work.py::run")}


@pytest.mark.parametrize(
    ("setup", "decorator"),
    [
        ("from celery import Celery\napp = Celery('shop')\ntask = app.task\n", "@task"),
        ("from celery.task import task\n", "@task(ignore_result=True)"),
        ("from celery.app.base import Celery\napp = Celery()\n", "@app.task"),
        ("from celery import Celery as C\napp = C()\n", "@app.task"),
        (
            "from celery import shared_task as job\ndef quick(fn):\n    return job(fn)\n",
            "@quick",
        ),
        (
            "from celery import Celery\ntry:\n    app = Celery()\nexcept OSError:\n    app = None\n",
            "@app.task",
        ),
        ("from celery import Celery\napp = Celery('shop')\n", "@app.task(bind=True)"),
        ("import celery\napp: celery.Celery = celery.Celery()\n", "@app.task"),
        ("from celery import current_app as app\n", "@app.task"),
        ("from celery import Celery\napp = Celery[Base]('shop')\n", "@app.task(bind=True)"),
        (
            "from celery import Celery\n"
            "def make_celery(flask):\n    celery = Celery(flask)\n    return celery\n"
            "app = make_celery('shop')\n",
            "@app.task",
        ),
        (
            "from celery import shared_task\n"
            "def quick_task(**kwargs):\n    return shared_task(bind=True, **kwargs)\n",
            "@quick_task()",
        ),
        (
            "from celery import shared_task\n"
            "def quick_task(fn):\n"
            "    @shared_task(bind=True)\n"
            "    def wrapper(self, *args):\n        return fn(*args)\n"
            "    return wrapper\n",
            "@quick_task",
        ),
    ],
)
def test_a_decorator_is_followed_to_celery(tmp_path: Path, setup: str, decorator: str) -> None:
    name = decorator.lstrip("@").partition("(")[0].partition(".")[0]
    files = {
        "queue_app.py": setup,
        "work.py": f"from queue_app import {name}\n\n{decorator}\ndef run():\n    pass\n",
        "views.py": "from work import run\ndef view():\n    run.delay()\n",
    }

    assert _jobs(tmp_path, files) == {("views.py::view", "work.py::run")}


@pytest.mark.parametrize(
    ("setup", "decorator"),
    [
        ("from rq.decorators import job\n", "@job('default')"),
        ("from task_processor import register_task_handler\n", "@register_task_handler()"),
        ("from airflow.decorators import task\n", "@task"),
        ("from prefect import flow as app\n", "@app.task"),
        ("def task(fn):\n    return fn\n", "@task"),
        ("from celery.utils import task\n", "@task"),
        # A wrapper that hands the function itself back.
        (
            "from celery import shared_task\n"
            "def task(fn):\n    queued = shared_task(fn)\n    return fn\n",
            "@task",
        ),
        # Two names that lead to each other.
        ("import setup_b\ntask = setup_b.task\n", "@task"),
    ],
)
def test_another_queue_is_not_celery(tmp_path: Path, setup: str, decorator: str) -> None:
    files = {
        "setup_b.py": "import work\ntask = work.task\n",
        "work.py": f"{setup}\n{decorator}\ndef run():\n    pass\n",
        "views.py": "from work import run\ndef view():\n    run.delay()\n",
    }

    assert _jobs(tmp_path, files) == set()


def test_names_with_many_paths_to_each_other_are_read_once(tmp_path: Path) -> None:
    steps = "".join(
        f"if x:\n    task{i} = task{i - 1}\nelse:\n    task{i} = task{i - 2}\n"
        for i in range(2, 60)
    )
    files = {
        "queue_app.py": f"task0 = unknown_task\ntask1 = unknown_task\n{steps}",
        "work.py": "from queue_app import task59\n@task59\ndef run():\n    pass\n",
        "views.py": "from work import run\ndef view():\n    run.delay()\n",
    }

    assert _jobs(tmp_path, files) == set()


def test_a_module_of_the_repository_named_celery_is_not_the_package(tmp_path: Path) -> None:
    files = {
        "celery.py": "def shared_task(fn):\n    return fn\n",
        "work.py": "from celery import shared_task\n@shared_task\ndef run():\n    pass\n",
        "views.py": "from work import run\ndef view():\n    run.delay()\n",
    }

    assert _jobs(tmp_path, files) == set()


def test_a_signature_names_the_task_without_starting_it(tmp_path: Path) -> None:
    files = {
        "tasks.py": _TASKS,
        "views.py": (
            "from tasks import plain, send_email, sync\n"
            "def view():\n    chain(send_email.s(1), sync.si(), plain.s()).delay()\n"
        ),
    }

    assert _jobs(tmp_path, files, "references") == {
        ("views.py::view", "tasks.py::send_email"),
        ("views.py::view", "tasks.py::sync"),
    }


def test_one_edge_a_pair_and_a_call_wins(tmp_path: Path) -> None:
    files = {
        "tasks.py": _TASKS,
        "views.py": (
            "from tasks import send_email\n"
            "def both():\n    send_email(1)\n    send_email.delay(1)\n"
            "def twice():\n    register(send_email)\n    send_email.delay(1)\n"
            "    send_email.delay(2)\n"
            "send_email.delay(3)\n"
        ),
    }
    for rel, text in files.items():
        (tmp_path / rel).write_text(text)
    graph = build_repo_graph(tmp_path, [], collect_sources=True)[2].graph()
    into = {
        source: (attrs["edge_type"], attrs.get("call_lines"))
        for source, _, attrs in graph.in_edges("tasks.py::send_email", data=True)
        if source.startswith("views.py::")
    }

    assert into == {
        "views.py::both": ("calls", [3]),
        "views.py::twice": ("starts_job", [7, 8]),
        "views.py::__module__": ("starts_job", [9]),
    }
