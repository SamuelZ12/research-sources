"""Console entry point. Version probes don't load sources or build the parser."""

import sys
from importlib import metadata

PACKAGE = "research-sources"
VERSION_FLAGS = ("-v", "-V", "--version")


def installed() -> str:
    try:
        return metadata.version(PACKAGE)
    except metadata.PackageNotFoundError:
        return "unknown"


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] in VERSION_FLAGS:
        print(installed())
        return 0
    from rsrc import cli
    return cli.main()
