"""Allow `python -m app` to behave like the `mahi` command."""

from app.cli.main import main

if __name__ == "__main__":
    raise SystemExit(main())
