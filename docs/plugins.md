# Mission plugins

must-tui itself knows nothing about a particular mission. Mission-specific behaviour lives in a **plugin**: a small
Python object in a package of its own (for PLATO, for example, in `plato-pcot-scripts`). A mission in the config file
names its plugin:

```json
"missions": {
	"plato": {"data_provider": "PLATO", "plugin": "plato"}
}
```

`MUST_TUI_PLUGIN` overrides it (set it to an empty value for no plugin). Only the configured plugin is loaded. When it
isn't installed or fails to load, must-tui shows a warning and works as without a plugin; the status bar shows
`plugin: <name>`, or `plugin: <name> (not loaded)`.

## Finding and switching plugins

`must-tui --list-plugins` prints the installed plugins (name, entry point and package), marks the one configured for
the mission (`--mission` and `--config` apply), and exits. Listing doesn't import the plugins.

In the app, `F10` shows the same list, with "No plugin" and the active plugin marked. Picking another one switches
to it until must-tui stops: the parameter descriptions and groups are rebuilt, and the group selector goes back to
all parameters. The config file is never changed; to keep the plugin, set `"plugin"` in the mission (or
`MUST_TUI_PLUGIN`). When the chosen plugin can't be loaded, the current one stays and the error is shown. A MIB
source type that the new plugin adds (`mib_fetchers`) is used from the next MIB refresh (`F5`) on; source types of
the previous plugin stay registered until must-tui stops.

## The generic plugin

must-tui comes with one optional plugin, `generic`, for any mission with a MIB. It groups the parameters by
generic SCOS-2000 PCF fields: "Not in the MIB" (parameters MUST knows but the MIB doesn't describe), "Numeric",
"Status" and "Text" (`PCF_CATEG`), "Synthetic" (`PCF_NATUR` D, H or S), and "Subsystem <id>" (`PCF_SUBSYS`).
Try it with:

```bash
MUST_TUI_PLUGIN=generic must-tui
```

or `"plugin": "generic"` in a mission of the config file. A mission has one plugin; a mission plugin that wants
these groups too can subclass `must_tui.generic_plugin.GenericPlugin` (and add to its `parameter_groups()`). Its
source is also a starting point for a mission plugin.

## Writing a plugin

A plugin package registers a function (or class) in the `must_tui.plugins` entry-point group, in its
`pyproject.toml`:

```toml
[project.entry-points."must_tui.plugins"]
plato = "pcot.must_tui_plugin:create_plugin"
```

The name on the left (`plato`) is what the config's `plugin` refers to. must-tui calls `create_plugin(context)` once,
when the mission starts; `context.profile` is the mission's profile (its name, data provider and MIB sources) and
`context.api_version` the plugin API version of this must-tui.

```python
class PlatoPlugin:
    name = "PLATO"  # shown in the status bar
    api_version = 1  # the plugin API version this plugin was written for

    def __init__(self, context):
        self.profile = context.profile

    def parameter_description(self, mib_name, metadata, mib_info):
        """The description shown after the parameter name in the list, or None for must-tui's own."""
        # e.g. prefer the MIB's long description over MUST's
        return mib_info.get("description_2") or None


def create_plugin(context):
    return PlatoPlugin(context)
```

The plugin doesn't need to import must-tui: every hook is optional, and must-tui only calls the ones the plugin has.
A hook that raises an exception is logged and not called again in that session.

## Hooks

| Hook | Called | Purpose |
|---|---|---|
| `name` | at load | The name shown to the user (default: the entry-point name). |
| `api_version` | at load | The plugin API version it needs (default 1). A newer one than must-tui's is not loaded. |
| `mib_fetchers()` | at load | Extra MIB source types: `{"sftp": fetch}`. `fetch(source, cached_meta)` is an `async` function returning an object with `content` (bytes, or `None` when the cached copy is still current), `etag` and `last_modified`; see `must_tui.mib_source.MibFetcher`. The downloaded file is cached like an `https://` source. |
| `parameter_description(mib_name, metadata, mib_info)` | per parameter, whenever the catalog or the MIB is (re)loaded | The description shown in brackets after the name in the parameter list (and searched). `metadata` is the parameter's MUST metadata, `mib_info` its PCF fields (empty when the MIB doesn't have it). Return `None` to keep must-tui's own choice. Called for every parameter, so keep it fast. |

| `parameter_groups(catalog, mib)` | after every catalog or MIB (re)load, on a worker thread | Named groups of parameters, offered in a selector next to the search field: `{"Camera N1": ["NC01A001", …], …}`, shown in this order. `catalog` maps the MIB names known to MUST to their metadata, `mib` the loaded PCF (MIB name → fields). Members are MIB names; names that aren't in the catalog are ignored, and the selector shows per group how many are. An invalid group is logged and left out. |

### Parameter groups

When the plugin returns groups, a selector appears to the right of the Regex checkbox. Choosing a group limits the
parameter list, and the search, to that group; "All parameters" shows everything again, and the status bar shows
`<n> of <total> parameters in <group>`. When the groups are recomputed (after `F5`/`Ctrl+R`, or a background
MIB refresh) and the selected group no longer exists, the list goes back to all parameters.

```python
import collections

class PlatoPlugin:
    def parameter_groups(self, catalog, mib):
        groups = collections.defaultdict(list)
        for name in catalog:
            subsystem = mib.get(name, {}).get("subsys")
            if subsystem:
                groups[f"Subsystem {subsystem}"].append(name)
        return dict(sorted(groups.items()))
```

More hooks (extra keys and commands, derived parameters) will follow; the API version goes up when a plugin using
one would misbehave on an older must-tui.
