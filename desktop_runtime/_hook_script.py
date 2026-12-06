"""Source checkout launcher for locations where the project is not installed."""
from pathlib import Path
import sys


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from desktop_runtime.hook_entry import main

    raise SystemExit(main())
