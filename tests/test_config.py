"""Tests for config module."""

import argparse
import stat
from typing import Any, cast

import pytest
import tomlkit

from siftd import config as cfg
from siftd.cli._common import apply_config_defaults
from siftd.config import (
    _coerce_value,
    _ensure_parent_table,
    _get_parent_table,
    _is_bool_like,
    _is_int_like,
    _is_size_like,
    _is_str,
    _is_str_list,
    _iter_config_items,
    _match_schema,
    append_config_list,
    get_adapter_locations,
    get_config,
    get_ingestion_filter_binary,
    get_query_defaults,
    get_sync_remote,
    get_sync_remotes,
    get_sync_timeouts,
    load_config,
    parse_size_bytes,
    remove_config_list,
    remove_sync_remote,
    set_config,
    set_remote_auth,
    set_sync_remote,
    update_last_pull,
    update_last_push,
    update_last_sent,
)
from siftd.paths import db_path

_L = "adapters.claude_code.locations"  # frequently used key


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path / "siftd"


def _w(config_dir, text):
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.toml").write_text(text)


def _d(doc: object) -> dict[str, Any]:
    return cast(dict[str, Any], doc)


class TestParseSizeBytes:
    # SI/decimal prefixes (1 MB = 1_000_000 bytes) matching Caddy's convention.
    @pytest.mark.parametrize("value,expected", [
        ("500MB", 500_000_000),
        ("1GB", 1_000_000_000),
        ("2TB", 2_000_000_000_000),
        ("1024KB", 1_024_000),
        ("100", 100),
        ("0", 0),
        (1024, 1024),
        ("500 MB", 500_000_000),   # whitespace between number and suffix
        ("1b", 1),                 # lowercase suffix
        ("10mb", 10_000_000),
    ])
    def test_valid(self, value, expected):
        assert parse_size_bytes(value) == expected

    @pytest.mark.parametrize("value", ["", "abc", "500XB", "1.5GB", "-100MB", -1])
    def test_invalid_raises(self, value):
        with pytest.raises(ValueError):
            parse_size_bytes(value)

    @pytest.mark.parametrize("val,expected", [
        (500, True), ("500MB", True), ("1GB", True), ("100", True), (0, True),
        (-1, False), (-100, False),
        (True, False), (False, False), ("1.5GB", False), ("abc", False),
        (None, False), ([], False),
    ])
    def test_is_size_like(self, val, expected):
        assert _is_size_like(val) is expected

    def test_schema_entry_exists(self):
        entry = _match_schema("serve.request_max_body_size")
        assert entry is not None
        assert entry.default == "500MB"


