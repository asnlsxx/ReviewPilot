# 在 Windows 启动 ReviewPilot

从仓库根目录打开 PowerShell，运行一条命令。

```powershell
.\start-reviewpilot.cmd
```

看到 `Application startup complete` 后打开 [本地工作台](http://127.0.0.1:8765)。按 `Ctrl+C` 停止。若端口被占用，运行 `.\start-reviewpilot.cmd 8877` 并打开终端显示的新地址。

## 首次启动

- 本机使用 Python 3.12、仓库内的 `.venv` 和 Node.js 22.14。新机器请先按[开发环境说明](setup.md)执行 `uv sync --locked`，确认 `npm.cmd` 在 PATH 中。
- 脚本优先使用已配置的 `TIKTOKEN_CACHE_DIR`，默认查找 `..\.tools\tiktoken`，并使用本地 LiteLLM 模型表。首次缺少前端依赖时会执行 `npm ci`，本机 npm 缓存不全时需要联网。每次启动都会检查类型并构建前端。单个 FastAPI 进程同时提供网页和 API，只监听本机。
- 四个预设与 Click、Poetry 历史记录首次从同级 `..\.reviewpilot` 导入。服务会重新核对原文和证据，缺失或校验失败的案例不会加载。预设回放不调用模型。工作台数据默认保存在 `..\.reviewpilot\workbench`，可用环境变量 `REVIEWPILOT_HOME` 指定另一目录。
- 在新机器离线演示时，保留此仓库的 `design/examples`，并将原工作台的 `snapshots/demo-*` 九个目录复制到新工作台的 `snapshots` 下。无需复制凭据或数据库，这样会从初始审阅状态开始。请勿将原始快照和个人数据提交到 Git。

## 分析新的公开 PR

在本机环境变量或仓库根目录已被 Git 忽略的 `.env` 中配置 `DEEPSEEK_API_KEY`，建议同时配置只读 `GITHUB_TOKEN` 以提高 GitHub 请求额度。提交新 PR 链接会访问 GitHub，并可能产生 DeepSeek 费用。人工决定和草稿只在本机保存。
