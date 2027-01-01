# TraceFinch 2.0.0

- 新增事件字段校验、共享看板、错误备注、版本映射自动加载和 UTC 日报。
- 增加三种成员角色、可选采集密钥及按团队分进程、分库运行的模式。
- 新增可选 ClickHouse 同步与分类计数查询。默认仍只需 SQLite。
- MCP 新增 daily、panels、catalog。升级前请备份数据库，具体配置见 README。

# TraceFinch 1.2.0

- 新增性能与回归页，支持两版本分位数、异常会话率对比及目标版本独有错误下钻。
- 新增 GET /api/releases、MCP releases 和事件版本过滤，兼容 Web-Tracing ext.appVersion。
- 新建 timings 表和错误查询索引，已有事件无性能样本时不推算历史值。

# TraceFinch 1.1.0

- 行为分析按时间顺序流式读取，移除 5 万事件限制，增加 100,001 条事件回归测试。
- 增加漏斗逐步流失人数、最近未转化访客和时间线下钻。

# TraceFinch 1.0.0

- 可切换五项指标的趋势与事件分布下钻，适配小屏。
- 新增最近五分钟错误阈值提示、可选 Webhook 和可选数据保留期。
- 增加 Host 限制、禁止控制台被嵌入、禁用响应缓存。容器需管理员令牌和严格注册。
- 使用 rustls，提供 Docker Compose、构建工作流与本地压缩包脚本。
- 修正 Web-Tracing 配置示例缺少 appName 的问题。
- 沿用 SQLite user_version 7，启动时补建接收时间索引，不更改已有记录。旧版升级前请先备份。
