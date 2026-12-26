"""Run the home stack by hand: ``python -m pebbo.homestack <command>``.

The home stack is in preparation and not available: install, start, restart and restore do
nothing. A stack from earlier can be checked, stopped and, once it is stopped, archived. Exit
code 0 means done, 1 a problem that is explained, 2 a wrong command line, 3 a command that is not
available yet. No command prints a password or a token.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from pebbo.homestack import layout
from pebbo.homestack.stack import LOGIN_FILE, OFFLINE, HomeStack, HomeStackError, NotReleased

NOT_AVAILABLE = 3


def _arguments(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m pebbo.homestack", description=__doc__)
    parser.add_argument("--data-dir", type=Path, help="Pebbo's data directory (default: the usual one)")
    parser.add_argument("--port", type=int, default=layout.HOME_ASSISTANT_PORT, help="Home Assistant's port")
    parser.add_argument("--page-port", type=int, default=layout.PAGE_PORT, help="The local page's port")
    parser.add_argument("--timezone", default="Europe/Zurich")
    parser.add_argument("--language", default="de", help="Language of the Home Assistant account")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan", help="Show what install would do (not available)")
    commands.add_parser("install", help="Not available in this version")
    commands.add_parser("check", help="Check an installed stack").add_argument("--json", action="store_true")
    commands.add_parser("start", help="Not available in this version")
    commands.add_parser("stop", help="Stop the stack. Data stays")
    commands.add_parser("restart", help="Not available in this version")
    commands.add_parser("status", help="List the containers")
    commands.add_parser("snapshot", help="Archive the data of a stopped stack")
    commands.add_parser("snapshots", help="List the snapshots")
    commands.add_parser("restore", help="Not available in this version").add_argument("name")
    commands.add_parser("render", help="Write the stack's files to a directory").add_argument(
        "directory", type=Path
    )
    return parser.parse_args(arguments)


def _run(options: argparse.Namespace) -> int:
    from pebbo.store import default_data_dir

    data_dir: Path = options.data_dir or default_data_dir()
    settings = layout.Settings(port=options.port, page_port=options.page_port, timezone=options.timezone)
    stack = HomeStack(settings, language=options.language)
    command = options.command
    if command == "render":
        print("\n".join(layout.render(options.directory, settings)))
    elif command == "plan":
        print("\n".join(stack.plan(data_dir)) or "Nothing to do.")
    elif command == "install":
        connection = stack.install(data_dir)
        print(f"Home Assistant is ready. Pebbo reaches it at {connection.url}.")
        print(OFFLINE)
        print(f"Then open {stack.page_url} in a browser on this computer.")
        print(f"Your first sign-in is in {layout.stack_directory(data_dir) / layout.SECRETS / LOGIN_FILE}.")
    elif command == "check":
        checks = stack.check(data_dir)
        if options.json:
            print(json.dumps([asdict(check) for check in checks], indent=2))
        else:
            for check in checks:
                print(f"[{check.status}] {check.id}: {check.message}")
                if check.fix:
                    print(f"    Fix: {check.fix}")
            if not checks:
                print("The home stack is not installed here.")
        return 1 if any(check.status == "error" for check in checks) else 0
    elif command == "status":
        if work := stack.at_work(data_dir):
            print(work)
        for service in stack.status(data_dir):
            print(f"{service.name}: {service.state} {service.health}".rstrip())
    elif command == "snapshot":
        print(stack.snapshot(data_dir))
    elif command == "snapshots":
        print("\n".join(stack.snapshots(data_dir)))
    elif command == "restore":
        stack.restore(data_dir, options.name)
    else:
        getattr(stack, command)(data_dir)
    return 0


def main(arguments: Sequence[str] | None = None) -> int:
    options = _arguments(arguments)

    from pebbo import netguard

    # This process itself only ever talks to this computer.
    netguard.install()
    try:
        return _run(options)
    except NotReleased as error:
        print(error, file=sys.stderr)
        return NOT_AVAILABLE
    except (HomeStackError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
