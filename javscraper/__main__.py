"""Allow ``python -m javscraper ...`` to run the CLI."""
import sys

from .scrape import main

if __name__ == "__main__":
    sys.exit(main())
