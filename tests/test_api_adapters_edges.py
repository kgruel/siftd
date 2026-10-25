from pathlib import Path
from types import SimpleNamespace

from siftd.api import adapters as api_adapters


def test_list_adapters_includes_entrypoint_plugins(monkeypatch):
    plugin = SimpleNamespace(name="entrypoint")
    monkeypatch.setattr("siftd.api.adapters.load_builtin_adapters", lambda: [])
    monkeypatch.setattr("siftd.api.adapters.load_dropin_adapters", lambda _p: [])
    monkeypatch.setattr("siftd.api.adapters.load_entrypoint_adapters", lambda: [plugin])
    monkeypatch.setattr(
        "siftd.api.adapters.plugin_to_adapter_info",
        lambda p: api_adapters.AdapterInfo(name=p.name, origin="entrypoint", locations=[]),
    )
    adapters = api_adapters.list_adapters(dropin_path=Path("/tmp"))
    assert len(adapters) == 1 and adapters[0].name == "entrypoint"


def test_list_adapters_reports_configured_locations(tmp_path, monkeypatch):
    config_dir = tmp_path / "config" / "siftd"
    config_dir.mkdir(parents=True)
    alternate = tmp_path / "alternate" / "chatgpt_web"
    (config_dir / "config.toml").write_text(
        f'[adapters.chatgpt_web]\nlocations = ["{alternate}"]\n'
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    adapters = api_adapters.list_adapters(dropin_path=tmp_path / "dropins")
    chatgpt = next(adapter for adapter in adapters if adapter.name == "chatgpt_web")
    assert chatgpt.locations == [str(alternate)]


def test_list_adapters_includes_mirror_inventory_and_unknown_pull_state(tmp_path, monkeypatch):
    """Web status counts local mirror files and leaves an unrun pull unknown."""
    from types import SimpleNamespace

    from siftd.plugin_discovery import PluginInfo

    data = tmp_path / "data"
    present = data / "siftd" / "mirror" / "web_present"
    present.mkdir(parents=True)
    (present / "one.json").write_text("{}")
    (present / "two.json").write_text("{}")
    (present / "ignored.txt").write_text("not a mirror snapshot")
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setattr("siftd.fetch.REGISTRY", {"web_present": object(), "web_absent": object()})
    monkeypatch.setattr(api_adapters, "get_adapter_settings", lambda: {})
    plugins = [
        PluginInfo(
            name=name,
            origin="builtin",
            module=SimpleNamespace(DEFAULT_LOCATIONS=[]),
            source_path=None,
            entrypoint=None,
        )
        for name in ("web_present", "web_absent", "local_adapter")
    ]
    monkeypatch.setattr(api_adapters, "load_builtin_adapters", lambda: plugins)
    monkeypatch.setattr(api_adapters, "load_dropin_adapters", lambda _p: [])
    monkeypatch.setattr(api_adapters, "load_entrypoint_adapters", lambda: [])

    adapters = {adapter.name: adapter for adapter in api_adapters.list_adapters()}

    assert (adapters["web_present"].mirror_present, adapters["web_present"].mirror_files) == (True, 2)
    assert (adapters["web_absent"].mirror_present, adapters["web_absent"].mirror_files) == (False, 0)
    assert adapters["local_adapter"].mirror_present is None
    assert all(adapter.last_pull is None for adapter in adapters.values())


def test_plugin_to_adapter_info_tier_default_and_explicit():
    from types import SimpleNamespace

    from siftd.plugin_discovery import PluginInfo

    bare = PluginInfo(
        name="x", origin="dropin", module=SimpleNamespace(DEFAULT_LOCATIONS=[]),
        source_path=None, entrypoint=None,
    )
    assert api_adapters.plugin_to_adapter_info(bare).tier == "contrib"

    tiered = PluginInfo(
        name="y", origin="builtin",
        module=SimpleNamespace(DEFAULT_LOCATIONS=[], SUPPORT_TIER="frozen"),
        source_path=None, entrypoint=None,
    )
    assert api_adapters.plugin_to_adapter_info(tiered).tier == "frozen"
