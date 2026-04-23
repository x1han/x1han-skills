# Stage 10: Approval-Gated Insertion

Input: clean Stage 9 exports.

Actions:
- ask the user for explicit approval before touching manuscript text
- after approval, insert citations from database state only
- insert at sentence and claim level using final reference numbers
- record each insertion in `citation_occurrences`

PASS only if approval was explicit and all prior gates passed in the same current state.

FAIL if approval is old, implied, given before the current clean audit or exports, or any prior gate changed after approval.
