"""Mission plugins: mission-specific behaviour that doesn't belong in must-tui itself.

A plugin is found by the name in the mission's `plugin` setting (config `missions.<name>.plugin`, or
`MUST_TUI_PLUGIN`), as an entry point in the `must_tui.plugins` group of an installed package, e.g. in its
`pyproject.toml`:

```toml
[project.entry-points."must_tui.plugins"]
plato = "pcot.must_tui_plugin:create_plugin"
```

The entry point is a callable (a function or a class) that takes a `PluginContext` and returns the plugin object.
Only the configured plugin is loaded, never all installed ones.

The plugin object is duck-typed: must-tui calls a hook only when the object has it, so a plugin doesn't need to
import must-tui, and new hooks can be added without breaking existing plugins. `MustTuiPlugin` documents the hooks.
A hook that raises is logged and switched off for the rest of the session, never crashing must-tui; must-tui then
behaves as without that hook.
"""

from __future__ import annotations

import importlib.metadata
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from egse.log import logger

from must_tui.profile import MissionProfile

PLUGIN_GROUP = "must_tui.plugins"
"""The entry-point group that plugins register in."""

PLUGIN_API_VERSION = 1
"""The version of the hooks below. A plugin may set `api_version`; one newer than this is not loaded."""


@dataclass(frozen=True)
class PluginContext:
    """What a plugin gets when it is created."""

    profile: MissionProfile
    """The mission it is loaded for (no credentials in its `repr()`)."""
    api_version: int = PLUGIN_API_VERSION
    """The `PLUGIN_API_VERSION` of this must-tui."""


@runtime_checkable
class MustTuiPlugin(Protocol):
    """The hooks a plugin can provide. Only for documentation and type checking: every hook is optional.

    - `name: str` — shown to the user (default: the entry point's name).
    - `api_version: int` — the `PLUGIN_API_VERSION` the plugin was written for (default 1).
    - `mib_fetchers() -> dict[str, MibFetcher]` — extra MIB source URL schemes, e.g. `{"sftp": fetch_sftp}`; see
      `must_tui.mib_source.MibFetcher`. Called once, when the plugin is loaded.
    - `parameter_description(mib_name, metadata, mib_info) -> str | None` — the description shown in brackets after
      a parameter's name in the parameter list (and searched), from its MUST metadata (`description`, ...) and its
      PCF fields (`mib_info`, empty when the MIB doesn't have it). `None` keeps must-tui's own choice (the MUST
      description, else the PCF description). Called for every parameter of the catalog, so keep it fast.
    - `parameter_groups(catalog, mib) -> dict[str, Iterable[str]]` — named groups of parameters (MIB names), offered
      in a selector above the parameter list, in this order. `catalog` maps the MIB names known to MUST to their
      metadata, `mib` the loaded PCF (MIB name → fields). Called on a worker thread (it may be slow) after every
      catalog or MIB (re)load. Names not in the catalog are ignored.
    """

    name: str


@dataclass
class LoadedPlugin:
    """A loaded plugin and the hooks that still work."""

    name: str
    """The plugin's `name`, else the entry point's name."""
    entry_point: str
    """The entry point's value (`module:callable`), for the user to see where the plugin comes from."""
    distribution: str | None
    """The installed package (`name version`) the entry point comes from, when known."""
    obj: Any = field(repr=False)
    """The plugin object."""
    disabled_hooks: set[str] = field(default_factory=set)
    """Hooks that raised once and are no longer called."""

    def has_hook(self, hook: str) -> bool:
        return hook not in self.disabled_hooks and callable(getattr(self.obj, hook, None))

    def call(self, hook: str, *args: Any, default: Any = None) -> Any:
        """Call `hook(*args)`; `default` when the plugin doesn't have it, or it raises (then it's switched off)."""

        if not self.has_hook(hook):
            return default
        try:
            return getattr(self.obj, hook)(*args)
        except Exception as exc:  # a plugin bug must not break must-tui
            self.disabled_hooks.add(hook)
            logger.error(f"Plugin {self.name}: hook {hook}() failed and is switched off: {exc!r}")
            return default


class PluginError(Exception):
    """The configured plugin can't be loaded; the message is meant for the user."""


def _entry_points() -> list[importlib.metadata.EntryPoint]:
    return list(importlib.metadata.entry_points(group=PLUGIN_GROUP))


def available_plugins() -> list[str]:
    """The names of the installed plugins."""

    return sorted({entry_point.name for entry_point in _entry_points()})


@dataclass(frozen=True)
class PluginInfo:
    """An installed plugin, as its entry point describes it (without importing it)."""

    name: str
    """The entry point's name: what a mission's `plugin` setting refers to."""
    entry_point: str
    """The entry point's value (`module:callable`)."""
    distribution: str | None
    """The installed package (`name version`) the entry point comes from, when known."""


def installed_plugins() -> list[PluginInfo]:
    """The installed plugins, sorted by name. Nothing is imported: listing them runs no plugin code."""

    plugins = []
    for entry_point in _entry_points():
        distribution = None
        if entry_point.dist is not None:
            distribution = f"{entry_point.dist.name} {entry_point.dist.version}"
        plugins.append(PluginInfo(entry_point.name, entry_point.value, distribution))
    return sorted(plugins, key=lambda info: (info.name, info.entry_point))


