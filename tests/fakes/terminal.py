"""In-memory terminal and paint recorder for live rendering tests."""

import io
from threading import Event


class FakeTTY(io.StringIO):
    def __init__(self, encoding="utf-8"):
        super().__init__()
        self._encoding = encoding

    @property
    def encoding(self):
        return self._encoding

    def isatty(self) -> bool:
        return True


class PaintRecorder:
    def __init__(self, stream):
        self.renders = []
        self.painted = Event()
        self.finalized = "<unset>"
        self.clears = 0
        self.exited = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.exited = True

    def render(self, block):
        self.renders.append(block)
        self.painted.set()

    def clear(self):
        self.clears += 1

    def finalize(self, block=None):
        self.finalized = block


def block_text(block) -> str:
    from painted import print_block

    stream = io.StringIO()
    print_block(block, stream, use_ansi=False)
    return stream.getvalue()
