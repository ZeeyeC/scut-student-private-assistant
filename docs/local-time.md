# 本机日期与时间

助手把系统当前时间换算到「设置 → 课程与学期」保存的 IANA 时区，默认为 `Asia/Shanghai`。查询结果包含带 UTC 偏移的 ISO 8601 时间、时区、夏令时状态，以及今天、昨天和明天的日期。

每次模型调用会补充当前日期，Agent 可用只读工具 `get_current_time` 再核对日期。学期首周日期仍用于计算教学周。相对截止日期的消息时间依据和本人校对流程继续适用。

时钟运行在本机后端。时区错误会显示失败原因，用户可以检查设置后重试。

## 验证

- `PYTHONPATH=backend backend/.venv/bin/python -m pytest backend/tests/test_clock.py backend/tests/test_task_deadline.py -q` 验证本机时区和相对日期。
- `backend/.venv/bin/python scripts/verify-desktop.py 'dist/desktop/课间助手.app/Contents/MacOS/CampusCompanion'` 使用隔离数据，验证打包应用默认启动时没有 MCP 子进程。
- `uv run --project backend --no-sync python scripts/verify-time.py` 用合成课表验证已配置模型会调用时间工具和课表查询。这个可选验收会产生模型费用。

## 高级外部扩展

「设置 → 模型连接 → 高级外部扩展（可选）」默认关闭。添加可信服务器并启用后，助手在开始对话操作时发现工具。调用前会显示目标服务和完整参数，请核对后批准。配置保存在当前本机用户的设置中。把数据备份恢复到新设备后，请检查服务器配置并在新设备重新启用。

服务器配置是 JSON 数组。下例的本机服务器需要用户提前启动，stdio 示例需要用户自行安装对应程序集。

```json
[
  {
    "name": "notes",
    "transport": "streamable_http",
    "url": "http://127.0.0.1:8866/mcp"
  },
  {
    "name": "example",
    "transport": "stdio",
    "command": "/absolute/path/to/mcp-server",
    "args": []
  }
]
```

远程服务器使用 HTTPS。本机回环服务也可使用 HTTP。认证值可存进当前本机的 `model.env`，从源码目录运行时则写入 `.env`。例如设置 `CAMPUS_MCP_NOTES_TOKEN`，Streamable HTTP 条目填写 `"token_env": "CAMPUS_MCP_NOTES_TOKEN"`。stdio 条目可填写 `"env": {"NOTES_TOKEN": "CAMPUS_MCP_NOTES_TOKEN"}`，进程会收到 `NOTES_TOKEN`。连接配置、URL 和命令参数里请使用可分享的值。
