#!/usr/bin/env python3
"""Quick coverage check for a few source files while writing tests. Run it from the repo root:

    python <kit>/scripts/measure.py <test.csproj> [<test2.csproj> ...] -- <src/relative/File.cs> ...

Pass every test project that references the source project: a line covered from another test project
counts. Runs the tests under dotnet-coverage, merges the results, and prints per file the uncovered
testable lines by method and the partly covered branches. Lines the kit scanner sends to QA and lines
with nothing to test are left out, using coverage/unit-scope.json from the last unit-report.sh run.
Prints ALL TESTABLE LINES AND BRANCHES COVERED when nothing is left.
"""
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
BRANCHING = re.compile(r"\b(if|else|switch|case|while|for|foreach|catch|when|is|and|or)\b|\?|&&|\|\||=>|\b(Where|Any|All|First|Single|OrDefault)\b")
OUT = "coverage/measure"


def ranges(nums):
    out = []
    for x in sorted(nums):
        if out and x == out[-1][1] + 1:
            out[-1][1] = x
        else:
            out.append([x, x])
    return ", ".join("%d-%d" % (a, b) if a != b else str(a) for a, b in out)


def main(argv):
    if "--" not in argv or argv.index("--") == 0 or argv.index("--") == len(argv) - 1:
        sys.exit(__doc__)
    cut = argv.index("--")
    projects, files = argv[:cut], [f.replace("\\", "/") for f in argv[cut + 1:]]
    scope_path = "coverage/unit-scope.json"
    if not os.path.isfile(scope_path):
        sys.exit("No %s here. Run unit-report.sh once first (SKIP_TESTS=1 is enough after a full run)." % scope_path)
    with open(scope_path, encoding="utf-8") as fh:
        scan = {f["path"]: f for f in json.load(fh)["files"]}
    runsettings = ".claude/coverage/refs/coverage.runsettings"
    if not os.path.isfile(runsettings):
        runsettings = os.path.join(HERE, "..", "templates", "coverage.runsettings")

    os.makedirs(OUT, exist_ok=True)
    for old in os.listdir(OUT):
        if old.endswith(".xml"):
            os.remove(os.path.join(OUT, old))
    for n, proj in enumerate(projects):
        out = "%s/p%d.xml" % (OUT, n)
        test = 'dotnet test "%s" --nologo -nr:false -p:UseSharedCompilation=false' % proj
        r = subprocess.run(["dotnet-coverage", "collect", test, "-f", "cobertura", "-o", out, "-s", runsettings],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        for line in r.stdout.splitlines():
            if re.search(r"error|Passed!|Failed!|Skipped!|\[FAIL\]", line):
                print(line[:220])
        if not os.path.exists(out):
            sys.exit("No coverage file for %s. Does it build?" % proj)
    subprocess.run(["reportgenerator", "-reports:%s/p*.xml" % OUT, "-targetdir:%s/merged" % OUT, "-reporttypes:Cobertura"],
                   capture_output=True, text=True)

    hits, branches = defaultdict(dict), defaultdict(dict)
    for cls in ET.parse("%s/merged/Cobertura.xml" % OUT).iter("class"):
        fn = cls.get("filename", "").replace("\\", "/")
        rel = next((f for f in files if fn.lower().endswith(f.lower())), None)
        if not rel:
            continue
        for ln in cls.iter("line"):
            no = int(ln.get("number"))
            hits[rel][no] = max(hits[rel].get(no, 0), int(ln.get("hits")))
            m = re.search(r"\((\d+)/(\d+)\)", ln.get("condition-coverage", ""))
            if m:
                c, t = int(m.group(1)), int(m.group(2))
                pc, pt = branches[rel].get(no, (0, t))
                branches[rel][no] = (max(c, pc), max(t, pt))

    done = True
    for rel in files:
        s = scan.get(rel, {})
        skip = set()
        for b in s.get("blocked", []):
            skip.update(range(b["from"], b["to"] + 1))
        for r in s.get("noLogic", []):
            skip.update(range(r["from"], r["to"] + 1) if isinstance(r, dict) else [r])
        for u in s.get("unused", []):
            skip.update(range(u["from"], u["to"] + 1))
        src = open(rel, encoding="utf-8-sig", errors="replace").read().splitlines() if os.path.exists(rel) else []
        h = hits.get(rel)
        if h is None:
            print("\n%s: NOT LOADED by these test projects" % rel)
            done = False
            continue
        testable = [n for n in h if n not in skip]
        miss = [n for n in testable if h[n] == 0]
        part = [(n, c, t) for n, (c, t) in branches[rel].items() if n not in skip and c < t
                and not (n <= len(src) and src[n - 1].strip() and not BRANCHING.search(src[n - 1]))]
        bc = sum(c for n, (c, t) in branches[rel].items() if n not in skip)
        bt = sum(t for n, (c, t) in branches[rel].items() if n not in skip)
        print("\n%s: C0 %d/%d  C1 %d/%d" % (rel, len(testable) - len(miss), len(testable), bc, bt))
        if miss or part:
            done = False
        by_method = defaultdict(list)
        for n in miss:
            by_method[next((m["method"] for m in s.get("methods", []) if m["from"] <= n <= m["to"]), "?")].append(n)
        for m, ns in by_method.items():
            print("  uncovered  %s: %s" % (m, ranges(ns)))
        for n, c, t in sorted(part):
            print("  branch %d: %d/%d  %s" % (n, c, t, src[n - 1].strip()[:90] if n <= len(src) else ""))
    print("\nALL TESTABLE LINES AND BRANCHES COVERED" if done else "\nGAPS REMAIN")


if __name__ == "__main__":
    main(sys.argv[1:])
