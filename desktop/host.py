"""Private stdio connection between the Windows window and the installed ColabPilot."""

import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import server


def main():
    if not sys.stdout or sys.stdout.isatty() or sys.stdin.isatty():
        raise SystemExit("Launch ColabPilot.exe instead.")
    logging.disable(logging.CRITICAL)
    server.watchdog.start()
    try:
        # The one-time browser handoff stays in an anonymous pipe, never in argv.
        print(server.web_bridge.ensure_started(), flush=True)
        sys.stdin.readline()
        while server.job_manager.has_running_jobs() or server.web_bridge.idle_seconds() == 0:
            time.sleep(1)
        server.web_bridge.shutdown()
        linger_deadline = time.monotonic() + 14400.0
        while time.monotonic() < linger_deadline and (
            server.job_manager.has_running_jobs() or server.has_guarded_active_runtimes()
        ):
            time.sleep(30)
    finally:
        server.watchdog.stop()
        server.web_bridge.shutdown()


if __name__ == "__main__":
    main()
