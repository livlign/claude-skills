#!/usr/bin/env python3
"""Split the report's gaps into backfill chunks, one agent each. Run it from the repo root:

    python <kit>/scripts/backfill-plan.py [--report-dir DIR] [--max-lines 1500] [--out coverage/backfill/chunks.json]

Reads gaps.json and unloaded.json from the newest report (or --report-dir). A chunk holds about
--max-lines of missing lines and branches, keeps files of one folder together, and splits a file that
is too big for one agent by method. Every part of a split file gets a testClassSuffix (Part1, Part2...)
so agents working on the same class in parallel never pick the same test class name. Projects that no
test project loads go into one extra chunk. Review the plan, then run setup.
"""
import argparse
import json
import os
import re
import sys


def newest_report():
    base = ".claude/coverage/reports"
    dated = sorted(d for d in os.listdir(base) if re.match(r"\d{4}-\d\d-\d\d$", d)) if os.path.isdir(base) else []
    return os.path.join(base, dated[-1]) if dated else None


def count(lines):
    n = 0
    for part in str(lines).split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            n += int(b) - int(a) + 1
        elif part:
            n += 1
    return n


def short(path):
    parts = [p for p in os.path.dirname(path).split("/") if p not in ("src", "Services", "Implementations", "Service")]
    name = re.sub(r"[^A-Za-z0-9]+", "-", "-".join(parts[-2:]) or "root").strip("-").lower()
    return name[:40] or "root"


def plan(gaps, unloaded, max_lines):
    chunks, current, size = [], [], 0

    def close():
        nonlocal current, size
        if current:
            chunks.append({"name": short(current[0]["file"]), "items": current})
        current, size = [], 0

    for g in sorted(gaps, key=lambda g: g["file"]):
        weight = g["missing"] + len(g.get("branches", []))
        methods = g.get("methods") or {}
        if weight > max_lines and len(methods) > 1:
            close()
            parts, part, psize = [], [], 0
            for m, lines in sorted(methods.items(), key=lambda x: -count(x[1])):
                w = count(lines)
                if part and psize + w > max_lines:
                    parts.append(part)
                    part, psize = [], 0
                part.append((m, lines))
                psize += w
            if part:
                parts.append(part)
            for n, p in enumerate(parts, 1):
                chunks.append({"name": "%s-part%d" % (short(g["file"]), n), "items": [{
                    "file": g["file"], "methods": [m for m, _ in p], "lines": {m: l for m, l in p},
                    "testClassSuffix": "Part%d" % n}]})
            continue
        if current and (size + weight > max_lines or os.path.dirname(current[0]["file"]) != os.path.dirname(g["file"]) and size > max_lines / 2):
            close()
        current.append({"file": g["file"], "methods": sorted(methods), "lines": methods})
        size += weight
    close()

    if unloaded:
        apps = {}
        for u in unloaded:
            apps.setdefault(u["app"], []).append(u["path"])
        chunks.append({"name": "unloaded-projects", "unloaded": [{"project": a, "files": sorted(f)} for a, f in sorted(apps.items())], "items": []})

    seen = {}
    for i, c in enumerate(chunks, 1):
        base = c["name"]
        seen[base] = seen.get(base, 0) + 1
        c["name"] = "c%02d-%s" % (i, base if seen[base] == 1 else "%s-%d" % (base, seen[base]))
    return chunks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report-dir")
    ap.add_argument("--max-lines", type=int, default=1500)
    ap.add_argument("--out", default="coverage/backfill/chunks.json")
    a = ap.parse_args()
    report = a.report_dir or newest_report()
    if not report or not os.path.isfile(os.path.join(report, "gaps.json")):
        sys.exit("No gaps.json found. Run unit-report.sh first.")
    with open(os.path.join(report, "gaps.json"), encoding="utf-8") as fh:
        gaps = json.load(fh)
    unloaded = []
    if os.path.isfile(os.path.join(report, "unloaded.json")):
        with open(os.path.join(report, "unloaded.json"), encoding="utf-8") as fh:
            unloaded = json.load(fh)
    chunks = plan(gaps, unloaded, a.max_lines)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(chunks, fh, indent=1)
    for c in chunks:
        w = sum(count(l) for it in c["items"] for l in (it["lines"] or {}).values())
        print("%-50s %3d files  %5d lines" % (c["name"], len(c["items"]) or len(c.get("unloaded", [])), w))
    print("%d chunks -> %s" % (len(chunks), a.out))


if __name__ == "__main__":
    main()
