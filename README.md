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
| `/excerpt-issue` | `request_id`, `session_id`, `start`, `end`（需 `serve --issuer-config`） | `excerpt_id`, `revision_id`, `start`, `end`, `package` |
| `/excerpt-check` | `excerpt_id`, `start`, `end`, `transfer`（发行台或 `excerpt-station`） | `excerpt_id`, `revision_id`, `start`, `end`, `audio_b64`, `provenance` |

原件解码后长度为 1 至 65536 字节，校样接受 1 至 32 段。区间从零开始，左闭右开，使用整数坐标。剪段必须非空，合法的零长试听读取返回空字节及原总长。校样出处按提交顺序保存，允许重复选段。样例中，A 的 `ABCD` 与 B 的 `DEFG` 各取 `[1,3)`，得到 `BCEF`，Base64 为 `QkNFRg==`。

HTTP 400 表示材料、参数或范围无效。HTTP 404 表示指定业务对象未知，或者单条节目当前不可见。HTTP 409 表示已有业务绑定冲突、修订或源件已不可用、听程已关闭等状态冲突。等待相关结果核实的请求返回 HTTP 202 和 `status: pending`，同时回显 `request_id`。开听和撤下可原号同参重投。同一类型的已绑定业务号换参返回 409。两种类型都使用了同一个业务号时，查询需指定 `kind`。响应丢失后也可按原业务号查询。

撤下待核时，受影响节目暂时从节目单隐藏。撤下成功后，旧节目不能首次开听，已经成立的听程仍可领取原字节。只引用其他可用录音的节目继续提供试听。同名补录取得新实例号。清源实存以 `/source-status` 的 `payload_present` 为准，历史实例信息仍可用于查回原出处。闭听可重复确认，交班条目保持原样。

## 试听摘样（社区电台交班核据）

值班员对在办听程按请求号签出 1 至 4096 字节的连续摘样；转交人无需签发权限，断联时只用原包和裁窗坐标即可裁出任一非空连续子段，只交该段字节与核据；核收站凭预装配置离线核回摘样号、原修订、准确试听区间、原字节和有序原出处。协议细节与样例见 `LISTENING_EXCERPTS.md`。

### 准备可信配置（本地交付方法）

发行台与核收站共用同一把值班 HMAC 密钥，由一条命令生成两份配置：

```sh
python3 -B -m app.listening.runtime excerpt-keygen \
  --issuer-config station-data/issuer.config.json \
  --verifier-config receiver/verifier.config.json
```

发行台用原 `serve` 命令加 `--issuer-config` 启动（不提供该参数时不挂载摘样接口，原行为不变）：

```sh
python3 -B -m app.listening.runtime serve --data-dir station-data --port 8080 \
  --issuer-config station-data/issuer.config.json
```

核收站是只监听 `127.0.0.1` 的独立进程，启动时只读核收配置，不打开数据目录或业务库：

```sh
python3 -B -m app.listening.runtime excerpt-station --port 8090 \
  --verifier-config receiver/verifier.config.json
```

### 签出与裁短

`POST /excerpt-issue` 的 `start`、`end` 是试听字节坐标（从零开始、左闭右开），窗长必须在 1 至 4096 之间且完全落在该在办听程总长内。成功响应的 `package` 是可转交的原包 JSON，内含原窗字节、有序原出处和发行台签名的核据包。摘样号在发行服务内唯一，同一窗的不同请求分别领号；同一 `request_id` 同参重投返回完全相同的原响应（含原包），同号换听程或区间返回 409；未知听程首签返回 404；格式或区间无效返回 400；听程已闭听后新签返回 409。

转交工具把 `package` 值从标准输入读入，`--start/--end` 仍用试听轴坐标，输出转交件 JSON（仅含裁窗实际 `audio_b64`、裁后有序 `provenance` 和自足的 `evidence`）；裁窗为空或越出该单原签区间时命令以非零状态退出：

```sh
echo "$PACKAGE_JSON" | python3 -B -m app.listening.runtime excerpt-crop \
  --start 1 --end 4 > transfer.json
```

核收站 `POST /excerpt-check`，请求体为 `{"excerpt_id", "start", "end", "transfer"}`。核据把摘样号、原修订、原签区间、原窗字节的 Merkle 根与完整有序出处一起签名，裁窗证明把申报区间绑定到具体字节位置；核收站用预装配置验签、重建 Merkle 根并重算出处交叠。验回成功返回 `excerpt_id`、`revision_id`、`start`、`end`、`audio_b64`、`provenance`（字节与出处以验证结果为准）。借用另一试听位置或另一摘样的核据、改动字节/出处/核据，一律返回 422 `excerpt_verification_failed` 且响应不含试听字节；外层格式无效、区间为空或超出已核实的原签区间返回 400 `invalid_range`。

### 闭听交班与失答

办理过摘样的听程闭听时，`/close` 与 `/lookup` 的 `handover` 附 `excerpts`，按签出顺序列出每次签出的 `excerpt_id`、`start`、`end`（每次签出一条，重复同窗各列一次）；签出已落账但答复丢失同样计入。没有摘样的普通听程以及历史闭听件保持原结构（不含 `excerpts` 字段）。闭听或服务重启后，已签摘样仍可凭原 `request_id` 同参复领原包并继续裁短核收；原号改参返回 409，闭听后用新请求号签出返回 409。闭听先成立、首签尚在提交闸门时，该首签返回 409 且不进入清单。

### 可复跑核验与演示

```sh
python3 -B check_project.py        # 全部 unittest（含 tests/test_excerpt.py 的 15 项摘样回归）
python3 -B excerpt_fixture.py      # 真实 HTTP 样例：ABxyBCD 两个 B 的位置辨析、失答闭听、
                                   # 同号复领、闭听竞态、删库后配置-only 核收站与全部 422/400 攻击
```

`excerpt_fixture.py` 先跑原有 `check_v1`（普通范围返回与失答后的原闭听件），再跑 `check_joint`（摘样联合请求核验，输出 `POINTWISE_EXCERPT_JOINT` 真实结果 JSON）；任一步断言失败都会以非零状态退出。样例数据 `examples/excerpt_day.json` 中原件 A 为 `ABCD`、B 为 `xy`，按 A[0,2)、B[0,2)、A[1,4) 排出 `ABxyBCD`：下标 1 与下标 4 的两个 `B` 都出自原件 A[1,2)，但核据分别绑定各自的试听位置与摘样号，互相申报均被 422 拒收。
