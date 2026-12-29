#!/usr/bin/env python3
"""Give every backfill chunk its own copy of the repo, so agents build and test in parallel without
touching each other or your working tree. Run it from the repo root:

    python <kit>/scripts/backfill-setup.py [--chunks coverage/backfill/chunks.json] [--root DIR]
    python <kit>/scripts/backfill-setup.py --remove [--root DIR]

Each chunk gets <root>/<chunk>/<repo>: a detached git worktree of your current state, uncommitted
changes included (a snapshot commit on no branch; nothing is pushed or added to any branch). Sibling
repos that a project references by a path outside this repo (for example ../../shared-lib) are
copied next to it without bin, obj or .git. coverage/unit-scope.json is copied in for measure.py.
Default root: <parent of repo>/<repo>-backfill. --remove deletes only the folders this script made.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

MARK = ".coverage-backfill"


def git(*args, env=None, check=True):
    r = subprocess.run(["git", *args], capture_output=True, text=True, env=env)
    if check and r.returncode:
        sys.exit("git %s failed: %s" % (" ".join(args), r.stderr.strip()))
    return r.stdout.strip()


def snapshot():
    """A commit of the working tree as it is now, parented on HEAD, on no branch."""
    index = os.path.abspath(os.path.join("coverage", "backfill", "snapshot.index"))
    os.makedirs(os.path.dirname(index), exist_ok=True)
    env = dict(os.environ, GIT_INDEX_FILE=index)
    git("read-tree", "HEAD", env=env)
    git("add", "-A", env=env)
    tree = git("write-tree", env=env)
    os.remove(index)
    return git("commit-tree", tree, "-p", "HEAD", "-m", "coverage backfill snapshot")


def siblings(repo):
    """Folders outside the repo that project files reference, as names next to the repo."""
    parent = os.path.dirname(repo)
    found = set()
    for dirpath, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in (".git", "bin", "obj", "node_modules", "coverage")]
        for f in files:
            if not f.endswith(".csproj"):
                continue
            with open(os.path.join(dirpath, f), encoding="utf-8-sig", errors="replace") as fh:
                for ref in re.findall(r'<ProjectReference\s+Include="([^"]+)"', fh.read()):
                    target = os.path.normpath(os.path.join(dirpath, ref.replace("\\", "/")))
                    if not target.startswith(repo + os.sep):
                        rel = os.path.relpath(target, parent)
                        if not rel.startswith(".."):
                            found.add(rel.split(os.sep)[0])
    return sorted(found)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunks", default="coverage/backfill/chunks.json")
    ap.add_argument("--root")
    ap.add_argument("--remove", action="store_true")
    a = ap.parse_args()
    repo = os.path.abspath(git("rev-parse", "--show-toplevel"))
    chunks_file = os.path.abspath(a.chunks)
    os.chdir(repo)
    name = os.path.basename(repo)
    root = os.path.abspath(a.root or os.path.join(os.path.dirname(repo), name + "-backfill"))

    if a.remove:
        if not os.path.isfile(os.path.join(root, MARK)):
            sys.exit("%s was not made by this script; not touching it." % root)
        for chunk in sorted(os.listdir(root)):
            wt = os.path.join(root, chunk, name)
            if os.path.isdir(wt):
                git("worktree", "remove", "--force", wt, check=False)
        shutil.rmtree(root, ignore_errors=True)
        git("worktree", "prune")
        print("removed %s" % root)
        return

    with open(chunks_file, encoding="utf-8") as fh:
        chunks = json.load(fh)
    if os.path.exists(root):
        sys.exit("%s already exists. Use it as is, or remove it first with --remove." % root)
    os.makedirs(root)
    open(os.path.join(root, MARK), "w").close()
    commit = snapshot()
    sibs = siblings(repo)
    ignore = shutil.ignore_patterns("bin", "obj", ".git", "node_modules", "coverage", "TestResults")
    folders = {}
    for c in chunks:
        wt = os.path.join(root, c["name"], name)
        git("worktree", "add", "--detach", wt, commit)
        for s in sibs:
            src = os.path.join(os.path.dirname(repo), s)
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(root, c["name"], s), ignore=ignore)
        if os.path.isfile("coverage/unit-scope.json"):
            os.makedirs(os.path.join(wt, "coverage"), exist_ok=True)
            shutil.copy("coverage/unit-scope.json", os.path.join(wt, "coverage", "unit-scope.json"))
        folders[c["name"]] = wt.replace("\\", "/")
    out = os.path.join(root, "folders.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"snapshot": commit, "repo": repo.replace("\\", "/"), "siblings": sibs, "folders": folders}, fh, indent=1)
    print("snapshot %s, %d folders, siblings copied: %s" % (commit[:9], len(folders), ", ".join(sibs) or "none"))
    print("FOLDERS=%s" % out.replace("\\", "/"))


if __name__ == "__main__":
    main()
