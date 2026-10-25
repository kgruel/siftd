"""Adapter discovery API."""

import stat
from dataclasses import dataclass
from pathlib import Path

from siftd.adapters import aider, claude_code, codex_cli
from siftd.adapters.registry import (
    load_builtin_adapters,
    load_dropin_adapters,
    load_entrypoint_adapters,
    wrap_adapter_paths,
)
from siftd.adapters.validation import DEFAULT_SUPPORT_TIER, support_tier
from siftd.config import adapter_locations, get_adapter_settings
from siftd.paths import adapters_dir
from siftd.plugin_discovery import PluginInfo

# Built-in adapters with their source modules (for copying)
_BUILTIN_ADAPTERS = {
    "aider": aider,
    "claude_code": claude_code,
    "codex_cli": codex_cli,
}


@dataclass
class AdapterInfo:
    """Extended adapter information for display/reporting.

    Extends PluginInfo with adapter-specific metadata like DEFAULT_LOCATIONS.
    """

    name: str
    origin: str  # "builtin", "dropin", "entrypoint"
    locations: list[str]
    source_path: str | None = None  # For drop-in, the .py file path
    entrypoint: str | None = None  # For entry points, the entry point name
    tier: str = DEFAULT_SUPPORT_TIER  # SUPPORT_TIER: "core", "contrib", or "frozen"
    mirror_present: bool | None = None
    mirror_files: int | None = None
    last_pull: str | None = None


def plugin_to_adapter_info(plugin: PluginInfo) -> AdapterInfo:
    """Convert a PluginInfo to an AdapterInfo with adapter-specific metadata.

    Args:
        plugin: Plugin information from the registry.

    Returns:
        AdapterInfo with locations extracted from the adapter module.
    """
    default_locations = getattr(plugin.module, "default_locations", None)
    locations = default_locations() if callable(default_locations) else getattr(plugin.module, "DEFAULT_LOCATIONS", [])
    return AdapterInfo(
        name=plugin.name,
        origin=plugin.origin,
        locations=locations,
        source_path=str(plugin.source_path) if plugin.source_path else None,
        entrypoint=plugin.entrypoint,
        tier=support_tier(plugin.module),
    )


def _mirror_status(name: str) -> tuple[bool | None, int | None]:
    """Return mirror directory presence and JSON snapshot count for web adapters."""
    from siftd.fetch import REGISTRY
    from siftd.paths import data_dir

    if name not in REGISTRY:
        return None, None

    mirror = data_dir() / "mirror" / name
    try:
        mode = mirror.stat().st_mode
    except FileNotFoundError:
        return False, 0
    except OSError:
        return None, None
    if not stat.S_ISDIR(mode):
        return False, 0
    try:
        count = sum(path.suffix == ".json" and path.is_file() for path in mirror.iterdir())
    except OSError:
        return True, None
    return True, count


def list_adapters(*, dropin_path: Path | None = None) -> list[AdapterInfo]:
    """List all discovered adapters from all sources.

    Unlike load_all_adapters(), this function:
    - Returns metadata instead of modules
    - Does NOT deduplicate (shows all sources)
    - Includes adapter-specific info like DEFAULT_LOCATIONS

    Args:
        dropin_path: Custom drop-in directory. Uses default if not specified.

    Returns:
        List of AdapterInfo for all discovered adapters.
    """
    if dropin_path is None:
        dropin_path = adapters_dir()

    result: list[AdapterInfo] = []
    settings = get_adapter_settings()

    def append_plugins(plugins: list[PluginInfo]) -> None:
        for plugin in plugins:
            locations = adapter_locations(settings.get(plugin.name, {}))
            if locations:
                plugin.module = wrap_adapter_paths(plugin.module, locations)
            info = plugin_to_adapter_info(plugin)
            info.mirror_present, info.mirror_files = _mirror_status(plugin.name)
            # Pull is not implemented yet; None is deliberate, not a fabricated
            # timestamp. A later acquisition slice can populate it from real state.
            info.last_pull = None
            result.append(info)

    # Keep the source groups separate: adapter reporting includes duplicate names.
    append_plugins(load_builtin_adapters())
    append_plugins(load_dropin_adapters(dropin_path))
    append_plugins(load_entrypoint_adapters())

    return result


def list_builtin_adapters() -> list[str]:
    """Return names of built-in adapters (for copy command).

    Returns:
        List of adapter names that can be copied.
    """
    return list(_BUILTIN_ADAPTERS.keys())
