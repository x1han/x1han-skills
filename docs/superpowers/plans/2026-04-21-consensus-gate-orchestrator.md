# Consensus Gate Orchestrator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** add manifest-driven orchestration, all-stage hooks, and explicit human gates to `consensus-citation-mapping`.

**Architecture:** hooks validate each stage; the controller reads the manifest, runs hooks, and pauses only at evidence and insertion gates. The skill documentation points future agents to the controller rather than relying on one long prompt.

**Tech Stack:** Python, SQLite, JSON, TSV, Markdown

---

### Task 1: Document orchestration

**Files:**
- Modify: `consensus-citation-mapping/SKILL.md`
- Create: `consensus-citation-mapping/policy/subagent-orchestration.md`
- Create: `docs/superpowers/specs/2026-04-21-consensus-gate-orchestrator-design.md`

- [ ] Write orchestration and human-gate docs
- [ ] Verify the skill now points to workflow controller usage

### Task 2: Build workflow controller

**Files:**
- Create: `consensus-citation-mapping/workflow/controller.py`
- Create: `consensus-citation-mapping/workflow/stage_manifest.json`

- [ ] Add manifest-driven stage sequencing
- [ ] Add human-gate pause logic and controller status output

### Task 3: Complete gate hooks

**Files:**
- Modify: `consensus-citation-mapping/hooks/common.py`
- Modify: `consensus-citation-mapping/hooks/run_gate.py`
- Create: `consensus-citation-mapping/hooks/gate_01.py`
- Create: `consensus-citation-mapping/hooks/gate_02.py`
- Create: `consensus-citation-mapping/hooks/gate_03.py`
- Create: `consensus-citation-mapping/hooks/gate_04.py`
- Create: `consensus-citation-mapping/hooks/gate_05.py`
- Modify: `consensus-citation-mapping/hooks/gate_06.py`
- Modify: `consensus-citation-mapping/hooks/gate_07.py`
- Modify: `consensus-citation-mapping/hooks/gate_08.py`
- Modify: `consensus-citation-mapping/hooks/gate_09.py`
- Create: `consensus-citation-mapping/hooks/gate_10.py`
- Create: `consensus-citation-mapping/hooks/gate_11.py`
- Create: `consensus-citation-mapping/hooks/gate_12.py`

- [ ] Add hook coverage for all twelve stages
- [ ] Export decision queue artifacts where needed

### Task 4: Add templates and verify behavior

**Files:**
- Modify: `consensus-citation-mapping/templates/README.md`
- Create: `consensus-citation-mapping/templates/evidence_gate_resolution.example.json`
- Create: `consensus-citation-mapping/templates/insertion_approval.example.json`

- [ ] Add template artifacts for the two human gates
- [ ] Run Python compile verification on controller and hooks
