---
name: vps-xray-repair
description: Repair an Xray-based VPS proxy stack when Windows and VPS resolve subscription node hostnames differently. Use when Codex needs to compare Windows vs VPS DNS answers for SS subscription nodes, map Windows-resolved IPs onto the VPS Xray config, update VPS node overrides, verify three external targets through Xray, and recommend the top available Europe, US/Canada, Australia, Singapore, and Argentina nodes by default.
---
# VPS Xray Repair Skill

Keep the workflow tight and deterministic. Reuse the bundled script instead of rebuilding ad hoc SSH commands.

## What To Read First
- Read `scripts/xray-sync-and-rank.py`.

## Required Inputs
- A Windows-side DNS comparison summary like `dns-compare-summary.json`.
- A provider inventory like `vps-ss_nodes.json`.
- SSH access to the VPS.
- The local SSH private key path.

## Workflow
1. Confirm the comparison summary and provider inventory are current for the active VPS subscription.
2. Run `scripts/xray-sync-and-rank.py` with the SSH key, summary file, and provider file.
3. Let the script generate an override file, upload it to `/home/x1han/xray-system/ip_overrides.json`, and restart the `xray` container.
4. Let the script test only the default scoped aliases:
   - `US-`
   - `CA-`
   - `UK-`
   - `DE-`
   - `FR-`
   - `AU-`
   - `SG-`
   - `AR-`
5. Let the script verify each scoped node against:
   - `https://cloudflare.com`
   - `https://www.google.com`
   - `https://chatgpt.com`
6. Rank nodes by:
   - total successful targets descending
   - average latency ascending
7. Report:
   - total mismatched nodes
   - how many VPS nodes were loopback-only before repair
   - override count applied
   - top 10 nodes with per-target status

## Commands
Use this pattern from a workspace that contains the comparison artifacts:

```bash
python scripts/xray-sync-and-rank.py \
  --key "C:\Users\hxsci\.ssh\id_ser992693372869" \
  --summary dns-compare-summary.json \
  --provider vps-ss_nodes.json \
  --scope-prefixes US- CA- UK- DE- FR- AU- SG- AR- \
  --output-overrides generated-ip-overrides.json \
  --output-ranking xray-ranking.json
```

## Outputs
- `generated-ip-overrides.json`
- `xray-ranking.json`

## Notes
- Prefer Windows-resolved IPs when Windows and VPS disagree.
- Treat VPS resolutions to `127.*` as broken for proxy use.
- If a node still fails after override sync, treat it as a transport-quality issue rather than a DNS-only issue.
- The default scope is: US, Canada, UK, Germany, France, Australia, Singapore, and Argentina.
