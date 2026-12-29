"""Fetch only the five NYB charts locally and submit to the pinned offline publisher."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "03_src"))
from agri_research_agent.application.sugar_yahoo import MAX_BYTES, contracts, parse_chart, yahoo_url


def fetch(as_of):
    reports = {}
    for symbol in contracts(as_of):
        with requests.get(yahoo_url(symbol), headers={"User-Agent": "Mozilla/5.0"}, stream=True,
                          allow_redirects=False, timeout=(8, 20)) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_content(16384):
                raw.extend(chunk)
                if len(raw) > MAX_BYTES:
                    raise ValueError("Oversized Yahoo chart")
            parse_chart(bytes(raw), symbol, as_of)
            reports[symbol] = raw.decode("utf-8")
    return json.dumps(reports, ensure_ascii=False).encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--log", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"sugar-yahoo-[0-9a-f]{7,12}-[0-9]{8}-b[0-9]{2}", args.release):
        parser.error("Invalid release")
    command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o",
               "ConnectTimeout=12", "tencent-market", "sudo", "-n", "/usr/bin/python3", "-I", "-B",
               f"/opt/market-data-releases/{args.release}/source/09_deploy/sugar_spread_server/run.py",
               "--config", f"/etc/market-data/sugar-spread-server/{args.release}.json", "--yahoo-stdin"]
    if args.publish:
        command.append("--publish")
    started = datetime.now(timezone.utc)
    try:
        proc = subprocess.run(command, input=fetch(started), capture_output=True, timeout=180)
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode("utf-8", "replace")[-500:])
        result = json.loads(proc.stdout)
        if result["status"] not in ("UPDATED", "NO_CHANGE") or not result["candidate_validated"]:
            raise RuntimeError(result["status"])
    except Exception as exc:
        result = {"status": "FAILED", "message": str(exc)[:500]}
    line = json.dumps(dict(started=started.isoformat(), **result), ensure_ascii=True)
    if args.log:
        with args.log.open("a", encoding="utf-8") as log:
            log.write(line + "\n")
    if sys.stdout:
        print(line)
    return int(result["status"] == "FAILED")


if __name__ == "__main__":
    raise SystemExit(main())
