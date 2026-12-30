# 按来源决定权限

本人在服务器本地执行 `local-helper permission list`。命令读取环境变量，使用 `.env` 的方法见[运行说明](mac.md)。每一项授权分别决定，未决定即拒绝。任何允许都无法打开[白名单](5.5.md#收什么)以外的写入。

| 活动 | 作用 | 撤回后的结果 |
|---|---|---|
| `collect` | 允许这个来源交付到本机 | 下一次交付被拒，包含重传 |
| `retain` | 允许写入并保留 | 阻止新写入，历史资料按本人删除决定处理 |
| `access` | 允许指定登记设备查看该来源 | 不能再通过本机接口获取记录、文件、覆盖或核对删除状态 |

设备上的系统权限和本地开关另行决定。撤销服务端授权无法远程抹掉离线设备、备份或手工副本。要立即停止设备观测，同时关设备开关、停止采集程序，核对未送队列。重新允许后待发项可能继续发送。

## 最小授权示例

```sh
local-helper token --name notes --platform macos --scopes write
local-helper permission allow mac:manual collect
local-helper permission allow mac:manual retain
local-helper token --name reader --platform macos --scopes read
local-helper permission allow mac:manual access dev_reader
local-helper permission list
```

把 `dev_reader` 换成实际只读设备编号。令牌仅显示一次，分开保管。`token` 每次新建设备，平台为 `macos` 或 `windows`。iPhone 和 Mac App 使用[配对](mac.md#iphone-与-mac-app)。重新登记或配对产生新的编号。新设备不能沿用原设备的写入身份或续写其更正。

`allow` 可加 `--until 2027-01-31T18:00:00+08:00`。按服务器数据库时钟判断到期。`deny` 明确禁止，`revoke` 撤回指定决定。匹配的任一明确禁止优先。其他决定按具体来源与设备、具体来源与所有设备、所有来源与具体设备、全部通配的顺序使用第一项，撤回或过期不回退到较宽的允许。`*` 需要在 shell 中加引号，范围也可能包含未来来源或设备，日常逐项决定。

```sh
local-helper permission revoke mac:manual access dev_reader
local-helper permission deny mac:manual collect
local-helper revoke dev_reader
```

`revoke` 使整台登记设备的凭据失效。配对设备也可用 `local-helper secretary revoke dev_id`。`secretary reset-keys` 影响全部配对设备，仅在需要轮换入口全部密钥时使用。历史 `analyze`、`disclose` 仅能拒绝和撤回，不再有相应的处理或外发入口。

## After restoring a backup

演练副本永不转正，没有程序能把它改成正式环境。正式恢复是本人控制的离线操作，5.5 没有自动开放功能。请在与运行环境隔离的空环境中执行。任何一步失败或无法核实，都保持离线。

本节三段 SQL 只由本人执行。每段存成单独的文件，由数据库的所有者分三次运行，退出状态为 0 才继续。不加 `-1`，不放进同一个事务。`COLD_DSN` 指向恢复用的新库，不放密码。

```sh
psql -X -v ON_ERROR_STOP=1 -v AUTOCOMMIT=on -d "$COLD_DSN" -f 其中一段.sql
```

### 1. 标记空库

先停止收件、配对入口、采集器、登录项和 LaunchAgent，保持入库、读取和签发新权限全部停用。再由管理员另建一个全新空库，撤销 PUBLIC 的连接权，归普通角色所有，不能是超级用户。在用的库和演练过的库都不能用。该角色须能管理 `public`，PostgreSQL 15 起的新库默认如此。旧备份需要的扩展在标记前装好。

`public` 上原有的注释会保留。

```sql
-- MARK_COLD
DO $$
DECLARE was text := obj_description('public'::regnamespace, 'pg_namespace');
BEGIN
  IF was ILIKE '%local-helper quarantine:%' THEN
    RAISE EXCEPTION 'this database is already marked: use a new, empty one';
  END IF;
  IF EXISTS (SELECT FROM pg_class WHERE oid >= 16384 AND relkind IN ('r', 'p', 'v', 'm', 'f', 'S')) THEN
    RAISE EXCEPTION 'this database is not empty';
  END IF;
  EXECUTE format('COMMENT ON SCHEMA public IS %L', concat_ws(E'\n', nullif(was, ''), 'local-helper quarantine: cold restore'));
END $$;
```

### 2. 确认没有其他连接

标记提交后、`pg_restore` 之前，单独执行这一段。标记只能拦住后来的连接。标记前就连上空库的服务仍可读写，恢复进来的资料会直接暴露给它。

```sql
-- CHECK_COLD
DO $$
DECLARE still_open bigint;
BEGIN
  IF pg_current_xact_id_if_assigned() IS NOT NULL THEN
    RAISE EXCEPTION 'commit the mark first, then run this check on its own';
  END IF;
  IF (SELECT array_agg(line) FROM regexp_split_to_table(obj_description('public'::regnamespace, 'pg_namespace'), E'\n') AS line
      WHERE line ILIKE '%local-helper quarantine:%') IS DISTINCT FROM ARRAY['local-helper quarantine: cold restore'] THEN
    RAISE EXCEPTION 'this database has no clear mark of a cold restore: use a new, empty one';
  END IF;
  SELECT count(*) INTO still_open FROM pg_stat_activity
    WHERE datname = current_database() AND pid <> pg_backend_pid() AND usesysid IS NOT NULL;
  IF still_open > 0 THEN
    RAISE EXCEPTION 'other connections to this database: %. Stop those services, then run this check again', still_open;
  END IF;
END $$;
```

提示还有其他连接时，停掉对应的服务和终端，再执行一次，通过后才能恢复。不要用强行断开或修改权限代替停服务。标记缺失或不明确时，换一个新库从头开始。通过后直到取消标记，不启动任何服务。不识别标记的旧版程序始终不得连接这个库。

### 3. 恢复与升级

只用已通过校验的备份和与它匹配的依赖、原件及凭据，并核对备份点。先列出备份内容：

```sh
local-helper backup verify --destination "$BACKUP_DIR" --backup-id "$BACKUP_ID"
DUMP="$BACKUP_DIR/verified/$BACKUP_ID/payload/db/snapshot.pgdump"
pg_restore --list "$DUMP" > restore.list
psql -X -d "$COLD_DSN" -c "SELECT nspname FROM pg_namespace"
```

在 `restore.list` 中找到目标库已有的 schema，给它们的 `SCHEMA` 行行首加 `;`，例如 `public` 和预装扩展所在的 schema。其他行不动。然后恢复：

```sh
pg_restore --single-transaction --exit-on-error --no-owner --no-acl --no-comments \
  --use-list=restore.list --dbname="$COLD_DSN" "$DUMP"
```

不能省略 `--no-comments`，否则备份里的注释可能冲掉标记。把 `payload/blobs`、`payload/inbox` 和手工文件复制到新的目录。`LOCAL_HELPER_DSN` 和[清单](backup-inventory.md#3-文件和路径)中的每个路径都要明确指向恢复副本，漏设的路径会落到项目默认位置。最后执行 `local-helper migrate`。

035 备份没有逐项授权。在带标记的库中，`migrate` 会自动撤回升级时推算出的允许。036 备份会带回当年的允许，不能按今天的决定使用。

### 4. 离线核对

标记期间可以使用 `migrate` 和以下命令。签发令牌、配对、新增允许、备份和启动服务都会被拒绝。撤回一条拒绝也不行，以免较宽的允许重新生效。

```sh
local-helper permission list
local-helper permission deny mac:manual collect
local-helper permission revoke mac:manual access dev_reader
local-helper revoke dev_reader
local-helper erase recover
```

按顺序核对，不能拿备份自身充作独立依据：

1. **原件。** 用独立清单比对本人原话、更正、附件数量与指纹，以及每个来源的允许与拒绝集合。
2. **删除。** 按[删除与收尾](删除.md)补做备份之后的每次删除，先预演再执行。检查原文、原件、旧副本及迟到补送，保留不含正文的删除依据。
3. **录音撤回。** 没有命令行入口。只补正式环境已经收下，且批次指纹和原设备编号都已核实的撤回。先在隔离环境中参照[合成验收](../tests/test_cold_restore.py)验证，再原样补入。须在拒绝该来源、吊销该设备之前完成。无法核实或已被拒收时，保持 `iphone:voice` 关闭，不猜测设备，也不放宽旧授权。
4. **拒绝与吊销。** 按来源、设备补齐备份之后的暂停、过期、撤权和吊销，再用 `permission list` 和 `devices` 表的 `revoked_at` 核对。旧密钥不可信时吊销旧设备。

无法核实的来源，拒绝 `collect`、`retain` 和 `access`。无法核实的设备，直接吊销。没有全部完成就继续离线。

### 5. 最后取消标记

全部核对完，再单独执行。取消后，库中仍有效的允许立即生效。

```sql
-- LIFT_COLD
DO $$
DECLARE was text := obj_description('public'::regnamespace, 'pg_namespace');
BEGIN
  IF (SELECT array_agg(line) FROM regexp_split_to_table(was, E'\n') AS line WHERE line ILIKE '%local-helper quarantine:%')
     IS DISTINCT FROM ARRAY['local-helper quarantine: cold restore'] THEN
    RAISE EXCEPTION 'this database is not marked as a cold restore, and a rehearsal stays one';
  END IF;
  IF to_regclass('public.permissions') IS NULL THEN
    RAISE EXCEPTION 'run local-helper migrate before lifting the cold restore mark';
  END IF;
  EXECUTE format('COMMENT ON SCHEMA public IS %L', (SELECT string_agg(line, E'\n' ORDER BY n)
    FROM regexp_split_to_table(was, E'\n') WITH ORDINALITY AS t(line, n) WHERE line <> 'local-helper quarantine: cold restore'));
END $$;
```

这一段会拒绝演练副本，不要手改注释绕过。之后仅重新开放本人明确批准的来源和设备。恢复本身不证明备份之后没有变化。无法确认哪些来源受影响时，全部保持关闭。
