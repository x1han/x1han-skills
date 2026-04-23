from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from pathlib import Path

from ._bootstrap import REPO_ROOT


TEST_TMP_ROOT = REPO_ROOT / "consensus-citation-mapping" / "tests" / ".tmp"

SCHEMA_SQL = """
CREATE TABLE claims (
    claim_id TEXT,
    section TEXT,
    sentence_id TEXT,
    exact_claim_text TEXT,
    claim_type TEXT,
    needs_citation INTEGER,
    manuscript_text_span TEXT,
    claim_chain_id TEXT,
    status TEXT,
    blocking_status TEXT
);
CREATE TABLE search_logs (
    search_id TEXT,
    claim_id TEXT,
    query TEXT,
    raw_result_path TEXT,
    created_at TEXT,
    status TEXT
);
CREATE TABLE candidate_papers (
    candidate_id TEXT,
    claim_id TEXT,
    search_id TEXT,
    paper_id TEXT,
    triage_decision TEXT,
    triage_reason TEXT,
    fulltext_needed INTEGER,
    eligible_for_support INTEGER
);
CREATE TABLE papers (
    paper_id TEXT,
    canonical_key TEXT,
    consensus_url TEXT,
    title TEXT,
    authors TEXT,
    year INTEGER,
    journal TEXT,
    citation_count INTEGER,
    is_journal_article INTEGER,
    raw_metadata_json TEXT
);
CREATE TABLE claim_support (
    claim_support_id TEXT,
    claim_id TEXT,
    paper_id TEXT,
    search_id TEXT,
    support_state TEXT,
    source_type TEXT,
    evidence_depth_decision TEXT,
    manuscript_text_span TEXT,
    evidence_span TEXT,
    cite_reason TEXT,
    evidence_snippet TEXT,
    caution_note TEXT,
    selection_order INTEGER,
    is_primary INTEGER,
    eligible_for_final_citation INTEGER,
    fulltext_needed INTEGER,
    insufficient_reason TEXT
);
CREATE TABLE refs (
    reference_id TEXT,
    paper_id TEXT,
    reference_number INTEGER,
    first_claim_id TEXT,
    status TEXT,
    consensus_url TEXT,
    is_journal_article INTEGER
);
CREATE TABLE citation_occurrences (
    occurrence_id TEXT,
    claim_id TEXT,
    paper_id TEXT,
    reference_number INTEGER,
    target_path TEXT,
    target_location TEXT,
    inserted_snapshot TEXT,
    insertion_status TEXT,
    consensus_url TEXT,
    overlap_audit_status TEXT,
    merge_justification TEXT,
    audit_note TEXT
);
"""


def make_sandbox(name: str) -> tuple[Path, Path, Path]:
    TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    root = TEST_TMP_ROOT / f"{name}-{uuid.uuid4().hex}"
    db_path = root / "citation_state.sqlite"
    artifacts = root / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    for subdir in ("exports", "audits", "decision_queue", "approvals"):
        (artifacts / subdir).mkdir(parents=True, exist_ok=True)
    return root, db_path, artifacts


def destroy_sandbox(root: Path) -> None:
    shutil.rmtree(root, ignore_errors=True)


def seed_minimal_state(db_path: Path, artifacts: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.execute(
        "INSERT INTO claims VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("C1", "Intro", "1", "Claim text", "background", 1, "0:10", "CHAIN1", "mapped", ""),
    )
    conn.execute(
        "INSERT INTO search_logs VALUES (?, ?, ?, ?, ?, ?)",
        ("S1", "C1", "claim query", "sources/search_1.json", "2026-04-21T00:00:00Z", "saved"),
    )
    conn.execute(
        "INSERT INTO candidate_papers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("CP1", "C1", "S1", "P1", "abstract_sufficient", "exact claim supported", 0, 1),
    )
    conn.execute(
        "INSERT INTO papers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "P1",
            "consensus:https://consensus.app/papers/details/p1",
            "https://consensus.app/papers/details/p1",
            "Title",
            "Author",
            2024,
            "Journal",
            10,
            1,
            '{"paper_id":"P1"}',
        ),
    )
    conn.execute(
        "INSERT INTO claim_support VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "CS1",
            "C1",
            "P1",
            "S1",
            "abstract_supported",
            "abstract",
            "abstract_sufficient",
            "0:10",
            "abstract span",
            "supports claim",
            "snippet",
            "",
            1,
            1,
            1,
            0,
            "",
        ),
    )
    conn.execute(
        "INSERT INTO refs VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("R1", "P1", 1, "C1", "active", "https://consensus.app/papers/details/p1", 1),
    )
    conn.commit()
    conn.close()

    (artifacts / "exports" / "citation_registry_export.tsv").write_text(
        "reference_number\tpaper_id\tconsensus_url\n1\tP1\thttps://consensus.app/papers/details/p1\n",
        encoding="utf-8",
    )
    (artifacts / "exports" / "citation_occurrences.tsv").write_text(
        "occurrence_id\tclaim_id\tconsensus_url\n",
        encoding="utf-8",
    )
    (artifacts / "audits" / "citation_overlap_audit.tsv").write_text(
        "occurrence_id\tcitation_block\toverlap_audit_status\n",
        encoding="utf-8",
    )
    (artifacts / "exports" / "citation_final_human_review.tsv").write_text(
        "occurrence_id\tsection\tsentence_id\tclaim_id\tclaim_text\tcitation_block\treference_number\tpaper_id\ttitle\tauthors\tyear\tjournal\tconsensus_url\tsupport_state\tsource_type\tevidence_depth_decision\tevidence_span\tcite_reason\tevidence_snippet\tcaution_note\tfulltext_needed\teligible_for_final_citation\tinsertion_status\toverlap_audit_status\tmerge_justification\n"
        "1\tIntro\t1\tC1\tClaim text\t[1]\t1\tP1\tTitle\tAuthor\t2024\tJournal\thttps://consensus.app/papers/details/p1\tabstract_supported\tabstract\tabstract_sufficient\tabstract span\tsupports claim\tsnippet\t\t0\t1\tinserted\tpassed\tjustified\n",
        encoding="utf-8",
    )


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
