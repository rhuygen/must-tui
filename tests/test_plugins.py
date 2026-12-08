"""Mission plugins: finding and loading the configured plugin, its hooks, and how the app uses them."""

import asyncio
import datetime
import importlib.metadata
import textwrap

import pytest

import must_tui.plugins as plugins
from must_tui.mib_source import load_mib_async
from must_tui.plugins import PluginContext, PluginError, activate_plugin, available_plugins, load_plugin
from must_tui.profile import ConfigError, MibSourceSpec, MissionProfile, profile_from_config

PCF_LINE = "\t".join(["XYZ00001", "TEMP_A", "1", "degC"] + [""] * 19 + ["long description"]) + "\n"


def profile(plugin="demo", *sources) -> MissionProfile:
    return MissionProfile(
        name="ariel",
        data_provider="ARIEL",
        plugin=plugin,
        mib_sources=tuple(MibSourceSpec(source) for source in sources),
    )


@pytest.fixture
def install(monkeypatch, tmp_path, request):
    """Install plugin module source as an entry point: `install(name, source)`; the module is written to tmp_path."""

    entry_points = []
    monkeypatch.setattr(plugins, "_entry_points", lambda: list(entry_points))
    monkeypatch.syspath_prepend(str(tmp_path))

    def install_plugin(name: str, source: str, attribute: str = "create_plugin") -> None:
        module = f"plugin_{name}_{request.node.name}".replace("[", "_").replace("]", "_").replace("-", "_")
        (tmp_path / f"{module}.py").write_text(textwrap.dedent(source))
        entry_points.append(importlib.metadata.EntryPoint(name, f"{module}:{attribute}", plugins.PLUGIN_GROUP))

    return install_plugin


SIMPLE_PLUGIN = """
    class Plugin:
        name = "Demo plugin"

        def __init__(self, context):
            self.context = context

        def parameter_description(self, mib_name, metadata, mib_info):
            return f"demo {mib_name}" if mib_name.endswith("1") else None


    def create_plugin(context):
        return Plugin(context)
"""


# --- configuration ------------------------------------------------------------------------------------------------


def test_profile_reads_the_plugin_and_env_overrides_it(monkeypatch):
    config = {"missions": {"ariel": {"data_provider": "ARIEL", "plugin": "ariel"}}}
    assert profile_from_config(config).plugin == "ariel"
    monkeypatch.setenv("MUST_TUI_PLUGIN", "other")
    assert profile_from_config(config).plugin == "other"
    monkeypatch.setenv("MUST_TUI_PLUGIN", "")
    assert profile_from_config(config).plugin is None


def test_profile_without_plugin_and_legacy_top_level_plugin():
    assert profile_from_config({"missions": {"ariel": {"data_provider": "ARIEL"}}}).plugin is None
    assert profile_from_config({"plugin": "plato"}).plugin == "plato"


def test_profile_rejects_a_non_string_plugin():
    with pytest.raises(ConfigError, match="plugin"):
        profile_from_config({"missions": {"ariel": {"data_provider": "ARIEL", "plugin": 1}}})


# --- loading ------------------------------------------------------------------------------------------------------


def test_no_plugin_configured_loads_nothing(install):
    assert load_plugin(profile(None)) is None


def test_plugin_is_created_with_the_mission_context(install):
    install("demo", SIMPLE_PLUGIN)
    plugin = load_plugin(profile())

    assert plugin.name == "Demo plugin"
    assert plugin.entry_point.endswith(":create_plugin")
    assert isinstance(plugin.obj.context, PluginContext)
    assert plugin.obj.context.profile.name == "ariel"
    assert plugin.obj.context.api_version == plugins.PLUGIN_API_VERSION


def test_plugin_without_a_name_is_named_after_its_entry_point(install):
    install("demo", "def create_plugin(context):\n    return object()\n")
    assert load_plugin(profile()).name == "demo"


def test_only_the_configured_plugin_is_loaded(install):
    install("other", "raise RuntimeError('must not be imported')\n")
    install("demo", SIMPLE_PLUGIN)
    assert load_plugin(profile()).name == "Demo plugin"
    assert available_plugins() == ["demo", "other"]


