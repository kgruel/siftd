"""Adapter registry: discovers built-in, drop-in, and entry point adapters."""

from pathlib import Path

from siftd.adapters import (
    aider,
    antigravity_cli,
    chatgpt_web,
    claude_code,
    claude_web,
    codex_cli,
    copilot_cli,
    gemini_web,
    opencode,
    pi_agent,
    vscode,
)
from siftd.adapters.contract import adapt
from siftd.adapters.validation import validate_adapter
from siftd.plugin_discovery import PluginInfo, load_all_extensions, load_dropin_modules, load_entrypoint_modules

# Re-export for backwards compatibility (deprecated, use siftd.adapters.validation)
_validate_adapter = validate_adapter


def _adapted(plugins: list[PluginInfo]) -> list[PluginInfo]:
    """Give each loaded adapter that decodes the interface the framework derives for it."""
    for plugin in plugins:
        plugin.module = adapt(plugin.module)
    return plugins


def load_builtin_adapters() -> list[PluginInfo]:
    """Return the built-in adapters as PluginInfo (modules that decode, wrapped; see ``contract.adapt``)."""
    builtins = [
        aider,
        antigravity_cli,
        claude_code,
        chatgpt_web,
        claude_web,
        gemini_web,
        codex_cli,
        copilot_cli,
            opencode,
        pi_agent,
        vscode,
    ]
    return [
        PluginInfo(
            name=getattr(m, "NAME", m.__name__.split(".")[-1]),
            origin="builtin",
            module=adapt(m),
        )
        for m in builtins
    ]


def declared_tool_aliases(plugins: list[PluginInfo]) -> dict[str, dict[str, str]]:
    """Harness name -> its adapter's ``TOOL_ALIASES`` (raw name -> canonical tool)."""
    return {p.name: dict(getattr(p.module, "TOOL_ALIASES", None) or {}) for p in plugins}


def load_dropin_adapters(
    path: Path,
    *,
    failures_out: list[tuple[Path, str]] | None = None,
) -> list[PluginInfo]:
    """Scan a directory for .py adapter files, import and validate them."""
    return _adapted(
        load_dropin_modules(
            path,
            module_name_prefix="siftd_dropin_adapter_",
            validate=_validate_adapter,
            get_name=lambda m: getattr(m, "NAME", "unknown"),
            failures_out=failures_out,
        )
    )


def load_entrypoint_adapters() -> list[PluginInfo]:
    """Discover adapters registered via the 'siftd.adapters' entry point group."""
    return _adapted(
        load_entrypoint_modules(
            group="siftd.adapters",
            validate=_validate_adapter,
            get_name=lambda m: getattr(m, "NAME", "unknown"),
        )
    )


class _AdapterPathOverride:
    """Wrapper that overrides an adapter's DEFAULT_LOCATIONS."""

    def __init__(self, adapter, paths: list[str]):
        self._adapter = adapter
        self._paths = paths

    def __getattr__(self, name):
        if name == "DEFAULT_LOCATIONS":
            return self._paths
        return getattr(self._adapter, name)

    def _is_under_override(self, source) -> bool:
        source_path = Path(source.location).expanduser().resolve(strict=False)
        for base in self._paths:
            base_path = Path(base).expanduser().resolve(strict=False)
            try:
                source_path.relative_to(base_path)
                return True
            except ValueError:
                continue
        return False

    def default_locations(self):
        """Return configured roots instead of forwarding lazy defaults."""
        return self._paths

    def can_handle(self, source):
        """Constrain can_handle() to configured override roots."""
        if not self._is_under_override(source):
            return False
        return self._adapter.can_handle(source)

    def discover(self, locations=None):
        """Discover using overridden paths, delegating to the adapter."""
        return self._adapter.discover(locations=self._paths)


def wrap_adapter_paths(adapter, paths: list[str]):
    """Create an adapter wrapper with custom discovery paths.

    The adapter is adapted first (``contract.adapt``: a no-op for anything that is
    not a bare decoding module), because the override forwards every other
    attribute to what it wraps: wrapping a bare version-2 module would hide the
    ``parse``/``assemble`` the framework derives for it.

    Args:
        adapter: An adapter module, or an adapter already adapted.
        paths: List of directory paths to use instead of DEFAULT_LOCATIONS.

    Returns:
        Wrapped adapter that discovers from the given paths.
    """
    return _AdapterPathOverride(adapt(adapter), paths)


def load_all_adapters(
    dropin_path: Path | None = None,
    *,
    failures_out: list[tuple[Path, str]] | None = None,
    disabled_out: list[str] | None = None,
) -> list[PluginInfo]:
    """Load adapters from all sources, deduplicated by NAME.

    Priority: drop-in > entry point > built-in (drop-ins can override built-ins).
    Adapters disabled via config ([adapters.<name>] enabled = false) are
    filtered out here — the single assembly point all consumers (ingest, peek,
    doctor) share — and their names are appended to ``disabled_out`` so callers
    can surface the skip instead of staying silent.

    Returns:
        List of PluginInfo for all discovered, enabled adapters, deduplicated by name.
    """
    from siftd.paths import adapters_dir

    if dropin_path is None:
        dropin_path = adapters_dir()

    result = load_all_extensions(
        builtins=load_builtin_adapters(),
        dropin_path=dropin_path,
        dropin_prefix="siftd_dropin_adapter_",
        entrypoint_group="siftd.adapters",
        validate=_validate_adapter,
        get_name=lambda m: getattr(m, "NAME", "unknown"),
        failures_out=failures_out,
    )
    _adapted(result)

    # Apply adapter-specific config: disable knob, then location overrides.
    # One config read for the whole loop — the per-name accessors would
    # re-read and re-parse config.toml once per adapter.
    from siftd.config import adapter_enabled, adapter_locations, get_adapter_settings

    settings = get_adapter_settings()
    enabled: list[PluginInfo] = []
    for plugin in result:
        plugin_settings = settings.get(plugin.name, {})
        if not adapter_enabled(plugin_settings):
            if disabled_out is not None:
                disabled_out.append(plugin.name)
            continue
        locations = adapter_locations(plugin_settings)
        if locations:
            plugin.module = wrap_adapter_paths(plugin.module, locations)
        enabled.append(plugin)

    return enabled
