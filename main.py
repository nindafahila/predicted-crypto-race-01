"""Sandbox entrypoint for the predicted.gg crypto race entry.

The grader runs this file with no network and no secrets. Its only job is
to copy the committed bind-by-receipt file, PREDICTED.json, byte for byte
to /output/PREDICTED.json, where make.fun verifies the signed receipt
against the live predicted.gg agent. Running it twice produces identical
output.
"""

import os
import shutil
import sys


def source_path() -> str:
    # In the grader sandbox the repository is mounted at /bot; locally the
    # file sits next to this script.
    candidates = [
        "/bot/PREDICTED.json",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json"),
        os.path.join(os.getcwd(), "PREDICTED.json"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError("PREDICTED.json not found in /bot or beside main.py")


def main() -> int:
    src = source_path()
    out_dir = "/output" if os.path.isdir("/output") or os.access("/", os.W_OK) else "output"
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "PREDICTED.json")
    with open(src, "rb") as f:
        data = f.read()
    with open(dst, "wb") as f:
        f.write(data)
    print(f"copied {len(data)} bytes from {src} to {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
