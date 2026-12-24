"""同一个文件里（同一个类里），一个名字只定义一次。又写一次的，后面的悄悄盖掉前面的：前面那一处还在，看着没事，用的已经是后面的；测试重了名，前一个就不跑了。
拿自己改自己（ACT = {… for k, v in ACT.items()}）不算。"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = [f for d in ("local_helper", "collectors", "errand", "scripts", "tests") for f in sorted((ROOT / d).rglob("*.py"))]


def twice(body: list[ast.stmt], where: str = "") -> list[str]:
    seen, out = {}, []
    for n in body:
        if isinstance(n, ast.ClassDef):
            out += twice(n.body, f"{where}{n.name}.")
        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names = [n.name]
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            of = {x.id for x in ast.walk(n.value) if isinstance(x, ast.Name)} if n.value else set()
            names = [x.id for t in (n.targets if isinstance(n, ast.Assign) else [n.target]) for x in ast.walk(t)
                     if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store) and x.id not in of]
        else:
            continue
        for name in names:
            if name in seen and name != "_":
                out.append(f"{where}{name}（{seen[name]} 行、{n.lineno} 行）")
            seen[name] = n.lineno
    return out


def test_no_name_is_defined_twice():
    assert FILES and not {str(f.relative_to(ROOT)): x for f in FILES if (x := twice(ast.parse(f.read_text(encoding="utf-8")).body))}


def test_it_sees_the_second_one():
    code = "A = 1\nB = [A]\nA = 2\nC = {}\nC = {k: 1 for k in C}\ndef f(): ...\nclass K:\n    def g(self): ...\n    def g(self): ...\ndef f(): ...\n"
    assert twice(ast.parse(code).body) == ["A（1 行、3 行）", "K.g（8 行、9 行）", "f（6 行、10 行）"]
