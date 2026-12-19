import logging
import logging.handlers
import multiprocessing
import os

import pytest

from ikabot.helpers.logging import SharedRotatingFileHandler

needs_fork = pytest.mark.skipif(
    not hasattr(os, "fork"), reason="a log renamed while open and forked tasks only happen on Linux and macOS"
)

MAX_BYTES = 2000
LINE = "x" * 100


@pytest.fixture
def log_path(tmp_path):
    return str(tmp_path / "ikabot.log")


def make_logger(path, name, backups=20):
    handler = SharedRotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=backups)
    logger = logging.getLogger(name)
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    return logger, handler


def rotated_files(path):
    folder, name = os.path.split(path)
    return [f for f in os.listdir(folder) if f.startswith(name + ".") and f.rsplit(".", 1)[1].isdigit()]


def read(path):
    with open(path) as f:
        return f.read().splitlines()


@needs_fork
def test_tasks_forked_from_the_menu_rotate_a_full_log_only_once(log_path):
    menu, handler = make_logger(log_path, "test_log_rotation.menu")
    menu.info("menu started")
    # other processes fill the log while the menu writes nothing
    with open(log_path, "a") as f:
        f.write(LINE * (MAX_BYTES // len(LINE) + 1) + "\n")

    for task in range(3):
        pid = os.fork()
        if pid == 0:
            try:
                menu.info("task %d", task)
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
    handler.close()

    assert len(rotated_files(log_path)) == 1
    assert read(log_path) == ["task 0", "task 1", "task 2"]


@needs_fork
def test_a_task_writes_to_the_current_log_after_another_process_rotates_it(log_path):
    task, handler = make_logger(log_path, "test_log_rotation.task")
    task.info("before")
    other = logging.handlers.RotatingFileHandler(log_path, maxBytes=MAX_BYTES, backupCount=20)
    other.doRollover()
    other.close()

    task.info("after")
    handler.close()

    assert len(rotated_files(log_path)) == 1
    assert read(log_path) == ["after"]


def _write_lines(path, name, count):
    logger, handler = make_logger(path, "test_log_rotation." + name, backups=100)
    for i in range(count):
        logger.info("%s %d %s", name, i, LINE)
    handler.close()


def test_several_processes_writing_at_once_lose_no_line(log_path):
    # spawn leaves no forkserver behind: one started here would keep this test's environment for later tests
    context = multiprocessing.get_context("spawn")
    processes = [context.Process(target=_write_lines, args=(log_path, "p%d" % n, 150)) for n in range(4)]
    for process in processes:
        process.start()
    for process in processes:
        process.join()

    files = [log_path] + [os.path.join(os.path.dirname(log_path), f) for f in rotated_files(log_path)]
    lines = [line for f in files for line in read(f)]
    assert sorted(lines) == sorted("p%d %d %s" % (n, i, LINE) for n in range(4) for i in range(150))
    assert max(os.path.getsize(f) for f in files) <= MAX_BYTES
