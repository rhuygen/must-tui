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

More hooks (parameter groups, extra keys and commands, derived parameters) will follow; the API version goes up when
one is added.
