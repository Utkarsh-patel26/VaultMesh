"""The window may be there before the engine is."""

import threading

from vaultmesh import desktop


class Slow:
    """A runtime whose engine is not there yet."""

    def __init__(self):
        self.engine, self.loop, self.ready, self.said, self.told = None, self, threading.Event(), [], threading.Event()

    def wait(self):
        assert self.ready.wait(5)

    def call_soon_threadsafe(self, fn, *args):
        fn(*args)

    def log(self, text, error=False):
        self.said.append(text)
        self.told.set()


def test_no_tray_before_the_engine_is_there():
    rt = Slow()
    desktop._no_tray(rt, "the desktop does not offer one")  # raised here, which ended the whole program on Linux
    assert not rt.said
    rt.engine = rt
    rt.ready.set()
    assert rt.told.wait(5) and "No tray icon here" in rt.said[0]
