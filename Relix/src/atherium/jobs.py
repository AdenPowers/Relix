"""Bounded daemon work queues: network work never blocks Qt or app shutdown."""

from concurrent.futures import Future
from queue import Queue
from threading import Thread
from PySide6.QtCore import QObject, Signal


class DaemonPool:
    def __init__(self, count, name):
        self.queue = Queue()
        for index in range(count):
            Thread(target=self.work, name=name + "-" + str(index), daemon=True).start()

    def submit(self, function, *args):
        future = Future()
        self.queue.put((future, function, args))
        return future

    def work(self):
        while True:
            future, function, args = self.queue.get()
            try:
                if future.set_running_or_notify_cancel():
                    try:
                        future.set_result(function(*args))
                    except BaseException as error:
                        future.set_exception(error)
            finally:
                self.queue.task_done()


WORK_POOL = DaemonPool(3, "atherium-work")
HTTP_POOL = DaemonPool(4, "vael-media")


class Worker(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)

    def run(self, kind, function):
        def work():
            try:
                value = function()
            except Exception as error:
                try:
                    self.failed.emit(kind, str(error))
                except RuntimeError:
                    pass
            else:
                try:
                    self.completed.emit(kind, value)
                except RuntimeError:
                    pass

        return WORK_POOL.submit(work)