class TestSchema:
    @pytest.mark.parametrize("val,expected", [("hello", True), (42, False), (None, False)])
    def test_is_str(self, val, expected):
        assert _is_str(val) is expected

    @pytest.mark.parametrize("val,expected", [
        (True, False), (False, False), (42, True), (0, True),
        ("42", True), ("-1", True), ("abc", False), (3.14, False), (None, False),
    ])
    def test_is_int_like(self, val, expected):
        assert _is_int_like(val) is expected

    @pytest.mark.parametrize("val,expected", [
        (True, True), (False, True), ("true", True), ("false", True),
        ("0", True), ("1", True), ("yes", True), ("no", True),
        (" True ", True), (" NO ", True), ("maybe", False), (42, False), (None, False),
    ])
    def test_is_bool_like(self, val, expected):
        assert _is_bool_like(val) is expected

    @pytest.mark.parametrize("val,expected", [
        (["a", "b"], True), ([], True), ([1, 2], False), ("x", False),
    ])
    def test_is_str_list(self, val, expected):
        assert _is_str_list(val) is expected

    @pytest.mark.parametrize(
        "key,typ",
        [("serve.host", "string"), ("serve.ui_dir", "string"), ("ui.theme", "string"), (_L, "list[string]")],
    )
    def test_match(self, key, typ):
        entry = _match_schema(key)
        assert entry is not None and entry.expected == typ

    def test_serve_defaults(self):
        serve_host = _match_schema("serve.host")
        auth_token = _match_schema("auth.token")
        assert serve_host is not None and serve_host.default == "127.0.0.1"
        assert auth_token is not None and auth_token.expected == "string"

    @pytest.mark.parametrize(
        "key,typ",
        [
            ("embed.backend", "string"),
            ("embed.api_key", "string"),
            ("embed.model", "string"),
            ("embed.model_path", "string"),
            ("embed.dimensions", "int"),
            ("embed.base_url", "string"),
            ("embed.auto_index", "bool"),
            ("embed.db_path", "string"),
            ("embed.query_prefix", "string"),
            ("embed.document_prefix", "string"),
        ],
    )
    def test_embed_schema_keys(self, key, typ):
        entry = _match_schema(key)
        assert entry is not None and entry.expected == typ

    def test_embed_auto_index_default(self):
        entry = _match_schema("embed.auto_index")
        assert entry is not None and entry.default == "true"

    def test_no_match(self):
        assert _match_schema("totally.unknown.deep.key") is None

    def test_iter_config_items(self):
        keys = [k for k, _ in _iter_config_items({"serve": {"host": "0.0.0.0"}})]
        assert "serve" in keys and "serve.host" in keys
        assert list(_iter_config_items("not a dict")) == []

    def test_config_reports_unknown_keys_and_wrong_types(self, config_dir, capsys):
        from siftd.cli import main

        _w(config_dir, 'unknown_key = "v"\n[query]\nlimit = "x"\n')
        assert main(["config"]) == 0
        out, err = capsys.readouterr()
        assert _d(tomlkit.parse(out))["query"]["limit"] == "x"
        assert "Unknown config key" in err and "unknown_key" in err
        assert "query.limit" in err and "expects int" in err

    def test_config_displays_clean_config_without_warnings(self, config_dir, capsys):
        from siftd.cli import main

        _w(config_dir, '[serve]\nhost = "0.0.0.0"\n')
        assert main(["config"]) == 0
        out, err = capsys.readouterr()
        assert _d(tomlkit.parse(out))["serve"]["host"] == "0.0.0.0"
        assert err == ""

    def test_config_accepts_its_own_sync_state_keys(self, config_dir, capsys):
        from siftd.cli import main

        set_sync_remote("box", "box.local", "/data/db")
        update_last_push("box", "2026-01-01T00:00:00Z", filter_signature="p")
        update_last_pull("box", "2026-03-21T12:00:00Z", filter_signature="q")
        update_last_sent("box", "2026-03-22T15:00:00Z", filter_signature="s")
        assert main(["config"]) == 0
        out, err = capsys.readouterr()
        assert _d(tomlkit.parse(out))["sync"]["remotes"]["box"] == {
            "host": "box.local",
            "path": "/data/db",
            "last_push": "2026-01-01T00:00:00Z", "last_push_filters": "p",
            "last_pull": "2026-03-21T12:00:00Z", "last_pull_filters": "q",
            "last_sent": "2026-03-22T15:00:00Z", "last_sent_filters": "s",
        }
        assert err == ""

    def test_get_schema_default(self):
        from siftd.config import get_schema_default

        assert get_schema_default("ui.theme") == "auto"
        assert get_schema_default("embed.backend") is None
        assert get_schema_default("totally.unknown.key") is None

    def test_ensure_parent(self):
        doc = tomlkit.document()
        _ensure_parent_table(doc, ["sync", "remotes", "leaf"])
        assert "remotes" in _d(doc)["sync"]
        with pytest.raises(ValueError, match="is not a table"):
            _ensure_parent_table(tomlkit.parse('search = "x"\n'), ["search", "f"])

    def test_get_parent(self):
        assert _get_parent_table(tomlkit.document(), ["a", "b", "c"]) is None
        doc = tomlkit.parse('[sync.remotes]\nbox = "str"\n')
        assert _get_parent_table(doc, ["sync", "remotes", "box", "leaf"]) is None


