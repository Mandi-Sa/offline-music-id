"""Music-ID desktop application launcher (React + FastAPI + Edge WebView2)."""

from __future__ import annotations

import os
import sys

from music_id.desktop import run_desktop_app


def main() -> None:
    if sys.stdout is None or sys.stderr is None:
        null_stream = open(os.devnull, "w")
        if sys.stdout is None:
            sys.stdout = null_stream
        if sys.stderr is None:
            sys.stderr = null_stream

    dev_url = os.environ.get("MUSIC_ID_DEV_URL") or None
    run_desktop_app(dev_url=dev_url, debug="--debug" in sys.argv)


if __name__ == "__main__":
    from multiprocessing import freeze_support

    freeze_support()
    main()
