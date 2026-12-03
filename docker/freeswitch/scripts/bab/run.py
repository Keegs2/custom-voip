"""Entry point: `python3 -B -P /usr/local/freeswitch/scripts/bab/run.py <command> ...`.

`-P` keeps the current directory and this file's directory off the import path; the one
directory added here is the scripts directory that holds this package (root-owned, in the image).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bab.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
