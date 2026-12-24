import argparse
import json
import sys
from pathlib import Path

from tracer.ingest.convert import IngestError, convert


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert a folder of exports into a Tracer evidence bundle.")
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--resource", help="name of the affected resource when the folder holds no alert")
    args = parser.parse_args()
    try:
        manifest = convert(args.source, args.target, args.resource)
    except IngestError as error:
        sys.exit(f"cannot import {args.source}: {error}")
    print(json.dumps({"bundle": str(args.target), "notes": manifest.get("import_notes", [])}, indent=1))


if __name__ == "__main__":
    main()
