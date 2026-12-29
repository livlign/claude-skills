#!/usr/bin/env python3
"""Join coverage (Cobertura) with the unit-scope scan and write the reports (manifest schema 2).

Every executable line of this repo's own code lands in exactly one group:

  testable   a unit test can reach it. Target: all of it covered.
  qa         every route to it needs something real (Redis, SQL Server, a running app). Goes to QA.
  no-logic   nothing to test (auto-properties, generated code). Not counted.

Nobody classifies code by hand. The scanner decides, and coverage evidence overrules it: when a test
has executed code behind a blocker, that blocker is disproved and the code counts as testable.

Writes into --out-dir: REPORT.md, REPORT.html, QA-HANDOVER.md, QA-HANDOVER.html, qa-handover.json,
gaps.json, unloaded.json. All of it is regenerated on every run and none of it belongs in git.

Exit code 1 only for a check named in the manifest's gate.enforce: `target` (whole repo at target),
`diff` (every changed testable line is covered; needs --base) or `reflection` (no test calls a private
method through reflection).
"""
import argparse
import datetime
import importlib.util
import json
import os
import re
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("coverage_gate", os.path.join(HERE, "coverage-gate.py"))
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

VIEW = {"testType": "System", "needs": "a browser showing the real page",
        "why": "This is a web page template. It has to be checked on screen.",
        "unlock": "None. Check it in a UI test."}
# Blockers reported once per application instead of once per method.
PER_APP = ("app-startup", "lambda-host", "razor-view")
SHARED = "used by several applications"
TEST_PATH = re.compile(r"(^|/)[^/]*Tests?(/|\.)", re.I)
REFLECT = re.compile(r"\.(GetMethods?|InvokeMember)\s*\(\s*(?:\"(\w+)\"|nameof\(([\w.]+)\))?")
BRANCHING = re.compile(r"\b(if|else|switch|case|while|for|foreach|catch|when|is|and|or)\b|\?|&&|\|\||=>|\b(Where|Any|All|First|Single|OrDefault)\b")


def pct(cov, tot):
    return 100.0 if tot == 0 else 100.0 * cov / tot


def words(name):
    """GetTokensByPassword -> Get tokens by password"""
    name = re.sub(r"(Async|Handler|Service|Controller)$", "", name) or name
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)
    return " ".join(p if p.isupper() and len(p) > 1 else p.lower() for p in parts).capitalize() or name


def project_finder(repo_root):
    """Returns path -> name of the project (nearest .csproj above the file)."""
    cache = {}

    def find(folder):
        if folder not in cache:
            try:
                found = sorted(f for f in os.listdir(os.path.join(repo_root, folder)) if f.lower().endswith(".csproj"))
            except OSError:
                found = []
            parent = os.path.dirname(folder)
            cache[folder] = found[0][:-7] if found else (find(parent) if folder else "(no project)")
        return cache[folder]
    return lambda path: find(os.path.dirname(path))


def is_not_product(path, patterns):
    return gate.is_test_source(path) or any(gate.match(path, p) for p in patterns)


class Index:
    """Maps Cobertura's absolute, machine-specific paths to the scan's repo-relative ones."""
    def __init__(self, scan):
        self.files = {f["path"].lower(): f for f in scan["files"]}

    def find(self, filename):
        parts = filename.replace("\\", "/").lower().split("/")
        for i in range(len(parts)):
            hit = self.files.get("/".join(parts[i:]))
            if hit:
                return hit
        return None


def live_blocks(scanned, lines):
    """Blocked ranges that coverage has not disproved, as {line: range}. A blocker is disproved when a
    line after it ran: the test got past it. A hit on the blocker's own line proves nothing, because a
    call that throws still counts as executed."""
    groups = {}
    for b in scanned["blocked"]:
        groups.setdefault((b["type"], b["method"], b["blocker"], b["evidenceLine"]), []).append(b)
    out = {}
    for found in groups.values():
        past = min((b["pastLine"] for b in found if b.get("pastLine") is not None), default=None)
        blocked = {no: b for b in found for no in range(b["from"], b["to"] + 1)}
        if past is not None and any(no > past and no in lines and lines[no]["hit"] for no in blocked):
            continue
        for no, b in blocked.items():
            out.setdefault(no, b)
    return out


