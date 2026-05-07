---
name: vps-xray-repair
description: Use when an Xray-based VPS proxy stack suddenly loses node reachability after subscription updates, or when Windows and VPS resolve SS node hostnames differently and the VPS starts returning loopback or stale targets.
---
# VPS Xray Repair Skill

Keep the workflow tight and deterministic. Reuse the bundled script instead of rebuilding ad hoc SSH commands.

## What To Read First
- Read `scripts/xray-sync-and-rank.py`.

## When To Use
- `cpa test-best` suddenly shows the whole scoped pool at `0/3` or `0/6`.
- A node that worked earlier on the same VPS becomes unusable after `cpa refresh`.
- Windows can still use the subscription, but the VPS starts resolving many provider hosts to `127.*`.
- The VPS can switch nodes, but actual requests through `xray:7890` fail or rank far worse than expected.

## Required Inputs
- A freshly rebuilt Windows-side DNS comparison summary like `dns-compare-summary.json`.
- A current provider inventory like `vps-ss_nodes.json`.
- SSH access to the VPS.
- The local SSH private key path.

## Workflow
1. Run `cpa refresh` on the VPS first.
2. Pull the current `/home/x1han/xray-system/ss_nodes.json` to a local file like `vps-ss_nodes.json`.
3. Rebuild both DNS snapshots for the refreshed subscription:
   - Windows-local resolution for the current `vps-ss_nodes.json`
   - VPS-side resolution for the same nodes
4. Generate a fresh comparison summary from those two current snapshots.
5. Run `scripts/xray-sync-and-rank.py` with the SSH key, summary file, and provider file.
6. Let the script generate an override file, upload it to `/home/x1han/xray-system/ip_overrides.json`, and restart the `xray` container.
7. Let the script test only the default scoped aliases:
   - `US-`
   - `CA-`
   - `UK-`
   - `DE-`
   - `FR-`
   - `AU-`
   - `SG-`
   - `AR-`
8. Let the script verify each scoped node against:
   - `https://cloudflare.com`
   - `https://www.google.com`
   - `https://chatgpt.com`
9. Rank nodes by:
   - total successful targets descending
   - average latency ascending
10. Report:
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

## Verification
- Check that the override file uploaded successfully and contains the expected top aliases.
- Verify the current top node on the VPS with:

```bash
cpa switch-node FR-A01
cpa test-current
```

- If you want one direct no-wrapper probe through the current node, use:

```bash
sudo -n docker run --rm --network cpa-net curlimages/curl:8.7.1 \
  -sS --connect-timeout 5 --max-time 12 \
  -o /dev/null -w '%{http_code} %{time_total}\n' \
  -x http://xray:7890 https://chatgpt.com
```

`403` for `chatgpt.com` is a healthy proxy-path result here.

## Common Failure Patterns
- All scoped nodes suddenly drop to `0/3` right after a subscription refresh:
  This usually means the provider rotated hosts and the old overrides became stale. Rebuild DNS snapshots again before touching Xray logic.

- The VPS resolves many provider hosts to `127.*` while Windows resolves them to public IPs:
  Treat this as a DNS-level mismatch first, not an Xray-core failure.

- A direct one-shot probe succeeds, but `cpa test-current` or `cpa test-best` reports only `FAIL`:
  Suspect a test harness bug before blaming the node. Compare the helper path against a direct `docker run ... -x http://xray:7890` probe.

- The repair script hangs for a long time on bad nodes:
  The probe path must keep explicit timeout layers:
  - connect timeout
  - request max time
  - outer `timeout` around `docker run`

- `cpa test-current` works under `bash -x` or after rerunning, but an earlier run showed all `FAIL`:
  Re-test once after the node is already switched. A stale path or wrapper bug can create false negatives during debugging.

- JSON comparison artifacts look valid in an editor but the Python scripts throw decode errors:
  PowerShell `>` often writes UTF-16. Do not use shell redirection for intermediate JSON consumed by Python unless you force UTF-8. Prefer Python `write_text(..., encoding="utf-8")`.

## Recovery Notes From This Incident
- The provider hostnames drifted again after `cpa refresh`.
- Fresh comparison showed `33/34` mismatches and `30` VPS loopback-only answers.
- Rebuilding `ip_overrides.json` from the refreshed Windows-side answers restored working nodes.
- The repair script itself needed two hardening fixes:
  - `args.output-ranking` had to be corrected to `args.output_ranking`
  - probe commands needed explicit timeout protection
- The CPA CLI also needed hardening:
  - progress and timeout protection in `test-current`, `test-best`, and `switch-best`
  - `docker_cmd()` should prefer `sudo -n docker`
  - result writing should use a temp file then atomic replace

## Notes
- Prefer Windows-resolved IPs when Windows and VPS disagree.
- Treat VPS resolutions to `127.*` as broken for proxy use.
- If a node still fails after override sync, treat it as a transport-quality issue rather than a DNS-only issue.
- The default scope is: US, Canada, UK, Germany, France, Australia, Singapore, and Argentina.
- Always rebuild the comparison summary after `cpa refresh`. Do not blindly reuse yesterday's DNS artifacts.
