"""Validate the complete pip-audit result before applying temporary CI decisions."""

from collections import Counter
from datetime import date, datetime, timezone
from importlib.metadata import distribution
import json
import os
from pathlib import Path
import re
import sys

EXPIRES = date(2027, 1, 31)
ORJSON = {f"PYSEC-2026-{n}" for n in range(4403, 4407)}
PILLOW = "CVE-2026-137940"


def canonical(name):
    """Match distribution names as pip does."""
    return re.sub(r"[-_.]+", "-", name).lower()


def findings(snapshot, report, status):
    """Require a complete, unskipped report and a consistent scanner exit code."""
    expected = Counter()
    for line in snapshot.splitlines():
        name, version = line.split("==")
        expected[canonical(name), version] += 1
    actual = Counter()
    hits = Counter()
    for dep in report["dependencies"]:
        name, version = canonical(dep["name"]), dep["version"]
        if "skip_reason" in dep or not isinstance(dep["vulns"], list):
            raise ValueError("Incomplete dependency result")
        actual[name, version] += 1
        for vuln in dep["vulns"]:
            hits[name, version, vuln["id"]] += 1
    if not expected or actual != expected or status != int(bool(hits)):
        raise ValueError("Scanner status or package inventory mismatch")
    return hits


def redirected():
    """Probe the interpreter used for HA, including both JSON entry points."""
    import meteorjson
    import orjson

    return (orjson is meteorjson and orjson.loads is meteorjson.loads
            and orjson.dumps is meteorjson.dumps
            and orjson.loads(orjson.dumps({"probe": True})) == {"probe": True})


def image_math_unused():
    """Invalidate the review on new ImageMath references in the reviewed sources."""
    roots = [Path("custom_components"), Path("tests"), Path("scripts")]
    for package in ("homeassistant", "vaillant-netatmo-api-ng"):
        roots.append(Path(distribution(package).locate_file(package.replace("-", "_"))))
    for root in roots:
        if not root.is_dir() or not any(root.rglob("*.py")):
            return False
        if any(b"imagemath" in path.read_bytes().lower() for path in root.rglob("*.py")):
            return False
    return True


def decision(key, versions, today, probe, unused):
    """Exceptions apply only to reviewed HA pins, with a fixed UTC expiry."""
    name, version, advisory = key
    if today >= EXPIRES or versions.get("homeassistant") != "2026.12.4":
        return "BLOCK"
    if (name, version) == ("orjson", "3.13.0") and advisory in ORJSON:
        if (versions.get("meteorjson") == "3.13.0"
                and versions.get("meteorjson-orjson") == "0.1.0" and probe()):
            return "WARN (meteorjson verified)"
    if key == ("pillow", "13.0.0", PILLOW) and unused():
        return "WARN (temporary CI risk acceptance)"
    return "BLOCK"


def main():
    """Publish every distinct finding and preserve occurrence counts."""
    folder = Path(sys.argv[1])
    snapshot = (folder / "inventory.txt").read_text()
    report = json.loads((folder / "audit.json").read_text())
    hits = findings(snapshot, report, int(sys.argv[2]))
    versions = {canonical(d["name"]): d["version"] for d in report["dependencies"]}
    today = datetime.now(timezone.utc).date()
    lines = ["## Dependency audit", "",
             f"{len(versions)} packages, {hits.total()} records, {len(hits)} distinct findings.",
             f"Reviewed exceptions expire on {EXPIRES} UTC.", "",
             "| Package | Version | Advisory | Count | Decision |", "|---|---|---|---|---|"]
    blocked = False
    for key, count in sorted(hits.items()):
        result = decision(key, versions, today, redirected, image_math_unused)
        blocked |= result == "BLOCK"
        lines.append("| " + " | ".join((*key, str(count), result)) + " |")
    summary = "\n".join(lines) + "\n"
    sys.stdout.write(summary)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as stream:
        stream.write(summary)
    if hits.total() and not blocked:
        sys.stdout.write("::warning::Reviewed advisories remain. See the report and SECURITY.md.\n")
    return int(blocked)


if __name__ == "__main__":
    sys.exit(main())