def method_at(scanned, no):
    best = None
    for m in scanned["methods"]:
        if m["from"] <= no <= m["to"] and (best is None or m["to"] - m["from"] < best["to"] - best["from"]):
            best = m
    return best


def ranges(numbers):
    out = []
    for n in sorted(numbers):
        if out and n <= out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else "%d-%d" % (a, b) for a, b in out)


def analyse(cobertura, scan, manifest, repo_root):
    not_product = (manifest.get("scope") or {}).get("not_product") or []
    vendored = [p.strip("/").lower() for p in (manifest.get("scope") or {}).get("vendored_paths") or []]
    index = Index(scan)
    app_of = project_finder(repo_root)
    runnable = {app_of(f["path"]) for f in scan["files"] if os.path.basename(f["path"]) in ("Program.cs", "Startup.cs", "LambdaEntryPoint.cs", "Function.cs")}
    covered_files, _ = gate.parse_cobertura(cobertura)

    result = {"files": {}, "qa": {}, "unmeasured": [], "dead": [], "totals": {}}
    t = dict(own=0, own_cov=0, own_b=0, own_bcov=0, test=0, test_cov=0, test_b=0, test_bcov=0, qa=0, nologic=0, hidden_b=0, dead=0)
    seen = set()

    def qa(item_key, item, count, line=None, method=None, summary=None):
        e = result["qa"].setdefault(item_key, dict(item, lines=[], size=0, methods=[]))
        e["size"] += count
        e["summary"] = summary or e["summary"]
        if method and method not in e["methods"]:
            e["methods"].append(method)
        if line:
            e["lines"].append(line)

    for filename, d in sorted(covered_files.items()):
        norm = filename.replace("\\", "/")
        lines = d["linemap"]
        if norm.lower().endswith(".cshtml"):
            rel = norm[len(repo_root) + 1:] if norm.lower().startswith(repo_root.lower() + "/") else norm
            app = app_of(rel)
            t["qa"] += len(lines)
            t["own"] += len(lines)
            t["own_cov"] += sum(e["hit"] for e in lines.values())
            qa("razor-view|" + app, {"blocker": "razor-view", "app": app, "file": rel, "type": None, "method": None, "evidence": os.path.basename(rel), "summary": None, "evidenceLine": 1}, len(lines))
            continue
        scanned = index.find(filename)
        if scanned is None:
            continue
        path = scanned["path"]
        seen.add(path)
        if is_not_product(path, not_product) or any(path.lower().startswith(v + "/") for v in vendored):
            continue
        if scanned["generated"]:
            t["nologic"] += len(lines)
            continue

        blocks = live_blocks(scanned, lines)
        no_logic = set(scanned["noLogic"])
        dead = {}
        for m in scanned.get("unused") or []:
            if not any(lines.get(n, {}).get("hit") for n in range(m["from"], m["to"] + 1)):
                entry = {"file": path, "app": app_of(path), "type": m["type"], "method": m["method"], "from": m["from"], "lines": 0}
                result["dead"].append(entry)
                dead.update((n, entry) for n in range(m["from"], m["to"] + 1))
        f = {"lines": 0, "cov": 0, "b": 0, "bcov": 0, "missed": {}, "missed_branches": {}, "testable": {}, "app": app_of(path)}
        source = None
        for no, e in lines.items():
            if no in no_logic:
                t["nologic"] += 1
                continue
            t["own"] += 1; t["own_cov"] += e["hit"]; t["own_b"] += e["btot"]; t["own_bcov"] += e["bcov"]
            if no in dead:
                t["dead"] += 1; dead[no]["lines"] += 1
                continue
            b = blocks.get(no)
            if b is not None and not e["hit"]:
                t["qa"] += 1
                per_app = b["blocker"] in PER_APP
                owner = f["app"] if not per_app or b["blocker"] != "app-startup" or f["app"] in runnable else SHARED
                home = method_at(scanned, b["evidenceLine"])
                key = "|".join([b["blocker"], owner] if per_app else [b["blocker"], path, b["type"], home["method"] if home else "(field)"])
                qa(key, {"blocker": b["blocker"], "app": owner, "file": path, "type": b["type"], "method": b["method"], "evidence": b["evidence"],
                         "evidenceLine": b["evidenceLine"], "summary": b.get("summary"), "whole": b["wholeMethod"]}, 1, None if per_app else no, b["method"], b.get("summary") if home and home["method"] == b["method"] else None)
                continue
            f["testable"][no] = e["hit"]
            f["lines"] += 1; f["cov"] += e["hit"]; f["b"] += e["btot"]; f["bcov"] += e["bcov"]
            if not e["hit"]:
                m = method_at(scanned, no)
                f["missed"].setdefault(m["method"] if m else "(class)", []).append(no)
            elif e["bcov"] < e["btot"]:
                if source is None:
                    try:
                        with open(os.path.join(repo_root, path), encoding="utf-8-sig", errors="replace") as fh:
                            source = fh.read().splitlines()
                    except OSError:
                        source = []
                text = source[no - 1] if no - 1 < len(source) else ""
                hidden = bool(text) and not BRANCHING.search(text)
                m = method_at(scanned, no)
                f["missed_branches"][no] = {"method": m["method"] if m else "(class)", "missed": e["btot"] - e["bcov"], "total": e["btot"], "hidden": hidden, "code": text.strip()[:110]}
                if hidden:
                    t["hidden_b"] += e["btot"] - e["bcov"]
        t["test"] += f["lines"]; t["test_cov"] += f["cov"]; t["test_b"] += f["b"]; t["test_bcov"] += f["bcov"]
        if f["lines"]:
            result["files"][path] = f

    for s in scan["files"]:
        if s["path"] in seen or s["generated"] or not s["methods"]:
            continue
        if is_not_product(s["path"], not_product) or any(s["path"].lower().startswith(v + "/") for v in vendored):
            continue
        result["unmeasured"].append({"path": s["path"], "app": app_of(s["path"]), "methods": len(s["methods"])})
    result["dead"] = [d for d in result["dead"] if d["lines"]]
    result["totals"] = t
    return result