def test_missing_plugin_lists_the_installed_ones(install):
    install("other", SIMPLE_PLUGIN)
    with pytest.raises(PluginError, match="'demo' is not installed.*other"):
        load_plugin(profile())


@pytest.mark.parametrize(
    "source",
    [
        "raise ImportError('no pcot here')\n",
        "def create_plugin(context):\n    raise ValueError('bad setup')\n",
    ],
)
def test_plugin_that_fails_to_import_or_create_is_a_plugin_error(install, source):
    install("demo", source)
    with pytest.raises(PluginError, match="could not be loaded"):
        load_plugin(profile())


def test_plugin_for_a_newer_api_is_refused(install):
    install("demo", "class P:\n    api_version = 99\n\ndef create_plugin(context):\n    return P()\n")
    with pytest.raises(PluginError, match="API version 99"):
        load_plugin(profile())


def test_activate_plugin_never_raises_and_loads_once(install):
    install("demo", "COUNT = []\ndef create_plugin(context):\n    COUNT.append(1)\n    return object()\n")
    first, error = activate_plugin(profile())
    second, _ = activate_plugin(profile())
    assert error is None and first is second  # created once: the factory makes a new object per call

    missing, message = activate_plugin(profile("absent"))
    assert missing is None
    assert "'absent' is not installed" in message


# --- hooks --------------------------------------------------------------------------------------------------------


def test_missing_hook_gives_the_default(install):
    install("demo", "def create_plugin(context):\n    return object()\n")
    plugin = load_plugin(profile())
    assert not plugin.has_hook("parameter_description")
    assert plugin.call("parameter_description", "X", {}, {}, default="dflt") == "dflt"


def test_a_failing_hook_is_switched_off(install):
    install(
        "demo",
        """
        class P:
            calls = 0

            def parameter_description(self, *args):
                P.calls += 1
                raise KeyError("boom")


        def create_plugin(context):
            return P()
        """,
    )
    plugin = load_plugin(profile())
    assert plugin.call("parameter_description", "X", {}, {}) is None
    assert plugin.call("parameter_description", "Y", {}, {}) is None
    assert plugin.obj.calls == 1
    assert "parameter_description" in plugin.disabled_hooks


def test_plugin_mib_fetcher_is_used_for_its_scheme(install, tmp_path):
    (tmp_path / "remote_pcf.dat").write_text(PCF_LINE)
    install(
        "demo",
        f"""
        from pathlib import Path


        class FetchResult:
            def __init__(self, content):
                self.content, self.etag, self.last_modified = content, None, None


        async def fetch_demo(source, cached_meta):
            return FetchResult(Path({str(tmp_path / "remote_pcf.dat")!r}).read_bytes())


        class P:
            def mib_fetchers(self):
                return {{"demo": fetch_demo}}


        def create_plugin(context):
            return P()
        """,
    )
    prof = profile("demo", "demo://host/pcf.dat")
    before = asyncio.run(load_mib_async(prof))
    assert "no support for 'demo://'" in before.warning

    activate_plugin(prof)
    after = asyncio.run(load_mib_async(prof))
    assert after.origin == "downloaded"
    assert list(after.pcf) == ["XYZ00001"]


# --- the app ------------------------------------------------------------------------------------------------------


def _run_app(monkeypatch, prof, check):
    from textual.widgets import Static

    import must_tui.must_app as must_app

    async def fake_login(**_kwargs):
        return must_app.MustContext(base_url="http://x", token="t", authenticated=True)

    async def fake_load_catalog(data_provider, ctx, force_refresh=False):
        return {"XYZ00001": {"description": "from MUST"}, "XYZ00002": {"description": "also MUST"}}

    fresh = datetime.datetime.now(datetime.timezone.utc)
    monkeypatch.setattr(must_app, "login", fake_login)
    monkeypatch.setattr(must_app, "load_parameter_catalog_async", fake_load_catalog)
    monkeypatch.setattr(must_app, "get_parameter_cache_updated_at", lambda data_provider=None: fresh)

    async def main():
        app = must_app.MUSTApp(profile=prof)
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append((message, kwargs.get("severity")))
        async with app.run_test(size=(140, 40)) as pilot:
            while not isinstance(app.screen, must_app.MainScreen):
                await pilot.pause(0.05)
            await pilot.pause()
            status = str(app.screen.query_one("#status-bar", Static)._Static__content)
            check(app, status, notifications)

    asyncio.run(main())


