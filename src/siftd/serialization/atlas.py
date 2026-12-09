"""JSON for the atlas survey sheet (``GET /api/v1/atlas``) and a conversation's related neighbours.

The points travel columnar (one array per field, aligned by index) because the
sheet carries every conversation: about 0.9 MB for 20,000 grains, against 1.25
MB as one object a point.
"""

from __future__ import annotations

from typing import Any


def serialize_atlas(atlas: Any) -> dict[str, Any]:
    """``{status, index, layout, points, clusters, unplaced}``; ``hint`` when there is something to run."""
    out: dict[str, Any] = {"status": atlas.status}
    if atlas.hint:
        out["hint"] = atlas.hint
    out["index"] = atlas.index
    out["layout"] = atlas.layout
    out["points"] = {
        "ids": atlas.ids,
        "x": atlas.x,
        "y": atlas.y,
        "cluster": atlas.cluster,
        "nn": atlas.nn,
    }
    out["clusters"] = [
        {
            "id": p.id,
            "size": p.size,
            "name": p.name,
            "terms": p.terms,
            "workspace": p.workspace,
            "harness": p.harness,
            "centre": p.centre,
            "exemplars": p.exemplars,
        }
        for p in atlas.places
    ]
    out["unplaced"] = {"count": len(atlas.unplaced), "ids": atlas.unplaced}
    return out


def serialize_related(related: Any) -> dict[str, Any]:
    """``{id, status, basis, index, related: [{id, score, kin}], dropped: {duplicate}}``."""
    return {
        "id": related.id,
        "status": related.status,
        "basis": related.basis,
        "index": related.index,
        "related": [{"id": r.id, "score": r.score, "kin": r.kin} for r in related.related],
        "dropped": {"duplicate": related.duplicates},
    }
