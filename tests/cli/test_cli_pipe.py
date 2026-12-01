"""Exercise the CLI's real EPIPE and interruption backstops."""

import os
import subprocess
import sys

import pytest

_RUN_MAIN = "from siftd.cli import main; import sys; sys.exit(main(sys.argv[1:]))"


@pytest.mark.parametrize("argv", [[], ["--help"], ["--version"], ["query"]])
def test_closed_stdout_pipe_exits_quietly(argv, test_db):
    # A pipe whose reader already exited makes EPIPE deterministic, even for
    # outputs smaller than the pipe buffer or flushed only at process exit.
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(
            [sys.executable, "-c", _RUN_MAIN, "--db", str(test_db), *argv],
            stdout=writer, stderr=subprocess.PIPE, timeout=10,
        )
    finally:
        os.close(writer)
    assert result.returncode == 141
    assert b"BrokenPipeError" not in result.stderr
    assert b"Exception ignored" not in result.stderr
    assert b"Traceback" not in result.stderr


class TestInterruptBackstop:
    """P5: Ctrl+C leaves one line behind, on stderr, with exit 130.

    In-process: ``main`` catches ``KeyboardInterrupt`` from the handler, so a
    command that raises it exercises the same path a real SIGINT takes.
    """

    def test_interrupt_reports_and_exits_130(self, monkeypatch, capsys):
        from siftd.cli import main

        def boom(_args):
            raise KeyboardInterrupt

        monkeypatch.setattr("siftd.cli.data.cmd_doctor", boom)
        rc = main(["doctor"])
        out, err = capsys.readouterr()
        assert rc == 130  # 128 + SIGINT
        assert "Interrupted." in err
        assert out == ""  # never on the answer stream

    def test_a_commands_resume_hint_rides_the_interrupt_line(self, monkeypatch, capsys):
        from siftd.cli import main
        from siftd.output import status

        def boom(_args):
            with status.interrupt_hint(lambda: "Re-run 'siftd db push box' to continue"):
                raise KeyboardInterrupt

        monkeypatch.setattr("siftd.cli.data.cmd_doctor", boom)
        assert main(["doctor"]) == 130
        assert "Re-run 'siftd db push box' to continue" in capsys.readouterr().err