def test_app_uses_the_plugin_parameter_descriptions(monkeypatch, install):
    install("demo", SIMPLE_PLUGIN)

    def check(app, status, notifications):
        assert app.plugin.name == "Demo plugin"
        assert "XYZ00001 [demo XYZ00001]" in app.options  # from the plugin
        assert "XYZ00002 [also MUST]" in app.options  # the plugin returned None: must-tui's own choice
        assert "plugin: Demo plugin" in status
        assert notifications == []

    _run_app(monkeypatch, profile(), check)


def test_app_with_a_failing_description_hook_keeps_its_own_descriptions(monkeypatch, install):
    install(
        "demo",
        "class P:\n    def parameter_description(self, *a):\n        1 / 0\n\ndef create_plugin(c):\n    return P()\n",
    )

    def check(app, _status, _notifications):
        assert "XYZ00001 [from MUST]" in app.options
        assert "XYZ00002 [also MUST]" in app.options

    _run_app(monkeypatch, profile(), check)


def test_app_warns_when_the_plugin_is_not_installed(monkeypatch, install):
    def check(app, status, notifications):
        assert app.plugin is None
        assert "plugin: demo (not loaded)" in status
        assert any("'demo' is not installed" in text and severity == "warning" for text, severity in notifications)
        assert "XYZ00001 [from MUST]" in app.options  # otherwise the app works as without a plugin

    _run_app(monkeypatch, profile(), check)


def test_app_without_a_plugin_shows_none(monkeypatch, install):
    def check(app, status, _notifications):
        assert app.plugin is None
        assert "plugin" not in status

    _run_app(monkeypatch, profile(None), check)


# --- parameter groups ---------------------------------------------------------------------------------------------

GROUPS_PLUGIN = """
    class Plugin:
        name = "Groups"

        def parameter_groups(self, catalog, mib):
            return {
                "Ones": [name for name in catalog if name.endswith("1")],
                "Twos": {"XYZ00002", "NOT_IN_CATALOG"},
                "Empty": [],
            }


    def create_plugin(context):
        return Plugin()
"""


def test_parameter_groups_from_plugin_keeps_order_and_drops_invalid_entries(install):
    install(
        "demo",
        """
        class P:
            def parameter_groups(self, catalog, mib):
                return {"B": ["x", 3], "A": ("y",), 5: ["z"], "S": "not a collection", "N": None}


        def create_plugin(context):
            return P()
        """,
    )
    groups = plugins.parameter_groups_from_plugin(load_plugin(profile()), {}, {})
    assert list(groups) == ["B", "A"]
    assert groups == {"B": frozenset({"x"}), "A": frozenset({"y"})}


def test_parameter_groups_without_the_hook_or_with_a_bad_result_are_empty(install):
    source = "class P:\n    def parameter_groups(self, c, m):\n        return []\n\ncreate_plugin = lambda c: P()\n"
    install("demo", source)
    assert plugins.parameter_groups_from_plugin(load_plugin(profile()), {}, {}) == {}


def _run_app_with_groups(monkeypatch, prof, check, catalog=None):
    from textual.widgets import OptionList, Select, Static

    import must_tui.must_app as must_app

    catalog = catalog or {f"XYZ0000{i}": {"description": f"par {i}"} for i in range(1, 4)}

    async def fake_login(**_kwargs):
        return must_app.MustContext(base_url="http://x", token="t", authenticated=True)

    async def fake_load_catalog(data_provider, ctx, force_refresh=False):
        return catalog

    fresh = datetime.datetime.now(datetime.timezone.utc)
    monkeypatch.setattr(must_app, "login", fake_login)
    monkeypatch.setattr(must_app, "load_parameter_catalog_async", fake_load_catalog)
    monkeypatch.setattr(must_app, "get_parameter_cache_updated_at", lambda data_provider=None: fresh)

    async def main():
        app = must_app.MUSTApp(profile=prof)
        async with app.run_test(size=(160, 40)) as pilot:
            while not isinstance(app.screen, must_app.MainScreen):
                await pilot.pause(0.05)
            await app.workers.wait_for_complete()
            await pilot.pause()

            def status():
                return str(app.screen.query_one("#status-bar", Static)._Static__content)

            def shown():
                option_list = app.screen.query_one(OptionList)
                return [str(option_list.get_option_at_index(i).prompt) for i in range(option_list.option_count)]

            await check(app, pilot, app.screen.query_one("#parameter-group", Select), shown, status)

    asyncio.run(main())