def format_plugin_list(plugins: list[PluginInfo], configured: str | None = None) -> str:
    """The plugin list as printed by `must-tui --list-plugins`; `configured` (a name) is marked."""

    if not plugins:
        return "No must-tui plugins are installed."
    width = max(len(info.name) for info in plugins)
    lines = []
    for info in plugins:
        source = info.entry_point + (f" ({info.distribution})" if info.distribution else "")
        marker = "  ← configured" if info.name == configured else ""
        lines.append(f"{info.name:<{width}}  {source}{marker}")
    return "\n".join(lines)


def load_plugin(profile: MissionProfile) -> LoadedPlugin | None:
    """Load `profile.plugin` (`None` when the mission has no plugin).

    Raises:
        PluginError: when it isn't installed, can't be imported or created, or needs a newer must-tui.
    """

    if not profile.plugin:
        return None
    matches = [entry_point for entry_point in _entry_points() if entry_point.name == profile.plugin]
    if not matches:
        installed = ", ".join(available_plugins()) or "none"
        raise PluginError(f"Plugin '{profile.plugin}' is not installed (installed plugins: {installed}).")
    entry_point = matches[0]
    if len(matches) > 1:
        logger.warning(f"Several plugins are named '{profile.plugin}'; using {entry_point.value}.")

    try:
        factory = entry_point.load()
        obj = factory(PluginContext(profile))
    except Exception as exc:
        raise PluginError(f"Plugin '{profile.plugin}' ({entry_point.value}) could not be loaded: {exc!r}") from exc

    api_version = getattr(obj, "api_version", 1)
    if not isinstance(api_version, int) or api_version > PLUGIN_API_VERSION:
        raise PluginError(
            f"Plugin '{profile.plugin}' needs plugin API version {api_version}; this must-tui has "
            f"{PLUGIN_API_VERSION}. Update must-tui."
        )

    distribution = None
    if entry_point.dist is not None:
        distribution = f"{entry_point.dist.name} {entry_point.dist.version}"
    name = getattr(obj, "name", None)
    plugin = LoadedPlugin(
        name=name if isinstance(name, str) and name else entry_point.name,
        entry_point=entry_point.value,
        distribution=distribution,
        obj=obj,
    )
    _register_mib_fetchers(plugin)
    logger.info(f"Loaded plugin {plugin.name} ({plugin.entry_point}).")
    return plugin


def _register_mib_fetchers(plugin: LoadedPlugin) -> None:
    from must_tui.mib_source import register_mib_fetcher

    fetchers = plugin.call("mib_fetchers", default={})
    if not isinstance(fetchers, dict):
        logger.error(f"Plugin {plugin.name}: mib_fetchers() must return a dict, not {type(fetchers).__name__}.")
        return
    for scheme, fetcher in fetchers.items():
        if isinstance(scheme, str) and callable(fetcher):
            register_mib_fetcher(scheme, fetcher)
        else:
            logger.error(f"Plugin {plugin.name}: ignoring MIB fetcher {scheme!r}: not a scheme and a callable.")


_ACTIVE: dict[str, tuple[LoadedPlugin | None, str | None]] = {}
"""Per mission name: the loaded plugin (or `None`) and the error message, see `activate_plugin()`."""


def activate_plugin(profile: MissionProfile) -> tuple[LoadedPlugin | None, str | None]:
    """Load the mission's plugin once per mission (also for the REPL helpers). Never raises.

    Returns:
        `(plugin, None)`, `(None, None)` without a plugin, or `(None, message)` when it can't be loaded.
    """

    key = f"{profile.name}:{profile.plugin}"
    if key not in _ACTIVE:
        try:
            _ACTIVE[key] = (load_plugin(profile), None)
        except PluginError as exc:
            logger.error(str(exc))
            _ACTIVE[key] = (None, str(exc))
    return _ACTIVE[key]


def parameter_groups_from_plugin(
    plugin: LoadedPlugin,
    catalog: dict[str, dict],
    mib: dict[str, dict],
) -> dict[str, frozenset[str]]:
    """Call the plugin's `parameter_groups` hook and check its result: `{name: frozenset(MIB names)}`, in its order.

    Invalid entries (a non-string name, members that aren't a collection of strings) are logged and left out; an
    invalid result as a whole, or a hook that raises, gives no groups.
    """

    groups = plugin.call("parameter_groups", catalog, mib, default={})
    if not isinstance(groups, dict):
        logger.error(f"Plugin {plugin.name}: parameter_groups() must return a dict, not {type(groups).__name__}.")
        return {}
    result: dict[str, frozenset[str]] = {}
    for name, members in groups.items():
        if not isinstance(name, str) or not name or isinstance(members, (str, bytes)):
            logger.error(f"Plugin {plugin.name}: ignoring parameter group {name!r}: not a name and a collection.")
            continue
        try:
            names = frozenset(members)
        except TypeError:
            logger.error(f"Plugin {plugin.name}: ignoring parameter group {name!r}: its members aren't a collection.")
            continue
        result[name] = frozenset(member for member in names if isinstance(member, str))
    return result
