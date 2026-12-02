"""Core-safe console script wrapper with lazy optional dependency loading."""

import sys


def main() -> int:
    from robot_fleet.__main__ import main as cli

    return cli(["gui", *sys.argv[1:]])