def test_group_selector_filters_the_parameter_list(monkeypatch, install):
    install("demo", GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, status):
        assert select.display
        assert [str(prompt) for prompt, _value in select._options[1:]] == ["Ones (1)", "Twos (1)", "Empty (0)"]
        assert len(shown()) == 3 and "3 parameters" in status()

        select.value = "Twos"
        await pilot.pause()
        assert app.group == "Twos"
        assert shown() == ["XYZ00002 [par 2]"]
        assert "1 of 3 parameters in Twos" in status()

        select.clear()
        await pilot.pause()
        assert app.group is None
        assert len(shown()) == 3

    _run_app_with_groups(monkeypatch, profile(), check)


def test_search_works_within_the_selected_group(monkeypatch, install):
    from textual.widgets import Input

    install("demo", GROUPS_PLUGIN)
    catalog = {name: {"description": "temperature"} for name in ("XYZ00001", "XYZ00011", "XYZ00002")}

    async def check(app, pilot, select, shown, _status):
        select.value = "Ones"
        await pilot.pause()
        assert sorted(shown()) == ["XYZ00001 [temperature]", "XYZ00011 [temperature]"]

        async def search(text, expected):
            app.screen.query_one("#input-search", Input).value = text
            for _ in range(100):  # the search is debounced and runs in a worker
                await pilot.pause(0.05)
                if sorted(shown()) == expected:
                    break
            assert sorted(shown()) == expected

        await search("temp", ["XYZ00001 [temperature]", "XYZ00011 [temperature]"])  # not XYZ00002
        await search("00011", ["XYZ00011 [temperature]"])
        await search("0000", ["XYZ00001 [temperature]"])  # XYZ00002 would match too, but isn't in the group

    _run_app_with_groups(monkeypatch, profile(), check, catalog)


def test_group_selector_dropdown_is_not_styled_as_the_parameter_list(monkeypatch, install):
    """The dropdown (a SelectOverlay) is an OptionList too: a type rule for the parameter list shrank it to 7×2."""

    from textual.widgets import OptionList

    install("demo", GROUPS_PLUGIN)

    async def check(app, pilot, select, _shown, _status):
        select.focus()
        await pilot.press("enter")
        await pilot.pause()
        overlay = select.query_one("SelectOverlay")
        assert select.expanded
        assert overlay.region.width == select.region.width
        assert overlay.region.height >= 4  # three groups + "All parameters" (+ its border)
        assert app.screen.query_one("#parameter-list", OptionList).region.width > 0

    _run_app_with_groups(monkeypatch, profile(), check)


def test_group_selector_is_hidden_without_groups(monkeypatch, install):
    install("demo", SIMPLE_PLUGIN)  # a plugin without the parameter_groups hook

    async def check(app, _pilot, select, shown, _status):
        assert not select.display
        assert app.parameter_groups == {}
        assert len(shown()) == 3

    _run_app_with_groups(monkeypatch, profile(), check)


