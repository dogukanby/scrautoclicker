"""Entry point when running from a checkout: ``python main.py <command> ...``.

Same as the installed ``scrautoclicker`` command; see autoclicker/cli.py or
``python main.py --help`` for the commands, options and exit codes.

The original form still works and runs the watch engine:
    python main.py --config config.yaml [--dry-run | --live] [--timeout S] [--exit-when-done]
"""
from __future__ import annotations

import sys

from autoclicker import cli


def main():
    sys.exit(cli.main(default_command="watch"))


if __name__ == "__main__":
    main()
