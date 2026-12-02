from types import SimpleNamespace

from siftd.output import painted_bridge as pb


class _Style:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def merge(self, other):
        return _Style(**(self.kwargs | getattr(other, "kwargs", {})))


def test_multiline_tool_result_indents_continuations_and_omits_blank_results(
    terminal_streams,
):
    from fakes.terminal import block_text

    from siftd.output.terminal import set_ascii_override
    from siftd.output.theme import domain_styles

    terminal_streams()
    for ascii_mode, ellipsis in ((True, "..."), (False, "…")):
        set_ascii_override(ascii_mode)
        emitter = pb.PaintedEmitter(domain_styles(), tool_chars=8, ascii_mode=ascii_mode)
        emitter.tool_output("blank", " \n \t ")
        assert block_text(emitter.result()) == ""

        emitter = pb.PaintedEmitter(domain_styles(), tool_chars=8, ascii_mode=ascii_mode)
        emitter.tool_output("result", "one\ntwo beyond budget")
        emitter.tool_output("result", "done")
        first, second, gap, third = [
            line.rstrip() for line in block_text(emitter.result()).splitlines()
        ]
        assert first.endswith("[result] one")
        assert second.endswith("two " + ellipsis)
        assert second.index("two") == first.index("one")
        assert gap == "" and third.endswith("[result] done")


def test_tool_content_title_count_suffix(monkeypatch):
    # No box now — the count rides the `→ name ×N` header line the collapsed
    # tool summary also uses; the input/result append beneath it.
    d = SimpleNamespace(
        _role_styles=_Style(),
        _tool_chars=0,
        _width=None,
        _pending=[],
        _ds=SimpleNamespace(tool_error=_Style(), tool_name=_Style(), separator=_Style()),
    )
    d._block_break = lambda: None
    d._set_kind = lambda *a, **k: None
    monkeypatch.setattr(pb, "_render_tool_content_lines", lambda *a, **k: [])
    monkeypatch.setattr(pb, "_line", lambda *parts: parts)  # capture header parts
    pb.PaintedEmitter.tool_content(d, "search", 2, None, None, None)
    header_text = "".join(text for text, _style in d._pending[0])
    assert "→ search ×2" in header_text
