from __future__ import annotations

import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
HOOKS_DIR = REPO_ROOT / "consensus-citation-mapping" / "hooks"
WORKFLOW_DIR = REPO_ROOT / "consensus-citation-mapping" / "workflow"

for path in (HOOKS_DIR, WORKFLOW_DIR):
    as_str = str(path)
    if as_str not in sys.path:
        sys.path.insert(0, as_str)
