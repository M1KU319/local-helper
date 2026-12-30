"""用另一个隔离空库做正式恢复的合成验收。既不打开演练副本，也不接触在用的数据库。"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

import test_rehearsal_database as recovery
from local_helper import auth, authorization as az, backup, db, erase, ingest, query, rehearsal
from local_helper.api import create_app
from local_helper.blobstore import BlobStore, blob_key
from local_helper.client import UploadError
from local_helper.secretary import server
from paired_client import OuterError
from test_capture import T, correction, interval, note, retired, uid, visit
from test_life_archive import allowed, at, desktop, paired, stored_audio, synthetic_aac, wipe
from test_rehearsal_database import DSN, TARGET, blank

pytestmark = recovery.pytestmark


def restore(dest: Path, backup_id: str, target: Path) -> BlobStore:
    """所有者先标记空库，提交后另行确认没有其他连接。只有已验证的合成备份。跳过目标已有的 schema，保留隔离标记。"""
    run = dest / "verified" / backup_id
    dump = run / backup.DB_RELPATH
    recovery.run(recovery.MARK_COLD)
    recovery.run(recovery.CHECK_COLD)
    with psycopg.connect(TARGET) as conn:
        existing = {name for name, in conn.execute("SELECT nspname FROM pg_namespace")}
    toc = subprocess.check_output(["pg_restore", "--list", str(dump)], text=True)
    lines = [line for line in toc.splitlines() if not ((m := rehearsal._TOC_SCHEMA_RE.fullmatch(line)) and m[1] in existing)]
    subprocess.run(["pg_restore", "--single-transaction", "--no-comments", "--no-owner", "--no-acl", "--exit-on-error",
                    "--use-list=/dev/stdin", "--dbname", TARGET, str(dump)], input="\n".join([*lines, ""]), text=True, check=True)
    assert recovery.comment().endswith(db.COLD)
    for folder in ("blobs", "inbox"):
        if (src := run / "payload" / folder).exists():
            shutil.copytree(src, target / folder)
    assert recovery.content(TARGET)
    recovery.locked_out(target, *recovery.ISSUES)
    if "permissions" not in recovery.content(TARGET):
        with pytest.raises(psycopg.errors.RaiseException, match="migrate"):
            recovery.run(recovery.LIFT_COLD)
        assert recovery.comment().endswith(db.COLD)
    db.migrate(TARGET)
    recovery.locked_out(target, *recovery.ISSUES)
    return BlobStore(str(target))


@pytest.mark.parametrize("version", [35, 36])
def test_recovery_from_an_older_backup_has_only_confirmed_permissions(tmp_path, blank, version):
    source = recovery.Source(tmp_path, version)
    with psycopg.connect(DSN) as conn:
        conn.execute("COMMENT ON SCHEMA public IS 'pre-upgrade database'")
    source.backup("full")
    store = restore(source.dest, "bk-real", source.target)
    assert ingest.sha256_hex((store.root / blob_key(source.picture)).read_bytes()) == source.picture
    with db.make_pool(TARGET, cold=True) as pool, pool.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records WHERE ext_id='trip'").fetchone()["n"] == 2
        rules = az.load(conn)
        if version == 35:  # 旧版没有授权决定。迁移不能替本人授权。
            assert len(rules.storing(["mac:manual"])) == 2
            assert rules.refusal("mac:manual", az.ACCESS, "dev_1")
        else:
            assert not rules.storing(["mac:manual"])
            assert rules.refusal("mac:manual", az.ACCESS, "dev_1") is None
        az.decide(conn, "mac:manual", az.COLLECT, az.HERE, az.DENY)
    recovery.run(recovery.LIFT_COLD)
    with db.make_pool(TARGET) as pool, pool.connection() as conn:
        assert az.load(conn).refusal("mac:manual", az.COLLECT, az.HERE)
        assert conn.execute("SELECT revoked_at FROM devices WHERE device_id = 'dev_2'").fetchone()["revoked_at"]
        if version == 35:
            az.decide(conn, "mac:manual", az.ACCESS, "dev_1", az.ALLOW)
            assert az.load(conn).refusal("mac:manual", az.RETAIN, az.HERE)
        az.as_reader(conn, "dev_1")
        assert [r["payload"]["body"] for r in query.list_records(conn) if r["ext_id"] == "trip"] == ["hotel new plan"]


def fingerprint(folder):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).digest() for p in folder.rglob("*") if p.is_file()}


def test_isolated_recovery_and_rollback_of_a_full_backup(env, paired, blank, tmp_path):
    phone, lost, win = paired(), paired(), desktop(env, "windows")
    old, edit = note(10, "只删我"), {**correction(11, 10), "t_event_ms": T + 99}
    keep = {**note(12, "完整保留"), "t_event_ms": T + 1000}
    env.w.upload([old, edit, keep, interval(30)])
    win.upload([interval(31, source="windows:activity")])
    hidden = note(14, source="iphone:manual")
    spoken = stored_audio(phone, 13)
    phone.upload([hidden, spoken, visit()])
    with env.pool.connection() as conn:
        token = auth.create_token(conn, lost.device_id, ["read"])
    for name in ("dest", "repo", "copy", "diaries"):
        (tmp_path / name).mkdir()
    hand = {slot: tmp_path / f"{slot}.md" for slot, _, _ in backup.HANDFILE_SLOTS}
    protection = backup.ProtectionConfig(volume_probe=lambda _: backup.VolumeEncryptionStatus(True, "synthetic"))
    done = backup.create_backup(destination=tmp_path / "dest", sources=backup.BackupSources(env.ctx.blobs.root, hand),
                                snapshot_provider=backup.PostgresSnapshotProvider(DSN), protection=protection, db_scope="full",
                                backup_id="bk-safe", repo_root=tmp_path / "repo", min_overhead_bytes=4096)
    assert done.state == "verified"
    # 备份之后，新增三条记录，删除一条带更正的原话，撤回一段录音，分别撤销三种权限，吊销丢失的手机。
    env.w.upload([{**note(20), "t_event_ms": T + 3000}, {**correction(21, 20), "t_event_ms": T + 4000}])
    phone.upload([stored_audio(phone, 22, synthetic_aac(9))])
    wipe(env, "mac:manual")
    phone.upload([retired(13)])
    denials = [("mac:activity", az.COLLECT, az.HERE), ("windows:activity", az.RETAIN, az.HERE), ("iphone:manual", az.ACCESS, az.ANY)]
    for source, activity, party in denials:
        allowed(env, source, activity, az.DENY, party)
    with env.pool.connection() as conn:
        auth.revoke_device(conn, lost.device_id)
        key = conn.execute("SELECT b.object_key FROM batches b JOIN records r USING (batch_sha256) WHERE r.gone AND r.ext_id=%s",
                           (uid(13),)).fetchone()["object_key"]
    marker = (env.ctx.blobs.root / key).read_bytes()
    before = fingerprint(env.ctx.blobs.root), recovery.content(DSN)
    # 只对另一空库操作。核实过的原始撤回批次由原设备署名，先走既有校验，无法核实时不得开放。
    archive = restore(tmp_path / "dest", "bk-safe", tmp_path / "copy")
    with db.make_pool(TARGET, cold=True) as pool:
        rep = erase.execute(pool, archive, erase.Scope(at(T), at(T + 1), source="mac:manual"), by="合成恢复",
                            diary=tmp_path / "diaries", errands=tmp_path / "old")
        assert rep["seq"] and not rep["errors"]
        with pool.connection() as conn:
            assert ingest.append_batch(conn, archive, phone.device_id, ingest.sha256_hex(marker), marker, 1 << 20, header=False)["new"] == 1
            for source, activity, party in denials:
                az.decide(conn, source, activity, party, az.DENY)
            auth.revoke_device(conn, lost.device_id)
            assert auth.lookup_token(conn, token) is None
    recovery.locked_out(tmp_path / "copy", *recovery.ISSUES)
    recovery.run(recovery.LIFT_COLD)
    settings = replace(env.http.app.state.settings, dsn=TARGET, blob_dir=str(archive.root),
                       secretary_dir=str(tmp_path / "keys"), pair_socket=str(tmp_path / "b" / "p"))
    entry = server.Entrance(settings, blobs=archive, die=lambda: pytest.fail("收件失败"))
    with TestClient(create_app(settings)) as api, TestClient(entry) as inbox:
        for client in (phone, lost):
            client.http, client.ohttp_keys = inbox, entry.keys.ohttp_keys()
        env.w.http = env.r.http = win.http = api
        assert api.get("/v1/status", headers={"Authorization": f"Bearer {token}"}).status_code == 401
        with pytest.raises(OuterError) as revoked:
            lost.upload([visit(T + 2000)])
        assert revoked.value.status in (401, 403)
        for writer, source in ((env.w, "mac:activity"), (win, "windows:activity")):
            with pytest.raises(UploadError) as blocked:
                writer.upload([interval(32, source=source)])
            assert blocked.value.status == 403
        assert env.r.get("/v1/records", source="iphone:manual")["records"] == []
        assert env.r.get("/v1/records", source="iphone:voice")["records"] == []
        sha = spoken["blobs"][0]["sha256"]
        assert api.get(f"/v1/blobs/sha256:{sha}", headers=env.r.headers).status_code == 404
        assert archive.has(blob_key(sha))
        assert phone.upload([visit(T + 3000)])["new"] == 1
        reply = env.w.upload([old, edit, {**note(15), "t_event_ms": T + 4000}])
        assert (reply["new"], reply["refused"]) == (1, 2)
        assert {r["ext_id"] for r in env.r.get("/v1/records", source="mac:manual")["records"]} == {uid(12), uid(15)}
    # 回退环境未导入新资料，升级后的原件、索引、更正和设备状态没有遭到改动。
    assert before == (fingerprint(env.ctx.blobs.root), recovery.content(DSN))
    assert env.scalar("SELECT count(DISTINCT ext_id) FROM records WHERE erased_by IS NULL AND ext_id = ANY(%s)",
                      [uid(20), uid(21), uid(22)]) == 3
