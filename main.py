#!/usr/bin/env python3
"""news-image-20261204 v2 entrypoint: copy the pre-rendered entry.png
to the output directory (argv[1], else $MAKEFUN_OUTPUT_DIR, else /output).
Standard library only. Deterministic: the same bytes every run."""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    os.makedirs(out, exist_ok=True)
    shutil.copyfile(os.path.join(HERE, "entry.png"), os.path.join(out, "entry.png"))


if __name__ == "__main__":
    main()
