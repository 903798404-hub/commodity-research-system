"""Deliver only the validated research projection, separately from code rollout."""
from __future__ import annotations

import argparse
from datetime import date, datetime
import gzip
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "03_src"))
from agri_research_agent.sugar_research import (
    LIMIT, digest, load_snapshot, packed, research_dir, validate,
)

DELIVERY = Path("/etc/market-data/production-data-delivery/sugar-research")
REMOTE = "sudo -n /usr/bin/python3 -I -B /etc/market-data/production-data-delivery/sugar-research/receiver.py"


def events(root):
    from openpyxl import load_workbook
    book = load_workbook(root / "白糖事件日历.xlsx", read_only=True, data_only=True, keep_links=False)
    result = []
    try:
        sheet = book["各国数据更新计划"]
        if sheet["B4"].value != "数据系列" or sheet["G4"].value != "核查起日":
            raise ValueError("日历表头发生变化")
        for country, topic, _, _, release, _, start, end, kind in sheet.iter_rows(
                min_row=5, max_col=9, values_only=True):
            if not isinstance(start, date):
                continue
            def day(x):
                return x.date().isoformat() if isinstance(x, datetime) else x.isoformat()
            result.append(dict(country=country, topic=topic, start=day(start), end=day(end or start),
                               release=day(release) if isinstance(release, date) else None, kind=kind))
    finally:
        book.close()
    return result


def project(root):
    sys.path.insert(0, str(ROOT / "04_scripts"))
    from export_sugar_research import export
    data = export(root)
    data["events"] = events(root)
    if not data["events"] or not {"brazil_unica_sugar_cum_mt", "brazil_mapa_sugar_cum_10kt",
                                   "brazil_czapp_sugar_ethanol_spread", "brazil_cepea_sugar_ethanol_spread",
                                   "brazil_anp_ethanol_gasoline_ratio", "brazil_williams_planned_sugar_t",
                                   "brazil_secex_sugar_export_mtd_10kt", "br_export_fx"} <= {r["id"] for r in data["series"]}:
        raise ValueError("核心表缺失或数据契约变化")
    return validate(data)


def content(data):
    return {k: v for k, v in data.items() if k != "generated_at"}


def check_history(old, new):
    if not old:
        return
    if datetime.fromisoformat(new["generated_at"]) < datetime.fromisoformat(old["generated_at"]):
        raise ValueError("拒绝较早批次")
    incoming = {s["id"]: s for s in new["series"]}
    for series in old["series"]:
        other = incoming.get(series["id"])
        if not other or any(other[k] != series[k] for k in ("unit", "source", "group")):
            raise ValueError("系列缺失或口径变化")
        after = {p["date"]: p["value"] for p in other["points"]}
        if any(p["date"] not in after or p["value"] is not None and after[p["date"]] is None
               for p in series["points"]):
            raise ValueError("历史覆盖回退")
    after = {(q["date"], q["shipment"]): q for q in new["vhp"]}
    for row in old["vhp"]:
        q = after.get((row["date"], row["shipment"]))
        if not q or any(row[k] is not None and q[k] is None for k in ("quote", "ice_month")):
            raise ValueError("历史船期缺项")


def atomic(path, blob, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
            os.chmod(tmp, mode)
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def publish(root, payload, expected):
    validate(payload)
    old = load_snapshot(root)
    if digest(old) != expected:
        raise ValueError("正式版本已变化，重新核查后再同步")
    check_history(old, payload)
    if content(old) == content(payload):
        return "NO_CHANGE"
    directory = research_dir(root)
    current = directory / "current.json"
    before = current.read_bytes() if old else None
    if before is not None:
        atomic(directory / "previous.json", before, 0o600)
    artifact = packed({"payload": payload, "sha256": digest(payload)})
    atomic(current, artifact)
    try:
        if load_snapshot(root) != payload:
            raise ValueError("正式版本回读不一致")
    except Exception:
        if before is not None:
            atomic(current, before)
        elif current.read_bytes() == artifact:
            current.unlink()
        raise
    return "PUBLISHED"


def receive(action, baseline):
    import fcntl
    def run(*cmd):
        return subprocess.check_output(cmd, text=True, timeout=15).strip()

    cfg = json.loads((DELIVERY / "approved.json").read_bytes())
    root = Path(cfg["data"])
    mount = json.loads(run("docker", "inspect", "--format", "{{json .Mounts}}", "spread-dashboard"))
    if (not root.is_absolute() or not os.path.ismount(cfg["disk"])
            or run("findmnt", "-no", "UUID", "-T", str(root)) != cfg["uuid"]
            or not any(m["Source"] == str(root) and m["Destination"] == "/runtime/01_data"
                       and m["RW"] is False for m in mount)
            or str(ROOT) != cfg["source"] or run("git", "-C", str(ROOT), "rev-parse", "HEAD") != cfg["commit"]
            or run("git", "-C", str(ROOT), "status", "--porcelain")):
        raise RuntimeError("正式数据根目录、挂载或接收程序身份不匹配")
    directory = research_dir(root)
    if directory.is_symlink() or not directory.is_dir() or directory.resolve().parent != (root / "processed").resolve():
        raise RuntimeError("正式目录身份异常")
    with (DELIVERY / "publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status = "BASELINE"
        if action == "publish":
            buf = sys.stdin.buffer.read(LIMIT + 1)
            if len(buf) > LIMIT:
                raise ValueError("传输包超限")
            with gzip.GzipFile(fileobj=io.BytesIO(buf)) as stream:
                body = stream.read(LIMIT + 1)
            if len(body) > LIMIT:
                raise ValueError("候选超限")
            envelope = json.loads(body)
            if digest(envelope["data"]) != envelope["sha256"]:
                raise ValueError("传输校验不符")
            status = publish(root, envelope["data"], baseline)
        live = load_snapshot(root)
        print(json.dumps({"status": status, "sha256": digest(live), "content": digest(content(live)),
                          "series": len(live.get("series", [])), "vhp": len(live.get("vhp", []))}))


def send(data):
    def ssh(args, blob=b""):
        return json.loads(subprocess.check_output(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
             "-o", "ConnectTimeout=12", "tencent-market", REMOTE + " " + args],
            input=blob, timeout=120))

    before = ssh("status")
    if not re.fullmatch("[0-9a-f]{64}", before["sha256"]):
        raise ValueError("无效基线")
    if digest(content(data)) == before["content"]:
        return dict(before, status="NO_CHANGE")
    blob = gzip.compress(packed({"sha256": digest(data), "data": data}))
    result = ssh("publish " + before["sha256"], blob)
    if result["sha256"] != digest(data) or result["status"] != "PUBLISHED":
        raise ValueError("发布回执不匹配")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("verify", "sync", "status", "publish"))
    parser.add_argument("baseline", nargs="?")
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.action in ("status", "publish"):
        receive(args.action, args.baseline)
        return
    if args.root is None or not args.root.is_absolute():
        parser.error("请指定本地研究根目录绝对路径")
    data = project(args.root)
    print(json.dumps(send(data) if args.action == "sync" else {
        "sha256": digest(data), "series": len(data["series"]),
        "events": len(data["events"]), "vhp": len(data["vhp"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
