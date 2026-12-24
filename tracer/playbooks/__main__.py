import sys
from pathlib import Path

from tracer.playbooks.registry import PlaybookError, PlaybookRegistry


def main() -> int:
    directory = Path(sys.argv[1] if len(sys.argv) > 1 else "playbooks")
    try:
        registry = PlaybookRegistry.load(directory)
    except PlaybookError as error:
        sys.stderr.write(f"invalid playbook: {error}\n")
        return 1
    sys.stdout.write(f"{len(registry.playbooks)} playbooks valid\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
