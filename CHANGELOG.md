# TraceFinch 1.0.0

- 可切换五项指标的趋势与事件分布下钻，适配小屏。
- 新增最近五分钟错误阈值提示、可选 Webhook 和可选数据保留期。
- 增加 Host 限制、禁止控制台被嵌入、禁用响应缓存。容器需管理员令牌和严格注册。
- 使用 rustls，提供 Docker Compose、构建工作流与本地压缩包脚本。
- 修正 Web-Tracing 配置示例缺少 appName 的问题。
- 沿用 SQLite user_version 7，启动时补建接收时间索引，不更改已有记录。旧版升级前请先备份。
