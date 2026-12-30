"""The help of every command can be written: a stray % in one help text stops the whole program on Python 3.15."""
import argparse

from riskmesh.presentation.cli import build_parser


def test_every_command_can_write_its_help():
    todo, seen, bad = [build_parser()], 0, []
    while todo:
        parser = todo.pop()
        seen += 1
        try:
            parser.format_help()
        except (ValueError, TypeError, KeyError) as e:
            bad.append(f"{parser.prog}: {e}")
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                todo += action.choices.values()
    assert seen > 50 and not bad, bad
