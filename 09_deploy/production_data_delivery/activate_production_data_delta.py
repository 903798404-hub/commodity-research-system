"""Receive, validate, publish, and roll back crop/FAS production deltas.

The host driver uses only the Python standard library.  Dataframe semantics run
once in an explicitly pinned application image with networking disabled.  This
module never runs a provider, builds or pulls an image, creates an approval, or
accepts AkShare/public-package artifacts.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
from datetime import date, datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid

# Protected publisher imports must never alter its pinned source checkout,
# including when an operator invokes the host entry without Python -B.
sys.dont_write_bytecode = True


ROOT = Path(__file__).resolve().parents[2]
MANIFEST_NAME = "delta_contract.json"
SCHEMA_VERSION = "production-data-delta/1"
POLICY_VERSION = "production-data-delta-policy/1"
POLICY_ROOT = Path("/etc/market-data/production-data-delivery")
INCOMING_ROOT = Path("/var/lib/market-data/production-data-incoming")
UPLOAD_ROOT = Path("/var/lib/market-data/production-data-uploads")
CANDIDATE_ROOT = Path("/var/lib/market-data/production-data-candidates")
EVIDENCE_ROOT = Path("/var/lib/market-data/production-data-evidence")
BACKUP_ROOT = Path("/var/lib/market-data/production-data-backups")
ALLOCATION_ROOT = Path("/var/lib/market-data/production-runtime")
CANONICAL_ORIGINS = {
    "git@github.com:903798404-hub/commodity-research-system.git",
    "https://github.com/903798404-hub/commodity-research-system.git",
}
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{2,100}$")
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,120}$")
IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")

CROP_PROGRESS = "01_data/processed/soybean_crop_progress/soybeans_crop_progress_weekly.parquet"
CROP_CONDITION = "01_data/processed/soybean_crop_progress/soybeans_crop_condition_weekly.parquet"
CROP_LEGACY_PROGRESS = "01_data/processed/soybean_crop_progress/soybeans_crop_progress_weekly_2021_2026.parquet"
CROP_LEGACY_CONDITION = "01_data/processed/soybean_crop_progress/soybeans_crop_condition_weekly_2021_2026.parquet"
CROP_STATUS = "01_data/update_status/soybean_crop_progress.json"
FAS_STABLE = "01_data/processed/soybean_export_sales/soybean_export_sales_weekly.parquet"
FAS_MANIFEST = "01_data/processed/soybean_export_sales/soybean_export_sales_weekly.manifest.json"
FAS_STATUS = "01_data/update_status/soybean_export_sales.json"
CANOLA_STABLE = "01_data/processed/canada_canola/canola_weekly.json"
CANOLA_SOURCES = "01_data/processed/canada_canola/source_evidence.json"
CANOLA_STATUS = "01_data/update_status/canada_canola.json"
BRAZIL_STABLE = "01_data/processed/brazil_soy/soy_weekly.json"
BRAZIL_SOURCES = "01_data/processed/brazil_soy/source_evidence.json"
BRAZIL_STATUS = "01_data/update_status/brazil_soy.json"
EXPORTS_STABLE = "01_data/processed/canola_exports/weekly.json"
EXPORTS_SOURCES = "01_data/processed/canola_exports/source_evidence.json"
EXPORTS_STATUS = "01_data/update_status/canola_exports.json"
POSITIONS_STABLE = "01_data/processed/commodity_positions/positions_archive.json"
POSITIONS_STATUS = "01_data/update_status/commodity_positions.json"
FX_STABLE = "01_data/processed/foreign_fx/daily.json"
FX_SOURCES = "01_data/processed/foreign_fx/source_evidence.json"
FX_STATUS = "01_data/processed/foreign_fx/status.json"

DOMAIN_CONTRACTS = {
    "foreign_fx": {
        "payloads": {"daily.json": FX_STABLE, "source_evidence.json": FX_SOURCES},
        "baseline": (FX_STABLE, FX_SOURCES, FX_STATUS),
        "domain_dir": "01_data/processed/foreign_fx", "status_path": FX_STATUS,
        "metadata": ("record_count", "latest_dates", "added", "revised"),
    },
    "commodity_positions": {
        "payloads": {"positions_archive.json": POSITIONS_STABLE},
        "baseline": (POSITIONS_STABLE, POSITIONS_STATUS),
        "domain_dir": "01_data/processed/commodity_positions", "status_path": POSITIONS_STATUS,
        "metadata": ("record_count", "latest_dates", "added_partitions", "revised_partitions"),
    },
    "canola_exports": {
        "payloads": {"weekly.json": EXPORTS_STABLE, "source_evidence.json": EXPORTS_SOURCES},
        "baseline": (EXPORTS_STABLE, EXPORTS_SOURCES, EXPORTS_STATUS),
        "domain_dir": "01_data/processed/canola_exports", "status_path": EXPORTS_STATUS,
        "metadata": ("record_count", "latest_cutoff", "crop_years"),
    },
    "brazil_soy": {
        "payloads": {"soy_weekly.json": BRAZIL_STABLE, "source_evidence.json": BRAZIL_SOURCES},
        "baseline": (BRAZIL_STABLE, BRAZIL_SOURCES, BRAZIL_STATUS),
        "domain_dir": "01_data/processed/brazil_soy", "status_path": BRAZIL_STATUS,
        "metadata": ("record_count", "latest_dates", "revision_keys"),
    },
    "canada_canola": {
        "payloads": {"canola_weekly.json": CANOLA_STABLE,
                     "source_evidence.json": CANOLA_SOURCES},
        "baseline": (CANOLA_STABLE, CANOLA_SOURCES, CANOLA_STATUS),
        "domain_dir": "01_data/processed/canada_canola",
        "status_path": CANOLA_STATUS,
        "metadata": ("record_count", "latest_dates", "revision_keys"),
    },
    "soybean_crop_progress": {
        "payloads": {
            "soybeans_crop_progress_weekly.parquet": CROP_PROGRESS,
            "soybeans_crop_condition_weekly.parquet": CROP_CONDITION,
        },
        "baseline": (CROP_PROGRESS, CROP_CONDITION, CROP_LEGACY_PROGRESS,
                     CROP_LEGACY_CONDITION, CROP_STATUS),
        "domain_dir": "01_data/processed/soybean_crop_progress",
        "status_path": CROP_STATUS,
        "metadata": ("current_year", "retrieved_at_utc", "raw_snapshot",
                     "duplicate_counts", "source_manifest_sha256"),
    },
    "soybean_export_sales": {
        "payloads": {"soybean_export_sales_weekly.parquet": FAS_STABLE},
        "baseline": (FAS_STABLE, FAS_MANIFEST, FAS_STATUS),
        "domain_dir": "01_data/processed/soybean_export_sales",
        "status_path": FAS_STATUS,
        "metadata": ("batch_id", "source", "source_latest_week",
                     "source_release_time_raw", "source_release_timezone",
                     "fetch_scope", "raw_snapshot_sha256",
                     "raw_manifest_sha256", "quality_status"),
    },
}


class DeltaError(ValueError):
    """Safe fail-closed contract or protected-host error."""


def require(condition: object, message: str) -> None:
    if not condition:
        raise DeltaError(message)


def canonical_json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_file(path: str | Path) -> str:
    selected = Path(path)
    require(selected.is_file() and not selected.is_symlink(),
            "regular non-symlink file required")
    with selected.open("rb") as handle:
        if hasattr(hashlib, "file_digest"):
            return hashlib.file_digest(handle, "sha256").hexdigest()
        return sha256_bytes(handle.read())


def strict_json_bytes(raw: bytes) -> dict[str, object]:
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result

    def constant(_value):
        raise DeltaError("non-finite JSON value")

    try:
        value = json.loads(raw.decode("utf-8", errors="strict"),
                           object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, json.JSONDecodeError):
        raise DeltaError("invalid UTF-8 JSON") from None
    require(type(value) is dict, "JSON document must be an object")
    return value


def read_json(path: str | Path) -> dict[str, object]:
    return strict_json_bytes(Path(path).read_bytes())


def _exact(value: object, keys: set[str], label: str) -> dict[str, object]:
    require(type(value) is dict and set(value) == keys, f"{label} fields are invalid")
    return value


def _timestamp(value: object, label: str) -> datetime:
    require(type(value) is str, f"{label} timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise DeltaError(f"{label} timestamp is invalid") from None
    require(parsed.utcoffset() is not None, f"{label} timestamp requires timezone")
    return parsed.astimezone(timezone.utc)


def _file_identity(value: object, *, nullable: bool = False) -> dict[str, object] | None:
    if value is None and nullable:
        return None
    item = _exact(value, {"sha256", "size_bytes"}, "file identity")
    require(type(item["sha256"]) is str and HEX64.fullmatch(item["sha256"]),
            "file identity SHA-256 is invalid")
    require(type(item["size_bytes"]) is int and item["size_bytes"] > 0,
            "file identity size is invalid")
    return item


def _parquet_identity(value: object) -> dict[str, object]:
    item = _exact(value, {"sha256", "size_bytes", "row_count",
                          "parquet_schema_sha256"}, "Parquet identity")
    _file_identity({"sha256": item["sha256"], "size_bytes": item["size_bytes"]})
    require(type(item["row_count"]) is int and item["row_count"] > 0,
            "Parquet row count is invalid")
    require(type(item["parquet_schema_sha256"]) is str
            and HEX64.fullmatch(item["parquet_schema_sha256"]),
            "Parquet schema SHA-256 is invalid")
    return item


def contract_for_domain(domain: str) -> dict[str, object]:
    """Return a copy of the pure fixed-path contract used by local producers."""
    require(domain in DOMAIN_CONTRACTS,
            "delta domain is not supported")
    item = DOMAIN_CONTRACTS[domain]
    return {
        "domain": domain,
        "payloads": dict(item["payloads"]),
        "baseline": list(item["baseline"]),
        "domain_dir": item["domain_dir"],
        "status_path": item["status_path"],
        "metadata": list(item["metadata"]),
    }


def validate_delta_document(value: object) -> dict[str, object]:
    """Validate the closed transfer contract without host or data dependencies."""
    root = _exact(value, {"schema_version", "status", "delta_id",
                          "generated_at_utc", "domain", "producer", "run",
                          "baseline", "domain_metadata", "payloads"}, "delta")
    require(root["schema_version"] == SCHEMA_VERSION and root["status"] == "CANDIDATE",
            "delta schema version or status is invalid")
    require(type(root["delta_id"]) is str and SAFE_ID.fullmatch(root["delta_id"]),
            "delta_id is invalid")
    _timestamp(root["generated_at_utc"], "generated_at_utc")
    require(root["domain"] in DOMAIN_CONTRACTS,
            "delta domain is not supported")
    contract = DOMAIN_CONTRACTS[root["domain"]]

    producer = _exact(root["producer"], {"commit", "tree", "origin"}, "producer")
    require(type(producer["commit"]) is str and HEX40.fullmatch(producer["commit"])
            and type(producer["tree"]) is str and HEX40.fullmatch(producer["tree"]),
            "producer Git identity is invalid")
    require(producer["origin"] in CANONICAL_ORIGINS, "producer origin is invalid")

    run = _exact(root["run"], {"run_id", "git_head", "business_status", "published"}, "run")
    require(type(run["run_id"]) is str and RUN_ID.fullmatch(run["run_id"]),
            "run_id is invalid")
    require(run["git_head"] == producer["commit"], "run Git identity differs from producer")
    require(run["business_status"] in {"initialized", "updated", "no_change"}
            and run["published"] is False, "local run publication state is invalid")

    baseline = _exact(root["baseline"], {"files"}, "baseline")
    files = baseline["files"]
    require(type(files) is dict and set(files) == set(contract["baseline"]),
            "baseline file set is invalid")
    for path, identity in files.items():
        nullable = path not in {CROP_LEGACY_PROGRESS, CROP_LEGACY_CONDITION}
        _file_identity(identity, nullable=nullable)
    require((files.get(CROP_PROGRESS) is None) == (files.get(CROP_CONDITION) is None),
            "crop stable baseline must be a complete pair")
    require((files.get(FAS_STABLE) is None) == (files.get(FAS_MANIFEST) is None),
            "FAS stable baseline must include its manifest")
    if root["domain"] in {"canada_canola", "brazil_soy", "canola_exports", "commodity_positions", "foreign_fx"}:
        require(len({files[path] is None for path in contract["baseline"]}) == 1,
                "canola baseline must include data, evidence and status together")

    metadata = root["domain_metadata"]
    require(type(metadata) is dict and set(metadata) == set(contract["metadata"]),
            "domain metadata fields are invalid")
    if root["domain"] == "soybean_crop_progress":
        require(type(metadata["current_year"]) is int and metadata["current_year"] >= 2021,
                "crop current_year is invalid")
        _timestamp(metadata["retrieved_at_utc"], "crop retrieved_at_utc")
        raw_match = (re.fullmatch(
            r"01_data/raw/soybean_crop_progress/"
            r"nass_soybeans_crop_weekly_([0-9]{4})_"
            r"([0-9]{8}T(?:[0-9]{6}|[0-9]{12})Z)\.json",
            metadata["raw_snapshot"])
            if type(metadata["raw_snapshot"]) is str else None)
        calendar_valid = False
        if raw_match is not None:
            captured = raw_match.group(2)
            try:
                datetime.strptime(
                    captured,
                    "%Y%m%dT%H%M%SZ" if len(captured) == 16
                    else "%Y%m%dT%H%M%S%fZ")
                calendar_valid = True
            except ValueError:
                pass
        require(raw_match is not None
                and calendar_valid
                and int(raw_match.group(1)) == metadata["current_year"]
                and raw_match.group(2)[:4] == raw_match.group(1),
                "crop raw snapshot identity is invalid")
        counts = _exact(metadata["duplicate_counts"], {"PROGRESS", "CONDITION"},
                        "crop duplicate counts")
        require(all(type(item) is int and item >= 0 for item in counts.values()),
                "crop duplicate counts are invalid")
        require(type(metadata["source_manifest_sha256"]) is str
                and HEX64.fullmatch(metadata["source_manifest_sha256"]),
                "crop source manifest identity is invalid")
    elif root["domain"] == "foreign_fx":
        require(type(metadata["record_count"]) is int and metadata["record_count"] > 0, "FX record count invalid")
        for key in ("added", "revised"):
            require(type(metadata[key]) is int and 0 <= metadata[key] <= metadata["record_count"], "FX change count invalid")
        dates = _exact(metadata["latest_dates"], {"BRL", "CAD", "AUD", "MYR", "IDR", "THB", "INR", "CNY"}, "FX latest dates")
        for value in dates.values():
            require(type(value) is str and date.fromisoformat(value).isoformat() == value, "FX latest date invalid")
    elif root["domain"] == "commodity_positions":
        require(type(metadata["record_count"]) is int and metadata["record_count"] > 0,
                "positions record count invalid")
        dates = metadata["latest_dates"]
        require(type(dates) is dict and dates, "positions latest dates invalid")
        series = (r"(?:(?:sugar|rapeseed|soybean|palm)/(?:foreign/[a-z0-9_]+/(?:combined|futures_only)|domestic/[A-Z]+[0-9]*)"
                  r"|sugar/domestic/SR/goldman_official_product_v1)")
        for key, value in dates.items():
            require(type(key) is str and re.fullmatch(series, key) and type(value) is str
                    and date.fromisoformat(value).isoformat() == value, "positions report series invalid")
        for name in ("added_partitions", "revised_partitions"):
            values = metadata[name]
            require(type(values) is list and all(type(v) is str for v in values)
                    and values == sorted(set(values)), "positions partition list invalid")
            for value in values:
                require(re.fullmatch(series + r"/\d{4}-\d{2}-\d{2}", value)
                        and date.fromisoformat(value[-10:]).isoformat() == value[-10:],
                        "positions partition invalid")
        require(not set(metadata["added_partitions"]) & set(metadata["revised_partitions"]),
                "positions partition changes overlap")
    elif root["domain"] == "canola_exports":
        require(type(metadata["record_count"]) is int and metadata["record_count"] > 0,
                "export record count is invalid")
        cutoff = metadata["latest_cutoff"]
        require(type(cutoff) is str and date.fromisoformat(cutoff).isoformat() == cutoff,
                "export latest cutoff is invalid")
        years = metadata["crop_years"]
        require(type(years) is list and years and all(type(year) is str for year in years)
                and years == sorted(set(years)), "export crop years are invalid")
        for year in years:
            require(re.fullmatch(r"20\d{2}-20\d{2}", year)
                    and int(year[5:]) == int(year[:4]) + 1, "export crop year is invalid")
    elif root["domain"] == "brazil_soy":
        require(type(metadata["record_count"]) is int and metadata["record_count"] > 0,
                "Brazil record count is invalid")
        require(type(metadata["latest_dates"]) is dict and metadata["latest_dates"], "Brazil latest dates invalid")
        for key, value in metadata["latest_dates"].items():
            _brazil_revision_keys([key + "/" + value])
        _brazil_revision_keys(metadata["revision_keys"])
    elif root["domain"] == "canada_canola":
        require(type(metadata["record_count"]) is int and metadata["record_count"] > 0,
                "canola record count is invalid")
        require(type(metadata["latest_dates"]) is dict and metadata["latest_dates"],
                "canola latest dates are invalid")
        for key, value in metadata["latest_dates"].items():
            require(type(key) is str and re.fullmatch(
                r"(?:SK|AB|MB)/(?:PLANTED|HARVESTED|GOOD_EXCELLENT|PRE_EMERGING|SEEDLING|ROSETTE|BOLTING|FLOWERING|PODDED|RIPE)", key),
                "canola latest date key is invalid")
            require(type(value) is str and date.fromisoformat(value).isoformat() == value,
                    "canola latest date is invalid")
        _canola_revision_keys(metadata["revision_keys"])
    else:
        require(type(metadata["batch_id"]) is str and RUN_ID.fullmatch(metadata["batch_id"]),
                "FAS batch_id is invalid")
        require(metadata["source"] == "usda_fas_esr"
                and metadata["source_release_timezone"] == "America/New_York"
                and metadata["quality_status"] == "passed", "FAS source identity is invalid")
        require(type(metadata["source_latest_week"]) is str
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", metadata["source_latest_week"]),
                "FAS latest week is invalid")
        try:
            date.fromisoformat(metadata["source_latest_week"])
        except ValueError:
            raise DeltaError("FAS latest week is invalid") from None
        require(type(metadata["source_release_time_raw"]) is str
                and bool(metadata["source_release_time_raw"]), "FAS release time is invalid")
        scope = metadata["fetch_scope"]
        if isinstance(scope, dict) and set(scope) == {"report_market_years", "mode", "reconciliation_at"}:
            require(scope["mode"] in {"incremental", "reconciliation"}, "FAS collection mode invalid")
            try:
                checked = datetime.fromisoformat(scope["reconciliation_at"].replace("Z", "+00:00"))
                generated = datetime.fromisoformat(root["generated_at_utc"].replace("Z", "+00:00"))
                require(checked.tzinfo is not None and checked <= generated, "FAS reconciliation timestamp invalid")
            except (ValueError, TypeError, AttributeError):
                raise DeltaError("FAS reconciliation timestamp invalid") from None
        else:
            scope = _exact(scope, {"report_market_years"}, "FAS fetch scope")
        years = scope["report_market_years"]
        require(type(years) is list and years and all(type(year) is int and year >= 2000 for year in years)
                and len(years) == len(set(years)), "FAS report market years are invalid")
        for key in ("raw_snapshot_sha256", "raw_manifest_sha256"):
            require(type(metadata[key]) is str and HEX64.fullmatch(metadata[key]),
                    f"FAS {key} is invalid")

    payloads = root["payloads"]
    require(type(payloads) is dict and set(payloads) == set(contract["payloads"]),
            "delta payload file set is invalid")
    for identity in payloads.values():
        if root["domain"] in {"canada_canola", "brazil_soy", "canola_exports", "commodity_positions", "foreign_fx"}:
            _file_identity(identity)
        else:
            _parquet_identity(identity)
        if root["domain"] == "commodity_positions":
            require(identity["size_bytes"] <= 384 * 1024 * 1024, "positions payload size bound exceeded")
    return root


def _canola_revision_keys(value: object) -> list[str]:
    require(type(value) is list and all(type(key) is str for key in value)
            and len(value) == len(set(value)), "canola revision keys are invalid")
    for key in value:
        require(re.fullmatch(
            r"(?:SK|AB|MB)/(?:PLANTED|HARVESTED|GOOD_EXCELLENT|PRE_EMERGING|SEEDLING|ROSETTE|BOLTING|FLOWERING|PODDED|RIPE)/[0-9]{4}-[0-9]{2}-[0-9]{2}", key),
            "canola revision key is invalid")
        require(date.fromisoformat(key.rsplit("/", 1)[1]).isoformat() == key.rsplit("/", 1)[1],
                "canola revision key date is invalid")
    return value


def _canola_observations(candidate_path: Path, baseline_path: Path | None,
                         evidence: dict, revision_keys: list[str]) -> dict:
    """Use image business validators; preserve history and verify archived bytes.

    Official tables remain manually reviewed. Source bytes and locators are
    evidence, not an assertion that a generic PDF parser extracted each value.
    """
    from agri_research_agent.pipelines.canada_canola import (
        RECORD_FIELDS, check_source_url, import_workbook, load_bundle,
    )
    candidate = load_bundle(candidate_path)
    baseline = load_bundle(baseline_path) if baseline_path is not None else None
    def key(row):
        return "/".join(row[field] for field in ("province", "metric", "date"))
    old = {key(row): row for row in baseline["records"]} if baseline else {}
    new = {key(row): row for row in candidate["records"]}
    require(old.keys() <= new.keys(), "canola history deletion is forbidden")
    require(baseline is None or candidate["import_notes"] == baseline["import_notes"],
            "canola historical import notes changed")
    revised = {item for item in old if old[item] != new[item]}
    require(revised == set(_canola_revision_keys(revision_keys)),
            "canola history revision requires its exact explicit keys")
    changed = [new[item] for item in sorted(new.keys() - old.keys() | revised)]
    _exact(evidence, {"schema_version", "sources"}, "canola source evidence")
    require(evidence["schema_version"] == "canada-canola-source-evidence/1"
            and type(evidence["sources"]) is list, "canola source evidence schema invalid")
    reports, workbooks = {}, {}
    total_bytes = 0
    for item in evidence["sources"]:
        _exact(item, {"kind", "sha256", "bytes_base64", "province", "source_url", "retrieved_at"},
               "canola source")
        require(item["kind"] in {"workbook", "report"}
                and type(item["sha256"]) is str and HEX64.fullmatch(item["sha256"])
                and type(item["bytes_base64"]) is str and len(item["bytes_base64"]) <= 28_000_000,
                "canola source identity invalid")
        raw = base64.b64decode(item["bytes_base64"], validate=True)
        total_bytes += len(raw)
        require(raw and len(raw) <= 20_000_000 and total_bytes <= 100_000_000
                and sha256_bytes(raw) == item["sha256"], "canola source byte identity mismatch")
        if item["kind"] == "report":
            check_source_url(item["province"], item["source_url"])
            _timestamp(item["retrieved_at"], "canola source retrieval")
            source_key = (item["province"], item["source_url"], item["sha256"], item["retrieved_at"])
            require(source_key not in reports, "duplicate canola report evidence")
            reports[source_key] = item
        else:
            require(baseline is None and item["province"] is None and item["source_url"] is None
                    and item["retrieved_at"] is None and item["sha256"] not in workbooks,
                    "workbook evidence is only valid for first historical import")
            with tempfile.TemporaryDirectory(prefix="canola-source-") as temporary:
                path = Path(temporary) / "source.xlsx"
                path.write_bytes(raw)
                workbooks[item["sha256"]] = {key(row): row for row in import_workbook(path)["records"]}
    required_reports, required_workbooks = set(), set()
    for row in changed:
        if row["date_basis"] == "report_cutoff":
            source_key = (row["province"], row["source_url"], row["source_sha256"], row["retrieved_at"])
            require(source_key in reports, "canola observation lacks archived official source")
            required_reports.add(source_key)
        else:
            require(baseline is None and row["source_sha256"] in workbooks,
                    "canola workbook data requires first-import evidence")
            expected = workbooks[row["source_sha256"]].get(key(row))
            require(expected is not None and all(row[field] == expected[field]
                    for field in RECORD_FIELDS - {"retrieved_at"}), "canola workbook observation mismatch")
            required_workbooks.add(row["source_sha256"])
    require(set(reports) == required_reports and set(workbooks) == required_workbooks,
            "canola source evidence contains unused or missing sources")
    for digest, rows in workbooks.items():
        actual = {key(row) for row in changed if row["date_basis"] == "workbook_date"
                  and row["source_sha256"] == digest}
        require(actual == set(rows), "canola first import omitted historical workbook records")
    latest = {}
    for row in candidate["records"]:
        group = row["province"] + "/" + row["metric"]
        latest[group] = max(latest.get(group, ""), row["date"])
    return {"business_changed": bool(changed), "added": len(new.keys() - old.keys()),
            "revised": len(revised), "unchanged": len(old) - len(revised),
            "record_count": len(new), "latest_dates": latest}


def _brazil_revision_keys(value: object) -> list[str]:
    require(type(value) is list and all(type(key) is str for key in value)
            and len(value) == len(set(value)), "Brazil revision keys are invalid")
    for key in value:
        match = re.fullmatch(r"(20[0-9]{2})/(20[0-9]{2})/(BR|PA|TO|MA|PI|BA|MT|MS|GO|MG|SP|PR|SC|RS)/(PLANTED|HARVESTED|EMERGENCE|VEGETATIVE|FLOWERING|GRAIN_FILLING|MATURING|STAGE_HARVEST)/([0-9]{4}-[0-9]{2}-[0-9]{2})", key)
        require(match is not None, "Brazil revision key is invalid")
        start, end, region, metric, day = match.groups()
        require(int(end) == int(start) + 1 and date(int(start), 9, 1) <= date.fromisoformat(day) <= date(int(end), 8, 31),
                "Brazil revision key season/date invalid")
        require(metric in {"PLANTED", "HARVESTED"} or region == "BR", "Brazil growth is national only")
    return value


def _brazil_observations(candidate_path: Path, baseline_path: Path | None, evidence: dict, revision_keys: list[str]) -> dict:
    from agri_research_agent.pipelines.brazil_soy import FIELDS, check_source_url, import_workbook, load_bundle, parse_area_reference
    candidate = load_bundle(candidate_path)
    baseline = load_bundle(baseline_path) if baseline_path is not None else None
    def key(row):
        return "/".join(row[field] for field in ("season", "region", "metric", "date"))
    old = {key(row): row for row in baseline["records"]} if baseline else {}
    new = {key(row): row for row in candidate["records"]}
    require(old.keys() <= new.keys(), "Brazil history deletion is forbidden")
    require(baseline is None or candidate["import_notes"] == baseline["import_notes"], "Brazil historical notes changed")
    revised = {item for item in old if old[item] != new[item]}
    require(revised == set(_brazil_revision_keys(revision_keys)), "Brazil revision requires exact explicit keys")
    changed = [new[item] for item in sorted(new.keys() - old.keys() | revised)]
    area = candidate.get("area_reference")
    previous_area = baseline.get("area_reference") if baseline else None
    require(not previous_area or area is not None, "Brazil area reference deletion is forbidden")
    require(not previous_area or (area["season"], area["published_at"]) >=
            (previous_area["season"], previous_area["published_at"]), "Brazil area reference cannot move backwards")
    area_changed = area != previous_area
    _exact(evidence, {"schema_version", "sources"}, "Brazil source evidence")
    require(evidence["schema_version"] == "brazil-soy-source-evidence/1" and type(evidence["sources"]) is list,
            "Brazil source evidence schema invalid")
    reports, area_reports, workbooks, total_bytes = {}, {}, {}, 0
    for item in evidence["sources"]:
        _exact(item, {"kind", "sha256", "bytes_base64", "source_url", "retrieved_at", "published_at"}, "Brazil source")
        require(item["kind"] in {"workbook", "report", "area_report"} and type(item["sha256"]) is str and HEX64.fullmatch(item["sha256"])
                and type(item["bytes_base64"]) is str and len(item["bytes_base64"]) <= 28_000_000, "Brazil source identity invalid")
        raw = base64.b64decode(item["bytes_base64"], validate=True)
        total_bytes += len(raw)
        require(raw and len(raw) <= 20_000_000 and total_bytes <= 100_000_000 and sha256_bytes(raw) == item["sha256"],
                "Brazil source byte identity mismatch")
        if item["kind"] in {"report", "area_report"}:
            check_source_url(item["source_url"])
            _timestamp(item["retrieved_at"], "Brazil retrieval")
            require(type(item["published_at"]) is str and date.fromisoformat(item["published_at"]) <= date.today(),
                    "Brazil report publication invalid")
            source_key = (item["source_url"], item["sha256"], item["retrieved_at"], item["published_at"])
            collection = reports if item["kind"] == "report" else area_reports
            require(source_key not in collection, "duplicate Brazil source evidence")
            collection[source_key] = item
        else:
            require(baseline is None and item["source_url"] is None and item["retrieved_at"] is None
                    and item["published_at"] is None and item["sha256"] not in workbooks,
                    "Brazil workbook evidence only valid for first import")
            with tempfile.TemporaryDirectory(prefix="brazil-source-") as temporary:
                path = Path(temporary) / "source.xlsm"
                path.write_bytes(raw)
                workbooks[item["sha256"]] = {key(row): row for row in import_workbook(path)["records"]}
    required_reports, required_workbooks = set(), set()
    required_area = set()
    if area_changed and area:
        import io
        area_key = (area["source_url"], area["source_sha256"], area["retrieved_at"], area["published_at"])
        require(area_key in area_reports, "Brazil area reference lacks archived official report")
        source = area_reports[area_key]
        expected = parse_area_reference(io.BytesIO(base64.b64decode(source["bytes_base64"], validate=True)), source)
        require(expected == area, "Brazil area reference differs from archived source")
        required_area.add(area_key)
    for row in changed:
        if row["date_basis"] == "report_cutoff":
            source_key = (row["source_url"], row["source_sha256"], row["retrieved_at"], row["published_at"])
            require(source_key in reports, "Brazil observation lacks archived official report")
            required_reports.add(source_key)
        else:
            require(baseline is None and row["source_sha256"] in workbooks, "Brazil workbook requires first-import evidence")
            expected = workbooks[row["source_sha256"]].get(key(row))
            require(expected is not None and all(row[field] == expected[field] for field in FIELDS - {"retrieved_at"}),
                    "Brazil historical workbook observation mismatch")
            required_workbooks.add(row["source_sha256"])
    require(set(reports) == required_reports and set(workbooks) == required_workbooks, "Brazil evidence contains missing or unused sources")
    require(set(area_reports) == required_area, "Brazil area evidence contains missing or unused sources")
    for digest, rows in workbooks.items():
        actual = {key(row) for row in changed if row["date_basis"] == "workbook_date" and row["source_sha256"] == digest}
        require(actual == set(rows), "Brazil first import omitted historical records")
    latest = {}
    for row in candidate["records"]:
        group = "/".join(row[field] for field in ("season", "region", "metric"))
        latest[group] = max(latest.get(group, ""), row["date"])
    return {"business_changed": bool(changed) or area_changed, "added": len(new.keys() - old.keys()), "revised": len(revised),
            "unchanged": len(old) - len(revised), "record_count": len(new), "latest_dates": latest}


def _absolute(path: str | Path) -> Path:
    selected = Path(path)
    require(selected.is_absolute() and ".." not in selected.parts
            and selected == Path(os.path.abspath(selected)), "absolute canonical path required")
    return selected


def _no_links(path: str | Path) -> Path:
    selected = _absolute(path)
    for item in (selected, *selected.parents):
        if item.exists() or item.is_symlink():
            require(not item.is_symlink()
                    and not getattr(item, "is_junction", lambda: False)(),
                    "symlink or junction is forbidden")
    return selected


def _under(path: str | Path, parent: Path, *, allow_equal: bool = False) -> Path:
    selected = _no_links(path)
    require((allow_equal and selected == parent) or parent in selected.parents,
            "path is outside its protected namespace")
    return selected


def _protected(path: str | Path, *, exists: bool = True) -> Path:
    selected = _no_links(path)
    require(os.name == "posix" and os.geteuid() == 0,
            "protected operation requires Linux host root")
    require(not exists or selected.exists(), "protected path is missing")
    for item in (selected, *selected.parents):
        if item.exists():
            info = item.stat()
            require(info.st_uid == 0 and not info.st_mode & 0o022,
                    "unprotected ownership or permissions")
            require(stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode),
                    "unsupported protected file type")
    return selected


def _file_set(root: Path) -> dict[str, dict[str, object]]:
    root = _no_links(root)
    require(root.is_dir(), "file-set root is not a directory")
    result = {}
    for path in sorted(root.rglob("*")):
        _no_links(path)
        require(path.is_dir() or path.is_file(), "special file is forbidden")
        if path.is_file():
            require(path.stat().st_nlink == 1, "hard-linked file is forbidden")
            result[path.relative_to(root).as_posix()] = {
                "sha256": sha256_file(path), "size_bytes": path.stat().st_size}
    return result


def _protected_tree(root: Path) -> Path:
    _protected(root)
    for path in root.rglob("*"):
        _protected(path)
    return root


def _make_tree_readonly(root: Path, *, public_read: bool = False) -> None:
    file_mode, directory_mode = ((0o444, 0o555) if public_read else (0o400, 0o500))
    for path in root.rglob("*"):
        path.chmod(directory_mode if path.is_dir() else file_mode)
    root.chmod(directory_mode)


def _write_exclusive(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def _write_json_exclusive(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.sealing")
    linked = False
    try:
        _write_exclusive(temporary, canonical_json_bytes(value))
        os.link(temporary, path)
        linked = True
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            # Once the exclusive hard link exists, cleanup of its hidden twin
            # must not turn a valid sealed receipt into a reported failure.
            if not linked:
                raise


def _atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        _write_exclusive(temporary, canonical_json_bytes(value))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _git_identity(root: Path) -> dict[str, str]:
    _protected_tree(root)
    environment = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent",
        "XDG_CONFIG_HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    def git_bytes(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(root), *args],
                                       env=environment, stderr=subprocess.DEVNULL)
    def git(*args: str) -> str:
        return git_bytes(*args).decode("utf-8", errors="strict").strip()
    require((root / ".git").is_dir(), "source clone must be an independent Git repository")
    require(git("status", "--porcelain=v1", "--untracked-files=all", "--ignored=matching") == "",
            "source clone must be clean")
    require(git("rev-parse", "--is-shallow-repository") == "true",
            "source clone must be shallow")
    require(git("rev-parse", "--abbrev-ref", "HEAD") == "HEAD",
            "source clone must use detached HEAD")
    origin = git("remote", "get-url", "origin")
    require(origin in CANONICAL_ORIGINS, "source clone origin is invalid")
    require(git("replace", "-l") == "", "Git replace refs are forbidden")
    autocrlf_result = subprocess.run(
        ["git", "-C", str(root), "config", "--local", "--get", "core.autocrlf"],
        env=environment, capture_output=True, timeout=10, check=False)
    require(autocrlf_result.returncode in {0, 1}
            and autocrlf_result.stdout.decode("utf-8", errors="strict").strip() in {"", "false"},
            "source clone core.autocrlf must be false")
    listing = git_bytes("ls-files", "-z", "--stage").split(b"\0")
    for record in listing:
        if not record:
            continue
        header, relative_raw = record.split(b"\t", 1)
        mode, blob, stage = header.decode("ascii").split()
        require(mode == "100644" or mode == "100755", "source clone tracked special file is forbidden")
        require(stage == "0", "source clone has an unmerged index entry")
        relative = relative_raw.decode("utf-8", errors="strict")
        path = root / relative
        require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1,
                "source clone tracked file is unsafe")
        require(git_bytes("hash-object", "--no-filters", str(path)).decode().strip() == blob,
                "source clone tracked bytes differ from approved Git blob")
    flags = git("ls-files", "-v").splitlines()
    require(all(line and line[0] == "H" for line in flags),
            "source clone skip-worktree or assume-unchanged state is forbidden")
    subprocess.run(["git", "-C", str(root), "fsck", "--full", "--no-progress"],
                   env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=120, check=True)
    commit, tree = git("rev-parse", "HEAD"), git("show", "-s", "--format=%T", "HEAD")
    require(HEX40.fullmatch(commit) and HEX40.fullmatch(tree), "source clone Git identity is invalid")
    return {"commit": commit, "tree": tree, "origin": origin}


def _validate_policy(value: object) -> dict[str, object]:
    policy = _exact(value, {"schema_version", "status", "policy_id", "domain",
                            "allocation_root", "source_clone", "approved_producer",
                            "validation_image"}, "policy")
    require(policy["schema_version"] == POLICY_VERSION and policy["status"] == "ACTIVE",
            "policy schema version or status is invalid")
    require(type(policy["policy_id"]) is str and SAFE_ID.fullmatch(policy["policy_id"]),
            "policy_id is invalid")
    require(policy["domain"] in DOMAIN_CONTRACTS, "policy domain is invalid")
    allocation = _under(policy["allocation_root"], ALLOCATION_ROOT)
    source = _absolute(policy["source_clone"])
    require(source == ROOT, "policy source clone differs from executing tool checkout")
    producer = _exact(policy["approved_producer"], {"commit", "tree", "origin"},
                      "approved producer")
    require(type(producer["commit"]) is str and HEX40.fullmatch(producer["commit"])
            and type(producer["tree"]) is str and HEX40.fullmatch(producer["tree"])
            and producer["origin"] in CANONICAL_ORIGINS, "approved producer identity is invalid")
    image = _exact(policy["validation_image"], {"image_id", "commit", "tree"},
                   "validation image")
    require(type(image["image_id"]) is str and IMAGE_ID.fullmatch(image["image_id"])
            and type(image["commit"]) is str and HEX40.fullmatch(image["commit"])
            and type(image["tree"]) is str and HEX40.fullmatch(image["tree"]),
            "validation image identity is invalid")
    return policy


def _load_policy(path: str | Path) -> tuple[dict[str, object], str]:
    selected = _protected(_under(path, POLICY_ROOT))
    policy = _validate_policy(read_json(selected))
    require(_git_identity(ROOT) == policy["approved_producer"],
            "approved producer differs from source clone")
    _protected(_under(policy["allocation_root"], ALLOCATION_ROOT))
    return policy, sha256_file(selected)


def _policy_unchanged(path: str | Path, expected_sha256: str) -> None:
    selected = _protected(_under(path, POLICY_ROOT))
    require(sha256_file(selected) == expected_sha256,
            "protected host policy changed during operation")


def _fas_reconciliation_contract():
    # Load this stdlib-only domain contract directly. Importing its package
    # __init__ would also import pandas, which the protected host does not have.
    import importlib.util
    source = ROOT / "03_src/agri_research_agent/soybean_exports/reconciliation.py"
    spec = importlib.util.spec_from_file_location("fas_reconciliation_host_contract", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fas_reconciliation_pointer(policy):
    return _derived(EVIDENCE_ROOT, policy, "fas-reconciliation-current", ".json")


def _load_fas_reconciliation(policy, policy_sha, files):
    """Verify immutable receipt attestation before reusing a monthly check.

    No candidate directory must stay expanded: receive/validation/publication
    receipts and the versioned small check preserve the complete attestation.
    A valid check for an old business snapshot is ignored only after verifying
    its evidence; corrupt or future checks are never silently accepted.
    """
    pointer_path = _fas_reconciliation_pointer(policy)
    if not pointer_path.exists() and not pointer_path.is_symlink():
        return None
    pointer = read_json(_protected(pointer_path))
    _exact(pointer, {"schema_version", "delta_id", "check_sha256"}, "FAS reconciliation pointer")
    require(pointer["schema_version"] == "fas-reconciliation-pointer/1"
            and type(pointer["delta_id"]) is str and SAFE_ID.fullmatch(pointer["delta_id"])
            and type(pointer["check_sha256"]) is str and HEX64.fullmatch(pointer["check_sha256"]),
            "FAS reconciliation pointer identity invalid")
    key = pointer["delta_id"]
    checkpoint_path = _protected(_derived(EVIDENCE_ROOT, policy, key, ".fas-reconciliation.json"))
    require(sha256_file(checkpoint_path) == pointer["check_sha256"], "FAS reconciliation check SHA differs")
    value = read_json(checkpoint_path)
    contract = _fas_reconciliation_contract()
    now = datetime.now(timezone.utc)
    contract.validate(value, now=now)
    require(value["policy_id"] == policy["policy_id"] and value["policy_sha256"] == policy_sha
            and value["delta_id"] == key, "FAS reconciliation policy differs")
    validation_path = _protected(_derived(EVIDENCE_ROOT, policy, key, ".validation.json"))
    publication_path = _protected(_derived(EVIDENCE_ROOT, policy, key, ".publication.json"))
    received_path = _protected(_derived(EVIDENCE_ROOT, policy, key, ".received.json"))
    require(sha256_file(validation_path) == value["validation_report_sha256"]
            and sha256_file(publication_path) == value["publication_receipt_sha256"], "FAS reconciliation receipt SHA differs")
    validation, publication, received = (read_json(path) for path in (validation_path, publication_path, received_path))
    for receipt in (validation, publication, received):
        require(receipt.get("policy_id") == policy["policy_id"] and receipt.get("policy_sha256") == policy_sha
                and receipt.get("delta_id") == key and receipt.get("domain") == "soybean_export_sales",
                "FAS reconciliation receipt namespace differs")
    require(validation.get("schema_version") == "production-data-delta-validation/1"
            and validation.get("status") == "PASS" and validation.get("producer") == policy["approved_producer"]
            and validation.get("validation_image") == policy["validation_image"]
            and validation.get("validated_at_utc") == value["checked_at_utc"], "FAS reconciliation validation differs")
    require(received.get("schema_version") == "production-data-delta-receive/1" and received.get("status") == "RECEIVED"
            and received.get("producer") == policy["approved_producer"]
            and received.get("candidate_files") == validation.get("candidate_files")
            and received.get("transfer_manifest_sha256") == validation.get("transfer_manifest_sha256")
            and sha256_file(received_path) == validation.get("receive_receipt_sha256"), "FAS reconciliation receive chain differs")
    semantic = validation["semantic"]
    require(semantic.get("status") == "PASS" and semantic.get("domain") == "soybean_export_sales"
            and semantic.get("image") == {key: policy["validation_image"][key] for key in ("commit", "tree")}
            and semantic["observations"].get("business_changed") is False, "FAS reconciliation semantic proof differs")
    observed = semantic["observations"].get("reconciliation_checked")
    expected = {key: value[key] for key in ("baseline_sha256", "manifest_sha256", "reconciliation_at_utc",
                                          "report_market_years", "retained_report_years")}
    require(observed == expected, "FAS reconciliation coverage/baseline proof differs")
    require(publication.get("schema_version") == "production-data-delta-publication/1"
            and publication.get("status") == "NO_CHANGE" and publication.get("backup_path") is None
            and publication.get("validation_report_sha256") == value["validation_report_sha256"],
            "FAS reconciliation NO_CHANGE publication required")
    published = contract.timestamp(publication.get("published_at_utc"))
    require(contract.timestamp(value["checked_at_utc"]) <= published <= now, "FAS reconciliation publication time differs")
    formal = publication.get("formal_files")
    require(type(formal) is dict and set(formal) == {FAS_STABLE, FAS_MANIFEST, FAS_STATUS}, "FAS reconciliation formal file set differs")
    for item in formal.values():
        _file_identity(item)
    require(formal[FAS_STABLE]["sha256"] == value["baseline_sha256"]
            and formal[FAS_MANIFEST]["sha256"] == value["manifest_sha256"], "FAS reconciliation published baseline differs")
    if any(formal[key] != files[key] for key in (FAS_STABLE, FAS_MANIFEST)):
        return None
    return value


def _check_fas_reconciliation_claim(policy, policy_sha, delta):
    if delta["domain"] != "soybean_export_sales" or delta["domain_metadata"]["fetch_scope"].get("mode") != "incremental":
        return
    files = delta["baseline"]["files"]
    require(files[FAS_MANIFEST] is not None, "incremental FAS collection requires a formal baseline")
    manifest = read_json(_protected(Path(policy["allocation_root"]) / FAS_MANIFEST))
    prior = manifest["fetch_scope"].get("reconciliation_at", manifest["fetch_completed_at_utc"])
    contract = _fas_reconciliation_contract()
    check = _load_fas_reconciliation(policy, policy_sha, files)
    allowed = max([contract.timestamp(prior)] + ([] if check is None else [contract.timestamp(check["reconciliation_at_utc"])]))
    require(contract.timestamp(delta["domain_metadata"]["fetch_scope"]["reconciliation_at"]) == allowed,
            "FAS collection watermark lacks current protected evidence")


def _record_fas_reconciliation(policy, policy_sha, delta, report, validation_sha, publication):
    if delta["domain"] != "soybean_export_sales" or delta["domain_metadata"]["fetch_scope"].get("mode") != "reconciliation":
        return
    contract = _fas_reconciliation_contract()
    observed = report["semantic"]["observations"]["reconciliation_checked"]
    require(publication["status"] == "NO_CHANGE" and report["semantic"]["observations"]["business_changed"] is False,
            "FAS check requires successful NO_CHANGE validation/publication")
    publication_path = _protected(_derived(EVIDENCE_ROOT, policy, delta["delta_id"], ".publication.json"))
    require(read_json(publication_path) == publication, "FAS reconciliation publication receipt differs")
    value = {"schema_version": contract.SCHEMA, "policy_id": policy["policy_id"], "policy_sha256": policy_sha,
        "delta_id": delta["delta_id"], "checked_at_utc": report["validated_at_utc"],
        "validation_report_sha256": validation_sha, "publication_receipt_sha256": sha256_file(publication_path), **observed}
    contract.validate(value, now=datetime.now(timezone.utc))
    require(value["baseline_sha256"] == delta["baseline"]["files"][FAS_STABLE]["sha256"]
            and value["manifest_sha256"] == delta["baseline"]["files"][FAS_MANIFEST]["sha256"], "FAS reconciliation snapshot differs")
    checkpoint = _derived(EVIDENCE_ROOT, policy, delta["delta_id"], ".fas-reconciliation.json")
    _protected(checkpoint.parent)
    pointer = _fas_reconciliation_pointer(policy)
    if pointer.exists() or pointer.is_symlink():
        _load_fas_reconciliation(policy, policy_sha, delta["baseline"]["files"])
    previous = _protected(pointer).read_bytes() if pointer.exists() or pointer.is_symlink() else None
    _write_json_exclusive(checkpoint, value)
    checkpoint.chmod(0o400)
    try:
        _atomic_json(pointer, {"schema_version": "fas-reconciliation-pointer/1", "delta_id": delta["delta_id"],
                               "check_sha256": sha256_file(checkpoint)})
        require(_load_fas_reconciliation(policy, policy_sha, delta["baseline"]["files"]) == value,
                "FAS reconciliation pointer failed read-back")
    except Exception:
        if previous is None:
            pointer.unlink(missing_ok=True)
        else:
            restore = pointer.with_name(".fas-check-restore-" + uuid.uuid4().hex)
            _write_exclusive(restore, previous)
            os.replace(restore, pointer)
        raise


def snapshot_fx_baseline(policy_path: str | Path, *, resolved_positions=False) -> dict[str, object]:
    """Return fixed approved domain bytes consistently under the allocation lock."""
    policy, policy_sha = _load_policy(policy_path)
    domain = policy["domain"]
    require(domain in {"foreign_fx", "canola_exports", "commodity_positions", "soybean_crop_progress", "soybean_export_sales", "brazil_soy"},
            "baseline export is restricted to the scheduled allowlist")
    allocation = _protected(_under(policy["allocation_root"], ALLOCATION_ROOT))
    contract = DOMAIN_CONTRACTS[domain]
    with _lock(allocation):
        formal = _under(allocation / contract["domain_dir"], allocation)
        if domain == "foreign_fx" and formal.exists():
            require(set(_file_set(_protected_tree(formal))) <= {"daily.json", "source_evidence.json", "status.json"},
                    "FX baseline has unmanaged files")
        files, contents = {}, {}
        for relative in contract["baseline"]:
            path = _under(allocation / relative, allocation)
            identity = _actual_identity(path)
            files[relative] = identity
            if identity is None:
                contents[relative] = None
            else:
                _protected(path)
                # The positions archive embeds four domains and their source
                # evidence. Its transport budget already allows 256 MiB;
                # applying the FX file ceiling stopped normal daily growth.
                limit = (256 if domain == "commodity_positions" and relative == POSITIONS_STABLE else 64) * 1024 * 1024
                require(identity["size_bytes"] <= limit, "baseline size bound exceeded")
                raw = path.read_bytes()
                require(len(raw) == identity["size_bytes"] and hashlib.sha256(raw).hexdigest() == identity["sha256"],
                        "FX baseline changed while reading")
                contents[relative] = base64.b64encode(raw).decode("ascii")
        if domain in {"foreign_fx", "canola_exports", "commodity_positions", "brazil_soy"}:
            require(len({value is None for value in files.values()}) == 1, "FX baseline incomplete")
        else:
            require((files.get(CROP_PROGRESS) is None) == (files.get(CROP_CONDITION) is None), "crop baseline pair incomplete")
            require((files.get(FAS_STABLE) is None) == (files.get(FAS_MANIFEST) is None), "FAS baseline manifest incomplete")
            if domain == "soybean_crop_progress":
                require(files[CROP_LEGACY_PROGRESS] is not None and files[CROP_LEGACY_CONDITION] is not None,
                        "crop historical baseline absent")
        _policy_unchanged(policy_path, policy_sha)
        result = {"schema_version": ("foreign-fx-baseline-snapshot/1" if domain == "foreign_fx"
                                   else "production-domain-baseline-snapshot/1"), "domain": domain,
                "policy_sha256": policy_sha, "producer": policy["approved_producer"],
                "image_id": policy["validation_image"]["image_id"], "allocation_root": str(allocation),
                "files": files, "contents": contents}
        if domain == "soybean_export_sales":
            check = _load_fas_reconciliation(policy, policy_sha, files)
            if check is not None:
                result["fas_reconciliation_check"] = check
        if resolved_positions:
            require(domain == "commodity_positions" and files[POSITIONS_STABLE] is not None,
                    "resolved positions requires an initialized positions baseline")
            sys.path.insert(0, str(ROOT / "03_src"))
            from agri_research_agent.positions import delivery as codec
            raw = codec.canonical(codec.read_archive(allocation / POSITIONS_STABLE))
            require(len(raw) <= codec.MAX_DOCUMENT, "resolved positions baseline exceeds bound")
            result.update(schema_version="production-domain-baseline-snapshot/2",
                resolved_positions={"sha256": codec.digest(raw), "size_bytes": len(raw),
                                    "bytes_base64": base64.b64encode(raw).decode("ascii")})
        return result


def record_fx_failure(policy_path: str | Path, run_id: str, expected_stable_sha256: str, error_type: str) -> dict[str, object]:
    """Record a failed check only against unchanged, already verified FX quotes."""
    policy, policy_sha = _load_policy(policy_path)
    require(policy["domain"] == "foreign_fx", "failed check logging is restricted to FX")
    require(type(run_id) is str and RUN_ID.fullmatch(run_id) and type(expected_stable_sha256) is str
            and HEX64.fullmatch(expected_stable_sha256), "FX failure check identity invalid")
    require(type(error_type) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", error_type), "FX failure type invalid")
    allocation = _protected(_under(policy["allocation_root"], ALLOCATION_ROOT))
    with _lock(allocation):
        stable = _protected(_under(allocation / FX_STABLE, allocation))
        require(sha256_file(stable) == expected_stable_sha256, "FX stable changed since failed check began")
        status_path = _protected(_under(allocation / FX_STATUS, allocation))
        previous = status_path.read_bytes()
        status = read_json(status_path)
        require(status.get("schema_version") == "foreign-fx-update/1" and status.get("stable_sha256") == expected_stable_sha256,
                "FX existing status is not bound to current quotes")
        checked_at = datetime.now(timezone.utc).isoformat()
        status.update(result="FAILED", checked_at=checked_at, run_id=run_id, error=error_type)
        _policy_unchanged(policy_path, policy_sha)
        try:
            _atomic_json(status_path, status)
        except Exception:
            restore = status_path.with_name(".status.restore-" + uuid.uuid4().hex)
            _write_exclusive(restore, previous)
            os.replace(restore, status_path)
            raise
        return {"schema_version": "foreign-fx-failed-check/1", "status": "RECORDED", "policy_sha256": policy_sha,
                "stable_sha256": expected_stable_sha256, "checked_at": checked_at}


def _derived(root: Path, policy: dict[str, object], delta_id: str, suffix: str = "") -> Path:
    require(SAFE_ID.fullmatch(delta_id) is not None, "delta_id is invalid")
    return root / str(policy["policy_id"]) / (delta_id + suffix)


def _actual_identity(path: Path) -> dict[str, object] | None:
    if not path.exists() and not path.is_symlink():
        return None
    _no_links(path)
    require(path.is_file() and path.stat().st_nlink == 1, "baseline must be a regular file")
    return {"sha256": sha256_file(path), "size_bytes": path.stat().st_size}


def _check_baseline(policy: dict[str, object], delta: dict[str, object]) -> None:
    allocation = _protected(_under(policy["allocation_root"], ALLOCATION_ROOT))
    for relative, expected in delta["baseline"]["files"].items():
        path = _under(allocation / relative, allocation)
        if expected is not None:
            _protected(path)
        require(_actual_identity(path) == expected, "production baseline drift detected")


def _candidate_files(candidate: Path, delta: dict[str, object]) -> dict[str, dict[str, object]]:
    expected_names = {MANIFEST_NAME, *delta["payloads"]}
    actual = _file_set(candidate)
    require(set(actual) == expected_names, "candidate contains missing or extra files")
    for name, identity in delta["payloads"].items():
        observed = actual[name]
        require(observed["sha256"] == identity["sha256"]
                and observed["size_bytes"] == identity["size_bytes"],
                "candidate payload identity mismatch")
    return actual


def _receive_receipt(policy: dict[str, object], policy_sha: str,
                     delta: dict[str, object], candidate_files: dict[str, object]) -> tuple[dict[str, object], str]:
    path = _protected(_derived(EVIDENCE_ROOT, policy, delta["delta_id"], ".received.json"))
    receipt = read_json(path)
    _exact(receipt, {"schema_version", "status", "received_at_utc", "policy_id",
                     "policy_sha256", "delta_id", "domain",
                     "transfer_manifest_sha256", "candidate_path",
                     "candidate_files", "producer"}, "receive receipt")
    require(receipt["schema_version"] == "production-data-delta-receive/1"
            and receipt["status"] == "RECEIVED"
            and receipt["policy_id"] == policy["policy_id"]
            and receipt["policy_sha256"] == policy_sha
            and receipt["delta_id"] == delta["delta_id"]
            and receipt["domain"] == delta["domain"]
            and receipt["producer"] == policy["approved_producer"]
            and receipt["transfer_manifest_sha256"]
                == sha256_file(_derived(CANDIDATE_ROOT, policy, delta["delta_id"]) / MANIFEST_NAME)
            and receipt["candidate_path"]
                == str(_derived(CANDIDATE_ROOT, policy, delta["delta_id"]))
            and receipt["candidate_files"] == candidate_files,
            "receive receipt identity mismatch")
    return receipt, sha256_file(path)


def stage_upload(policy_path: str | Path, upload_dir: str | Path,
                 transfer_manifest_sha256: str) -> dict[str, object]:
    """Copy an untrusted transport drop into a new protected incoming directory.

    The upload namespace may be owned by the restricted transport account.  It
    is never consumed directly: this function validates a fixed file set twice,
    copies exclusively as root, and makes the sealed result world-readable but
    writable only by root for the later read-only worker mount.
    """
    policy, policy_sha = _load_policy(policy_path)
    require(HEX64.fullmatch(transfer_manifest_sha256) is not None,
            "transfer manifest SHA-256 is invalid")
    upload = _under(upload_dir, UPLOAD_ROOT)
    require(upload.is_dir(), "transport upload directory is missing")
    manifest = upload / MANIFEST_NAME
    require(sha256_file(manifest) == transfer_manifest_sha256,
            "transport manifest SHA-256 mismatch")
    delta = validate_delta_document(read_json(manifest))
    require(delta["domain"] == policy["domain"]
            and delta["producer"] == policy["approved_producer"],
            "transport delta differs from host policy")
    before = _file_set(upload)
    expected_names = {MANIFEST_NAME, *delta["payloads"]}
    require(set(before) == expected_names, "transport upload contains missing or extra files")
    for name, identity in delta["payloads"].items():
        require(before[name]["sha256"] == identity["sha256"]
                and before[name]["size_bytes"] == identity["size_bytes"],
                "transport payload identity mismatch")
    incoming = _derived(INCOMING_ROOT, policy, delta["delta_id"])
    _protected(incoming.parent)
    require(not incoming.exists() and not incoming.is_symlink(), "sealed incoming already exists")
    incoming.mkdir(mode=0o700)
    try:
        for name in sorted(expected_names):
            _write_exclusive(incoming / name, (upload / name).read_bytes())
        require(_file_set(upload) == before, "transport upload changed while sealing")
        require(_file_set(incoming) == before, "sealed incoming copy mismatch")
        _make_tree_readonly(incoming, public_read=True)
        _policy_unchanged(policy_path, policy_sha)
    except Exception:
        # Partial sealed input is retained and its delta_id cannot be reused.
        raise
    return {
        "schema_version": "production-data-delta-upload-stage/1", "status": "SEALED",
        "sealed_at_utc": datetime.now(timezone.utc).isoformat(),
        "policy_id": policy["policy_id"], "policy_sha256": policy_sha,
        "delta_id": delta["delta_id"], "domain": delta["domain"],
        "transfer_manifest_sha256": transfer_manifest_sha256,
        "incoming_path": str(incoming), "incoming_files": before,
    }


def receive(policy_path: str | Path, incoming_dir: str | Path,
            transfer_manifest_sha256: str) -> dict[str, object]:
    policy, policy_sha = _load_policy(policy_path)
    require(HEX64.fullmatch(transfer_manifest_sha256) is not None,
            "transfer manifest SHA-256 is invalid")
    incoming = _protected_tree(_protected(_under(incoming_dir, INCOMING_ROOT)))
    manifest_path = incoming / MANIFEST_NAME
    require(sha256_file(manifest_path) == transfer_manifest_sha256,
            "transfer manifest SHA-256 mismatch")
    delta = validate_delta_document(read_json(manifest_path))
    require(delta["domain"] == policy["domain"], "delta domain differs from policy")
    require(delta["producer"] == policy["approved_producer"],
            "delta producer differs from policy")
    _check_baseline(policy, delta)
    _check_fas_reconciliation_claim(policy, policy_sha, delta)
    incoming_files = _file_set(incoming)
    expected_names = {MANIFEST_NAME, *delta["payloads"]}
    require(set(incoming_files) == expected_names, "incoming contains missing or extra files")
    for name, identity in delta["payloads"].items():
        require(incoming_files[name]["sha256"] == identity["sha256"]
                and incoming_files[name]["size_bytes"] == identity["size_bytes"],
                "incoming payload identity mismatch")

    candidate = _derived(CANDIDATE_ROOT, policy, delta["delta_id"])
    _protected(candidate.parent)
    require(not candidate.exists() and not candidate.is_symlink(), "candidate already exists")
    candidate.mkdir(mode=0o700)
    try:
        for name in sorted(expected_names):
            _write_exclusive(candidate / name, (incoming / name).read_bytes())
        require(_candidate_files(candidate, delta) == incoming_files,
                "candidate copy differs from incoming")
        _make_tree_readonly(candidate, public_read=True)
        _policy_unchanged(policy_path, policy_sha)
    except Exception:
        # The unique candidate is retained as evidence and can never be reused.
        raise
    receipt = {
        "schema_version": "production-data-delta-receive/1", "status": "RECEIVED",
        "received_at_utc": datetime.now(timezone.utc).isoformat(),
        "policy_id": policy["policy_id"], "policy_sha256": policy_sha,
        "delta_id": delta["delta_id"], "domain": delta["domain"],
        "transfer_manifest_sha256": transfer_manifest_sha256,
        "candidate_path": str(candidate), "candidate_files": incoming_files,
        "producer": policy["approved_producer"],
    }
    receipt_path = _derived(EVIDENCE_ROOT, policy, delta["delta_id"], ".received.json")
    _protected(receipt_path.parent)
    _write_json_exclusive(receipt_path, receipt)
    return {**receipt, "receipt_path": str(receipt_path),
            "receipt_sha256": sha256_file(receipt_path)}


def _inspect_image(image: dict[str, str]) -> dict[str, object]:
    raw = subprocess.check_output(["docker", "image", "inspect", image["image_id"]],
                                  stderr=subprocess.DEVNULL, timeout=30)
    # Docker returns an array. Reject duplicate keys and non-finite values just
    # like every other identity document.
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate image inspection field")
            result[key] = value
        return result
    try:
        items = json.loads(raw.decode("utf-8", errors="strict"),
                           object_pairs_hook=pairs,
                           parse_constant=lambda _value: (_ for _ in ()).throw(
                               DeltaError("non-finite image inspection value")))
    except (UnicodeError, json.JSONDecodeError):
        raise DeltaError("validation image inspection is invalid") from None
    require(type(items) is list and len(items) == 1 and type(items[0]) is dict,
            "validation image inspection is invalid")
    info = items[0]
    labels = (info.get("Config") or {}).get("Labels") or {}
    require(info.get("Id") == image["image_id"], "validation image ID mismatch")
    require(labels.get("org.opencontainers.image.revision") == image["commit"]
            and labels.get("market-data.git.tree") == image["tree"],
            "validation image Git identity mismatch")
    return {"image_id": info["Id"], "commit": image["commit"], "tree": image["tree"]}


def _worker(policy: dict[str, object], candidate: Path, *, materialization: Path | None = None) -> dict[str, object]:
    image = policy["validation_image"]
    before = _inspect_image(image)
    name = "production-data-delta-" + uuid.uuid4().hex
    source_dir = ROOT / "09_deploy" / "production_data_delivery"
    allocation = Path(policy["allocation_root"])
    command = [
        "docker", "run", "--rm", "--name", name, "--pull", "never",
        "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--user", "65532:65532",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
        "--mount", f"type=bind,src={candidate},dst=/candidate,readonly",
        "--mount", f"type=bind,src={allocation},dst=/allocation,readonly",
        "--mount", f"type=bind,src={source_dir},dst=/opt/production-data-delivery,readonly",
        "--entrypoint", "python", image["image_id"], "-B",
        "/opt/production-data-delivery/activate_production_data_delta.py",
        "_worker", "--domain", str(policy["domain"]),
        "--expected-commit", image["commit"], "--expected-tree", image["tree"],
    ]
    if policy["domain"] in {"soybean_crop_progress", "soybean_export_sales"}:
        index = command.index("--mount")
        command[index:index] = ["--memory", "768m", "--memory-swap", "768m", "--cpus", "1", "--pids-limit", "96"]
    if materialization is not None:
        require(policy["domain"] in {"soybean_crop_progress", "soybean_export_sales"}, "invalid materializer domain")
        index = command.index("--entrypoint")
        command[index:index] = ["--mount", f"type=bind,src={materialization},dst=/materialized"]
        command.append("--materialize")
    # Positions replays historical source files for both the approved baseline
    # and the candidate, even when just one new report date is appended.
    timeout = 1200 if policy["domain"] == "commodity_positions" else 300
    try:
        completed = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
        require(completed.returncode == 0, "semantic validation worker failed")
        result = strict_json_bytes(completed.stdout)
        require(result.get("schema_version") == "production-data-delta-worker/1"
                and result.get("status") == "PASS" and result.get("domain") == policy["domain"],
                "semantic validation worker result is invalid")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60,
                       check=False)
        listing = subprocess.check_output(
            ["docker", "container", "ls", "-aq", "--filter", f"name=^/{name}$"],
            stderr=subprocess.DEVNULL, timeout=30).strip()
        require(listing == b"", "semantic validation worker was not removed")
    require(_inspect_image(image) == before, "validation image identity changed")
    require(_git_identity(ROOT) == policy["approved_producer"],
            "source clone changed during semantic validation")
    return result


def _seal_materialized(scratch, files):
    """Seal Linux container output after its process has been removed."""
    require(_file_set(scratch) == files, "materialization changed before sealing")
    for name in files:
        path = scratch / name
        require(path.stat().st_uid == 65532, "materializer output owner differs")
        os.chown(path, 0, 0)
        path.chmod(0o444)
    os.chown(scratch, 0, 0)
    scratch.chmod(0o500)
    _protected_tree(scratch)
    require(_file_set(scratch) == files, "materialization changed during sealing")


def _materialize_tables(policy, candidate, delta, report):
    """Create only validated compatibility bytes in isolated owned scratch.

    The source and production allocation remain read-only in this exact-image
    run. No frame library is imported by the protected host. Generated files
    are sealed after the container has exited, checked against the prior
    independent validation, and moved into the existing controlled stage.
    """
    semantic = report["semantic"]
    require(semantic.get("table_transport") is True
            and semantic["observations"]["business_changed"] is True,
            "only changed validated table transport can be materialized")
    expected = semantic.get("compatibility_files")
    require(type(expected) is dict and set(expected) == set(delta["payloads"]),
            "compatibility file set differs from domain")
    for name, identity in expected.items():
        _parquet_identity(identity)
        require(all(identity[key] == delta["payloads"][name][key]
                    for key in ("row_count", "parquet_schema_sha256")), "compatibility schema/count differs")
    scratch = _derived(CANDIDATE_ROOT, policy, delta["delta_id"], ".materialized-" + uuid.uuid4().hex)
    _protected(scratch.parent)
    require(not scratch.exists() and not scratch.is_symlink(), "materialization scratch already exists")
    scratch.mkdir(mode=0o700)
    os.chown(scratch, 65532, 65532)
    # Failure evidence is retained. Never consume or clean a partial output.
    observed = _worker(policy, candidate, materialization=scratch)
    require(observed == semantic, "materializer differs from independent validation")
    require(set(path.name for path in scratch.iterdir()) == set(expected), "materializer output file set differs")
    files = _file_set(scratch)
    require(files == {name: {key: identity[key] for key in ("sha256", "size_bytes")}
                      for name, identity in expected.items()}, "materializer output bytes differ")
    _seal_materialized(scratch, files)
    require(_file_set(scratch) == files, "materialization changed during sealing")
    evidence = _derived(EVIDENCE_ROOT, policy, delta["delta_id"], ".materialization.json")
    _protected(evidence.parent)
    _write_json_exclusive(evidence, {"schema_version": "production-table-materialization/1", "status": "SEALED",
        "policy_id": policy["policy_id"], "delta_id": delta["delta_id"], "domain": delta["domain"],
        "validation_image": policy["validation_image"], "scratch_root": str(scratch), "files": expected,
        "transfer_manifest_sha256": sha256_file(candidate / MANIFEST_NAME), "history_versions_deleted": 0})
    return scratch, expected


def validate(policy_path: str | Path, delta_id: str) -> dict[str, object]:
    policy, policy_sha = _load_policy(policy_path)
    candidate = _protected_tree(_protected(_derived(CANDIDATE_ROOT, policy, delta_id)))
    delta = validate_delta_document(read_json(candidate / MANIFEST_NAME))
    require(delta["delta_id"] == delta_id and delta["domain"] == policy["domain"],
            "candidate identity differs from request")
    before = _candidate_files(candidate, delta)
    _received, receive_sha = _receive_receipt(policy, policy_sha, delta, before)
    _check_baseline(policy, delta)
    report_path = _derived(EVIDENCE_ROOT, policy, delta_id, ".validation.json")
    _protected(report_path.parent)
    generated = datetime.now(timezone.utc).isoformat()
    try:
        _check_fas_reconciliation_claim(policy, policy_sha, delta)
        semantic = _worker(policy, candidate)
        _check_baseline(policy, delta)
        require(_candidate_files(candidate, delta) == before,
                "candidate changed during semantic validation")
        _policy_unchanged(policy_path, policy_sha)
        report = {
            "schema_version": "production-data-delta-validation/1", "status": "PASS",
            "validated_at_utc": generated, "policy_id": policy["policy_id"],
            "policy_sha256": policy_sha, "delta_id": delta_id,
            "domain": delta["domain"], "producer": policy["approved_producer"],
            "validation_image": policy["validation_image"],
            "transfer_manifest_sha256": sha256_file(candidate / MANIFEST_NAME),
            "receive_receipt_sha256": receive_sha,
            "candidate_files": before, "semantic": semantic,
        }
    except Exception as exc:
        report = {
            "schema_version": "production-data-delta-validation/1", "status": "FAIL",
            "validated_at_utc": generated, "policy_id": policy["policy_id"],
            "policy_sha256": policy_sha, "delta_id": delta_id,
            "domain": policy["domain"], "producer": policy["approved_producer"],
            "validation_image": policy["validation_image"],
            "transfer_manifest_sha256": sha256_file(candidate / MANIFEST_NAME),
            "receive_receipt_sha256": receive_sha,
            "candidate_files": before, "error_type": type(exc).__name__,
        }
        _write_json_exclusive(report_path, report)
        raise
    _write_json_exclusive(report_path, report)
    return {**report, "report_path": str(report_path),
            "report_sha256": sha256_file(report_path)}


def _copy_tree(source: Path, destination: Path) -> None:
    require(not destination.exists() and not destination.is_symlink(),
            "staging or backup destination already exists")
    if source.exists():
        _no_links(source)
        _file_set(source)
        shutil.copytree(source, destination, symlinks=False)
    else:
        destination.mkdir(parents=True)
    _file_set(destination)


def _atomic_copy(source: Path, target: Path) -> None:
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        _write_exclusive(temporary, source.read_bytes())
        require(sha256_file(temporary) == sha256_file(source), "staged file copy mismatch")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _renameat2(source: Path, target: Path, flag: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    function = libc.renameat2
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                         ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    if function(-100, os.fsencode(source), -100, os.fsencode(target), flag) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(target))


def _status_document(domain: str, delta: dict[str, object], identities: dict[str, object],
                     published_at: str, initialized: bool,
                     semantic: dict[str, object]) -> dict[str, object]:
    metadata = delta["domain_metadata"]
    status = "initialized" if initialized else "updated"
    if domain == "foreign_fx":
        return {"schema_version": "foreign-fx-update/1", "run_id": delta["run"]["run_id"],
                "result": "NO_CHANGE" if delta["run"]["business_status"] == "no_change" else "UPDATED",
                "checked_at": published_at, "published_at": published_at,
                "stable_sha256": identities[FX_STABLE]["sha256"], "latest_by_currency": semantic["latest_dates"],
                "added": semantic["added"], "revised": semantic["revised"]}
    if domain == "commodity_positions":
        return {"schema_version": "commodity-positions-publish-status/1", "status": status,
                "published": True, "published_at_utc": published_at, "delta_id": delta["delta_id"],
                "git_head": delta["producer"]["commit"], "stable_sha256": identities[POSITIONS_STABLE]["sha256"],
                **{key: semantic[key] for key in DOMAIN_CONTRACTS[domain]["metadata"]}}
    if domain == "canola_exports":
        return {"schema_version": "canola-exports-publish-status/1", "status": status,
                "published": True, "published_at_utc": published_at,
                "delta_id": delta["delta_id"], "git_head": delta["producer"]["commit"],
                "stable_sha256": identities[EXPORTS_STABLE]["sha256"],
                "record_count": semantic["record_count"], "latest_cutoff": semantic["latest_cutoff"],
                "crop_years": semantic["crop_years"], "added": semantic["added"], "revised": semantic["revised"]}
    if domain == "brazil_soy":
        return {"schema_version": "brazil-soy-publish-status/1", "status": status, "published": True,
                "published_at_utc": published_at, "delta_id": delta["delta_id"], "git_head": delta["producer"]["commit"],
                "stable_sha256": identities[BRAZIL_STABLE]["sha256"], "record_count": semantic["record_count"],
                "latest_dates": semantic["latest_dates"], "added": semantic["added"], "revised": semantic["revised"]}
    if domain == "canada_canola":
        return {"schema_version": "canada-canola-publish-status/1", "status": status,
                "published": True, "published_at_utc": published_at,
                "delta_id": delta["delta_id"], "git_head": delta["producer"]["commit"],
                "stable_sha256": identities[CANOLA_STABLE]["sha256"],
                "record_count": semantic["record_count"], "latest_dates": semantic["latest_dates"],
                "added": semantic["added"], "revised": semantic["revised"]}
    if domain == "soybean_export_sales":
        stable = identities[FAS_STABLE]
        last_success = {
            "batch_id": metadata["batch_id"], "completed_at_utc": published_at,
            "status": status, "stable_path": FAS_STABLE,
            "stable_manifest_path": FAS_MANIFEST,
            "stable_sha256": stable["sha256"].upper(),
            "source_latest_week": metadata["source_latest_week"],
            "source_release_time_raw": metadata["source_release_time_raw"],
        }
        return {
            "schema_version": 1, "source": "usda_fas_esr",
            "batch_id": metadata["batch_id"], "git_head": delta["producer"]["commit"],
            "status": status, "published": True, "backup_dir": None,
            "raw_snapshot_dir": None, "candidate_path": None,
            "stable_path": FAS_STABLE, "revision_count": 0,
            "validation": {"passed": True, "row_count": stable["row_count"],
                           "latest_week": metadata["source_latest_week"]},
            "latest_attempt": {"batch_id": metadata["batch_id"],
                               "completed_at_utc": published_at, "status": status,
                               "published": True}, "last_success": last_success,
        }
    changes = semantic["business_changes"]
    old_max = [value for value in semantic["old_max_week"].values() if value is not None]
    new_max = [value for value in semantic["new_max_week"].values() if value is not None]
    return {
        "status": status, "started_at_utc": delta["generated_at_utc"],
        "finished_at_utc": published_at, "current_year": metadata["current_year"],
        "old_latest_week": max(old_max) if old_max else None,
        "new_latest_week": max(new_max) if new_max else None,
        "progress_old_rows": semantic["progress_old_rows"],
        "progress_new_rows": identities[CROP_PROGRESS]["row_count"],
        "condition_old_rows": semantic["condition_old_rows"],
        "condition_new_rows": identities[CROP_CONDITION]["row_count"],
        "added_records": changes["progress"]["added"] + changes["condition"]["added"],
        "corrected_records": changes["progress"]["corrected"] + changes["condition"]["corrected"],
        "deleted_records": changes["progress"]["deleted"] + changes["condition"]["deleted"],
        "stable_files_initialized": initialized, "raw_path": metadata["raw_snapshot"],
        "manifest_path": None, "processed_progress_path": CROP_PROGRESS,
        "processed_condition_path": CROP_CONDITION,
        "processed_sha256": {"progress": identities[CROP_PROGRESS]["sha256"],
                             "condition": identities[CROP_CONDITION]["sha256"]},
        "git_head": delta["producer"]["commit"], "run_mode": "host_delta_publish",
        "business_change_found": semantic["business_changed"], "published": True,
        "recommended_to_publish": True, "error": None,
    }


def _fas_manifest(delta: dict[str, object], identity: dict[str, object],
                  published_at: str) -> dict[str, object]:
    metadata = delta["domain_metadata"]
    return {
        **identity, "sha256": identity["sha256"].upper(),
        "parquet_schema_sha256": identity["parquet_schema_sha256"].upper(),
        "path": FAS_STABLE, "schema_version": 1,
        "source": "usda_fas_esr", "generated_at_utc": published_at,
        "fetch_started_at_utc": delta["generated_at_utc"],
        "fetch_completed_at_utc": delta["generated_at_utc"],
        "batch_id": metadata["batch_id"],
        "source_latest_week": metadata["source_latest_week"],
        "source_release_time_raw": metadata["source_release_time_raw"],
        "source_release_timezone": "America/New_York", "source_dataset_updated_at": None,
        "stable_relative_path": FAS_STABLE,
        "raw_snapshot_id": metadata["batch_id"],
        "raw_snapshot_sha256": metadata["raw_snapshot_sha256"].upper(),
        "raw_manifest_sha256": metadata["raw_manifest_sha256"].upper(),
        "git_head": delta["producer"]["commit"], "generator_version": 1,
        "fetch_scope": metadata["fetch_scope"],
        "revision_coverage": {"mode": "candidate_vs_current",
                              "report_market_years": metadata["fetch_scope"]["report_market_years"]},
        "quality_status": "passed", "quality": {"passed": True,
            "row_count": identity["row_count"], "latest_week": metadata["source_latest_week"]},
        "stable_path": FAS_STABLE, "published_batch_id": metadata["batch_id"],
    }


def _load_pass_report(path: Path, expected_sha: str, policy: dict[str, object],
                      policy_sha: str, delta: dict[str, object]) -> dict[str, object]:
    require(HEX64.fullmatch(expected_sha) is not None, "validation report SHA-256 is invalid")
    selected = _protected(_under(path, EVIDENCE_ROOT))
    require(sha256_file(selected) == expected_sha, "validation report SHA-256 mismatch")
    report = read_json(selected)
    _exact(report, {"schema_version", "status", "validated_at_utc", "policy_id",
                    "policy_sha256", "delta_id", "domain", "producer",
                    "validation_image", "transfer_manifest_sha256",
                    "receive_receipt_sha256", "candidate_files", "semantic"},
           "validation report")
    require(report.get("schema_version") == "production-data-delta-validation/1"
            and report.get("status") == "PASS", "PASS validation report required")
    require(report.get("policy_id") == policy["policy_id"]
            and report.get("policy_sha256") == policy_sha
            and report.get("delta_id") == delta["delta_id"]
            and report.get("domain") == delta["domain"]
            and report.get("producer") == policy["approved_producer"]
            and report.get("validation_image") == policy["validation_image"]
            and report.get("transfer_manifest_sha256")
                == sha256_file(_derived(CANDIDATE_ROOT, policy, delta["delta_id"]) / MANIFEST_NAME),
            "validation report identity mismatch")
    _received, receive_sha = _receive_receipt(policy, policy_sha, delta,
                                              report["candidate_files"])
    require(report["receive_receipt_sha256"] == receive_sha,
            "validation report receive chain mismatch")
    return report


def _lock(allocation: Path):
    import fcntl
    lock_path = allocation / ".production-data-delta.lock"
    handle = lock_path.open("a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    return handle


def _publish_positions(policy_path, policy, policy_sha, delta, candidate, report,
                       validation_report_path, validation_report_sha256, allocation,
                       formal_before, baseline, resolved):
    """Append sealed objects, then CAS the status pointer. Never clone history."""
    from agri_research_agent.positions import delivery as codec, formal_store as store
    formal = allocation / DOMAIN_CONTRACTS["commodity_positions"]["domain_dir"]
    status_path = allocation / POSITIONS_STATUS
    backup = _derived(BACKUP_ROOT, policy, delta["delta_id"])
    _protected(backup.parent)
    require(not backup.exists() and not backup.is_symlink(), "backup already exists")
    backup.mkdir(mode=0o700)
    old_status = status_path.read_bytes()
    _write_exclusive(backup / "status.json", old_status)
    previous_sha = codec.digest(codec.canonical(baseline))
    _write_json_exclusive(backup / "position-view.json", {
        "archive_sha256": previous_sha, "position_store": store.pointer(formal)})
    backup_files = _file_set(backup)
    _make_tree_readonly(backup)
    _protected_tree(backup)
    selected, metrics = store.prepare(formal, baseline, codec.read_json(candidate / "positions_archive.json"), resolved)
    after = _file_set(_protected_tree(formal))
    require(all(after.get(name) == item for name, item in formal_before.items()),
            "positions existing history changed during preparation")
    published_at = datetime.now(timezone.utc).isoformat()
    new_status = _status_document("commodity_positions", delta,
        {POSITIONS_STABLE: _actual_identity(allocation / POSITIONS_STABLE)}, published_at,
        False, report["semantic"]["observations"])
    new_status["position_store"] = selected
    _check_baseline(policy, delta)
    require(_candidate_files(candidate, delta) == report["candidate_files"], "candidate changed before positions commit")
    require(_file_set(backup) == backup_files, "positions rollback pointer changed")
    require(sha256_file(_protected(_under(validation_report_path, EVIDENCE_ROOT))) == validation_report_sha256,
            "positions validation report changed")
    _policy_unchanged(policy_path, policy_sha)
    require(_git_identity(ROOT) == policy["approved_producer"], "source changed before positions commit")
    try:
        _atomic_json(status_path, new_status)
        store._sync_directory(status_path.parent)
        codec.verify_materialized(resolved, formal)
        require(_file_set(formal) == after, "positions immutable objects changed during commit")
        _policy_unchanged(policy_path, policy_sha)
        require(_git_identity(ROOT) == policy["approved_producer"], "source changed during positions commit")
        receipt = {
            "schema_version": "production-data-delta-publication/2", "status": "PUBLISHED",
            "published_at_utc": published_at, "policy_id": policy["policy_id"], "policy_sha256": policy_sha,
            "delta_id": delta["delta_id"], "domain": "commodity_positions",
            "validation_report_sha256": validation_report_sha256,
            "formal_files": {name: _actual_identity(allocation / name) for name in (POSITIONS_STABLE, POSITIONS_STATUS)},
            "backup_path": str(backup), "backup_files": backup_files, "displaced_path": None,
            "previous_domain_present": True, "storage_mode": "positions-objects/1",
            "position_store": selected, "previous_archive_sha256": previous_sha,
            "storage_metrics": metrics, "history_versions_deleted": 0,
        }
        receipt_path = _derived(EVIDENCE_ROOT, policy, delta["delta_id"], ".publication.json")
        _write_json_exclusive(receipt_path, receipt)
    except Exception:
        # Sealed additions remain recoverable; only the atomic pointer is restored.
        _atomic_copy(backup / "status.json", status_path)
        store._sync_directory(status_path.parent)
        require(status_path.read_bytes() == old_status, "positions pointer restoration failed")
        codec.verify_materialized(baseline, formal)
        raise
    return {**receipt, "receipt_path": str(receipt_path), "receipt_sha256": sha256_file(receipt_path)}


def publish(policy_path: str | Path, delta_id: str, validation_report_path: str | Path,
            validation_report_sha256: str) -> dict[str, object]:
    policy, policy_sha = _load_policy(policy_path)
    candidate = _protected_tree(_protected(_derived(CANDIDATE_ROOT, policy, delta_id)))
    delta = validate_delta_document(read_json(candidate / MANIFEST_NAME))
    require(delta["delta_id"] == delta_id and delta["domain"] == policy["domain"],
            "candidate identity differs from publication request")
    report = _load_pass_report(Path(validation_report_path), validation_report_sha256,
                               policy, policy_sha, delta)
    require(report["candidate_files"] == _candidate_files(candidate, delta),
            "candidate differs from validation report")
    allocation = _protected(_under(policy["allocation_root"], ALLOCATION_ROOT))
    with _lock(allocation):
        _check_baseline(policy, delta)
        _check_fas_reconciliation_claim(policy, policy_sha, delta)
        contract = DOMAIN_CONTRACTS[delta["domain"]]
        formal = _under(allocation / contract["domain_dir"], allocation)
        status_path = _under(allocation / contract["status_path"], allocation)
        if formal.exists():
            _protected_tree(formal)
        if status_path.exists():
            _protected(status_path)
        formal_before = _file_set(formal) if formal.exists() else None
        initialized = not formal.exists()
        existing_payloads = {
            target: _actual_identity(allocation / target)
            for target in contract["payloads"].values()
        }
        semantic_changed = report["semantic"]["observations"].get("business_changed")
        if delta["domain"] == "commodity_positions":
            # Pin the actual files used by pages, not only the archive container.
            sys.path.insert(0, str(ROOT / "03_src"))
            from agri_research_agent.positions.delivery import read_json as positions_json, read_archive as positions_archive, verify_materialized, resolve_increment
            if existing_payloads[POSITIONS_STABLE] is not None:
                verify_materialized(positions_archive(allocation / POSITIONS_STABLE), formal)
            else:
                require(formal_before is None or not formal_before, "unmanaged positions baseline exists")
            require((delta["run"]["business_status"] == "initialized") ==
                    (delta["baseline"]["files"][POSITIONS_STABLE] is None), "positions initialization differs")
            positions_candidate = resolve_increment(positions_json(candidate / "positions_archive.json"),
                positions_archive(allocation / POSITIONS_STABLE) if existing_payloads[POSITIONS_STABLE] is not None else None)
        if delta["domain"] == "foreign_fx":
            require((delta["run"]["business_status"] == "initialized") ==
                    (delta["baseline"]["files"][FX_STABLE] is None), "FX initialization differs")
            require(formal_before is None or set(formal_before) <= {"daily.json", "source_evidence.json", "status.json"},
                    "FX formal directory has unmanaged files")
        require(type(semantic_changed) is bool, "validation report lacks business comparison")
        table_transport = report["semantic"].get("table_transport") is True
        if table_transport:
            require(delta["domain"] in {"soybean_crop_progress", "soybean_export_sales"},
                    "unexpected table transport domain")
        require(delta["run"]["business_status"] != "no_change" or semantic_changed is False,
                "no-change producer status differs from semantic validation")
        require(delta["run"]["business_status"] != "updated" or semantic_changed is True,
                "updated producer status differs from semantic validation")
        if delta["domain"] == "canada_canola":
            require((delta["run"]["business_status"] == "initialized")
                    == (delta["baseline"]["files"][CANOLA_STABLE] is None),
                    "canola initialization status differs from formal baseline")
        if delta["domain"] == "brazil_soy":
            require((delta["run"]["business_status"] == "initialized") == (delta["baseline"]["files"][BRAZIL_STABLE] is None),
                    "Brazil initialization differs from formal baseline")
        if delta["domain"] == "canola_exports":
            require((delta["run"]["business_status"] == "initialized") == (delta["baseline"]["files"][EXPORTS_STABLE] is None),
                    "export initialization differs from formal baseline")
            sys.path.insert(0, str(ROOT / "03_src"))
            from agri_research_agent.canola_exports.increment import resolve as resolve_exports
            export_candidate, export_evidence = resolve_exports(
                read_json(candidate / "weekly.json"),
                read_json(allocation / EXPORTS_STABLE) if existing_payloads[EXPORTS_STABLE] is not None else None,
                read_json(candidate / "source_evidence.json"),
                read_json(allocation / EXPORTS_SOURCES) if existing_payloads[EXPORTS_SOURCES] is not None else None)
        if delta["run"]["business_status"] == "no_change" or all(existing_payloads[target] is not None
               and existing_payloads[target]["sha256"] == delta["payloads"][name]["sha256"]
               for name, target in contract["payloads"].items()):
            no_change_paths = {contract["status_path"], *contract["payloads"].values()}
            if delta["domain"] == "soybean_export_sales":
                no_change_paths.add(FAS_MANIFEST)
            formal_files = {path: _actual_identity(allocation / path)
                            for path in no_change_paths}
            require(all(identity is not None for identity in formal_files.values()),
                    "NO_CHANGE formal file set is incomplete")
            _check_baseline(policy, delta)
            require((_file_set(formal) if formal.exists() else None) == formal_before,
                    "production domain changed before NO_CHANGE receipt")
            require(_candidate_files(candidate, delta) == report["candidate_files"],
                    "candidate changed before NO_CHANGE receipt")
            _policy_unchanged(policy_path, policy_sha)
            require(_git_identity(ROOT) == policy["approved_producer"],
                    "source clone changed before NO_CHANGE receipt")
            if delta["domain"] == "foreign_fx":
                # Refresh only check status; quotes and their original provenance remain byte-identical.
                old_check = status_path.read_bytes()
                try:
                    _atomic_json(status_path, _status_document(delta["domain"], delta, formal_files,
                        datetime.now(timezone.utc).isoformat(), False, report["semantic"]["observations"]))
                except Exception:
                    _write_restore = status_path.with_name(".status.restore-" + uuid.uuid4().hex)
                    _write_exclusive(_write_restore, old_check)
                    os.replace(_write_restore, status_path)
                    raise
                formal_files[FX_STATUS] = _actual_identity(status_path)
            receipt = {
                "schema_version": "production-data-delta-publication/1", "status": "NO_CHANGE",
                "published_at_utc": datetime.now(timezone.utc).isoformat(),
                "policy_id": policy["policy_id"], "policy_sha256": policy_sha,
                "delta_id": delta_id, "domain": delta["domain"],
                "validation_report_sha256": validation_report_sha256,
                "formal_files": formal_files, "backup_path": None,
            }
            receipt_path = _derived(EVIDENCE_ROOT, policy, delta_id, ".publication.json")
            _write_json_exclusive(receipt_path, receipt)
            _record_fas_reconciliation(policy, policy_sha, delta, report, validation_report_sha256, receipt)
            return {**receipt, "receipt_path": str(receipt_path),
                    "receipt_sha256": sha256_file(receipt_path)}

        if delta["domain"] == "commodity_positions" and existing_payloads[POSITIONS_STABLE] is not None:
            return _publish_positions(policy_path, policy, policy_sha, delta, candidate, report,
                validation_report_path, validation_report_sha256, allocation, formal_before,
                positions_archive(allocation / POSITIONS_STABLE), positions_candidate)

        materialized = materialized_identities = None
        if table_transport:
            materialized, materialized_identities = _materialize_tables(policy, candidate, delta, report)
            _check_baseline(policy, delta)
            require(_candidate_files(candidate, delta) == report["candidate_files"], "candidate changed during materialization")

        token = uuid.uuid4().hex
        stage = formal.parent / f".{formal.name}.publishing-{token}"
        backup = _derived(BACKUP_ROOT, policy, delta_id)
        _protected(backup.parent)
        require(not backup.exists() and not backup.is_symlink(), "backup already exists")
        backup.mkdir(mode=0o700)
        if formal.exists():
            _copy_tree(formal, backup / "domain")
        if status_path.exists():
            _atomic_copy(status_path, backup / "status.json")
        backup_files = _file_set(backup)
        _make_tree_readonly(backup)
        _protected_tree(backup)
        _copy_tree(formal, stage)
        identities = {}
        for name, target in contract["payloads"].items():
            destination = stage / Path(target).name
            if table_transport:
                source = _protected(materialized / name)
                identity = materialized_identities[name]
                require(_actual_identity(source) == {key: identity[key] for key in ("sha256", "size_bytes")},
                        "sealed compatibility file changed")
                os.replace(source, destination)
                require(_actual_identity(destination) == {key: identity[key] for key in ("sha256", "size_bytes")},
                        "staged compatibility file differs")
                identities[target] = dict(identity)
            elif delta["domain"] == "canola_exports":
                # Only the final compatibility view is materialized. Transport
                # and validation reuse the baseline's immutable source objects.
                _atomic_json(destination, export_candidate if name == "weekly.json" else export_evidence)
                identities[target] = _actual_identity(destination)
            elif delta["domain"] == "commodity_positions" and positions_json(candidate / name).get("schema_version") == "commodity-positions-increment/1":
                # Reconstruct the compatibility view once at publication, not at
                # every collection/transfer stage. Backups retain the prior view.
                _atomic_json(destination, positions_candidate)
                identities[target] = _actual_identity(destination)
            else:
                _atomic_copy(candidate / name, destination)
                identities[target] = {**delta["payloads"][name]}
        if delta["domain"] == "commodity_positions":
            from agri_research_agent.positions.delivery import materialize
            materialize(positions_candidate, stage)
        published_at = datetime.now(timezone.utc).isoformat()
        if delta["domain"] == "soybean_export_sales":
            _atomic_json(stage / Path(FAS_MANIFEST).name,
                         _fas_manifest(delta, identities[FAS_STABLE], published_at))
            identities[FAS_MANIFEST] = _actual_identity(stage / Path(FAS_MANIFEST).name)
        new_status = _status_document(
            delta["domain"], delta, identities, published_at,
            initialized or all(value is None for value in existing_payloads.values()),
            report["semantic"]["observations"])
        if delta["domain"] == "foreign_fx":
            # The page reads status beside quotes: switch all three as one directory.
            _atomic_json(stage / Path(contract["status_path"]).name, new_status)
        staged_files = _file_set(stage)
        swapped = False
        old_status = status_path.read_bytes() if status_path.exists() else None
        try:
            _check_baseline(policy, delta)
            require((_file_set(formal) if formal.exists() else None) == formal_before,
                    "production domain changed while staging publication")
            require(_candidate_files(candidate, delta) == report["candidate_files"],
                    "candidate changed while staging publication")
            require(_file_set(backup) == backup_files,
                    "publication backup changed while staging publication")
            require(sha256_file(_protected(_under(validation_report_path, EVIDENCE_ROOT)))
                    == validation_report_sha256,
                    "validation report changed while staging publication")
            _policy_unchanged(policy_path, policy_sha)
            require(_git_identity(ROOT) == policy["approved_producer"],
                    "source clone changed before publication")
            if formal.exists():
                _renameat2(stage, formal, 2)  # RENAME_EXCHANGE
            else:
                _renameat2(stage, formal, 1)  # RENAME_NOREPLACE
            swapped = True
            if delta["domain"] != "foreign_fx":
                _atomic_json(status_path, new_status)
            require(_file_set(formal) == staged_files,
                    "formal domain differs after publication exchange")
            for name, target in contract["payloads"].items():
                require(_actual_identity(allocation / target)["sha256"] == identities[target]["sha256"],
                        "formal payload identity mismatch after publication")
            require(_file_set(backup) == backup_files,
                    "publication backup changed during publication")
            require(_git_identity(ROOT) == policy["approved_producer"],
                    "source clone changed during publication")
            _policy_unchanged(policy_path, policy_sha)
            receipt = {
                "schema_version": "production-data-delta-publication/1", "status": "PUBLISHED",
                "published_at_utc": published_at, "policy_id": policy["policy_id"],
                "policy_sha256": policy_sha, "delta_id": delta_id, "domain": delta["domain"],
                "validation_report_sha256": validation_report_sha256,
                "formal_files": {path: _actual_identity(allocation / path)
                                 for path in (*contract["payloads"].values(),
                                              *(() if delta["domain"] != "soybean_export_sales" else (FAS_MANIFEST,)),
                                              contract["status_path"])},
                "backup_path": str(backup),
                "backup_files": backup_files,
                "displaced_path": None if initialized else str(stage),
                "previous_domain_present": not initialized,
            }
            receipt_path = _derived(EVIDENCE_ROOT, policy, delta_id, ".publication.json")
            _write_json_exclusive(receipt_path, receipt)
        except Exception as publication_error:
            rollback_errors = []
            if swapped:
                try:
                    if initialized:
                        failed = formal.parent / f".{formal.name}.failed-{token}"
                        os.replace(formal, failed)
                    else:
                        _renameat2(stage, formal, 2)
                        failed = stage.with_name(f".{formal.name}.failed-{token}")
                        os.replace(stage, failed)
                except Exception as exc:
                    rollback_errors.append("domain:" + type(exc).__name__)
                try:
                    # Restore regardless of whether _atomic_json returned: an
                    # fsync failure can happen after os.replace succeeded.
                    if old_status is None:
                        status_path.unlink(missing_ok=True)
                    else:
                        temporary = status_path.with_name(f".{status_path.name}.{token}.restore")
                        _write_exclusive(temporary, old_status)
                        os.replace(temporary, status_path)
                except Exception as exc:
                    rollback_errors.append("status:" + type(exc).__name__)
            if rollback_errors:
                broken = {
                    "schema_version": "production-data-delta-broken/1", "status": "BROKEN",
                    "failed_at_utc": datetime.now(timezone.utc).isoformat(),
                    "policy_id": policy["policy_id"], "policy_sha256": policy_sha,
                    "delta_id": delta_id, "domain": delta["domain"],
                    "error_type": type(publication_error).__name__,
                    "rollback_errors": rollback_errors, "backup_path": str(backup),
                }
                broken_path = _derived(EVIDENCE_ROOT, policy, delta_id, ".broken.json")
                _write_json_exclusive(broken_path, broken)
                raise DeltaError("publication failed and rollback was incomplete") from publication_error
            raise
        # With EXCHANGE, stage is the displaced old domain. Retain it alongside
        # the immutable backup as rollback evidence; successful cleanup is not a
        # condition of publication.
        return {**receipt, "receipt_path": str(receipt_path),
                "receipt_sha256": sha256_file(receipt_path)}


def _rollback_positions(policy_path, policy, policy_sha, publication, publication_sha):
    """Restore the prior pointer; retain every object and legacy recovery input."""
    from agri_research_agent.positions import delivery as codec, formal_store as store
    keys = {"schema_version", "status", "published_at_utc", "policy_id", "policy_sha256",
        "delta_id", "domain", "validation_report_sha256", "formal_files", "backup_path",
        "backup_files", "displaced_path", "previous_domain_present", "storage_mode",
        "position_store", "previous_archive_sha256", "storage_metrics", "history_versions_deleted"}
    _exact(publication, keys, "positions publication receipt")
    require(publication["status"] == "PUBLISHED" and publication["domain"] == policy["domain"] == "commodity_positions"
            and publication["policy_id"] == policy["policy_id"] and publication["policy_sha256"] == policy_sha
            and publication["storage_mode"] == "positions-objects/1"
            and publication["history_versions_deleted"] == 0 and publication["previous_domain_present"] is True
            and publication["displaced_path"] is None, "positions rollback identity invalid")
    delta_id = publication["delta_id"]
    require(type(delta_id) is str and SAFE_ID.fullmatch(delta_id), "positions rollback delta invalid")
    backup = _protected_tree(_protected(_under(publication["backup_path"], BACKUP_ROOT)))
    require(backup == _derived(BACKUP_ROOT, policy, delta_id), "positions rollback backup path differs")
    require(_file_set(backup) == publication["backup_files"]
            and set(publication["backup_files"]) == {"status.json", "position-view.json"},
            "positions rollback backup bytes differ")
    require(set(publication["formal_files"]) == {POSITIONS_STABLE, POSITIONS_STATUS}, "positions formal files invalid")
    allocation = _protected(_under(policy["allocation_root"], ALLOCATION_ROOT))
    formal = allocation / DOMAIN_CONTRACTS["commodity_positions"]["domain_dir"]
    _protected_tree(formal)
    status_path = _protected(allocation / POSITIONS_STATUS)
    previous = read_json(backup / "position-view.json")
    _exact(previous, {"archive_sha256", "position_store"}, "positions rollback view")
    require(previous["archive_sha256"] == publication["previous_archive_sha256"], "previous view SHA differs")
    with _lock(allocation):
        for name, item in publication["formal_files"].items():
            _file_identity(item)
            require(_actual_identity(allocation / name) == item, "current positions differ from publication")
        require(store.pointer(formal) == publication["position_store"], "current positions pointer differs")
        old = (codec.read_json(allocation / POSITIONS_STABLE) if previous["position_store"] is None
               else store.read_archive(formal, previous["position_store"]))
        require(codec.digest(codec.canonical(old)) == previous["archive_sha256"], "previous positions view damaged")
        before = _file_set(formal)
        status_before = status_path.read_bytes()
        _policy_unchanged(policy_path, policy_sha)
        require(_git_identity(ROOT) == policy["approved_producer"], "positions rollback source changed")
        try:
            _atomic_copy(backup / "status.json", status_path)
            store._sync_directory(status_path.parent)
            codec.verify_materialized(old, formal)
            require(_file_set(formal) == before, "positions rollback changed immutable history")
            _policy_unchanged(policy_path, policy_sha)
            require(_git_identity(ROOT) == policy["approved_producer"], "positions rollback source changed")
            result = {"schema_version": "production-data-delta-rollback/2", "status": "ROLLED_BACK",
                "rolled_back_at_utc": datetime.now(timezone.utc).isoformat(), "policy_id": policy["policy_id"],
                "policy_sha256": policy_sha, "delta_id": delta_id, "domain": "commodity_positions",
                "publication_receipt_sha256": publication_sha, "restored_archive_sha256": previous["archive_sha256"],
                "restored_files": {name: _actual_identity(allocation / name) for name in (POSITIONS_STABLE, POSITIONS_STATUS)},
                "displaced_path": None, "history_versions_deleted": 0, "full_history_copies": 0}
            result_path = _derived(EVIDENCE_ROOT, policy, delta_id, ".rollback.json")
            _write_json_exclusive(result_path, result)
        except Exception:
            temporary = status_path.with_name(".positions-restore-" + uuid.uuid4().hex)
            _write_exclusive(temporary, status_before)
            os.replace(temporary, status_path)
            require(status_path.read_bytes() == status_before, "positions rollback restoration failed")
            raise
    return {**result, "receipt_path": str(result_path), "receipt_sha256": sha256_file(result_path)}


def rollback(policy_path: str | Path, publication_receipt_path: str | Path,
             publication_receipt_sha256: str) -> dict[str, object]:
    policy, policy_sha = _load_policy(policy_path)
    require(HEX64.fullmatch(publication_receipt_sha256) is not None,
            "publication receipt SHA-256 is invalid")
    receipt_path = _protected(_under(publication_receipt_path, EVIDENCE_ROOT))
    require(sha256_file(receipt_path) == publication_receipt_sha256,
            "publication receipt SHA-256 mismatch")
    publication = read_json(receipt_path)
    if publication.get("schema_version") == "production-data-delta-publication/2":
        return _rollback_positions(policy_path, policy, policy_sha, publication, publication_receipt_sha256)
    _exact(publication, {"schema_version", "status", "published_at_utc",
                         "policy_id", "policy_sha256", "delta_id", "domain",
                         "validation_report_sha256", "formal_files", "backup_path",
                         "backup_files", "displaced_path", "previous_domain_present"},
           "publication receipt")
    require(publication.get("schema_version") == "production-data-delta-publication/1"
            and publication.get("status") == "PUBLISHED"
            and publication.get("policy_id") == policy["policy_id"]
            and publication.get("policy_sha256") == policy_sha
            and publication.get("domain") == policy["domain"],
            "current PUBLISHED receipt required for rollback")
    delta_id = publication.get("delta_id")
    require(type(delta_id) is str and SAFE_ID.fullmatch(delta_id), "rollback delta identity is invalid")
    backup = _protected_tree(_protected(_under(publication["backup_path"], BACKUP_ROOT)))
    require(backup == _derived(BACKUP_ROOT, policy, delta_id), "rollback backup identity mismatch")
    require(type(publication["backup_files"]) is dict
            and _file_set(backup) == publication["backup_files"],
            "rollback backup bytes differ from publication receipt")
    allocation = _protected(_under(policy["allocation_root"], ALLOCATION_ROOT))
    contract = DOMAIN_CONTRACTS[policy["domain"]]
    expected_formal = {contract["status_path"], *contract["payloads"].values()}
    if policy["domain"] == "soybean_export_sales":
        expected_formal.add(FAS_MANIFEST)
    require(type(publication["formal_files"]) is dict
            and set(publication["formal_files"]) == expected_formal,
            "publication receipt formal file set is invalid")
    for identity in publication["formal_files"].values():
        _file_identity(identity)
    formal = _under(allocation / contract["domain_dir"], allocation)
    status_path = _under(allocation / contract["status_path"], allocation)
    _protected_tree(formal)
    _protected(status_path)
    with _lock(allocation):
        for relative, identity in publication["formal_files"].items():
            require(_actual_identity(allocation / relative) == identity,
                    "current formal data differs from publication receipt")
        previous_present = publication["previous_domain_present"]
        require(type(previous_present) is bool, "publication prior-domain state is invalid")
        require((backup / "domain").is_dir() == previous_present,
                "rollback domain backup state is invalid")
        formal_before = _file_set(formal)
        token = uuid.uuid4().hex
        stage = formal.parent / f".{formal.name}.rollback-{token}"
        if previous_present:
            _copy_tree(backup / "domain", stage)
            restored_domain_files = _file_set(stage)
        else:
            restored_domain_files = {}
        restored_status = (_actual_identity(backup / "status.json")
                           if (backup / "status.json").exists() else None)
        old_status = status_path.read_bytes() if status_path.exists() else None
        exchanged = False
        try:
            require(_file_set(formal) == formal_before,
                    "current production domain changed while staging rollback")
            require(_file_set(backup) == publication["backup_files"],
                    "rollback backup changed while staging rollback")
            _policy_unchanged(policy_path, policy_sha)
            require(_git_identity(ROOT) == policy["approved_producer"],
                    "source clone changed before rollback")
            if previous_present:
                _renameat2(stage, formal, 2)
            else:
                os.replace(formal, stage)
            exchanged = True
            if (backup / "status.json").exists():
                _atomic_copy(backup / "status.json", status_path)
            else:
                status_path.unlink(missing_ok=True)
            require((_file_set(formal) if previous_present else {}) == restored_domain_files,
                    "rollback domain differs after exchange")
            require(_actual_identity(status_path) == restored_status,
                    "rollback status differs after restoration")
            require(_git_identity(ROOT) == policy["approved_producer"],
                    "source clone changed during rollback")
            _policy_unchanged(policy_path, policy_sha)
            result = {
                "schema_version": "production-data-delta-rollback/1", "status": "ROLLED_BACK",
                "rolled_back_at_utc": datetime.now(timezone.utc).isoformat(),
                "policy_id": policy["policy_id"], "policy_sha256": policy_sha,
                "delta_id": delta_id, "domain": policy["domain"],
                "publication_receipt_sha256": publication_receipt_sha256,
                "restored_files": _file_set(formal) if previous_present else {},
                "displaced_path": str(stage),
            }
            result_path = _derived(EVIDENCE_ROOT, policy, delta_id, ".rollback.json")
            _write_json_exclusive(result_path, result)
        except Exception as rollback_error:
            restoration_errors = []
            if exchanged:
                try:
                    if previous_present:
                        _renameat2(stage, formal, 2)
                    else:
                        os.replace(stage, formal)
                except Exception as exc:
                    restoration_errors.append("domain:" + type(exc).__name__)
                try:
                    if old_status is None:
                        status_path.unlink(missing_ok=True)
                    else:
                        temporary = status_path.with_name(f".{status_path.name}.{token}.restore")
                        _write_exclusive(temporary, old_status)
                        os.replace(temporary, status_path)
                except Exception as exc:
                    restoration_errors.append("status:" + type(exc).__name__)
            if restoration_errors:
                broken = {
                    "schema_version": "production-data-delta-broken/1", "status": "BROKEN",
                    "failed_at_utc": datetime.now(timezone.utc).isoformat(),
                    "operation": "rollback", "policy_id": policy["policy_id"],
                    "policy_sha256": policy_sha, "delta_id": delta_id,
                    "domain": policy["domain"],
                    "error_type": type(rollback_error).__name__,
                    "restoration_errors": restoration_errors,
                    "backup_path": str(backup), "displaced_path": str(stage),
                }
                broken_path = _derived(EVIDENCE_ROOT, policy, delta_id,
                                       ".rollback-broken.json")
                _write_json_exclusive(broken_path, broken)
                raise DeltaError("rollback failed and restoration was incomplete") from rollback_error
            raise
        # Stage intentionally retains the displaced published domain as evidence.
        return {**result, "receipt_path": str(result_path),
                "receipt_sha256": sha256_file(result_path)}


def _schema_fingerprint(path: Path) -> str:
    import pyarrow.parquet as pq
    schema = pq.read_schema(path).remove_metadata()
    return sha256_bytes(schema.to_string().encode("utf-8"))


def _safe_worker_value(value: object, pandas_module) -> object:
    """Convert known dataframe scalars without stringifying unknown objects."""
    if value is None or type(value) in {str, bool, int}:
        return value
    if type(value) is float:
        require(math.isfinite(value), "worker observation contains a non-finite number")
        return value
    if isinstance(value, (datetime, date)):
        if pandas_module.isna(value):
            return None
        return value.isoformat()
    if value is pandas_module.NA or value is pandas_module.NaT:
        return None
    if type(value) is dict:
        require(all(type(key) is str for key in value),
                "worker observation contains a non-string key")
        return {key: _safe_worker_value(item, pandas_module)
                for key, item in value.items()}
    if type(value) in {list, tuple}:
        return [_safe_worker_value(item, pandas_module) for item in value]
    if hasattr(value, "item") and type(value).__module__.startswith("numpy"):
        return _safe_worker_value(value.item(), pandas_module)
    raise DeltaError("worker observation contains an unsupported value")


def worker_validate(domain: str, expected_commit: str, expected_tree: str, *, materialize_to: Path | None = None) -> dict[str, object]:
    require(domain in DOMAIN_CONTRACTS, "worker domain is invalid")
    release = read_json("/app/RELEASE.json")
    require(release.get("git_commit") == expected_commit and release.get("git_tree") == expected_tree,
            "worker RELEASE identity mismatch")
    require(os.environ.get("MARKET_DATA_GIT_HEAD") == expected_commit
            and os.environ.get("MARKET_DATA_GIT_TREE") == expected_tree,
            "worker embedded Git identity mismatch")
    candidate = Path("/candidate")
    delta = validate_delta_document(read_json(candidate / MANIFEST_NAME))
    require(delta["domain"] == domain, "worker delta domain mismatch")
    sys.path.insert(0, "/app/03_src")
    import pandas as pd
    observations = {}
    table_frames = {}
    table_transports = set()
    if domain == "foreign_fx":
        from agri_research_agent.market_data.foreign_fx_delivery import observations as fx_observations
        baseline = (read_json(Path("/allocation") / FX_STABLE)
                    if delta["baseline"]["files"][FX_STABLE] is not None else None)
        formal = Path("/allocation") / DOMAIN_CONTRACTS[domain]["domain_dir"]
        require(not formal.exists() or set(_file_set(formal)) <= {"daily.json", "source_evidence.json", "status.json"},
                "FX baseline has unmanaged files")
        if baseline is not None:
            fx_observations(baseline, None, read_json(Path("/allocation") / FX_SOURCES))
        observations = fx_observations(read_json(candidate / "daily.json"), baseline,
                                      read_json(candidate / "source_evidence.json"))
        require(all(observations[key] == delta["domain_metadata"][key]
                    for key in DOMAIN_CONTRACTS[domain]["metadata"]), "FX candidate metadata differs")
    elif domain == "commodity_positions":
        from agri_research_agent.positions.delivery import observations as positions_observations
        from agri_research_agent.positions.delivery import read_json as positions_json, read_archive as positions_archive, verify_materialized, resolve_increment
        baseline = (positions_archive(Path("/allocation") / POSITIONS_STABLE)
                    if delta["baseline"]["files"][POSITIONS_STABLE] is not None else None)
        if baseline is not None:
            verify_materialized(baseline, Path("/allocation") / DOMAIN_CONTRACTS[domain]["domain_dir"])
        else:
            formal = Path("/allocation") / DOMAIN_CONTRACTS[domain]["domain_dir"]
            require(not formal.exists() or not any(formal.iterdir()), "unmanaged positions baseline exists")
        resolved = resolve_increment(positions_json(candidate / "positions_archive.json"), baseline)
        observations = positions_observations(resolved, baseline, Path("/app"))
        require(all(observations[key] == delta["domain_metadata"][key]
                    for key in DOMAIN_CONTRACTS[domain]["metadata"]), "positions candidate metadata mismatch")
    elif domain == "canola_exports":
        from agri_research_agent.canola_exports.delivery import observations as export_observations
        from agri_research_agent.canola_exports.increment import resolve as resolve_exports
        baseline = (read_json(Path("/allocation") / EXPORTS_STABLE)
                    if delta["baseline"]["files"][EXPORTS_STABLE] is not None else None)
        baseline_evidence = read_json(Path("/allocation") / EXPORTS_SOURCES) if baseline is not None else None
        resolved, sources = resolve_exports(read_json(candidate / "weekly.json"), baseline,
                                           read_json(candidate / "source_evidence.json"), baseline_evidence)
        observations = export_observations(resolved, baseline, sources)
        require(all(observations[key] == delta["domain_metadata"][key]
                    for key in DOMAIN_CONTRACTS[domain]["metadata"]), "export candidate metadata mismatch")
    elif domain == "brazil_soy":
        baseline = Path("/allocation") / BRAZIL_STABLE if delta["baseline"]["files"][BRAZIL_STABLE] is not None else None
        observations = _brazil_observations(candidate / "soy_weekly.json", baseline,
            read_json(candidate / "source_evidence.json"), delta["domain_metadata"]["revision_keys"])
        require(observations["record_count"] == delta["domain_metadata"]["record_count"]
                and observations["latest_dates"] == delta["domain_metadata"]["latest_dates"], "Brazil candidate metadata mismatch")
    elif domain == "canada_canola":
        baseline = (Path("/allocation") / CANOLA_STABLE
                    if delta["baseline"]["files"][CANOLA_STABLE] is not None else None)
        observations = _canola_observations(
            candidate / "canola_weekly.json", baseline,
            read_json(candidate / "source_evidence.json"), delta["domain_metadata"]["revision_keys"])
        require(observations["record_count"] == delta["domain_metadata"]["record_count"]
                and observations["latest_dates"] == delta["domain_metadata"]["latest_dates"],
                "canola candidate metadata mismatch")
    elif domain == "soybean_export_sales":
        from agri_research_agent.soybean_exports.fas import (FAS_KEY, FAS_STABLE_COLUMNS,
                                                             _business_equal, validate_fas_stable, validate_fas_increment)
        from agri_research_agent.shared import table_delivery
        name = "soybean_export_sales_weekly.parquet"
        metadata = delta["domain_metadata"]
        baseline_identity = delta["baseline"]["files"][FAS_STABLE]
        baseline = Path("/allocation") / FAS_STABLE if baseline_identity is not None else None
        frame, sparse = table_delivery.read(candidate / name, baseline,
            baseline_sha256=baseline_identity["sha256"] if baseline_identity else None,
            key_columns=FAS_KEY, scope_column="report_market_year_end",
            scope_values=metadata["fetch_scope"]["report_market_years"],
            refresh_columns=("source_fetch_id", "batch_id", "raw_snapshot_id", "raw_snapshot_sha256",
                             "fetch_time_utc", "source_release_time_raw", "source_release_timezone"))
        table_frames[name] = frame
        if sparse:
            table_transports.add(name)
        require(tuple(frame.columns) == FAS_STABLE_COLUMNS, "FAS Parquet columns mismatch")
        require(not frame.duplicated(list(FAS_KEY)).any(), "FAS business key is not unique")
        quality = validate_fas_stable(frame)
        require(quality["latest_week"] == metadata["source_latest_week"], "FAS latest week mismatch")
        require(set(frame["source"].astype(str)) == {"usda_fas_esr"}, "FAS source differs")
        validate_fas_increment(frame, pd.read_parquet(baseline) if baseline is not None else None, metadata)
        business_changed = baseline is None or not _business_equal(pd.read_parquet(baseline), frame)
        observations = {**quality, "business_changed": business_changed}
        if metadata["fetch_scope"].get("mode") == "reconciliation":
            from agri_research_agent.soybean_exports import reconciliation
            years = metadata["fetch_scope"]["report_market_years"]
            retained = sorted({int(value) for value in pd.read_parquet(baseline)["report_market_year_end"]}) if baseline else []
            reconciliation.require_complete_coverage(years, retained)
            fresh = frame.loc[frame["report_market_year_end"].isin(years)]
            fetched_at = pd.to_datetime(fresh["fetch_time_utc"], utc=True, errors="raise")
            require(not fetched_at.isna().any()
                    and fetched_at.min().to_pydatetime() >= reconciliation.timestamp(metadata["fetch_scope"]["reconciliation_at"])
                    and fetched_at.max().to_pydatetime() <= reconciliation.timestamp(delta["generated_at_utc"]),
                    "FAS monthly source fetch predates the reconciliation or is in the future")
            observations["reconciliation_checked"] = {
                "baseline_sha256": sha256_file(baseline) if baseline else None,
                "manifest_sha256": sha256_file(Path("/allocation") / FAS_MANIFEST) if baseline else None,
                "reconciliation_at_utc": metadata["fetch_scope"]["reconciliation_at"],
                "report_market_years": years, "retained_report_years": retained}
    else:
        from agri_research_agent.pipelines.soybean_crop_progress import CROP_STABLE_KEY, CROP_WEEKLY_COLUMNS
        from agri_research_agent.pipelines.soybean_crop_weekly_update import (compare_business_records,
                                                                              validate_candidate_pair)
        from agri_research_agent.shared import table_delivery
        baseline_files = delta["baseline"]["files"]
        progress_base = CROP_PROGRESS if baseline_files[CROP_PROGRESS] is not None else CROP_LEGACY_PROGRESS
        condition_base = CROP_CONDITION if baseline_files[CROP_CONDITION] is not None else CROP_LEGACY_CONDITION
        baseline_progress = pd.read_parquet(Path("/allocation") / progress_base)
        baseline_condition = pd.read_parquet(Path("/allocation") / condition_base)
        metadata = delta["domain_metadata"]
        for name, relative in (("soybeans_crop_progress_weekly.parquet", progress_base),
                               ("soybeans_crop_condition_weekly.parquet", condition_base)):
            frame, sparse = table_delivery.read(candidate / name, Path("/allocation") / relative,
                baseline_sha256=baseline_files[relative]["sha256"], key_columns=CROP_STABLE_KEY,
                scope_column="calendar_year", scope_values=[metadata["current_year"]],
                refresh_columns=("retrieved_at_utc", "raw_snapshot"))
            table_frames[name] = frame
            if sparse:
                table_transports.add(name)
        progress = table_frames["soybeans_crop_progress_weekly.parquet"]
        condition = table_frames["soybeans_crop_condition_weekly.parquet"]
        require(list(progress.columns) == CROP_WEEKLY_COLUMNS
                and list(condition.columns) == CROP_WEEKLY_COLUMNS, "crop Parquet columns mismatch")
        require(not progress.duplicated(CROP_STABLE_KEY).any()
                and not condition.duplicated(CROP_STABLE_KEY).any(), "crop stable key is not unique")
        observations = validate_candidate_pair(
            baseline_progress=baseline_progress, baseline_condition=baseline_condition,
            candidate_progress=progress, candidate_condition=condition,
            current_year=metadata["current_year"], retrieved_at_utc=metadata["retrieved_at_utc"],
            raw_snapshot=metadata["raw_snapshot"], duplicate_counts=metadata["duplicate_counts"],
            display_config=Path("/app/02_configs/soybean_crop_progress_display.yaml"))
        progress_change = compare_business_records(baseline_progress, progress)
        condition_change = compare_business_records(baseline_condition, condition)
        observations = {**observations,
                        "business_changed": bool(progress_change["business_changed"]
                                                 or condition_change["business_changed"]),
                        "business_changes": {"progress": progress_change,
                                             "condition": condition_change},
                        "progress_old_rows": len(baseline_progress),
                        "condition_old_rows": len(baseline_condition)}
    for name, identity in delta["payloads"].items():
        path = candidate / name
        require(sha256_file(path) == identity["sha256"] and path.stat().st_size == identity["size_bytes"],
                "worker payload byte identity mismatch")
        if domain not in {"canada_canola", "brazil_soy", "canola_exports", "commodity_positions", "foreign_fx"}:
            if name in table_transports:
                import pyarrow as pa
                frame = table_frames[name]
                schema_sha = sha256_bytes(pa.Schema.from_pandas(frame, preserve_index=False).remove_metadata().to_string().encode("utf-8"))
                count = len(frame)
            else:
                schema_sha = _schema_fingerprint(path)
                import pyarrow.parquet as pq
                count = pq.read_metadata(path).num_rows
            require(schema_sha == identity["parquet_schema_sha256"], "worker Parquet schema identity mismatch")
            require(count == identity["row_count"], "worker Parquet row count mismatch")
    observations = _safe_worker_value(observations, pd)
    result = {"schema_version": "production-data-delta-worker/1", "status": "PASS",
            "domain": domain, "image": {"commit": expected_commit, "tree": expected_tree},
            "observations": observations}
    if table_transports:
        from agri_research_agent.shared import table_delivery
        table_metadata = {name: {} for name in table_frames}
        if domain == "soybean_export_sales":
            from agri_research_agent.soybean_exports.common import SCHEMA_VERSION as fas_schema
            metadata = delta["domain_metadata"]
            table_metadata["soybean_export_sales_weekly.parquet"] = {
                "schema_version": str(fas_schema), "source": metadata["source"],
                "batch_id": metadata["batch_id"], "git_head": delta["producer"]["commit"],
                "raw_snapshot_sha256": metadata["raw_snapshot_sha256"], "quality_status": "passed",
                "generated_at_utc": delta["generated_at_utc"], "source_latest_week": metadata["source_latest_week"],
                "source_release_time_raw": metadata["source_release_time_raw"],
                "source_release_timezone": metadata["source_release_timezone"],
                "stable_relative_path": FAS_STABLE, "generator_version": str(fas_schema),
            }
        result["table_transport"] = True
        result["compatibility_files"] = table_delivery.compatibility(table_frames, table_metadata,
            business_changed=observations["business_changed"], output=materialize_to)
    else:
        require(materialize_to is None, "materialization requires sparse table transport")
    return result


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    snapshot_cmd = commands.add_parser("snapshot-baseline")
    snapshot_cmd.add_argument("--policy", type=Path, required=True)
    snapshot_cmd.add_argument("--resolved-positions", action="store_true")
    failed_cmd = commands.add_parser("record-check-failure")
    failed_cmd.add_argument("--policy", type=Path, required=True)
    failed_cmd.add_argument("--run-id", required=True)
    failed_cmd.add_argument("--expected-stable-sha256", required=True)
    failed_cmd.add_argument("--error-type", required=True)
    stage_cmd = commands.add_parser("stage-upload")
    stage_cmd.add_argument("--policy", type=Path, required=True)
    stage_cmd.add_argument("--upload", type=Path, required=True)
    stage_cmd.add_argument("--manifest-sha256", required=True)
    receive_cmd = commands.add_parser("receive")
    receive_cmd.add_argument("--policy", type=Path, required=True)
    receive_cmd.add_argument("--incoming", type=Path, required=True)
    receive_cmd.add_argument("--manifest-sha256", required=True)
    validate_cmd = commands.add_parser("validate")
    validate_cmd.add_argument("--policy", type=Path, required=True)
    validate_cmd.add_argument("--delta-id", required=True)
    publish_cmd = commands.add_parser("publish")
    publish_cmd.add_argument("--policy", type=Path, required=True)
    publish_cmd.add_argument("--delta-id", required=True)
    publish_cmd.add_argument("--validation-report", type=Path, required=True)
    publish_cmd.add_argument("--validation-sha256", required=True)
    rollback_cmd = commands.add_parser("rollback")
    rollback_cmd.add_argument("--policy", type=Path, required=True)
    rollback_cmd.add_argument("--publication-receipt", type=Path, required=True)
    rollback_cmd.add_argument("--publication-sha256", required=True)
    worker_cmd = commands.add_parser("_worker")
    worker_cmd.add_argument("--domain", required=True)
    worker_cmd.add_argument("--expected-commit", required=True)
    worker_cmd.add_argument("--expected-tree", required=True)
    worker_cmd.add_argument("--materialize", action="store_true")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "snapshot-baseline":
            result = snapshot_fx_baseline(args.policy, resolved_positions=args.resolved_positions)
        elif args.command == "record-check-failure":
            result = record_fx_failure(args.policy, args.run_id, args.expected_stable_sha256, args.error_type)
        elif args.command == "stage-upload":
            result = stage_upload(args.policy, args.upload, args.manifest_sha256)
        elif args.command == "receive":
            result = receive(args.policy, args.incoming, args.manifest_sha256)
        elif args.command == "validate":
            result = validate(args.policy, args.delta_id)
        elif args.command == "publish":
            result = publish(args.policy, args.delta_id, args.validation_report,
                             args.validation_sha256)
        elif args.command == "rollback":
            result = rollback(args.policy, args.publication_receipt,
                              args.publication_sha256)
        else:
            result = worker_validate(args.domain, args.expected_commit, args.expected_tree,
                                     materialize_to=Path("/materialized") if args.materialize else None)
        print(canonical_json_bytes(result).decode("utf-8"), end="")
        return 0
    except Exception as exc:
        print(canonical_json_bytes({"status": "FAILED", "error_type": type(exc).__name__}).decode("utf-8"), end="")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
