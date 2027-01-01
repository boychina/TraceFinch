# TraceFinch · 迹雀 v2.0.0

面向个人和小团队的 Web-Tracing 事件分析工具。Rust + Axum + SQLx，内嵌中文控制台。运行无需 Node、Java、Docker 或独立数据库。SQLite 随程序编译，HTTP 客户端使用 rustls。

![TraceFinch 控制台演示](docs/console.png)

## 启动

在仓库根目录执行（已在 Rust 1.90 验证）

    cargo run --locked

浏览器打开 http://127.0.0.1:17001 。点击「生成演示应用」生成独立的 TraceFinch Demo 数据，再从错误分组进入事件，点击会话标识查看该次访问。每次生成都会追加数据。真实项目请使用不同的 appCode。

    FINCH_PORT=18080 FINCH_DB=local.db cargo run --locked
    cargo build --release --locked
    ./target/release/tracefinch

默认在工作目录创建 tracefinch.db。使用 WAL，备份时先停止服务并保留同名附属文件，或使用 SQLite 在线备份。默认不自动清理。请使用新库，不能直接打开旧 Java 项目的 MySQL 数据。

## 接入已有 Web-Tracing SDK

在原有初始化参数中设置 appCode、appName 和 dsn，保留自己的其他配置。

    { appCode: 'shop', appName: 'Shop', ext: { appVersion: '2.0' }, dsn: 'http://127.0.0.1:17001/trackweb' }

浏览页面并等 SDK 刷新缓冲区后，刷新控制台，选择 shop。也可手动发送一次：

    curl -i http://127.0.0.1:17001/trackweb -H 'Content-Type: application/json' \
      -d '{"baseInfo":{"appCode":"shop","sdkUserUuid":"anon1","sessionId":"s1","appVersion":"0.1"},"eventInfo":[{"eventType":"pv","triggerPageUrl":"/cart"},{"eventType":"error","eventId":"code","errMessage":"Checkout timeout"}]}'

- POST /trackweb 和 /api/trackweb 接受 JSON、Beacon 文本。GET 同路径接受 URL 编码的 v 参数，返回 JSON。单批 1–500 条，POST 上限 2 MiB。
- triggerTime 为 Unix 毫秒整数，缺省使用接收时间。整批事务提交成功后返回 inserted 和 duplicates。单条非法则整批回滚。仅显式 eventUid 在同一应用内幂等，SDK 的 eventId 可以重复。
- GET /health 检查进程。GET /api/apps 列出应用。GET /api/report?app=shop&hours=24 返回概览，hours 支持 24、168、720，分成 24 个等宽时间段。分组最多 30 项。
- GET /api/events?app=shop&hours=24 按写入 ID 降序返回 50 条，可追加 kind、message、session 和 before（上一页最后一条 id）。session 和 visitor 使用接口返回的散列值，传入任一标识后按发生时间正序分页，before 仍传上一页最后一条 ID。
- 按发生时间统计。PV 只计 pv，UV 仅统计 pv 的不同访客，优先 userUuid 再 sdkUserUuid。缺失访客或会话标识不计去重数。错误按截断后的消息聚合，统计上报条数，未展开 SDK 批量合并的错误次数。

## 升级和访问控制

启动会在事务内升级 TraceFinch v1、v2 SQLite 结构至 user_version=7，保留历史事件并注册已有应用。旧版没有保存的堆栈、平台和录屏不做回填。升级前请先备份，回退时使用旧程序和备份副本。不要让旧二进制打开升级后的文件。

默认仅限可信本机，未设置管理员令牌时所有本机使用者拥有管理权限。控制台令牌只保存在页面内存中。启用方式如下，在终端预设两个不同的随机令牌（至少 16 个不含空格的可打印 ASCII 字符）。

    export FINCH_ADMIN_TOKEN="$(openssl rand -hex 32)"
    export FINCH_VIEWER_TOKEN="$(openssl rand -hex 32)"
    FINCH_STRICT=1 cargo run --locked

请在本机终端查看和保管令牌。请求使用 Authorization: Bearer 令牌。管理员可新建应用、暂停和恢复采集、维护问题状态、发起模型调查。只读令牌能读取所有应用及录屏，未提供按应用授权。FINCH_STRICT=1 只接受已注册应用。默认首批有效事件自动注册。每批只允许一个 appCode。暂停采集保留历史数据。

