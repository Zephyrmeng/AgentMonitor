"""CLI signal and process lifetime management for the desktop core."""
from argparse import ArgumentParser
import asyncio
from contextlib import contextmanager
from pathlib import Path
import signal
import sys

from platform_adapters.paths import user_data_dir


@contextmanager
def _signals(core):
    loop = asyncio.get_running_loop()
    def stop(*_):
        loop.call_soon_threadsafe(core.shutdown_requested.set)
    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_core(core_factory, argv):
    parser = ArgumentParser(description="Run the headless Agent Monitor desktop core.")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--helper-executable", type=Path)
    args = parser.parse_args(argv)

    async def run():
        core = core_factory(args.data_dir or user_data_dir(), helper_executable=args.helper_executable)
        with _signals(core):
            await core.run()

    try:
        asyncio.run(run())
    except (OSError, RuntimeError, ValueError, KeyboardInterrupt):
        print("Agent Monitor core stopped. Check the data directory or an existing core instance.",
              file=sys.stderr)
        return 1
    return 0
