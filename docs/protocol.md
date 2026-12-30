# 收件与回查协议

[5.5 事件白名单](5.5.md#收什么) · [授权](authorization.md) · [采集器约定](collector-contract.md)

本机服务连接本人登记的设备。授权以服务器数据库为准，不能在记录中指定设备、操作者身份或授权范围。

## 桌面投递

本机默认 `http://127.0.0.1:8090`。除 `GET /healthz` 外，每个请求都要带 `Authorization: Bearer <令牌>`。令牌由[主机命令](authorization.md#最小授权示例)签发。投递需要 `write`，查看需要 `read` 和来源的 `access`。请在受控终端中使用，避免在日志和命令行参数中留下令牌、查询串和正文。

1. `POST /v1/exchange` 提交 `{"sources":["mac:activity"]}`。只能询问登记平台可提交的一个或两个来源。`sources` 里的值为空，`denied` 说明缺哪些允许。先核对肯定答复，再开始[桌面观测](desktop.md#准许断线和撤权)。
2. 每行一个 UTF-8 JSON 对象。桌面客户端必须把 `{"local_helper_batch":1,"created_ms":1796100000000}` 写在第一行，后面为一条或多条记录。建议用[参考客户端](../local_helper/client.py)。可以用 zstd 或 gzip 压缩，上传上限默认 64 MiB，解压上限是上传上限的四倍。
3. 对实际发送的整个字节串计算 SHA-256，`PUT /v1/batches/sha256:<64 位小写十六进制>`。服务器复查平台、令牌、授权、编号、删除和整批格式。桌面无附件上传、标签解析或更新书签的接口。

以下示例只说明形状。换一条记录须生成新编号。

```json
{"source":"mac:manual","kind":"owner.note","ext_id":"718e2ee2-ec49-4501-9cbb-28a29054f3aa","t_event_ms":1796100000000,"t_captured_ms":1796100000000,"tz_offset_min":480,"payload":{"text":"晚饭是和旧同学聚餐。","ref":"相册里的合影"}}
```

## 配对 App

外层只接受 `POST /lh`，设备必须[配对](mac.md#iphone-与-mac-app)。签名、请求时间、重放检查、加密和响应验证由现有客户端完成。内层信封只有 `method`、`path`、`body`。下面六种方法与路径只存在于该信封内，不另外映射到网络端口。

| 方法和路径 | 用途 |
|---|---|
| `POST /v1/pair` | 一次性配对，固定平台 ios 或 macos，登记设备签名公钥 |
| `POST /v1/hello` | 核对设备、版本、时钟和入口公钥 |
| `POST /v1/batches` | 仅 `{"records":[…]}`，无批次头，Mac App 只可交付手记和更正 |
| `POST /v1/blobs/held` | iPhone 用 `sha256` 数组核对本机已传录音和续传位置，最多 1000 个 |
| `PUT /v1/blobs/sha256:<指纹>` | iPhone 传原音。`source` 为 `iphone:voice`，`mime` 为 `audio/aac`，另有 `offset`、`size` 和标准 base64 的 `data`。每块原始字节最多 512 KiB，单件最多 256 MiB |
| `POST /v1/memos` | 只核对主机已彻底删除的记录编号，不返回内容 |

`memos` 请求含 `kind` 和 `ext_ids`。种类为 `owner.note`、`owner.correction`，或 iPhone 的 `voice.memo`。旧版 iPhone 未指定种类时仅核对录音。每次 1 到 100 个互异的小写 UUID。来源根据配对平台决定。需对此设备和来源明确允许查看。回答中的 `memos` 数组只列所问编号中已经确认彻底删除的项，每项为 `{"ext_id":"…","status":"erased"}`。空答复、缺项、无权、失败都不构成删除依据。核对时不能用其他来源或种类的同号结果清理本机。

为续传临时保留文件。无新块的未完成上传和没有记录引用的已传文件到 24 小时清理阈值，由运行中的入口每小时清理。文件传输阶段会核对来源、授权、大小、指纹和 ADTS 头，无法由此判断录音内容或证明能播放。记录被接受前不能凭指纹下载。

字节格式见 [wire.py](../local_helper/secretary/wire.py)、[Swift 实现](../app/SecretaryKit/Sources/SecretaryLive/Wire.swift) 和[双向合成向量](../tests/vectors/)。历史编号对应[旧协议的加密与配对章节](https://github.com/shabi640/local-helper/blob/258134b01276597841f0381d675d9c3ea816a4f6/docs/秘书接口.md)。旧业务路径已经停用。

## 回执与失败

桌面回执含 `status`，`stored` 表示本批处理完成。配对 App 使用加密响应的成功状态，仅返回以下四项计数。`records` 等于 `new`、`same` 与 `refused` 之和，分别是新写入、已有和按删除决定拒收。相同设备重发相同原始批次可收到 `duplicate` 和第一次的统计。它只能证明此前处理过该批，不能证明数据仍在。另一台设备不得复用此批。

同一登记重复提交同一条手记、更正、活动区间、缺口或录音原件时，即使分批方式改变或更早的采集时间晚到，也只存一版。处理新批次时，重复的条目计入 `same`。再次观察可以留作投递依据，不改变更正的先后。到访仍可补充离开时间。录音撤回和本人删除优先。升级不自动合并旧库中已经存在的版本。

- `400` 或 `422` 须核对格式、编号和来源。检查失败的批次不写入总账。只隔离可靠定位的错误记录，保留其他待发项和原编号。
- `401`、`403` 时停止投递，核对设备和权限。`409` 可能需要补文件、核对续传位置或重新查询。`413` 表示大小超限。`426` 要求升级，保留原件。
- 没有完整可信的成功回执时，保留待发项。外层错误不能作为删除依据。

## 本人回查

`GET /v1/records` 返回 `records` 数组。列表仅列可见的当前版本。按 `source`、`kind`（可用逗号分隔）、`ext_id`、`from`、`to`、`q` 筛选。`q` 不区分大小写，按记录的 `text`、历史 `body` 或 `app` 字段作字面子串匹配。不会调用模型。`order` 为 `asc` 或 `desc`，默认倒序，同一时刻按总账号排序。`limit` 默认 100、最多 1000，`offset` 从 0 起。分页期间数据会变化。

`from` 含起点，`to` 不含终点。列表包括与窗口重叠的区段。支持 ISO 8601、10 位秒和 11 至 13 位毫秒。接口未写时区按 UTC，建议总是写明。示例中的令牌只在进程环境中提供。

```python
import os
from local_helper.client import Client

reader = Client("http://127.0.0.1:8090", os.environ["LOCAL_HELPER_READ_TOKEN"])
page = reader.get("/v1/records", source="mac:manual", kind="owner.note",
                  **{"from": "2026-12-01T00:00:00+08:00", "to": "2026-12-02T00:00:00+08:00"})
for entry in page["records"]:
    note = reader.get(f"/v1/records/{entry['seq']}")
    current = reader.get(f"/v1/records/{note['effective_seq']}")
    print(entry["seq"], current["seq"])
```

| 路径，均为 GET | 说明 |
|---|---|
| `/v1/records/{seq}` | 指定总账号的原文、来源、设备、时间、版本和原件引用。原手记另有更正编号数组 `corrections` 和当前采用的 `effective_seq`。不就地覆盖 `payload` |
| `/v1/blobs/sha256:<指纹>` | 仅当仍有可见且获准的记录引用原件时返回字节。撤回录音不再提供可见引用 |
| `/v1/status` | 可见来源的最近接收、过期提示、旧书签故障和文件统计 |
| `/v1/coverage` | `source`、`kind`、`from`、`to` 筛选的观测区段、缺口和统计，见[如何理解覆盖](collector-contract.md#如何理解覆盖) |

不可见的记录和文件按找不到处理。查询期间权限或删除状态变化可能导致中止，须重新授权核对，不能将出错当作空结果。