**采集地址是跨域公开写入接口，appCode 无认证作用。** 不要对公网开放。散列不是匿名化保证，SDK 端应移除敏感 URL、错误消息、堆栈和页面内容。未提供静态数据加密。

## 分析方法

- 概览显示访客、会话、事件 UID 和 PV 页面缺失数。缺 UID 意味着重发无法去重。
- 访客展示最近 50 位，点击查看时序事件和设备平台。路径取每个会话的 PV 序列，合并连续相同页面，展示前 30 条路径及会话数。
- 错误按消息（空格分隔的数字归一化）和首个栈帧分组，前 50 组可设为待处理、已解决或忽略。聚合不是源码级根因判断。事件详情中可选本地 v3 Source Map，按行列映射堆栈。请确保文件与构建版本及对应 chunk 匹配。单次只使用一份映射文件。
- 录屏默认不存储。确认 SDK 已脱敏后以 FINCH_REPLAY=1 启动，接收 recordscreen 的 rrweb 数组或 Web-Tracing 压缩字符串。事件内容前的 ▶ 打开播放器。播放器使用独立的随机回环端口，限制外部资源，因此样式和图像可能不完整。压缩数据解压后内层 Base64 最多 16 MB。关闭开关不会删除已存录屏。
- 自定义事件按 eventName（回退 eventId）计数。漏斗支持 2 至 8 步，例如 pv,click,custom:paid。按访客跨会话去重，允许中间事件，所有步骤均需在选定时段和首步起算的 1 至 720 小时窗口内。缺访客标识不计入漏斗和留存。
- D1/D7/D14 按选定时段内首次活跃 UTC 日计算，观察日完整结束才进入分母，回访指目标 UTC 日出现任意事件。不是历史首次注册留存，建议选 30 天。
- GET /api/insights?app=shop&hours=168&steps=pv,click,custom:paid&window=24 计算以上行为统计。按时间顺序流式读取整个窗口，不再截断到 5 万条。内存需求仍随访客数、会话路径长度和自定义事件种类增长。概览、事件分页、版本调查独立于此限制。

在「漏斗」中点击「未进入下一步」人数，可查看按最近活跃排序的前 20 位访客和各自的事件时间线。人数统计覆盖完整查询窗口。未转化包含仍在等待后续事件的访客，请结合转化窗口解读。API 字段 scanned 表示扫描事件数，losses 按步骤返回访客散列和最近活跃毫秒时间戳。

## 性能与回归

在应用发布时写入 ext.appVersion。也可以直接发送事件或 baseInfo 的 appVersion。进入「性能与回归」，选定基准和目标后点击「对比」。默认按窗口内首次出现时间倒序选择两个有版本号的版本，版本号不按语义排序。没有版本号时仍可查看性能分布。

    curl -i http://127.0.0.1:17001/trackweb -H 'Content-Type: application/json' \
      -d '{"baseInfo":{"appCode":"shop","ext":{"appVersion":"2.0"}},"eventInfo":[{"eventType":"performance","eventId":"page","ttfb":148,"loadon":1080,"cls":0.05}]}'

- 支持 performance 事件的 loadon、tti、ttfb、fmp、dns、tcp、lcp、inp、cls、fcp，以及 resource 和 server 的 duration。只统计实际传入的非负有限值。CLS 无单位，其余为毫秒。旧版未保存的值不会回填。
- GET /api/releases?app=shop&hours=168&baseline=1.0&target=2.0 与 MCP releases 返回样本数及 P50、P75、P95，使用排序后向上取整的秩。基准 P75 大于零才计算相对变化，两组各至少 20 个样本且 P75 增长至少 20% 时标记回归。此规则用于筛选线索，不代表统计显著性。
- 异常会话率按各版本有标识的会话去重。仅在目标版本出现的错误按受影响会话数排序，最多显示 20 组。点击错误进入目标版本事件，再查看对应会话。结果取决于筛选时段、流量分布和指纹，不直接说明发布导致了问题。
- 点击生成演示应用会追加两个带版本号的样本组，可手动选择 1.0 和 2.0 体验。启用 Webhook 后请注意演示事件也会触发告警。

## 从 1.x 升级

停止旧服务并备份数据库，再用 2.0 打开原文件。例如在默认目录执行以下命令，备份文件名应保持唯一。

    sqlite3 tracefinch.db ".backup 'tracefinch-before-$(date +%s).db'"
    cargo run --locked

