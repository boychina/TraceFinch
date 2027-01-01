# WorkBuddy 测试提示词 · TraceFinch 3.0

请作为独立 QA 工程师，在 TraceFinch 仓库根目录执行一次真实功能验收。请实际启动服务、操作 Chrome、核对接口和数据库测试结果，最后输出中文报告。只做测试，不更改源码、不提交代码、不发布、不读取真实配置或生产数据。遇到失败先保留证据并继续独立用例。

## 环境与隔离

1. 记录操作系统、浏览器版本、Git 提交和工作区初始状态。用 `cargo build --locked` 构建，用 `target/debug/tracefinch --version` 确认 3.0.0。若使用解压版，用随包二进制，标注缺少源码的用例。
2. 在独立终端运行 `python3 scripts/workbuddy.py`，保持进程运行。脚本生成临时库、随机回环端口、独立成员和写入地址，首行 JSON 包含 url、members 和 dsn。仅在内存中使用这些令牌。不要截取含密钥的画面，报告不得包含 token、完整采集地址或请求头。禁止操作默认 17001 服务、原库及其备份。
3. 使用全新浏览器上下文访问返回的 url。登录使用对应 role 的 token。接口调用仅向该 url 发送，管理 API 以 Bearer 令牌鉴权。采集用 url + dsn。禁用真实 AI、Webhook 和外部数据库。每次重启脚本均会生成一套新数据和凭据。
4. 将证据写到本次新建的临时目录，目录名带时间戳。给每条用例独立编号和状态 PASS、FAIL、BLOCKED 或 SKIP。没有执行的用例不得算通过。

## 浏览器必测

- P0-01 用错误令牌登录应失败，换 admin 登录成功。选择 WorkBuddyQA。第一时间检查实时监控，避免超过五分钟观察期。应有 15 个时间柱、5 次错误、历史均值 0、错误突增提示。点击包含 /pay 的热点，只显示 5 条 Payment timeout 错误，版本 3.0。返回后暂停刷新，观察至少 6 秒时间戳不动，继续后恢复更新。若样本已过期，重启脚本再测。
- P0-02 选择人群留存，选择近 90 天，自定义事件填 buy，平台填 mac，点击分析人群。35 天前的 UTC 入群日有 2 人，次日 1/2、第 7 天 1/2、第 30 天 2/2。路径只有 /a → /b 两次、/c → /d 一次。用 ios 重算应为空。切换至 ZeroEvents 后不应残留原应用内容，切回后验证过滤条件。
- P0-03 分别登录 admin、editor、viewer。仅管理员能打开成员审计。管理员停用 qa-editor 后，编辑者新请求 /api/me 应为 403，恢复后为 200。审计中有两条带操作人和目标的记录。只读成员能看数据，POST /api/panels 和 GET /api/team 必须返回 403。响应中不得出现成员密钥。用独立上下文避免登录态串用。
- P0-04 在 WorkBuddyQA 接入新的自定义事件。向采集地址 POST 以下 JSON 两次，第一次 inserted=1，第二次 duplicates=1。检查事件流只出现一次，页面不含查询参数。管理员暂停采集后换新 UID 重发，期望 403，恢复后同一新 UID 应成功。未注册应用和无密钥的 /trackweb 分别应返回 403 和 404。

```json
{"baseInfo":{"appCode":"WorkBuddyQA","appVersion":"qa-build"},"eventInfo":[{"eventType":"custom","eventName":"qa_checkout","eventUid":"qa-unique-01","sessionId":"qa-s1","userUuid":"qa-u1","triggerPageUrl":"/cart?hide=1","properties":{"amount":15}}]}
```

- P1-05 用 editor 建立 qa_checkout 字典，amount 类型 number。用新 UID 分别发送数字和字符串，查看新增违规数只增加 1。保存按 qa-build 筛选的分群看板，验证下钻。为已有错误添加备注，刷新并重新登录后仍可见。
- P1-06 从 url 加载 /finch.js，创建客户端，参数 appCode 使用 WorkBuddyQA，dsn 使用临时地址，plugins 传入一个忽略 drop 的函数。track 后调用 flush 或 stop，确认保留事件可查，被丢弃的事件未发出。向 dsn + /v1/logs 发送下方 JSON，应收到 200 和空对象，事件流新增一条 error，版本 otlp-qa。混合两个不同 service.name 的批次应整体拒绝。

```json
{"resourceLogs":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":"WorkBuddyQA"}},{"key":"service.version","value":{"stringValue":"otlp-qa"}}]},"scopeLogs":[{"logRecords":[{"severityNumber":17,"body":{"stringValue":"QA log error"}}]}]}]}
```

- P1-07 在独立演示应用生成数据。验证概览趋势、事件详情、会话下钻、错误处理、漏斗、版本 1.0 与 2.0 对比、应用日报及未配置 ClickHouse 时的空状态。未配置模型时 AI 按钮应提示错误，页面仍可继续操作。
- P1-08 用 1280×800 及 390×844 检查新旧页签，记录遮挡、滚动、无法点击和控制台异常。核对首页图标的 link、响应 200、image/svg+xml 和实际显示。回放页在独立端口，应使用同一图标。若存在同级 web-tracing-analysis，检查其 ui/index.html 和 src/main/resources/templates/index.html 的内嵌图标可解码。缺少旧仓库则跳过该项。

## 自动化交叉验证

在源码根目录逐条运行，记录退出码和关键结果。缺依赖时列出原因，继续其他项。

```sh
cargo fmt --check
cargo clippy --locked -- -D warnings
for suite in smoke integration ops scale releases v2 v2_infra v3 burst; do
  python3 "tests/$suite.py"
  echo "$suite exit=$?"
done
node tests/browser.cjs
node tests/sdk.cjs
```

浏览器依赖见 README。SDK 联调依赖同级 web-tracing 构建物。v3 使用模拟模型与告警服务，burst 覆盖并发去重、快照、防覆盖和恢复。真实 ClickHouse 验证只查看当前提交的 GitHub Actions clickhouse 作业，未经实际验证不得用模拟结果替代。

## 报告和清理

用 Ctrl+C 结束本次启动的 workbuddy.py，确认其临时端口关闭。不要停止其他服务。复查 git status。将结果保存为临时证据目录下的 TraceFinch-v3-QA.md，并在回复中附绝对路径。

报告应列出版本、提交、环境、执行时间、各状态计数、逐项预期和实测、截图或日志路径。每个缺陷包含严重级别、最短复现步骤、频率、实际值和期望值、影响范围。区分环境阻塞和产品缺陷。若存在未通过的 P0 或数据丢失、越权、跨团队泄漏，给出阻止发布的结论。最后列出未覆盖风险和下一轮复测建议。
