# 社区电台节目试听服务

录音室按实例入库，节目编辑按实际字节出校样，值班播务把校样排成当前节目。听众凭节目修订开听，断线后按听程领取同一份试听。录音室可以撤下原件，值班员可以按原号核对清源和闭听结果。

## 本地运行

需要 Python 3.11 和标准库。从项目根目录运行以下命令。

```sh
python3 -B check_project.py
python3 -B -m app.listening.runtime demo --fixture examples/day.json
python3 -B -m app.listening.runtime init --data-dir station-data
python3 -B -m app.listening.runtime serve --data-dir station-data --port 8080
```

服务仅监听 `127.0.0.1`。`init` 和 `serve` 可以重复执行，会保留库内原件、排播、听程和首执。`demo` 使用自己的临时目录，按顺序走完真实 HTTP 请求，核对校样、清源、补录后续领和最终交班。

## HTTP 接口

所有路径使用 POST，正文是 `application/json` 对象。没有参数时发送 `{}`。标题、节目键及各业务号使用 1 至 128 个字符的非空字符串，首尾不留空白。各接口返回 JSON 对象。下表列出正文参数和 HTTP 200 的结果。

| 路径 | 正文参数 | 成功字段 |
| --- | --- | --- |
| `/intake` | `title`, `audio_b64` | `source_id`, `title`, `length` |
| `/proof` | `clips`，每项含 `source_id`, `start`, `end` | `proof_id`, `audio_b64`, `total`, `provenance` |
| `/publish` | `programme`, `proof_id` | `programme`, `revision_id`, `total`, `provenance` |
| `/catalogue` | 可选 `programme` | 单条查询返回 `item`，节目单返回 `items` |
| `/open` | `request_id`, `revision_id` | `status` 为 `opened`，`receipt` 含 `session_id`, `revision_id`, `request_id`, `total` |
| `/range` | `session_id`, `start`, `end` | `session_id`, `start`, `end`, `audio_b64`, `total` |
| `/close` | `session_id` | `status` 为 `closed`，`handover` 含原修订、首执和原出处 |
| `/withdraw` | `request_id`, `source_id` | `status` 为 `withdrawn`，`receipt` 含 `request_id`, `source_id`, `cleared` |
| `/lookup` | `request_id`，可选 `kind` 为 `open` 或 `withdraw` | 确认成功时返回原 `receipt`。开听结果还含 `provenance` 及已存在的 `handover`。已拒绝开听返回 `status` 为 `rejected` 和 `error` |
| `/source-status` | `source_id` | `source_id`, `title`, `length`, `state`, `payload_present` |

原件解码后长度为 1 至 65536 字节，校样接受 1 至 32 段。区间从零开始，左闭右开，使用整数坐标。剪段必须非空，合法的零长试听读取返回空字节及原总长。校样出处按提交顺序保存，允许重复选段。样例中，A 的 `ABCD` 与 B 的 `DEFG` 各取 `[1,3)`，得到 `BCEF`，Base64 为 `QkNFRg==`。

HTTP 400 表示材料、参数或范围无效。HTTP 404 表示指定业务对象未知，或者单条节目当前不可见。HTTP 409 表示已有业务绑定冲突、修订或源件已不可用、听程已关闭等状态冲突。等待相关结果核实的请求返回 HTTP 202 和 `status: pending`，同时回显 `request_id`。开听和撤下可原号同参重投。同一类型的已绑定业务号换参返回 409。两种类型都使用了同一个业务号时，查询需指定 `kind`。响应丢失后也可按原业务号查询。

撤下待核时，受影响节目暂时从节目单隐藏。撤下成功后，旧节目不能首次开听，已经成立的听程仍可领取原字节。只引用其他可用录音的节目继续提供试听。同名补录取得新实例号。清源实存以 `/source-status` 的 `payload_present` 为准，历史实例信息仍可用于查回原出处。闭听可重复确认，交班条目保持原样。
