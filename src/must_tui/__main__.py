import argparse
import os
import sys
from pathlib import Path

from .config_init import offer_init_config, run_init_config
from .must_app import MUSTApp
from .profile import ConfigError, default_config_file

from textual import log


def main():
    parser = argparse.ArgumentParser(description="MUST TUI — terminal interface for MUST link.")
    parser.add_argument(
        "--config",
        metavar="PATH",
        type=Path,
        default=None,
        help="Path to the config JSON file (default: ~/.config/must-tui/config.json).",
    )
    parser.add_argument(
        "--mission",
        metavar="NAME",
        default=None,
        help="The mission from the config file's 'missions' to use (default: MUST_TUI_MISSION, the config's "
        "'default_mission', or its only mission).",
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="Create the config file (at --config, or the default location) by answering a few questions, then exit.",
    )
    args = parser.parse_args()

    config_file = args.config or default_config_file()
    if args.init_config:
        sys.exit(run_init_config(config_file))

    # Without a config file (and without credentials in the environment) the app can only start offline:
    # offer to create one, but only when someone is at the terminal to answer.
    if not config_file.exists() and not os.getenv("MUST_LINK_BASE_URL"):
        if sys.stdin.isatty() and sys.stdout.isatty():
            if not offer_init_config(config_file):
                sys.exit(1)
        else:
            print(f"must-tui: no config file at {config_file}; create one with: must-tui --init-config", file=sys.stderr)

    try:
        app = MUSTApp(config_file=args.config, mission=args.mission)
    except ConfigError as exc:
        sys.exit(f"must-tui: {exc}")

    app.log.info("Starting MUST TUI application...")
    app.run()
    app.log.info("MUST TUI application has stopped.")


if __name__ == "__main__":
    main()
