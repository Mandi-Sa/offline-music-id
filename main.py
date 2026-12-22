from multiprocessing import freeze_support

from music_id.cli import run_cli


if __name__ == "__main__":
    freeze_support()
    raise SystemExit(run_cli())