# 在 Mac 上运行 5.5

Mac 保存总账、文件和授权。先只启动本机收件与回查。要用 App 时再启动配对入口。桌面活动、到访和主动输入各自选择，默认没有授权。

## 升级前

1. 停止旧采集器、任务和服务，检查登录项及已安装的 LaunchAgent。删除仓库中的程序不会卸载已经安装的程序。先保全设备上的原件、待发队列、旧手工文件、已批准的备份和密钥，保留旧程序版本。
2. 用配套版本制作并校验完整备份，核对当时的授权、吊销、撤回、删除以及尚未收尾的工作。旧 wheel 若缺少备份清单，请使用对应版本的源码，显式配置旧文件和数据库路径，制作并验证备份后再迁移。旧库启用了扩展就保留相应扩展。数据库版本 035、036 有备份兼容检查。更早的库需先用配套版本核对。
3. 保持原来的数据库、数据目录和手工文件路径。确认每个盘都已挂载。不要在找不到旧文件时用同名空目录代替。以前装的是 wheel 时，先按[相对路径从哪里算](#相对路径从哪里算)写明旧数据的绝对路径。先在隔离环境演练，核实[授权和恢复顺序](authorization.md#after-restoring-a-backup)。
4. 服务停用时更新程序和依赖，执行下文的迁移。升级前已有的收件、保留和读取决定需要逐项核对，旧版的宽授权也要查。旧模型和旧采集器保持停用，旧客户端混合批次可能被拒绝。先更新服务，再逐台启用新版客户端。
5. 保留旧 App 的安装标识和本地资料。从旧版升级后，到访开关会回到关闭，系统以前允许过定位也一样。要继续记录，请在 App 里重新打开。升级后先查看发件箱、被隔离的项目和旧版残留。停采来源不会被转换成文字记录。旧队列未核实前不要卸载 App、重置身份或清空目录。旧版 Swift 命令行客户端已停用，若用过，请另行保全其状态文件和相邻的待发队列（默认在 `~/Library/Application Support/SecretaryCLI/`，自定路径按原设置）。新版不会搬移或自动重发。

回退步骤见[5.5 设计](5.5.md#升级与回退)。旧版程序不得连接升级后的数据库。

## 全新安装

用本人控制的私有目录、Python 3.11 或更新版本、PostgreSQL 和配套的命令行工具。以下命令在项目根目录执行。示例假设本机 PostgreSQL 已启动，当前管理角色可以建角色和库。数据库连接使用本机已有的安全认证方式。新装无需模型、向量扩展和外部服务账号。

```sh
umask 077
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
createuser --no-superuser --no-createdb --no-createrole local_helper
createdb --owner=local_helper local_helper
psql postgres -c "REVOKE CONNECT ON DATABASE local_helper FROM PUBLIC;"
mkdir -p data/archive data/logs docs/总结
cp -n .env.example .env
```

先核对 `.env` 里的 `LOCAL_HELPER_DSN` 和数据路径。库与文件目录须专用。`docs/总结` 仅供删除时排查旧文件，新版不再生成日记。以下命令和其他文档假设已经在环境中提供了同一份配置。若只写了 `.env`，请在每条服务端命令前加 `python -m dotenv -f .env run --`。采集端单独配置地址和令牌。

```sh
python -m dotenv -f .env run -- local-helper migrate
python -m dotenv -f .env run -- local-helper permission list
python -m dotenv -f .env run -- python -m uvicorn local_helper.api:create_app --factory --host 127.0.0.1 --port 8090 --no-access-log
```

`GET /healthz` 检查可用性。管理操作只在服务器命令行执行。不对公网开放 8090 或数据库。给另一台电脑使用时，只通过本人控制的可验证 HTTPS 连接，关闭代理的正文、查询串和凭据日志。

### 相对路径从哪里算

配置里的绝对路径始终照用。相对路径和没有设置的数据路径，按程序的装法决定从哪里算：

| 装法和启动位置 | 从哪里算 |
|---|---|
| 源码或 `pip install -e` | 源码所在的项目目录，与启动位置无关 |
| wheel，在项目根目录启动 | 这个项目目录 |
| wheel，在其他任何位置启动，包括项目的子目录 | `~/Library/Application Support/local-helper` |

项目根目录指同时有本项目的 `pyproject.toml` 和 `local_helper/config.py` 的目录，程序不会往上级查找。那里的 `pyproject.toml` 读不懂时程序报错退出，不改用别的位置。备份目的地不能与按上表选定的目录重叠，wheel 还会拒绝 `site-packages`。整个虚拟环境都不适合作为备份目的地，重建环境会删除里面的资料。wheel 只用随它安装的备份清单和数据库迁移，不读项目目录里的。清单缺失时备份报错。

项目根目录运行 `python -m uvicorn` 会优先导入当前源码。要明确运行虚拟环境里安装的 wheel，请用 `python -I -m uvicorn`，避免程序和管理命令版本不同。

脱离项目目录使用 wheel 时，最好把每个数据路径都写成绝对路径。使用默认位置则要先自己建目录，程序不会代建文件库：

```sh
umask 077
mkdir -p ~/Library/Application\ Support/local-helper/{data/archive,docs/总结}
```

旧版 wheel 把相对路径和默认路径算到了 Python 的 `site-packages` 里。新版不会查找、搬移或删除那里的文件。升级、重建或删除虚拟环境之前：

1. 停止服务，用旧环境的 Python 查出旧位置：`python -I -c "from local_helper.config import ROOT; print(ROOT)"`。
2. 核对那里的 `data/` 和 `docs/`，以及配置里写过的其他相对路径。
3. 把仍在用的路径在配置中写成现有文件的绝对路径：`LOCAL_HELPER_BLOB_DIR`、`LOCAL_HELPER_SECRETARY_DIR`、`LOCAL_HELPER_ERRAND_DIR`、`LOCAL_HELPER_DIARY_DIR`、`LOCAL_HELPER_DICTIONARY`、`LOCAL_HELPER_CHECKLIST`、`LOCAL_HELPER_ABOUT_ME`、`LOCAL_HELPER_HABITS`、`LOCAL_HELPER_ERASE_RULES`。写过相对路径的 `LOCAL_HELPER_PAIR_SOCKET` 和 `LOCAL_HELPER_APNS_KEY_FILE_*` 也要改。漏掉密钥目录会生成新的配对密钥，漏掉手工文件会让备份和删除核对不到它们。旧办事目录缺失时，待删任务会保留。请重新挂载或核对原路径后再执行清理。
4. 数据若在虚拟环境里，重建或删除环境会一并删掉它。先完成并校验备份，再由本人移到环境之外，并更新上面的绝对路径。

## 记录第一条文字

在服务端按[授权说明](authorization.md)分别允许 `mac:manual` 的采集与保留，给这台 Mac 签发只写令牌。采集终端只需 `LOCAL_HELPER_URL` 和 `LOCAL_HELPER_TOKEN`。下面是 zsh 示例，令牌从隐藏输入读入。不要把它写入历史或放进项目文件。

```sh
export LOCAL_HELPER_URL=http://127.0.0.1:8090
read -rs 'LOCAL_HELPER_TOKEN?写令牌 ' && export LOCAL_HELPER_TOKEN
python -m collectors.manual note
python -m collectors.manual correction 原记录的UUID
unset LOCAL_HELPER_TOKEN
```

每次从标准输入读一段 UTF-8 正文，按 Control-D 结束。`note` 可加一个本人选择的标签参数，参数可能被其他进程看到，敏感信息写在正文里。成功后保留打印的编号。更正要用原设备登记，始终指向原编号。回查另用只读令牌和明确的查看授权，见[协议](protocol.md)。前台活动另见[桌面采集](desktop.md)。

## iPhone 与 Mac App

`Secretary` 是沿用的安装和配对标识。只收件，不提供助手、模型、消息推送或外部工具。

- iPhone 使用本人配置的 HTTPS 地址 `LOCAL_HELPER_SECRETARY_URL`，路径是 `/lh`。只转发这个入口，关闭访问日志。Mac 使用本机地址 `LOCAL_HELPER_SECRETARY_LOCAL_URL`。
- 在另一个终端使用同一配置，启动单个配对进程。密钥目录与档案文件分开，勿同步或提交。

```sh
python -m dotenv -f .env run -- python -m uvicorn local_helper.secretary.server:create_app --factory --host 127.0.0.1 --port 8091 --no-access-log --lifespan on
```

`local-helper secretary pair` 生成仅本人可见、一次有效的配对码，15 分钟后失效。`local-helper secretary devices` 核对设备编号。Mac 也可使用同一用户下的私有套接字。默认在 `~/Library/Application Support/bid.smarttally.secretary/pair.sock`。Debug 使用带 `.test` 后缀的独立目录，联调还要单独配置数据库、资料、密钥、端口和 `LOCAL_HELPER_PAIR_SOCKET`。

iOS 18、macOS 15 起可构建。用 XcodeGen 在 `app/` 执行 `xcodegen generate`，打开生成的工程，分别选择 `Secretary-iOS` 或 `Secretary-macOS`。真机签名和系统授权由本人决定。只为要使用的功能开启权限。到访由系统报告，无法保证每次到离都能收到。录音须主动开始。

旧版演示、截图和自动配对、写入、删除的联调参数已移除。请停用旧脚本。带旧参数启动也会进入正常应用流程，不能当作隔离测试。以前的演示目录若用过真实定位或录音，请单独保全并核对。新版不会读取或清空那个目录。

App 配对成功后，会尝试把这台设备的待发记录送往刚配对的主机，重新配对也是如此。请先核对目标主机和待发内容。新登记不能改写旧登记的记录，也不能更正它们。独立运行的桌面活动采集器使用[绑定原登记的发件箱](desktop.md#重新登记和换令牌)。

配对不自动授权。按来源开启采集、保留。要让设备核对本人已在主机彻底删除的文字、更正和录音，还需对该设备明确授予对应来源的 `access`。断网、撤权、设备关机和隔离文件都可能使设备仍留有副本。只有设备完成核对才能确认本地结果。损坏后改名的清单不在核对范围内，见下文。

忘掉配对不会清除旧版 `cache.json`、`unsent.json` 中的对话或待发送文字。主机上删除旧对话也不再同步清理这些本机副本，请单独核对。

旧版 iPhone 的 `cache.json` 里，只有 `erasedMemos` 指向已删录音。以前删过的消息或对话编号不影响手记和录音。文件存在却无法读取或格式损坏时，App 暂停找回和发送录音，保留本地文件并提示原因。文字、到访和不带录音的删除通知仍可提交。临时不可读可在解锁后重试。若文件损坏，先保全设备资料，核对完整副本和后续删除记录，再恢复该文件并重开 App。没有可核实的副本时，保持暂停，不能靠移除旧文件来恢复上传。

旧版会把读不懂的 `cache.json` 改名为 `cache.broken.json`，再从空缓存开始，待删录音的编号可能只留在改名的那份里。只要它还在（名字带编号的也算），即使旁边有完好的新 `cache.json`，App 也按文件损坏处理：不读取它，不照它删除，暂停找回和发送录音。请按以下顺序处理：

1. 关掉 App，把设备资料连同这份文件私下保全。不要删除它，也不要卸载 App。
2. 对照完整副本和主机上的删除记录，查清哪些录音已删。确认 `cache.json` 完好（没有就从核实过的副本恢复），且 `erasedMemos` 列全了这些编号。
3. 核对完成后，把改名的文件移到 App 数据目录以外的私密位置留存，再重开 App。

查不清时保持暂停，不能靠删除或移走这份文件来恢复上传。

旧版 iPhone 的录音清单 `voice/memos.json` 里，有些行还存着转写文字，可能是仅有的一份。App 把它原样留在所属录音的那一行，不再生成、显示、上传或重新获取。已传到 Mac 的录音只留最近 50 行，带转写文字的旧行超出也保留。删除一段录音时，那一行的文字一起删掉，其他行不变。修复前的 5.5 构建会在重写清单时丢掉这些文字，已经丢掉的无法从 App 找回。

录音清单损坏时，App 把它改名为 `memos.broken.json`，再次损坏的名字带编号，如 `memos.broken.2.json`。App 不用这些文件找回录音，也不上传它们。里面可能有仅存的转写文字，也可能有已删录音的编号和文字，都没有核实过。

- 删除录音，或在主机彻底删除后由手机跟着删除时，录音文件、待发记录和清单里的那一行照常删除。坏清单里只去掉能按编号认出的同一段，其他行不动。认不出或读不了的文件原样留下，不影响其他录音。
- 只要还有这类文件，就不能认定手机上的内容已全部清除。录音页会一直提示。
- 确认不再需要后，在录音页点“删掉坏的那份…”，一次删掉全部损坏的录音清单。

## 备份与隔离演练

收件时若突然停机，封存文件可能还在等核对。备份报告 `PENDING_QUEUE_NOT_CLEAN` 时，先核对各项数量。若有 `tmp_batch_marks`，按[删除与恢复](删除.md)检查待办和旧档案路径，确认后用 `local-helper erase recover --execute` 续做，再核对结果并重试备份。这条命令也会继续其他未完成的删除，不要手动清空临时目录。

备份不自动启动。选择与项目、数据库和原件分离的受保护加密卷，确认剩余空间、保留周期和密钥恢复方式。停止写入与删除，核对所有手工文件。使用同一配置执行以下命令。变量由本人指定，DSN 不放密码。

```sh
local-helper backup create --mode quiet --db-scope full --destination "$BACKUP_DIR"
local-helper backup verify --destination "$BACKUP_DIR"
local-helper backup inspect --destination "$BACKUP_DIR"
local-helper rehearse --destination "$BACKUP_DIR" --target-dir "$EMPTY_DIR" \
  --target-dsn "$EMPTY_LOCAL_DSN" --expectations "$INDEPENDENT_EXPECTATIONS"
```

`full` 包含旧派生表，便于回退。另有 `authoritative` 范围，核对[兼容清单](backup-inventory.md)后选用。`backup recover` 只处理备份发布中断。未查清中断位置前先用 `inspect`，不要覆盖现有备份。

演练用独立加密卷上的空目录和隔离空库，数据库须在本机，撤销 PUBLIC 的连接权，其他程序不得连入。只在备份需要时安装旧扩展。预期文件由独立记录编写，结构见 [rehearsal.py](../local_helper/rehearsal.py) 顶部。核对文件指纹、历史版本、来源进度、授权、重传、时间和关键词结果。缺样本时报告未验证。不能拿备份清单自身充作独立预期。

同时核对进程退出状态、`rehearsal.json` 和 `rehearsal-result.json`。即使匹配，也不得启用演练副本。正式恢复另起空环境，先按[恢复门槛](authorization.md#after-restoring-a-backup)对齐之后的删除和撤权。

## 隔离测试

只在独立的、可丢弃的本机 PostgreSQL 实例中运行。不要指向正式实例、正式目录或设备。测试会清空专用测试库，并使用同名加上 `_rehearsal` 的第二个空库。示例用本机私有套接字，测试角色为 `local_helper_test`。设置实际的测试套接字和端口，确保当前系统用户有权限在这个临时实例创建库与测试角色。

```sh
export LOCAL_HELPER_TEST_DSN="host=${TEST_SOCKET_DIR:?} port=${TEST_PORT:?} user=local_helper_test dbname=local_helper_test55"
python tests/testdb.py create local_helper_test55
python -m pytest -q
(cd app/SecretaryKit && swift test)
```

请先安装开发依赖及匹配数据库版本的 `pg_dump`、`pg_restore`。Swift 测试需要本机 Xcode 和锁定版本的依赖。桌面和 App 的合成测试不会证明真实设备的后台交付或授权行为，见[分层验收](5.5-验收.md)。

## 启动模板

`launchd/` 只保留本机收件与配对两个可选模板。先手动验证需要的入口，再按需将模板中的 `@REPO@` 替换为绝对路径并单独安装到 `~/Library/LaunchAgents`。确认 `data/logs` 仅本人可读。升级本身不安装登录项，也不会自动启用任何采集器。