2.0 在原有结构上增加表，SQLite user_version 仍为 7。回滚请用旧程序打开备份副本，升级后收到的数据需另行保留。默认仍是本机免登录模式。要开放团队使用，请先配置成员。

## 团队工作流

1. 在事件字典中为自定义事件填写负责人、必填字段和类型。比如为 paid 定义 `{"amount":"number"}`。新事件优先检查 properties，类型可选 string、number、boolean、object、array。历史事件不追溯校验。
2. 保存团队共享看板。版本、平台、页面、事件类型和名称按精确匹配组合筛选，可下钻到原始事件。按错误指纹记录处理备注。
3. 在构建机上配置 FINCH_PORT 和管理员令牌 FINCH_ADMIN_TOKEN，执行 `python3 scripts/upload.py shop 2.0.0 "$(git rev-parse HEAD)" ./dist`。脚本连接本机服务，递归上传 .js.map 和 .mjs.map，移除顶层 sourcesContent。脚本文件名必须唯一，SDK 上报的版本应与上传版本一致。映射仍可能包含路径和标识符，发布前需检查。控制台按版本和文件名匹配，找不到时可手动加载。
4. 在日报中查看 UTC 当天统计和最近 30 天的快照。服务启动后每分钟检查一次，只归档昨天，停机多日不会补齐。默认使用本地统计。显式开启 FINCH_AI_DAILY=1 后，有错误的昨日快照会尝试使用下文的模型配置，失败时保留本地统计。

### 成员和团队隔离

单实例可用 FINCH_MEMBERS 传入 JSON 数组，替代旧的双令牌配置。每项包含 name、role 和 token。成员名和令牌各自唯一，令牌至少 16 个可打印非空格 ASCII 字符。viewer 可读取整个实例，包括录屏和映射。editor 还可以管理字典、看板、问题与备注。admin 可管理应用、发布和模型调查。

设置 FINCH_WRITE_KEY 后，SDK 需改用 `/collect/<key>`，原 trackweb 路径关闭。密钥至少 16 位，仅含英文字母、数字、下划线和短横线。浏览器用户可看到采集地址，请勿复用管理令牌。

多个团队可用独立进程、端口和 SQLite 文件。以下示例在新目录中生成一份配置，请妥善保管其中的随机令牌。

    umask 077
    mkdir finch-config && python3 - <<'PY'
    import json, secrets
    teams = [dict(id=name, port=port, write_key=secrets.token_hex(32),
                  members=[dict(name="owner",role="admin",token=secrets.token_hex(32))])
             for name,port in [("alpha",17101),("beta",17103)]]
    with open("finch-config/teams.json","x") as f:
        json.dump(teams,f,indent=2)
    PY
    FINCH_TEAMS=finch-config/teams.json FINCH_DATA_DIR=teams cargo run --locked

团队 ID 仅用小写字母、数字和短横线。各团队必须有管理员，令牌和写入密钥至少 20 位且跨团队唯一。团队模式强制先注册应用。可按团队配置 webhook 和 clickhouse 地址。正常退出请向父进程发 SIGTERM，强杀后需检查残留子进程。同一系统账号可接触配置和数据库，请将部署限制在可信环境。

### 可选 ClickHouse 副本

设置 FINCH_CH_URL、FINCH_CH_USER、FINCH_CH_PASSWORD 和唯一的 FINCH_TEAM。使用 HTTPS 或本机 HTTP 地址。首次启用会将已有事件排队，后台约每 5 秒尝试同步。账号需要建表、写入、查询权限。每个 SQLite 库应独占一张 tracefinch_团队名 表，短横线会转换为下划线。

SQLite 仍是主库。副本仅含事件 ID、应用、类型、版本、时间和同步元数据。数仓页面显示按类型汇总的数量和实例待同步条数。删除通过标记同步。关闭配置后触发器仍会积累队列，请监控磁盘空间。变更目标库不会自动重传已确认的数据。

## MCP 与 AI

先运行 HTTP 服务，再在 MCP 客户端注册 stdio 进程，command 为构建产物的绝对路径，args 为 ["mcp"]。FINCH_PORT 应与服务一致。若开启鉴权，请在客户端为 FINCH_MCP_TOKEN 设置只读令牌。支持 apps、report、insights、events、releases、daily、panels、catalog 八个只读工具。events 包含错误文本和堆栈，请仅授权可信客户端。

    target/debug/tracefinch mcp

