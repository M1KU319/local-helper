"""源码和装好的 wheel 各把相对路径、备份的禁区和清单算到哪里。只用临时目录里的合成副本，不连数据库，不碰真实目录。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from local_helper import config

REPO = Path(__file__).resolve().parent.parent
DEFAULT = "Library/Application Support/local-helper"
# 在新进程里引入指定位置的那一份：ROOT 在引入时定下。sys.prefix 换成合成的，不看运行测试的环境里装了什么。
PROBE = """
import json, sys
from pathlib import Path
site, sys.prefix, *destinations = sys.argv[1:]
sys.path.insert(0, site)
from local_helper import backup, config, db
def code(call):
    try:
        call()
    except backup.BackupFailure as e:
        return e.code
s = config.Settings.from_env({"LOCAL_HELPER_BLOB_DIR": "data/own", "LOCAL_HELPER_ABOUT_ME": "/synthetic/about.md"})
print(json.dumps({
    "package": str(Path(config.__file__).parents[1]), "root": str(config.ROOT), "home": str(config.home()),
    "paths": [s.blob_dir, s.about_me, s.secretary_dir], "sql": str(db.SQL_DIR),
    "inventory": str(backup.DEFAULT_INVENTORY_DOC), "inventory_error": code(backup.load_inventory_contract),
    "destinations": [code(lambda: backup.validate_destination(d)) for d in destinations],
}))
"""


@pytest.fixture()
def place(tmp_path):
    """两种装法各一份，加上别处的项目目录。项目目录里的清单是坏的，读了它就会报错。"""
    tmp_path = tmp_path.resolve()
    package = Path(config.__file__).resolve().parent
    for folder in ("site-packages", "source"):
        shutil.copytree(package, tmp_path / folder / "local_helper", ignore=shutil.ignore_patterns("__pycache__"))
    for folder in ("checkout", "source"):
        (tmp_path / folder / "docs").mkdir(parents=True)
        shutil.copy(REPO / "pyproject.toml", tmp_path / folder)
    (tmp_path / "checkout/local_helper").mkdir()
    (tmp_path / "checkout/local_helper/config.py").touch()
    (tmp_path / "checkout/docs/backup-inventory.md").write_text("synthetic, not trusted\n")
    (tmp_path / "prefix/share/local-helper").mkdir(parents=True)
    for inventory in ("prefix/share/local-helper", "source/docs"):
        shutil.copy(REPO / "docs/backup-inventory.md", tmp_path / inventory)
    for folder in ("home", "elsewhere", "outside"):
        (tmp_path / folder).mkdir()
    return tmp_path


def _probe(place: Path, site: str, cwd: str, *destinations: str) -> dict:
    out = subprocess.run([sys.executable, "-I", "-B", "-c", PROBE, str(place / site), str(place / "prefix"), *(str(place / d) for d in destinations)],
                         cwd=place / cwd, env={"PATH": os.environ["PATH"], "HOME": str(place / "home")}, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    seen = json.loads(out.stdout)
    assert seen["package"] == str(place / site) and seen["sql"] == str(place / site / "local_helper/sql")
    return seen


def _rooted(place: Path, seen: dict, root: str) -> None:
    assert seen["root"] == seen["home"] == str(place / root)
    assert seen["paths"] == [str(place / root / "data/own"), "/synthetic/about.md", str(place / root / "data/secretary")]


@pytest.mark.parametrize("cwd", ["source", "checkout", "elsewhere"])
def test_source_keeps_its_own_root_wherever_it_starts(place, cwd):
    seen = _probe(place, "source", cwd, "source/docs", "outside")
    _rooted(place, seen, "source")
    assert (seen["inventory"], seen["inventory_error"]) == (str(place / "source/docs/backup-inventory.md"), None)
    assert seen["destinations"] == ["REPO_DESTINATION_FORBIDDEN", None]


def test_a_wheel_started_in_a_checkout_uses_that_tree_but_its_own_inventory(place):
    seen = _probe(place, "site-packages", "checkout", "checkout/docs", "site-packages/local_helper", "outside")
    _rooted(place, seen, "checkout")
    assert (seen["inventory"], seen["inventory_error"]) == (str(place / "prefix/share/local-helper/backup-inventory.md"), None)
    assert seen["destinations"] == ["REPO_DESTINATION_FORBIDDEN", "REPO_DESTINATION_FORBIDDEN", None]

    # git worktree 的主目录仍是它从哪儿来的那一个。
    (place / "checkout/.git").write_text(f"gitdir: {place}/main/.git/worktrees/synthetic\n")
    seen = _probe(place, "site-packages", "checkout")
    assert (seen["root"], seen["home"]) == (str(place / "checkout"), str(place / "main"))


@pytest.mark.parametrize("cwd", ["elsewhere", "checkout/docs", "site-packages"])
def test_a_wheel_started_anywhere_else_uses_the_private_default(place, cwd):
    # 别的项目的 pyproject.toml 不算数，掉进 site-packages 的也不算。
    for folder in ("elsewhere", "site-packages"):
        (place / folder / "pyproject.toml").write_text('[project]\nname = "synthetic"\n')
    seen = _probe(place, "site-packages", cwd, "site-packages/local_helper", "home", "outside")
    _rooted(place, seen, f"home/{DEFAULT}")
    assert seen["inventory_error"] is None
    assert seen["destinations"] == ["REPO_DESTINATION_FORBIDDEN", "REPO_DESTINATION_FORBIDDEN", None]
    assert list((place / "home").iterdir()) == []           # 只算路径，什么都不建


def test_a_wheel_without_its_inventory_does_not_borrow_one(place):
    shutil.copy(REPO / "docs/backup-inventory.md", place / "checkout/docs")
    (place / "prefix/share/local-helper/backup-inventory.md").unlink()
    for cwd in ("checkout", "elsewhere"):
        assert _probe(place, "site-packages", cwd)["inventory_error"] == "INVENTORY_CONTRACT_ERROR"


def test_a_checkout_that_cannot_be_read_is_not_taken_for_another_place(place):
    (place / "checkout/pyproject.toml").write_text("<<<<<<< synthetic\n")
    with pytest.raises(AssertionError, match="TOMLDecodeError"):
        _probe(place, "site-packages", "checkout")
