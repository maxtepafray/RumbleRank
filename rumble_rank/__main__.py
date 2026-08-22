"""Entry point for `python -m rumble_rank` and for the packaged AppImage."""

from rumble_rank.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