def test_a_selected_group_that_disappears_falls_back_to_all(monkeypatch, install):
    install("demo", GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, _status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append(message)
        select.value = "Ones"
        await pilot.pause()
        assert len(shown()) == 1

        app._set_parameter_groups({"Other": frozenset({"XYZ00003"})})
        await pilot.pause()
        assert app.group is None
        assert len(shown()) == 3
        assert any("'Ones' no longer exists" in message for message in notifications)

    _run_app_with_groups(monkeypatch, profile(), check)


def test_groups_are_recomputed_after_a_catalog_refresh_and_the_selection_kept(monkeypatch, install):
    install("demo", GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, _status):
        select.value = "Ones"
        await pilot.pause()
        app._apply_parameter_catalog({**app.pars_catalog, "XYZ00021": {"description": "new"}})
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.group == "Ones"
        assert sorted(shown()) == ["XYZ00001 [par 1]", "XYZ00021 [new]"]
        assert select.value == "Ones"

    _run_app_with_groups(monkeypatch, profile(), check)


# --- listing and switching plugins --------------------------------------------------------------------------------


def test_installed_plugins_lists_entry_points_without_importing_them(install):
    install("zeta", "raise ImportError('must not be imported')\n")
    install("alpha", SIMPLE_PLUGIN)
    infos = plugins.installed_plugins()
    assert [info.name for info in infos] == ["alpha", "zeta"]
    assert infos[0].entry_point.endswith(":create_plugin") and infos[0].distribution is None

    text = plugins.format_plugin_list(infos, configured="zeta")
    assert text.splitlines()[0].startswith("alpha  plugin_alpha_")
    assert text.splitlines()[1].endswith("← configured")
    assert plugins.format_plugin_list([]) == "No must-tui plugins are installed."


def test_list_plugins_marks_the_configured_plugin_and_reports_a_missing_one(monkeypatch, install):
    from must_tui.__main__ import list_plugins

    install("groups", GROUPS_PLUGIN)
    lines = []
    monkeypatch.setenv("MUST_TUI_PLUGIN", "groups")
    assert list_plugins(None, None, print_fn=lines.append) == 0
    assert lines[0].endswith("← configured")

    lines.clear()
    monkeypatch.setenv("MUST_TUI_PLUGIN", "missing")
    list_plugins(None, None, print_fn=lines.append)
    assert "← configured" not in lines[0]
    assert lines[1] == "The plugin 'missing' of mission 'plato' is not installed."


def test_plugin_dialog_switches_the_plugin_for_the_session(monkeypatch, install):
    from textual.widgets import OptionList

    from must_tui.dialogs import PluginDialog

    install("demo", SIMPLE_PLUGIN)
    install("groups", GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append(message)
        assert "XYZ00001 [demo XYZ00001]" in shown() and not select.display

        await pilot.press("f10")
        await pilot.pause()
        assert isinstance(app.screen, PluginDialog)
        options = app.screen.query_one("#opt-plugins", OptionList)
        assert [options.get_option_at_index(i).id for i in range(options.option_count)] == [
            "no-plugin",
            "plugin-demo",
            "plugin-groups",
        ]
        assert options.highlighted == 1  # the active plugin
        await pilot.press("down", "enter")
        for _ in range(100):
            await pilot.pause(0.02)
            if app.parameter_groups:
                break

        assert app.plugin is not None and app.plugin.name == "Groups"
        assert app.profile.plugin == "groups" and app._configured_plugin == "demo"
        assert "XYZ00001 [par 1]" in shown()  # the descriptions of the previous plugin are gone
        assert select.display and list(app.parameter_groups) == ["Ones", "Twos", "Empty"]
        assert "plugin: Groups" in status()
        assert "Plugin Groups is active until must-tui stops." in notifications

        select.value = "Ones"
        await pilot.pause()
        await pilot.press("f10")
        await pilot.pause()
        assert app.screen.query_one("#opt-plugins", OptionList).highlighted == 2
        await pilot.press("home", "enter")  # No plugin
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert app.plugin is None and app.profile.plugin is None
        assert app.group is None and app.parameter_groups == {} and not select.display
        assert len(shown()) == 3 and "plugin:" not in status()

    _run_app_with_groups(monkeypatch, profile(), check)


def test_switching_to_a_plugin_that_fails_keeps_the_current_one(monkeypatch, install):
    install("demo", SIMPLE_PLUGIN)
    install("broken", "def create_plugin(context):\n    raise RuntimeError('boom')\n")

    async def check(app, _pilot, _select, shown, _status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append((message, kwargs.get("severity")))
        assert await app.switch_plugin("broken") is False
        assert app.plugin is not None and app.profile.plugin == "demo"
        assert "XYZ00001 [demo XYZ00001]" in shown()
        assert any("boom" in message and severity == "error" for message, severity in notifications)

    _run_app_with_groups(monkeypatch, profile(), check)
