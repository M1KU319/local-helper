"""mut.py 名单.py：一个一个去掉守卫，跑给的测试，看有没有红的。名单：M = [(名字, 文件, 旧, 新, [测试…]), …]。在 snap2/ 里改，不碰 worktree。"""
import subprocess, sys, shutil, os
S = "/private/tmp/claude-501/s/692491253882/scratchpad/fix/sync"; W = "/Users/li/Desktop/local-helper/.claude/worktrees/fix-sync"
ns = {}; exec(open(sys.argv[1]).read(), ns)
only = sys.argv[2:]
env = {**os.environ, "PATH": "/opt/homebrew/bin:" + os.environ["PATH"], "PYTHONPATH": f"{S}/snap2:{S}/snap2/tests",
       "LOCAL_HELPER_TEST_DSN": "postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper_test7"}
shutil.rmtree(f"{S}/snap2", ignore_errors=True); os.makedirs(f"{S}/snap2")
subprocess.run(f"git -C {W} archive {ns['AT']} | tar -x -C {S}/snap2", shell=True, check=True)
if not os.path.islink(f"{S}/snap2/.venv"):
    os.symlink("/Users/li/Desktop/local-helper/.venv", f"{S}/snap2/.venv")
for name, f, old, new, tests in ns["M"]:
    if only and name not in only:
        continue
    src = open(f"{S}/snap2/{f}", encoding="utf-8").read()
    if src.count(old) != 1:
        print(f"{name}: 找到 {src.count(old)} 处，没跑", flush=True); continue
    open(f"{S}/snap2/{f}", "w", encoding="utf-8").write(src.replace(old, new))
    r = subprocess.run(["/Users/li/Desktop/local-helper/.venv/bin/python", "-m", "pytest", "-q", "--tb=no", "-x", "-p", "no:cacheprovider", *tests],
                       cwd=f"{S}/snap2", env=env, capture_output=True, text=True)
    out = r.stdout.strip().splitlines()
    print(f"{name}: {'红了（对）' if r.returncode == 1 else '没红！！' if r.returncode == 0 else f'退出码 {r.returncode}'}  {out[-1] if out else r.stderr[-300:]}", flush=True)
    for x in [x for x in out if x.startswith(("FAILED", "ERROR"))][:4]:
        print("   ", x[:170], flush=True)
    open(f"{S}/snap2/{f}", "w", encoding="utf-8").write(src)