class TestConfigCRUD:
    def test_load(self, config_dir, caplog):
        assert len(load_config()) == 0
        _w(config_dir, '[serve]\nhost = "localhost"\n')
        assert _d(load_config())["serve"]["host"] == "localhost"
        _w(config_dir, "invalid [ toml")
        with caplog.at_level("WARNING", logger="siftd.config"):
            assert len(load_config()) == 0
        assert any("Invalid config file" in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize("key,expected", [
        ("serve.host", "localhost"), ("serve.nonexistent", None),
        ("nonexistent.key", None), ("serve", None), (_L, None),
    ])
    def test_get(self, config_dir, key, expected):
        _w(config_dir, '[adapters.claude_code]\nlocations = ["/a"]\n[serve]\nhost = "localhost"\n')
        assert get_config(key) == expected

    def test_set(self, config_dir):
        set_config("serve.host", "localhost")
        assert "localhost" in (config_dir / "config.toml").read_text()
        set_config("serve.host", "0.0.0.0")
        assert get_config("serve.host") == "0.0.0.0"

    def test_set_preserves_comments(self, config_dir):
        _w(config_dir, '# My config\n[serve]\nhost = "localhost"\n')
        set_config("query.limit", "20")
        content = (config_dir / "config.toml").read_text()
        assert "# My config" in content and "localhost" in content

    def test_set_accepts_the_ui_dir_serve_reads(self, config_dir):
        set_config("serve.ui_dir", "~/siftd-ui/dist")
        assert get_config("serve.ui_dir") == "~/siftd-ui/dist"

    @pytest.mark.parametrize("key,value,read_back", [
        ("serve.rate_limit_per_minute", "0", "0"),
        ("serve.allow_live_endpoints", "true", "True"),
        ("serve.trusted_proxies", "10.0.0.1,10.0.0.2", "10.0.0.1,10.0.0.2"),
    ])
    def test_set_accepts_the_serve_keys_serve_reads(self, config_dir, capsys, key, value, read_back):
        from siftd.cli import main

        set_config(key, value)
        # The string `siftd serve` and `_client_ip` read back through get_config.
        assert get_config(key) == read_back
        assert main(["config"]) == 0
        assert capsys.readouterr().err == ""  # declared: no unknown-key warning

    def test_set_rejects_unknown(self, config_dir):
        with pytest.raises(ValueError, match="Unknown config key"):
            set_config("search.limit", "20")

    def test_set_corrupt_recovery(self, config_dir):
        _w(config_dir, "invalid [ toml")
        set_config("serve.host", "localhost")
        assert get_config("serve.host") == "localhost"

    @pytest.mark.parametrize("val,expected", [
        ("true", True), ("TRUE", True), ("false", False), ("FALSE", False),
        ("verbose", "verbose"), ("20", "20"), ("yes", "yes"), ("", ""),
    ])
    def test_coerce(self, val, expected):
        assert _coerce_value(val) == expected

    def test_coercion_roundtrip(self, config_dir):
        set_config("ingestion.filter_binary", "false")
        assert _d(load_config())["ingestion"]["filter_binary"] is False
        set_config("ingestion.filter_binary", "true")
        assert _d(load_config())["ingestion"]["filter_binary"] is True
        set_config("serve.host", "localhost")
        assert isinstance(_d(load_config())["serve"]["host"], str)


class TestConfigListOps:
    def test_append_lifecycle(self, config_dir):
        assert append_config_list(_L, "/a") is True
        assert _d(load_config())["adapters"]["claude_code"]["locations"] == ["/a"]
        assert append_config_list(_L, "/a") is False  # dedup
        assert append_config_list(_L, "/b") is True
        assert "/b" in _d(load_config())["adapters"]["claude_code"]["locations"]

    def test_append_corrupt(self, config_dir):
        _w(config_dir, "invalid [ toml")
        assert append_config_list(_L, "/new") is True
        assert _d(load_config())["adapters"]["claude_code"]["locations"] == ["/new"]

    def test_remove_lifecycle(self, config_dir):
        _w(config_dir, '[adapters.claude_code]\nlocations = ["a", "b", "a"]\n')
        assert remove_config_list(_L, "a") is True
        assert _d(load_config())["adapters"]["claude_code"]["locations"] == ["b"]
        assert remove_config_list(_L, "b") is True
        assert _d(load_config())["adapters"]["claude_code"]["locations"] == []
        assert remove_config_list(_L, "b") is False

    @pytest.mark.parametrize("fn", [append_config_list, remove_config_list])
    def test_non_list_raises(self, config_dir, fn):
        _w(config_dir, '[serve]\nhost = "localhost"\n')
        with pytest.raises(ValueError):
            fn("serve.host", "x")

    @pytest.mark.parametrize("setup", [None, "invalid [ toml", "[search]\n", "[adapters.claude_code]\n"])
    def test_remove_returns_false(self, config_dir, setup):
        if setup is not None:
            _w(config_dir, setup)
        assert remove_config_list(_L, "x") is False


class TestDefaultsAndLookups:
    def test_query_defaults(self, config_dir):
        assert get_query_defaults() == {}
        _w(config_dir, "[query]\nlimit = 25\nchars = 300\ntool_chars = 80\n")
        assert get_query_defaults() == {"limit": 25, "chars": 300, "tool_chars": 80}
        _w(config_dir, '[query]\nlimit = "abc"\nchars = 200\n')
        assert "limit" not in get_query_defaults() and get_query_defaults()["chars"] == 200

    def test_tag_prefixes_defaults(self, config_dir):
        """No config file → built-in defaults are returned."""
        from siftd.config import DEFAULT_TAG_PREFIXES, get_tag_prefixes

        prefixes = get_tag_prefixes()
        for name, value in DEFAULT_TAG_PREFIXES.items():
            assert prefixes[name] == value

    def test_tag_prefixes_user_extends(self, config_dir):
        """User entries are merged on top of defaults."""
        from siftd.config import get_tag_prefixes

        _w(config_dir, '[tag_prefixes]\nmyproj = "myproj:"\n')
        prefixes = get_tag_prefixes()
        assert prefixes["myproj"] == "myproj:"
        # Defaults still present
        assert prefixes["research"] == "research:"

    def test_tag_prefixes_user_overrides_default(self, config_dir):
        """A user entry with the same name overrides the default value."""
        from siftd.config import get_tag_prefixes

        _w(config_dir, '[tag_prefixes]\nresearch = "rsrch:"\n')
        assert get_tag_prefixes()["research"] == "rsrch:"

    def test_tag_prefixes_skips_non_string_values(self, config_dir):
        """Non-string values in the user table are silently skipped."""
        from siftd.config import DEFAULT_TAG_PREFIXES, get_tag_prefixes

        _w(config_dir, '[tag_prefixes]\nbroken = 123\nok = "ok:"\n')
        prefixes = get_tag_prefixes()
        assert "broken" not in prefixes
        assert prefixes["ok"] == "ok:"
        # Defaults retained
        assert prefixes["research"] == DEFAULT_TAG_PREFIXES["research"]

    def test_adapter_locations(self, config_dir):
        assert get_adapter_locations("nonexistent") is None
        _w(config_dir, '[adapters.claude_code]\nlocations = ["~/.claude", "/other"]\n')
        assert get_adapter_locations("claude_code") == ["~/.claude", "/other"]
        assert get_adapter_locations("unknown") is None

    @pytest.mark.parametrize("toml", ['adapters = "x"\n', '[adapters]\nclaude_code = "x"\n'])
    def test_adapter_locations_type_guards(self, config_dir, toml):
        _w(config_dir, toml)
        assert get_adapter_locations("claude_code") is None

    def test_adapter_enabled_schema_match(self):
        entry = _match_schema("adapters.claude_code.enabled")
        assert entry is not None
        assert entry.expected == "bool"
        assert entry.default == "true"

    @pytest.mark.parametrize("toml,expected", [
        (None, True),  # default: enabled
        ("[adapters.claude_code]\nenabled = false\n", False),
        ("[adapters.claude_code]\nenabled = true\n", True),
        ('[adapters.claude_code]\nenabled = "false"\n', False),
        ('[adapters.claude_code]\nenabled = "no"\n', False),
        ('[adapters.claude_code]\nenabled = "0"\n', False),
        ('[adapters.claude_code]\nenabled = "yes"\n', True),
        ('adapters = "x"\n', True),          # malformed section: fail open
        ('[adapters]\nclaude_code = "x"\n', True),
    ])
    def test_adapter_enabled(self, config_dir, toml, expected):
        if toml is not None:
            _w(config_dir, toml)
        assert cfg.get_adapter_enabled("claude_code") is expected

    def test_adapter_enabled_unknown_name_defaults_true(self, config_dir):
        _w(config_dir, "[adapters.claude_code]\nenabled = false\n")
        assert cfg.get_adapter_enabled("no_such_adapter") is True

    def test_adapter_enabled_set_config_roundtrip(self, config_dir):
        set_config("adapters.aider.enabled", "false")
        assert cfg.get_adapter_enabled("aider") is False
        set_config("adapters.aider.enabled", "true")
        assert cfg.get_adapter_enabled("aider") is True

    @pytest.mark.parametrize("toml,expected", [
        (None, True),  # default
        ("[ingestion]\nfilter_binary = false\n", False),
        ("[ingestion]\nfilter_binary = true\n", True),
        ('[ingestion]\nfilter_binary = "false"\n', False),
        ('[ingestion]\nfilter_binary = "no"\n', False),
        ('[ingestion]\nfilter_binary = "0"\n', False),
        ('[ingestion]\nfilter_binary = "yes"\n', True),
    ])
    def test_ingestion_filter(self, config_dir, toml, expected):
        if toml is not None:
            _w(config_dir, toml)
        assert get_ingestion_filter_binary() is expected

    def test_db_path(self, config_dir, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        assert db_path().name == "siftd.db"
        _w(config_dir, '[db]\npath = "/tmp/custom.db"\n')
        assert str(db_path()) == "/tmp/custom.db"
        _w(config_dir, '[db]\npath = "~/my/siftd.db"\n')
        assert str(db_path()).endswith("my/siftd.db") and "~" not in str(db_path())

    def test_embeddings_db_path_override(self, config_dir, tmp_path, monkeypatch):
        from siftd.paths import embeddings_db_path

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        assert embeddings_db_path().name == "embeddings.db"
        _w(config_dir, '[embed]\ndb_path = "/tmp/custom-embed.db"\n')
        assert str(embeddings_db_path()) == "/tmp/custom-embed.db"
        _w(config_dir, '[embed]\ndb_path = "~/my/embed.db"\n')
        assert str(embeddings_db_path()).endswith("my/embed.db") and "~" not in str(embeddings_db_path())


class TestSyncRemotes:
    def test_lifecycle(self, config_dir):
        set_sync_remote("alcove", "alcove.local", "/data/siftd.db")
        r = get_sync_remotes()[0]
        assert (r["name"], r["host"], r["path"]) == ("alcove", "alcove.local", "/data/siftd.db")
        assert get_sync_remote("nonexistent") is None
        set_remote_auth("alcove", {"token": "abc"})
        assert get_sync_remotes()[0]["auth"] == {"token": "abc"}
        set_sync_remote("alcove", None, "/data/siftd.db")  # remove host
        alcove = get_sync_remote("alcove")
        assert alcove is not None and alcove["host"] is None
        assert remove_sync_remote("alcove") is True
        assert len(get_sync_remotes()) == 0
        # No host from start
        set_sync_remote("local", None, "/tmp/siftd.db")
        local = get_sync_remote("local")
        assert local is not None and local["host"] is None
        # Remove nonexistent name
        assert remove_sync_remote("nonexistent") is False

    def test_corrupt_recovery(self, config_dir):
        _w(config_dir, "invalid [ toml")
        set_sync_remote("fresh", "h", "/p")
        assert get_sync_remote("fresh") is not None

    @pytest.mark.parametrize("setup", [
        None, "invalid [ toml", '[serve]\nhost = "localhost"\n', "[sync]\n",
    ])
    def test_remove_error_paths(self, config_dir, setup):
        if setup is not None:
            _w(config_dir, setup)
        assert remove_sync_remote("x") is False

    @pytest.mark.parametrize("toml", [
        'sync = "x"\n', '[sync]\nremotes = "x"\n', '[sync.remotes]\nbad = "x"\n',
    ])
    def test_get_remotes_type_guards(self, config_dir, toml):
        _w(config_dir, toml)
        assert get_sync_remotes() == []

    def test_each_cursor_retains_its_filter_signature(self, config_dir):
        set_sync_remote("box", "box.local", "/data/db")
        update_last_push("box", "2026-01-01T00:00:00Z", filter_signature="p")
        update_last_pull("box", "2026-03-21T12:00:00Z", filter_signature="q")
        update_last_sent("box", "2026-03-22T15:00:00Z", filter_signature="s")
        remote = get_sync_remote("box")
        assert remote is not None
        assert remote["last_sent"] == "2026-03-22T15:00:00Z"
        assert (remote["last_push_filters"], remote["last_pull_filters"], remote["last_sent_filters"]) == ("p", "q", "s")
        assert remote["last_push"] == "2026-01-01T00:00:00Z"
        assert remote["last_pull"] == "2026-03-21T12:00:00Z"

    @pytest.mark.parametrize("fn_name", ["update_last_push", "update_last_pull", "update_last_sent"])
    @pytest.mark.parametrize("setup", [
        '[serve]\nhost = "localhost"\n', "[sync]\n", "invalid [ toml",
    ])
    def test_timestamp_error_paths(self, config_dir, fn_name, setup):
        _w(config_dir, setup)
        getattr(cfg, fn_name)("ghost", "ts")
        assert cfg.get_sync_remote("ghost") is None

    @pytest.mark.parametrize("fn_name", ["update_last_push", "update_last_pull", "update_last_sent"])
    def test_timestamp_unknown_remote(self, config_dir, fn_name):
        cfg.set_sync_remote("known", "h", "/p")
        getattr(cfg, fn_name)("unknown", "ts")
        assert cfg.get_sync_remote("unknown") is None


class TestSyncTimeouts:
    def test_hardcoded_defaults(self, config_dir):
        assert get_sync_timeouts() == (30, 600)

    def test_sync_global(self, config_dir):
        _w(config_dir, "[sync]\nconnect_timeout_s = 15\ncommand_timeout_s = 900\n")
        assert get_sync_timeouts() == (15, 900)

    def test_transport_overrides_global(self, config_dir):
        _w(config_dir, (
            "[sync]\nconnect_timeout_s = 15\ncommand_timeout_s = 900\n"
            "[sync.ssh]\nconnect_timeout_s = 20\ncommand_timeout_s = 1200\n"
        ))
        assert get_sync_timeouts(transport="ssh") == (20, 1200)
        # HTTP still uses sync global
        assert get_sync_timeouts(transport="http") == (15, 900)

    def test_per_remote_overrides_transport(self, config_dir):
        _w(config_dir, (
            "[sync.ssh]\nconnect_timeout_s = 20\ncommand_timeout_s = 300\n"
            "[sync.remotes.alcove]\ncommand_timeout_s = 900\n"
        ))
        # per-remote overrides transport for command, connect falls through
        assert get_sync_timeouts("alcove", "ssh") == (20, 900)

    def test_per_remote_transport_overrides_all(self, config_dir):
        _w(config_dir, (
            "[sync]\nconnect_timeout_s = 10\ncommand_timeout_s = 300\n"
            "[sync.ssh]\ncommand_timeout_s = 600\n"
            "[sync.remotes.alcove]\ncommand_timeout_s = 900\n"
            "[sync.remotes.alcove.ssh]\nconnect_timeout_s = 5\ncommand_timeout_s = 1800\n"
        ))
        assert get_sync_timeouts("alcove", "ssh") == (5, 1800)

    def test_partial_override(self, config_dir):
        _w(config_dir, "[sync.remotes.box.ssh]\ncommand_timeout_s = 120\n")
        # connect falls through all layers to hardcoded default
        assert get_sync_timeouts("box", "ssh") == (30, 120)

    def test_bad_values_ignored(self, config_dir):
        _w(config_dir, '[sync]\nconnect_timeout_s = "bad"\ncommand_timeout_s = 100\n')
        # bad connect falls through to hardcoded, command resolves normally
        assert get_sync_timeouts() == (30, 100)

    def test_nonexistent_remote(self, config_dir):
        _w(config_dir, "[sync.ssh]\ncommand_timeout_s = 400\n")
        assert get_sync_timeouts("nonexistent", "ssh") == (30, 400)


class TestCLIConfigIntegration:
    _Q = {"limit": 10, "chars": 200, "tool_chars": 120}

    def test_query_priority(self, config_dir):
        _w(config_dir, "[query]\nlimit = 25\nchars = 300\ntool_chars = 80\n")
        args = argparse.Namespace(limit=None, chars=None, tool_chars=None)
        apply_config_defaults(args, get_query_defaults, self._Q)
        assert (args.limit, args.chars, args.tool_chars) == (25, 300, 80)
        args = argparse.Namespace(limit=5, chars=None, tool_chars=None)
        apply_config_defaults(args, get_query_defaults, self._Q)
        assert args.limit == 5  # CLI wins
        _w(config_dir, "[search]\n")
        args = argparse.Namespace(limit=None, chars=None, tool_chars=None)
        apply_config_defaults(args, get_query_defaults, self._Q)
        assert (args.limit, args.chars, args.tool_chars) == (10, 200, 120)  # fallback

class TestConfigPermissions:
    def test_set_config_creates_file_with_0600(self, config_dir):
        set_config("serve.host", "localhost")
        path = config_dir / "config.toml"
        assert path.exists()
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o600

    def test_set_config_creates_dir_with_0700(self, config_dir):
        set_config("serve.host", "localhost")
        mode = stat.S_IMODE(config_dir.stat().st_mode)
        assert mode == 0o700

    def test_append_config_list_enforces_permissions(self, config_dir):
        append_config_list(_L, "/a")
        path = config_dir / "config.toml"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_sync_remote_write_enforces_permissions(self, config_dir):
        set_sync_remote("box", "box.local", "/data/db")
        path = config_dir / "config.toml"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_existing_file_gets_permissions_tightened(self, config_dir):
        """A config file written by an older siftd version gets hardened on next write."""
        _w(config_dir, '[serve]\nhost = "old"\n')
        path = config_dir / "config.toml"
        path.chmod(0o644)  # simulate lax permissions
        set_config("serve.host", "new")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
