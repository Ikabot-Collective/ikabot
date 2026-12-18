import logging
import logging.handlers
import os

import pytest

from ikabot.helpers.logging import SharedRotatingFileHandler

pytestmark = pytest.mark.skipif(
    not hasattr(os, "fork"), reason="a log renamed while open and forked tasks only happen on Linux and macOS"
)

MAX_BYTES = 2000
LINE = "x" * 100


@pytest.fixture
def log_path(tmp_path):
    return str(tmp_path / "ikabot.log")


def make_logger(path, name):
    handler = SharedRotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=20)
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