def private_reflection(repo_root, scan):
    """Tests that reach a private or protected method through reflection. Such a test runs code by a
    route production never takes, so its coverage proves nothing (and it often keeps dead code green)."""
    found = []
    for f in scan["files"]:
        path = f["path"]
        if not TEST_PATH.search(path) or not path.endswith(".cs"):
            continue
        try:
            with open(os.path.join(repo_root, path), encoding="utf-8-sig", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines):
            m = REFLECT.search(line)
            if m and "NonPublic" in (line[m.start():] + " " + " ".join(lines[i + 1:i + 4])).split(";")[0]:
                found.append({"file": path, "line": i + 1, "method": m.group(2) or (m.group(3) or "").split(".")[-1] or "?"})
    return found


def qa_items(result, scan, descriptions):
    items = []
    for key, e in sorted(result["qa"].items()):
        text = scan["blockers"].get(e["blocker"], VIEW)
        d = descriptions.get(key) or {}
        if e["blocker"] in PER_APP:
            title = "Shared startup code" if e["app"] == SHARED else {"app-startup": "%s starts up", "lambda-host": "%s Lambda runs", "razor-view": "%s pages"}[e["blocker"]] % e["app"]
            check = "Nothing separate to do: it runs whenever one of the applications above starts." if e["app"] == SHARED else {"app-startup": "The application starts, connects to everything it needs and answers its health check.",
                     "lambda-host": "Trigger the Lambda with a real message and check the result.",
                     "razor-view": "The pages open and show the right content."}[e["blocker"]]
        else:
            names = [words(m).lower() for m in e["methods"]]
            title = "%s: %s" % (words(e["type"].split(".")[-1]), ", ".join(names[:3]) + (" and %d more" % (len(names) - 3) if len(names) > 3 else ""))
            check = e.get("summary") or "These work against the real system: %s." % ", ".join(names)
        tested = result["files"].get(e["file"], {}).get("testable", {})
        spans = [m for m in result["_index"].get(e["file"], {}).get("methods", []) if m["type"] == e["type"] and m["method"] in e["methods"]]
        partly = e["blocker"] not in PER_APP and any(hit and m["from"] <= no <= m["to"] for m in spans for no, hit in tested.items())
        items.append({"key": key, "app": e["app"], "title": d.get("title") or title, "check": d.get("check") or check,
                      "risk": d.get("risk"), "unused": d.get("unused"), "testType": text["testType"], "needs": text["needs"], "why": text["why"], "unlock": text["unlock"],
                      "proof": "%s line %s" % (e["file"], e["evidenceLine"]), "code": e["evidence"], "lines": ranges(e["lines"]), "size": e["size"], "methods": e["methods"], "partlyUnitTested": partly})
    return items


