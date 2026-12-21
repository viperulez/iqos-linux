"""Interactive REPL sharing the one-shot argument parser."""

import argparse
import asyncio
import shlex
from typing import Any, Callable

from ..device import IqosDevice
from ..protocol.errors import IqosError
from . import render


def run_repl(global_args: argparse.Namespace, factory: Callable[[argparse.Namespace], Any],
             parser, out, err) -> int:
    try:
        return asyncio.run(_repl_loop(global_args, factory, parser, out, err))
    except (EOFError, KeyboardInterrupt):
        return 0


async def _repl_loop(global_args, factory, parser, out, err) -> int:
    from .main import _dispatch, UsageError

    transport = factory(global_args)
    device = IqosDevice(transport, allow_experimental=global_args.experimental, trace=global_args.trace)
    await device.connect()
    print(f"connected: {device.model.name} ({device.describe()}). Type 'help' or 'exit'.", file=out)

    session = _prompt_session()
    try:
        while True:
            try:
                line = await _prompt(session, "iqos> ")
            except (EOFError, KeyboardInterrupt):
                break
            line = line.strip()
            if not line:
                continue
            if line in ("exit", "quit"):
                break
            if line == "help":
                print(_help(parser), file=out)
                continue
            try:
                args = parser.parse_args(shlex.split(line))
            except UsageError as exc:
                if str(exc):
                    print(f"iqos: {exc}", file=err)
                continue
            if args.cmd in (None, "scan", "device"):
                print("iqos: not available in the REPL", file=err)
                continue
            args.json = args.json or global_args.json
            try:
                result = await _dispatch(device, args)
                print(render.as_json(result) if args.json else render.as_text(result), file=out)
            except (IqosError, UsageError) as exc:
                print(f"iqos: {exc}", file=err)
    finally:
        await device.close()
    return 0


def _prompt_session():
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import FileHistory
        import os

        state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
        path = os.path.join(state, "iqos")
        os.makedirs(path, exist_ok=True)
        return PromptSession(history=FileHistory(os.path.join(path, "history")))
    except Exception:
        return None


async def _prompt(session, text: str) -> str:
    if session is None:
        return input(text)
    return await session.prompt_async(text)


def _help(parser) -> str:
    actions = [a for a in parser._subparsers._group_actions] if parser._subparsers else []
    names = []
    for a in actions:
        names.extend(sorted(a.choices))
    return "commands: " + ", ".join(n for n in names if n not in ("scan", "device")) + ", exit"
