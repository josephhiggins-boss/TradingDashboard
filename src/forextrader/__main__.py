"""Entry point: python -m forextrader"""

from __future__ import annotations


def main() -> None:
    from forextrader.runner import run
    run()


if __name__ == "__main__":
    main()
