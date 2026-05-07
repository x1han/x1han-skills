#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


TARGETS = [
    "https://cloudflare.com",
    "https://www.google.com",
    "https://chatgpt.com",
]
PROBE_CONNECT_TIMEOUT = 5
PROBE_MAX_TIME = 12
PROBE_DOCKER_TIMEOUT = 20

DEFAULT_SCOPE_PREFIXES = [
    "US-",
    "CA-",
    "UK-",
    "DE-",
    "FR-",
    "AU-",
    "SG-",
    "AR-",
]


def run(cmd: list[str], *, text: bool = True, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, text=text, capture_output=True)


def ssh_base(key: str, user: str, host: str) -> list[str]:
    return ["ssh", "-i", key, f"{user}@{host}"]


def scp_base(key: str) -> list[str]:
    return ["scp", "-i", key]


def load_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def build_alias_overrides(summary_path: Path) -> dict[str, str]:
    summary = load_json(summary_path)
    overrides: dict[str, str] = {}
    for row in summary["mismatch_rows"]:
        windows_ips = row.get("windows_ips") or []
        if windows_ips and not str(windows_ips[0]).startswith("ERROR:"):
            overrides[row["alias"]] = windows_ips[0]
    return overrides


def write_local_override_file(output_path: Path, overrides: dict[str, str]) -> None:
    payload = {
        "aliases": overrides,
        "hosts": {},
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def upload_and_apply_overrides(key: str, user: str, host: str, override_file: Path) -> None:
    scp_cmd = scp_base(key) + [str(override_file), f"{user}@{host}:/home/x1han/xray-system/ip_overrides.json"]
    run(scp_cmd)
    remote = "sudo -n docker restart xray >/dev/null && echo applied"
    run(ssh_base(key, user, host) + [remote])


def remote_probe_cmd(alias: str, target: str) -> str:
    return (
        f"sudo -n cpa switch-node '{alias}' >/dev/null && "
        f"timeout {PROBE_DOCKER_TIMEOUT} sudo -n docker run --rm --network cpa-net curlimages/curl:8.7.1 "
        f"-sS --connect-timeout {PROBE_CONNECT_TIMEOUT} --max-time {PROBE_MAX_TIME} "
        f"-o /dev/null -w '%{{http_code}} %{{time_total}}\\n' "
        f"-x http://xray:7890 {target}"
    )


def test_alias(key: str, user: str, host: str, alias: str) -> dict[str, object]:
    target_rows = []
    successes = 0
    latencies = []
    for target in TARGETS:
        proc = run(ssh_base(key, user, host) + [remote_probe_cmd(alias, target)], check=False)
        output = (proc.stdout or "").strip().splitlines()
        line = output[-1].strip() if output else ""
        parts = line.split()
        code = "000"
        latency = None
        ok = False
        if len(parts) == 2:
            code = parts[0]
            try:
                latency = float(parts[1])
            except ValueError:
                latency = None
            ok = code != "000" and proc.returncode == 0
        if ok:
            successes += 1
            if latency is not None:
                latencies.append(latency)
        target_rows.append(
            {
                "target": target,
                "code": code,
                "latency_s": latency,
                "ok": ok,
            }
        )
    avg_latency = round(sum(latencies) / len(latencies), 4) if latencies else None
    return {
        "alias": alias,
        "successes": successes,
        "avg_latency_s": avg_latency,
        "targets": target_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True)
    parser.add_argument("--user", default="x1han")
    parser.add_argument("--host", default="103.242.2.139")
    parser.add_argument("--summary", required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--output-overrides", default="generated-ip-overrides.json")
    parser.add_argument("--output-ranking", default="xray-ranking.json")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument(
        "--scope-prefixes",
        nargs="+",
        default=DEFAULT_SCOPE_PREFIXES,
        help="Only test and rank aliases that start with these prefixes.",
    )
    args = parser.parse_args()

    summary_path = Path(args.summary)
    provider_path = Path(args.provider)
    override_path = Path(args.output_overrides)
    ranking_path = Path(args.output_ranking)

    overrides = build_alias_overrides(summary_path)
    write_local_override_file(override_path, overrides)
    upload_and_apply_overrides(args.key, args.user, args.host, override_path)

    provider = load_json(provider_path)
    aliases = [row["alias"] for row in provider if any(str(row["alias"]).startswith(prefix) for prefix in args.scope_prefixes)]
    results = [test_alias(args.key, args.user, args.host, alias) for alias in aliases]
    results.sort(key=lambda row: (-row["successes"], row["avg_latency_s"] if row["avg_latency_s"] is not None else 999999, row["alias"]))

    payload = {
        "override_count": len(overrides),
        "scope_prefixes": args.scope_prefixes,
        "top": results[: args.top],
        "all": results,
    }
    ranking_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
