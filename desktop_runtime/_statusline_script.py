"""Source checkout launcher for Claude Code statusLine rate_limits bridge under python -IB."""
from pathlib import Path
import sys


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from collector.claude_statusline_bridge import main

    raise SystemExit(main())
