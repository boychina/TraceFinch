# TraceFinch 3.0.0 验证

本机 macOS x86_64、Rust 1.90.0、Chrome。沿用下方 2.0 回归，增加以下命令。源码验收建议先运行 cargo build --locked。

    python3 tests/v3.py
    python3 tests/burst.py
    cargo build --release --locked
    python3 tests/bench.py
    FINCH_BIN="$PWD/target/release/tracefinch" python3 tests/burst.py

- 临时样本验证首次匹配人群的 D1、D7、D30 分别为 1/2、1/2、2/2。验证路径不跨会话，OTLP 混合应用整批拒绝，成员停用跨重启生效，突增告警去重，模拟模型只收到版本和计数。
- Chrome 检查 1280 和 390 像素宽度下实时监控、成员审计、人群留存及热点下钻。独立 SDK 测试检查事件丢弃、改名与发送，已有 SDK 覆盖 XHR 和 Beacon。
- 一次本地 release 回环基准中，4 个并发客户端各批 100 条，共 12,000 条，约 11,116 条/秒，POST P95 为 43.8 ms，10 次概览查询中位数 55.7 ms。另一次 24 并发、80 批写入的 P95 为 121.3 ms。4,000 条唯一事件与 4,000 条重试正确去重，快照与恢复均为 4,000 条。测量为单机短时样本，不代表生产容量。
- [3.0 集成测试](https://github.com/boychina/TraceFinch/actions/runs/53149815933) 增加真实 ClickHouse 25.8 版本统计验证。外部模型效果、长时间稳定性和跨主机容灾不在本次验证范围。

完整人工步骤见 [WorkBuddy 提示词](workbuddy-v3.md)。

# TraceFinch 2.0.0 发布验证

在 macOS x86_64 上执行以下命令。使用独立临时数据库，浏览器依赖与 SDK 文件路径见 README。

    cargo fmt --check
    cargo clippy --locked -- -D warnings
    cargo build --locked
    for suite in smoke integration scale releases ops v2 v2_infra; do
        python3 "tests/$suite.py" || exit 1
    done
    node tests/browser.cjs
    node tests/sdk.cjs
    bash scripts/package.sh

本地通过上述回归，覆盖 100,001 条事件统计、版本对比、成员权限、采集密钥、团队隔离和退出、日报归档、错误备注、映射上传与自动匹配、MCP 及 SDK 两种上报方式。规模测试检查结果正确性，不提供吞吐量保证。

本地使用模拟服务检查 ClickHouse 队列重试、回填与删除。另在 [GitHub Actions](https://github.com/boychina/TraceFinch/actions/runs/53147415184) 使用 ClickHouse 25.8 容器，验证三条事件写入、队列清空与分类计数。tests/clickhouse.py 仅用于临时服务，会创建随机命名的表。模型接口使用模拟响应，未验证外部模型质量。

以下保留早期版本的验证记录。

# TraceFinch 1.0.0 本机验证

环境为 macOS x86_64、Rust 1.90、SQLite WAL、Chrome。所有自动化数据写入使用独立临时库。

| 检查 | 覆盖 |
|---|---|
| fmt、Clippy、locked 构建 | debug、release，警告视为错误 |
| smoke.py | 接入、去重、回滚、隔离、重启 |
| integration.py | 旧库升级、角色权限、暂停、数据质量、指纹、漏斗与留存、MCP stdio、本机模拟 AI |
| ops.py | Host 限制、过期删除、录屏级联、Webhook 发送与去重 |
| browser.cjs | Chrome 登录、严格注册、指标切换、390px 宽度、Source Map、rrweb 页面恢复、分析与状态操作 |
| sdk.cjs | 同级 Web-Tracing 构建产物，真实回环网页跨端口发送 order_submit，XHR 和 sendBeacon 两条路径均入库。package.json 为 2.1.2，载荷 sdkVersion 为 2.1.3，以实测文件为准。 |

## 性能样本

运行 python3 tests/bench.py。4 并发、120 个 HTTP 请求、每批 100 个带独立 UID 的 PV，计入客户端生成 JSON 和 HTTP 开销。单轮实测 10,798 事件/秒，POST P95 114.2 ms。写入结束后连续请求 10 次最近七天报表，中位数 60.5 ms。总量 12,000，PV 12,000，UV 120，会话 120，错误 0。未进行长时间压力测试、混合录屏负载或断电恢复测试。

本机未安装容器引擎。Docker 及 Linux、Windows、Apple Silicon 的打包任务需在相应环境验证。模型测试使用本地模拟响应，未验证真实模型的诊断准确性。SDK 测试未覆盖实际业务站点。
