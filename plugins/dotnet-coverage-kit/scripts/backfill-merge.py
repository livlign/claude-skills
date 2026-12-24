#!/usr/bin/env python3
"""Bring the backfill's tests back into your working tree. Run it from the repo root:

    python <kit>/scripts/backfill-merge.py [--root DIR] [--dry-run]

Stops before copying anything if a chunk changed production code, if two chunks wrote different
content to the same file, or if you changed a file here after setup that a chunk also changed.
Otherwise it copies every new, changed or deleted test file, adds new test projects to the solution,
appends the chunks' pinned latent bugs to the manifest (only those whose pinning test exists), and
writes coverage/backfill/reasons.json (why each gap is still open) for the report.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

TEST_PATH = re.compile(r"(^|/)[^/]*Tests?(/|\.)", re.I)
PROJECT = re.compile(r'^Project\("\{[^}]+\}"\)\s*=\s*"[^"]*",\s*"([^"]+\.csproj)"', re.M)
MANIFEST = ".claude/coverage/refs/coverage-manifest.yml"


def git(cwd, *args, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True)
    if check and r.returncode:
        sys.exit("git %s failed in %s: %s" % (" ".join(args), cwd, r.stderr.decode(errors="replace").strip()))
    return r.stdout


def changes(wt):
    out = []
    for line in git(wt, "status", "--porcelain", "--untracked-files=all").decode(errors="replace").splitlines():
        code, path = line[:2], line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ")[1]
        out.append(("D" if "D" in code else "W", path.replace("\\", "/")))
    return out


def at_snapshot(snap, path):
    """The file as setup checked it out (line endings included), or b"" if it did not exist."""
    r = subprocess.run(["git", "cat-file", "--filters", "%s:%s" % (snap, path)], capture_output=True)
    return r.stdout if r.returncode == 0 else b""


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def final_results(results_dir):
    """The last stage each chunk wrote: fix over gen."""
    best = {}
    if not os.path.isdir(results_dir):
        return best
    rank = {"gen": 0, "fix": 1}
    for f in sorted(os.listdir(results_dir)):
        m = re.match(r"(.+)\.(gen|fix)\.json$", f)
        if m and rank[m.group(2)] >= best.get(m.group(1), ("", -1))[1]:
            with open(os.path.join(results_dir, f), encoding="utf-8") as fh:
                best[m.group(1)] = (json.load(fh), rank[m.group(2)])
    return {k: v[0] for k, v in best.items()}


def yaml_entry(b):
    q = lambda s: json.dumps(str(s), ensure_ascii=False)
    return "  - severity: %s\n    target: %s\n    file: %s\n    summary: %s\n    pinned_by: %s\n" % (
        b["severity"], q(b.get("target", "")), q(b.get("file", "")), q(b.get("summary", "")), q(b.get("pinnedBy", "")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    repo = os.path.abspath(git(".", "rev-parse", "--show-toplevel").decode().strip())
    os.chdir(repo)
    root = os.path.abspath(a.root or os.path.join(os.path.dirname(repo), os.path.basename(repo) + "-backfill"))
    with open(os.path.join(root, "folders.json"), encoding="utf-8") as fh:
        info = json.load(fh)
    snap = info["snapshot"]

    prod, writes, deletes, slns = [], {}, set(), []
    for chunk, wt in sorted(info["folders"].items()):
        for kind, path in changes(wt):
            if path.endswith(".sln"):
                slns.append((chunk, wt, path))
            elif not TEST_PATH.search(path):
                prod.append("%s: %s" % (chunk, path))
            elif kind == "D":
                deletes.add(path)
            else:
                writes.setdefault(path, []).append((chunk, wt))
    if prod:
        sys.exit("Production code changed in a chunk, nothing copied:\n  " + "\n  ".join(prod))

    clash, local = [], []
    for path, owners in writes.items():
        if len({read(os.path.join(wt, path)) for _, wt in owners}) > 1:
            clash.append("%s (%s)" % (path, ", ".join(c for c, _ in owners)))
    for path in list(writes) + sorted(deletes) + [p for _, _, p in slns]:
        before = at_snapshot(snap, path)
        if os.path.exists(path) and read(path) != before:
            local.append(path)
    if clash or local:
        msg = ""
        if clash:
            msg += "Two chunks wrote different content to the same file (rename one class and file, then re-run):\n  " + "\n  ".join(clash) + "\n"
        if local:
            msg += "Changed here after setup and also by a chunk (keep one version by hand, then re-run):\n  " + "\n  ".join(sorted(set(local)))
        sys.exit(msg)

    new_projects = []
    for chunk, wt, path in slns:
        before = set(PROJECT.findall(at_snapshot(snap, path).decode(errors="replace")))
        after = set(PROJECT.findall(read(os.path.join(wt, path)).decode("utf-8-sig", errors="replace")))
        new_projects += [(path, p) for p in sorted(after - before)]

    print("%d files to write, %d to delete, %d new test projects" % (len(writes), len(deletes), len(new_projects)))
    if a.dry_run:
        return
    for path, owners in writes.items():
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        shutil.copyfile(os.path.join(owners[0][1], path), path)
    for path in deletes:
        if os.path.exists(path):
            os.remove(path)
    for sln, proj in new_projects:
        r = subprocess.run(["dotnet", "sln", sln, "add", os.path.join(os.path.dirname(sln), proj.replace("\\", "/"))], capture_output=True, text=True)
        print(("added " if r.returncode == 0 else "FAILED to add ") + proj)

    results = final_results(os.path.join(root, "results"))
    tests = ""
    for dirpath, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in (".git", "bin", "obj", "coverage")]
        if TEST_PATH.search(dirpath.replace("\\", "/") + "/"):
            for f in files:
                if f.endswith(".cs"):
                    tests += read(os.path.join(dirpath, f)).decode("utf-8", errors="replace")
    with open(MANIFEST, encoding="utf-8") as fh:
        manifest_text = fh.read()
    have = {m.group(1)[:60] for m in re.finditer(r'summary: "(.*)"', manifest_text)}
    bugs, unpinned, reasons = [], 0, []
    for chunk, r in sorted(results.items()):
        for b in r.get("latentBugs", []):
            names = re.findall(r"[A-Za-z_]\w*_\w+", b.get("pinnedBy", ""))
            if not any(re.search(r"\b%s\b" % re.escape(n.split(".")[-1]), tests) for n in names):
                unpinned += 1
                continue
            key = json.dumps(str(b.get("summary", "")), ensure_ascii=False)[1:61]
            if key not in have:
                have.add(key)
                bugs.append(b)
        reasons += [dict(x, chunk=chunk) for x in r.get("stillUncovered", [])]
    if bugs:
        order = "ABCDE"
        text = "".join(yaml_entry(b) for b in sorted(bugs, key=lambda b: order.find(str(b.get("severity", "E")))))
        lines = manifest_text.splitlines(keepends=True)
        start = next((i for i, l in enumerate(lines) if re.match(r"latent_bugs:\s*(\[\])?\s*$", l)), None)
        if start is None:
            lines += ["\n" if lines and not lines[-1].endswith("\n") else "", "latent_bugs:\n", text]
        else:
            lines[start] = "latent_bugs:\n"
            end = next((i for i in range(start + 1, len(lines)) if re.match(r"\S", lines[i]) and not lines[i].startswith("#")), len(lines))
            if end == len(lines) and lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.insert(end, text)
        import yaml
        yaml.safe_load("".join(lines))
        with open(MANIFEST, "w", encoding="utf-8", newline="") as fh:
            fh.write("".join(lines))
    os.makedirs("coverage/backfill", exist_ok=True)
    with open("coverage/backfill/reasons.json", "w", encoding="utf-8") as fh:
        json.dump(reasons, fh, indent=1, ensure_ascii=False)
    print("latent bugs added to the manifest: %d (left out, no pinning test found: %d)" % (len(bugs), unpinned))
    print("gap reasons: %d -> coverage/backfill/reasons.json" % len(reasons))
    print("Next: build the solution, run unit-report.sh, review, then remove the folders with backfill-setup.py --remove.")


if __name__ == "__main__":
    main()
