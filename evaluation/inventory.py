"""Freeze tracked sources and measured reports only. Never traverse other work trees."""
import ast
import json
import subprocess
from pathlib import Path

BASE = "7292db19420b0539579c2425507d793b67c178a6"


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def audit():
    branches = {}
    blobs = {}
    for ref in ["main", *git("branch", "--no-merged", BASE, "--format=%(refname:short)").splitlines()]:
        rev = BASE if ref == "main" else git("rev-parse", ref)
        files = {}
        for row in git("ls-tree", "-r", rev, "--", "local_helper", "errand").splitlines():
            info, name = row.split("\t")
            if not name.endswith(".py"):
                continue
            oid = info.split()[-1]
            files[name] = oid
            if oid in blobs:
                continue
            src = git("cat-file", "blob", oid)
            tree = ast.parse(src)
            calls = [ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)]
            blobs[oid] = dict(lines=len(src.splitlines()), regex=sum(x.startswith("re.") for x in calls),
                              decisions=sorted({x for x in calls if x.endswith((".ask", ".stream", ".check", ".settle", ".judge", ".planned"))}))
        if ref == "main":
            main = files
        branches[ref] = dict(commit=rev, files={p: s for p, s in files.items() if ref == "main" or main.get(p) != s},
                             absent=sorted(main.keys() - files.keys()))
    return dict(reports=git("rev-parse", BASE + ":docs"), benchmarks=git("rev-parse", BASE + ":scripts"),
                tests=git("rev-parse", BASE + ":tests"), branches=branches, sources=blobs)


def render(data):
    """Keep one file per line and one summary per unique source blob."""
    meta = {k:v for k,v in data.items() if k != "sources"}
    header = json.dumps(meta, ensure_ascii=False, indent=2).removesuffix("\n}")
    rows = [f'    "{oid}": {json.dumps(entry, ensure_ascii=False)}' for oid, entry in data["sources"].items()]
    return header + ',\n  "sources": {\n' + ',\n'.join(rows) + '\n  }\n}'


if __name__ == "__main__":
    data = audit()
    print(len(data["branches"]), len(data["sources"]))
    Path(__file__).with_name("inventory.json").write_text(render(data) + "\n")
