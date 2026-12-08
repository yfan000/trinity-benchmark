#!/usr/bin/env python3
"""Build corrected-v4 by reusing unchanged corrected-v2 cells and the v23 rerun.

The merge mechanics are intentionally the same as corrected-v3; only the replacement corpus,
source prompts, and rubric version differ.  Supplying every path explicitly keeps the older
builder's defaults and the already-built corrected-v3 corpus reproducible.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.build_corrected_v3 import main  # noqa: E402


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.argv.extend([
            "--protocol", str(HERE / "protocol_corrected_v4.json"),
            "--previous-protocol", str(HERE / "protocol_corrected.json"),
            "--previous-dir", str(ROOT / "data/corpus/ccgrid_g3_corrected_v2"),
            "--replacement-protocol", str(HERE / "protocol_nekrs_v23_fixed.json"),
            "--replacement-dir", str(
                ROOT / "data/corpus/ccgrid_g3_nekrs_v23_fixed_effective_v2"
            ),
            "--output-dir", str(ROOT / "data/corpus/ccgrid_g3_corrected_v4"),
        ])
    raise SystemExit(main())
