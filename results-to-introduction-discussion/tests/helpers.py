from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

from ._bootstrap import REPO_ROOT


TEST_TMP_ROOT = REPO_ROOT / "results-to-introduction-discussion" / "tests" / ".tmp"


def make_sandbox(name: str) -> Path:
    TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    root = TEST_TMP_ROOT / f"{name}-{uuid.uuid4().hex}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def destroy_sandbox(root: Path) -> None:
    shutil.rmtree(root, ignore_errors=True)


def write_manifest(root: Path) -> Path:
    artifacts_dir = root / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    source_path = root / "manuscript.md"
    source_path.write_text("# Results\n\nA single result paragraph.\n", encoding="utf-8")
    (artifacts_dir / "narrative_modules.tsv").write_text("module_id\tlabel\nM1\tstory\n", encoding="utf-8")
    manifest = {
        "source_manuscript_path": str(source_path),
        "stage0_manuscript_output_path": str(root / "manuscript.stage0.md"),
        "sqlite_path": str(root / "citation_state.sqlite"),
        "artifacts_dir": str(artifacts_dir),
    }
    manifest_path = root / "stage0_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    return manifest_path


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))

