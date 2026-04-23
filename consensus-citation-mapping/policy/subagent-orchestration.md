# Subagent Orchestration

This workflow should use at least 7 distinct subagent roles when the environment supports delegation.

Minimum role coverage:
- `controller`: advances the state machine and never invents gate results
- `stage-worker`: performs the current stage task only
- `evidence-reviewer`: reviews Stage 4 and Stage 5 evidence-depth decisions
- `sql-auditor`: reviews Stage 6 and Stage 7 database integrity
- `numbering-auditor`: reviews Stage 8 and Stage 9 numbering and exports
- `insertion-auditor`: reviews Stage 10 and Stage 11 insertion and overlap behavior
- `final-review-packager`: prepares Stage 12 human review outputs

Recommended additional role:
- `adversarial-pressure-tester`: probes shortcut attempts, stale approvals, and context-overload failures

## Hard Rules
- Subagents are candidate generators and reviewers, not final gate authorities.
- Only the local controller may mark a gate passed.
- Subagents may propose SQL or TSV changes, but hook-backed verification must pass locally before state is promoted.
- Do not let one subagent both generate and approve the same gate artifact.
- Do not let subagents bypass the evidence decision gate or insertion approval gate.

## Human Gates
- After Stage 6: user decides what to delete, weaken, or hold for full text using the decision queue artifacts.
- Before Stage 10: user gives explicit insertion approval for the current audited state.

## Why This Exists
Large-context sessions drift. Role separation plus local hook verification reduces the chance that urgency, summarization, or subagent confidence bypasses the gate machine.