def previous_items(out_dir, explicit):
    """The QA list of an earlier run: an explicit file (CI passes the last release's), else the newest
    earlier dated folder beside this one."""
    path = explicit
    if not path:
        parent, me = os.path.split(os.path.abspath(out_dir))
        older = sorted(x for x in (os.listdir(parent) if os.path.isdir(parent) else []) if re.match(r"\d{4}-\d\d-\d\d$", x) and x < me and os.path.isfile(os.path.join(parent, x, "qa-handover.json")))
        path = os.path.join(parent, older[-1], "qa-handover.json") if older else None
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def render_qa(repo, items, previous, result, stamp):
    old = {i["key"]: i for i in (previous or {}).get("items", [])}
    L = ["# QA handover: %s" % repo, "", stamp, "",
         "This page lists what unit tests **cannot** check, so it needs an integration test (IT) or a system test. "
         "Everything else is the developers' job to cover with unit tests.", ""]
    unused = [i for i in items if i.get("unused")]
    by_type = {}
    for i in items:
        if i.get("unused"):
            continue
        by_type.setdefault(i["testType"], []).append(i)
    L += ["| Needs | Items |", "|---|---:|"] + ["| %s test | %d |" % (k, len(v)) for k, v in sorted(by_type.items())] + [""]
    if previous:
        new = [i for i in items if i["key"] not in old]
        gone = [i for k, i in old.items() if k not in {x["key"] for x in items}]
        L += ["## Changed since %s" % previous.get("date", "the last list"), ""]
        L += ["- **New:** %s (%s)" % (i["title"], i["app"]) for i in new] + ["- **No longer needed:** %s (%s)" % (i["title"], i["app"]) for i in gone]
        L += ["" if new or gone else "Nothing changed.\n"]
    L += ["## 1. Needs an integration or system test", ""]
    for kind in sorted(by_type):
        L += ["**%s tests**" % kind, ""]
        for i in sorted(by_type[kind], key=lambda x: (x["app"], x["title"])):
            mark = " (NEW)" if previous and i["key"] not in old else ""
            L += ["### %s%s" % (i["title"], mark), "",
                  "- **Application:** %s" % i["app"],
                  "- **Check that:** %s" % i["check"],
                  "- **Why not a unit test:** %s It needs %s." % (i["why"], i["needs"]),
                  "- **Proof:** `%s`: `%s`" % (i["proof"], i["code"].replace("`", "'").replace("|", "/"))]
            if i["risk"]:
                L.append("- **If it breaks:** %s" % i["risk"])
            if i["partlyUnitTested"]:
                L.append("- **Already unit tested:** the steps before this point")
            L.append("")
    L += ["## 2. Already covered by unit tests", "",
          "QA does not need to repeat these. A part counts as covered when every testable line has run in a unit test.", "",
          "| Application | Fully covered | Partly covered | Not covered yet |", "|---|---:|---:|---:|"]
    apps = {}
    for path, f in result["files"].items():
        a = apps.setdefault(f["app"], [0, 0, 0])
        a[0 if f["cov"] == f["lines"] else 2 if f["cov"] == 0 else 1] += 1
    L += ["| %s | %d | %d | %d |" % (a, *v) for a, v in sorted(apps.items())]
    L += ["", "_Numbers are source files. \"Partly\" and \"not covered yet\" are unit test gaps the developers still have to close, not QA work._", ""]
    if unused:
        L += ["", "## 3. Not for QA: unused code the developers should delete", ""]
        L += ["- **%s** (%s), `%s`: %s" % (i["title"], i["app"], i["proof"], i["unused"]) for i in sorted(unused, key=lambda x: x["title"])]
    return "\n".join(L)


