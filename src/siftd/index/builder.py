"""Zero-caller compatibility stub kept only until the owner updates ``tests/architecture/test_test_shape.py``.

Deleting this file fails ``test_private_reach_detector_has_teeth`` (``test_test_shape.py:276,287-296``)
because that owner-owned gate test constructs a synthetic probe importing ``builder as b`` against
``TREE.modules``. All callers in ``src/`` and ``tests/`` now import ``rebuild``, ``update``, ``tagmut``,
and ``stamp`` directly; delete this file when updating the gate at merge.
"""

from __future__ import annotations

from siftd.index.rebuild import RebuildResult, rebuild_index
from siftd.index.schema import finalize_and_swap_index
from siftd.index.stamp import FOLD_VERSION
from siftd.index.tagmut import apply_tag_mutation
from siftd.index.update import update_index

__all__ = [
    "FOLD_VERSION",
    "RebuildResult",
    "apply_tag_mutation",
    "finalize_and_swap_index",
    "rebuild_index",
    "update_index",
]