版本调查默认在本地统计错误数前 20 个版本的会话、异常会话和错误事件。默认仅在点击 AI 按钮时调用模型。使用兼容 Chat Completions 的完整端点配置 FINCH_AI_URL、FINCH_AI_MODEL 和可选 FINCH_AI_KEY。选择可信 HTTPS 服务或本机端点。发出的业务数据仅为上述版本名和计数，版本名也应避免包含敏感数据。模型推断需要人工核实。

## 验证

    cargo fmt --check
    cargo clippy --locked -- -D warnings
    cargo build --locked
    python3 tests/smoke.py
    python3 tests/integration.py

集成测试使用临时库和本地模拟模型，无需外部 API。使用已安装的 Google Chrome 可运行附加浏览器测试（Node 22）。

    npm install --prefix tests --no-save --no-package-lock playwright-core@1.66.1 rrweb@2.4.2
    node tests/browser.cjs

前端修改后重新构建。ui/vendor 包含 rrweb-player 2.0.0-alpha.18 的 UMD/CSS 与 @jridgewell/trace-mapping 0.3.31 的 esbuild IIFE（Mapping），许可证随文件附带。

## 本地运行与运维

解压对应平台二进制包，进入可写目录运行 ./tracefinch（Windows 为 tracefinch.exe）。运行 ./tracefinch --version 校验版本。使用 Ctrl+C 正常停止。建议固定 FINCH_DB 的绝对路径。仅限本机使用，不要通过公网反向代理转发。Host 仅接受 127.0.0.1 和 localhost。未设置管理员令牌时，同一台机器上的其他进程也能访问所有数据。

点击概览数字切换 24 个等宽时间桶的趋势。每个桶内分别去重，访客与会话各桶相加不等于全时段去重总数。点击事件分布进入明细。概览的告警状态在加载和刷新时查询，与报表时间窗口独立。

| 环境变量 | 默认值 | 行为 |
|---|---|---|
| FINCH_RETENTION_DAYS | 0 | 0 关闭，1 至 36500 按接收时间保留事件。启动后立即清理，分批删除过期事件及对应录屏。应用、问题状态和备份保留。 |
| FINCH_ERROR_LIMIT | 10 | 单应用近 5 分钟接收的错误事件达到此值即告警，含演示应用。 |
| FINCH_WEBHOOK | 空 | 关闭外发。配置后 POST 到指定 HTTPS 或 127.0.0.1 HTTP 地址。 |
| FINCH_CHECK_SECONDS | 60 | 两轮检查间隔 1 至 3600 秒。建议不超过 60 秒。 |
| FINCH_REPLAY_PORT | 0 | 独立播放器本机端口，默认动态分配。 |

Webhook 示例载荷为 {"app":"shop","errors":12,"threshold":10,"windowSeconds":300}。同一进程内成功发送后抑制重复告警，低于阈值后重新触发。失败在下一轮仍满足条件时重试，重启后可能再次通知。无持久化消息队列。开启清理前请先备份，清理不可撤销，已过期事件 UID 也不再参与去重。

    sqlite3 tracefinch.db ".backup 'before-upgrade.db'"
    sqlite3 before-upgrade.db "PRAGMA integrity_check;"
    FINCH_DB=tracefinch.db ./tracefinch

回滚时停止服务，使用原版本程序，指定备份的另一份副本作为 FINCH_DB，避免沿用新库的 WAL 文件。

### 容器运行

在源码仓库中保存并导出 FINCH_ADMIN_TOKEN 后执行 docker compose up --build -d。访问 http://127.0.0.1:17001 ，输入令牌并先新建应用。配置固定回环端口 17001 和 17002，数据存放在 finch-data 卷。容器模式强制严格注册与管理员鉴权。不要使用公开端口映射。停止时执行 docker compose down，保留数据卷。

### 补充验证

    python3 tests/v2.py
    python3 tests/v2_infra.py
    python3 tests/ops.py
    python3 tests/scale.py
    python3 tests/releases.py
    node tests/sdk.cjs
    cargo build --release --locked
    python3 tests/bench.py
    bash scripts/package.sh

SDK 联调默认使用同级 web-tracing/packages/core/dist/index.iife.min.js，可用 SDK_JS 指定路径，依赖上面的浏览器测试环境。基准脚本仅在临时数据库运行。详见 [发布验证](docs/validation.md)。
