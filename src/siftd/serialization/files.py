"""JSON for a conversation's files (``GET /api/v1/conversations/{id}/files``)."""

from __future__ import annotations

from typing import Any


def serialize_conversation_files(result: Any) -> dict[str, Any]:
    """``{id, files, shared, shared_status, coverage}``."""
    coverage = result.coverage
    return {
        "id": result.id,
        "files": [
            {"path": f.path, "basename": f.basename, "ops": dict(f.ops), "turns": list(f.turns),
             "first_at": f.first_at, "last_at": f.last_at}
            for f in result.files
        ],
        "shared": [
            {"id": s.id, "files": s.files, "paths": list(s.paths), "last_at": s.last_at}
            for s in result.shared
        ],
        "shared_status": result.shared_status,
        "coverage": None if coverage is None else {
            "harness": coverage.harness, "recorded": coverage.recorded, "note": coverage.note,
            **({} if coverage.recorded else {
                "shell_commands": coverage.shell_commands, "unnamed_file_calls": coverage.unnamed_file_calls,
            }),
        },
    }
