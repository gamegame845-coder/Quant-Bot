from __future__ import annotations

from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from quantbot.web.server import run_server  # noqa: E402


if __name__ == "__main__":
    run_server(host="127.0.0.1", port=8765, project_root=ROOT)