def render_report(repo, result, items, tests, target, checks, bugs, stamp, reasons=None):
    t = result["totals"]
    c0, c1 = pct(t["test_cov"], t["test"]), pct(t["test_bcov"], t["test_b"])
    r0, r1 = pct(t["own_cov"], t["own"]), pct(t["own_bcov"], t["own_b"])
    L = ["# Unit Test Report: %s" % repo, "", stamp, "", "**Unit-testable coverage:** C0 %.1f%% / C1 %.1f%%  " % (c0, c1),
         "**Target:** C0 %s%% / C1 %s%%" % (target["c0"], target["c1"]), ""]
    action = [b for b in bugs if str(b.get("severity", "")).upper() in "ABC"]
    if bugs:
        sev = ", ".join("%d %s" % (n, s) for s in "ABC" for n in [sum(str(b.get("severity", "")).upper() == s for b in action)] if n)
        L += ["!!! ACTION REQUIRED: %d latent product bugs are FROZEN, NOT FIXED (%d need resolving: %s). The tests pin what the code does today, so green does not mean correct." % (len(bugs), len(action), sev), ""]
    L += ["## 1. Test Results", "| Total | Passed | Failed | Skipped | Flaky | Duration |", "|---|---|---|---|---|---|"]
    L += ["| %d | %d | %d | %d | - | %.1fs |" % (tests["total"], tests["passed"], tests["failed"], tests["skipped"], tests["duration_s"]) if tests else "| - | - | - | - | - | - |", ""]
    L += ["## 2. Coverage Summary", "| | Raw (all own code) | Adjusted (unit-testable) | Target |", "|---|---|---|---|",
          "| C0 (line) | %.1f%% | %.1f%% | %s%% |" % (r0, c0, target["c0"]), "| C1 (branch) | %.1f%% | %.1f%% | %s%% |" % (r1, c1, target["c1"]), "",
          "Total lines (Adjusted): %d/%d   Total branches (Adjusted): %d/%d" % (t["test_cov"], t["test"], t["test_bcov"], t["test_b"]), "",
          "## 3. Where every line went", "| Group | Lines | Share |", "|---|---:|---:|"]
    own = t["own"] or 1
    L += ["| Unit-testable, covered | %d | %.1f%% |" % (t["test_cov"], 100.0 * t["test_cov"] / own),
          "| Unit-testable, **still to cover** | %d | %.1f%% |" % (t["test"] - t["test_cov"], 100.0 * (t["test"] - t["test_cov"]) / own),
          "| Needs IT / system test (QA list, %d items) | %d | %.1f%% |" % (len(items), t["qa"], 100.0 * t["qa"] / own),
          "| Dead code: nothing calls it, delete it (%d methods) | %d | %.1f%% |" % (len(result["dead"]), t.get("dead", 0), 100.0 * t.get("dead", 0) / own), "",
          "_Not counted: %d lines with nothing to test (plain properties and generated code)._" % t["nologic"], ""]
    if result.get("dead"):
        L += ["## Dead code: delete", "These private methods can never run: nothing in their class calls them, so no test of any kind can reach them. "
              "They are not unit test gaps and not QA work. Deleting them is a product change for the developers to make.", "",
              "| File | Method | Lines | Proof |", "|---|---|---:|---|"]
        L += ["| `%s` | `%s` | %d | private; line %d is the only place its name appears in `%s` |" % (d["file"], d["method"], d["lines"], d["from"], d["type"].split(".")[-1])
              for d in sorted(result["dead"], key=lambda d: (-d["lines"], d["file"]))]
        L += [""]
    if result.get("reflection"):
        refl = result["reflection"]
        L += ["## Tests that call private code (%d places)" % len(refl),
              "These tests reach private or protected methods through reflection, a route production code never takes. "
              "Test through the public method that calls it instead; if nothing calls it, it is dead code to delete.", "",
              "| File | Line | Method |", "|---|---:|---|"]
        L += ["| `%s` | %d | `%s` |" % (x["file"], x["line"], x["method"]) for x in refl[:60]]
        L += (["", "_%d more._" % (len(refl) - 60)] if len(refl) > 60 else []) + [""]
    if checks:
        L += ["## Checks"] + ["- %s" % c for c in checks] + [""]
    if result["unmeasured"]:
        by = {}
        for u in result["unmeasured"]:
            e = by.setdefault(u["app"], [0, 0]); e[0] += 1; e[1] += u["methods"]
        L += ["## 4. Code no test project loads", "The coverage tool only sees code that a test project references. This code is **missing from every number above**, so the target is not met until each project here has tests.", "",
              "| Project | Files | Methods |", "|---|---:|---:|"] + ["| %s | %d | %d |" % (k, *v) for k, v in sorted(by.items(), key=lambda x: -x[1][1])] + [""]
    gaps = sorted(((p, f) for p, f in result["files"].items() if f["cov"] < f["lines"]), key=lambda x: x[1]["cov"] - x[1]["lines"])
    L += ["## 5. Unit test gaps (%d files)" % len(gaps), "Every line here can be unit tested and is not yet.", "", "| File | Missing lines | C0 | C1 | Methods |", "|---|---:|---:|---:|---|"]
    for p, f in gaps[:60]:
        ms = sorted(f["missed"].items(), key=lambda x: -len(x[1]))
        L.append("| `%s` | %d | %.0f%% | %.0f%% | %s |" % (p, f["lines"] - f["cov"], pct(f["cov"], f["lines"]), pct(f["bcov"], f["b"]), ", ".join("`%s`" % m for m, _ in ms[:4]) + (" +%d" % (len(ms) - 4) if len(ms) > 4 else "")))
    if len(gaps) > 60:
        L.append("\n_%d more in gaps.json._" % (len(gaps) - 60))
    open_files = {p for p, _ in gaps}
    why = [x for x in (reasons or []) if x.get("file") in open_files]
    if why:
        L += ["", "### Why these are still open", "The backfill could not cover them. Each reason names the check or call that stops a unit test.", "",
              "| File | Lines | Why |", "|---|---|---|"]
        L += ["| `%s` | %s | %s |" % (x["file"], x.get("lines", ""), str(x.get("reason", "")).replace("|", "/").replace("\n", " ")) for x in why[:100]]
        if len(why) > 100:
            L.append("\n_%d more in coverage/backfill/reasons.json._" % (len(why) - 100))
    missed = [(p, no, b) for p, f in result["files"].items() for no, b in f["missed_branches"].items()]
    real = [x for x in missed if not x[2]["hidden"]]
    L += ["", "## 6. Missed branches on covered lines", "- **Can be tested, still to do:** %d branches" % sum(b["missed"] for _, _, b in real),
          "- **Probably added by the compiler** (the source line has no visible decision): %d branches" % t["hidden_b"], ""]
    if bugs:
        L += ["## 7. Latent bugs frozen by characterization (ACTION REQUIRED)", "| Severity | Where | What |", "|---|---|---|"]
        L += ["| %s | `%s` | %s |" % (b.get("severity"), b.get("target"), str(b.get("summary", "")).replace("|", "/")) for b in sorted(bugs, key=lambda b: str(b.get("severity")))]
        L += ["| Total | | %d |" % len(bugs)]
    return "\n".join(L) + "\n", c0, c1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cobertura", required=True)
    ap.add_argument("--scan", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--test-results-dir")
    ap.add_argument("--base", help="git ref to compare with, for the changed-lines check")
    ap.add_argument("--previous", help="qa-handover.json of the last release")
    ap.add_argument("--descriptions", help="JSON {item key: {title, check, risk, unused}} with plain-language wording")
    ap.add_argument("--summary", help="also append the report here ($GITHUB_STEP_SUMMARY)")
    ap.add_argument("--reasons", help="JSON [{file, lines, reason}] from the last backfill: why each gap is still open")
    a = ap.parse_args()

    with open(a.scan, encoding="utf-8") as fh:
        scan = json.load(fh)
    with open(a.manifest, encoding="utf-8") as fh:
        manifest = yaml.safe_load(fh) or {}
    descriptions = {}
    if a.descriptions and os.path.isfile(a.descriptions):
        with open(a.descriptions, encoding="utf-8") as fh:
            descriptions = json.load(fh)

    root = os.path.abspath(a.repo_root).replace("\\", "/")
    target = dict({"c0": 100, "c1": 95}, **(manifest.get("target") or {}))
    enforce = (manifest.get("gate") or {}).get("enforce") or []
    result = analyse(a.cobertura, scan, manifest, root)
    if not result["files"]:
        print("ERROR: no file in the coverage data matches this repo's source. Check the file filter.", file=sys.stderr)
        return 2
    result["_index"] = {f["path"]: f for f in scan["files"]}
    result["reflection"] = private_reflection(root, scan)
    items = qa_items(result, scan, descriptions)
    tests = gate.parse_trx(a.test_results_dir)
    if tests:  # xUnit leaves notExecuted at 0 for a skipped test, so count what neither passed nor failed
        tests["skipped"] = tests["total"] - tests["passed"] - tests["failed"]

    checks, failed = [], []
    if a.base:
        bad = []
        changed = gate.changed_lines(a.base)
        if changed is None:
            print("ERROR: cannot compare with %s. Fetch it first." % a.base, file=sys.stderr)
            return 2
        for path, nums in changed.items():
            f = result["files"].get(path.replace("\\", "/"))
            miss = [n for n in nums if f and f["testable"].get(n) is False]
            if miss:
                bad.append("`%s` lines %s" % (path, ranges(miss)))
        checks.append("**Changed lines:** " + ("all testable changed lines are covered" if not bad else "NOT covered: " + "; ".join(bad)))
        if bad:
            failed.append("diff")
    if result["reflection"]:
        checks.append("**Private code through reflection:** %d places in tests (see the section above)" % len(result["reflection"]))
        failed.append("reflection")
    commit = gate.git(["rev-parse", "--short", "HEAD"]).stdout.strip()
    branch = gate.git(["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    now = datetime.datetime.now().astimezone().replace(microsecond=0)
    stamp = "**Commit:** %s  **Branch:** %s  **Date:** %s  " % (commit, branch, now.isoformat())

    reasons = []
    if a.reasons and os.path.isfile(a.reasons):
        with open(a.reasons, encoding="utf-8") as fh:
            reasons = json.load(fh)
    report, c0, c1 = render_report(a.repo_name, result, items, tests, target, checks, manifest.get("latent_bugs") or [], stamp, reasons)
    if c0 < target["c0"] or c1 < target["c1"] or result["unmeasured"]:
        failed.append("target")

    os.makedirs(a.out_dir, exist_ok=True)
    previous = previous_items(a.out_dir, a.previous)
    qa = render_qa(a.repo_name, items, previous, result, stamp)
    gaps = [{"file": p, "missing": f["lines"] - f["cov"], "methods": {m: ranges(n) for m, n in f["missed"].items()},
             "branches": [{"line": no, **b} for no, b in sorted(f["missed_branches"].items()) if not b["hidden"]]}
            for p, f in result["files"].items() if f["cov"] < f["lines"] or any(not b["hidden"] for b in f["missed_branches"].values())]
    gaps.sort(key=lambda g: -g["missing"])

    def write(name, text):
        with open(os.path.join(a.out_dir, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    write("REPORT.md", report)
    write("REPORT.html", gate.md_to_html(report))
    write("QA-HANDOVER.md", qa)
    write("QA-HANDOVER.html", gate.md_to_html(qa).replace("Unit Test Report", "QA handover"))
    write("qa-handover.json", json.dumps({"repo": a.repo_name, "commit": commit, "date": now.date().isoformat(), "items": items}, indent=1, ensure_ascii=False))
    write("gaps.json", json.dumps(gaps, indent=1, ensure_ascii=False))
    write("unloaded.json", json.dumps(result["unmeasured"], indent=1, ensure_ascii=False))
    if a.summary:
        with open(a.summary, "a", encoding="utf-8") as fh:
            fh.write(report)

    t = result["totals"]
    print("C0 %.1f%% (%d/%d)  C1 %.1f%% (%d/%d)  target %s/%s" % (c0, t["test_cov"], t["test"], c1, t["test_bcov"], t["test_b"], target["c0"], target["c1"]))
    print("QA list: %d items (%d lines)   gaps: %d files   not loaded by any test: %d files" % (len(items), t["qa"], len(gaps), len(result["unmeasured"])))
    blocking = [c for c in failed if enforce is True or c in (enforce or [])]
    for c in failed:
        print("%s: %s" % ("FAIL" if c in blocking else "ADVISORY", c))
    return 1 if blocking else 0


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    sys.exit(main())
