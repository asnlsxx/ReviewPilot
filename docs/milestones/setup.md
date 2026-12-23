# 开发环境与首个公开样本

## 本机已完成

原开发工作区中，代码在 `ReviewPilot\`，工具在同级 `.tools\`，样本和测试输出在同级 `.reviewpilot\`。原版基线已经锁定，M1 在开发分支工作区实现。没有创建远程 Fork 或发布评论。远程 Fork 留到接入 Actions 时创建。

| 项目 | 实测结果 |
| --- | --- |
| Git | 2.52.0.windows.1。浅克隆 [官方 v0.51.0](https://github.com/The-PR-Agent/pr-agent/releases/tag/v0.51.0)，提交 `e34269a5faca6de7c5ef29b0a8eee417ee3019d0` |
| 分支 | 当前 `feature/reviewpilot`，原版 `baseline/pr-agent-v0.51.0`。上游名 `upstream`，本地禁用向它推送，无 `origin` |
| Python | 默认 `python` 是 3.10.11，低于上游要求。项目 `.venv` 使用 3.12.14，来自本机 Codex 运行环境。若原解释器路径改变，用可用的 Python 3.12 重建 |
| 依赖 | 工作区专用 uv 0.13.10，按 `uv.lock` 安装 150 个包，`uv pip check` 通过。未增加上游依赖。两个 tiktoken 分词表已经缓存 |
| CLI | 原生 `--help` 正常。标签对应的 [pyproject.toml](../../pyproject.toml#L6) 和 `--version` 显示 0.49.0，复现实验按 Git SHA 锁定 |
| 前端与容器 | Node 22.14.0、npm 10.9.2。未在 PATH 中发现 Docker 或 gh。尚未初始化前端，后续选与 Node 版本兼容的构建工具 |
| 模型和凭据 | M2 使用官方 DeepSeek Flash。凭据来自本机环境变量或 Git 忽略的仓库根 `.env`。M1 的 Qwen 2.5 3B、7B 仅留档。离线模式须显式传 `--rules-only` |

## 如何重现

以下为 PowerShell 命令。当前机器无需重复克隆或重新建分支。新工作区才执行第一段。原版比较以固定提交为准，不能直接取未来的 main。

```powershell
git -c core.autocrlf=false clone --origin upstream --branch v0.51.0 --single-branch --depth 1 https://github.com/The-PR-Agent/pr-agent.git ReviewPilot
Set-Location ReviewPilot
git config --local core.autocrlf false
git config --local remote.upstream.fetch '+refs/heads/*:refs/remotes/upstream/*'
git config --local remote.upstream.pushurl DISABLED
git rev-parse HEAD
git branch --no-track baseline/pr-agent-v0.51.0 refs/tags/v0.51.0
git switch -c feature/reviewpilot
```

在仓库根目录使用下面的本机路径。其他电脑可改为本机 Python 3.12 与 uv 0.13.10 的实际路径。依赖检查时保留 `--locked`，遇到变更先查原因。

```powershell
$python = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
$uv = '..\.tools\uv-0.13.10\bin\uv.exe'
$env:UV_CACHE_DIR = [IO.Path]::GetFullPath((Join-Path $PWD '..\.tools\uv-cache'))
$env:TIKTOKEN_CACHE_DIR = [IO.Path]::GetFullPath((Join-Path $PWD '..\.tools\tiktoken'))
$env:LITELLM_LOCAL_MODEL_COST_MAP = 'True'
$env:PYTHONPATH = '.'
$env:PYTHONUTF8 = '1'
if (-not (Test-Path $uv)) {
    & $python -m pip install --only-binary=:all: --no-deps --target ..\.tools\uv-0.13.10 uv==0.13.10
}
& $uv sync --locked --python $python --no-python-downloads
& $uv pip check
.\.venv\Scripts\pr-agent.exe --help
```

七组原生回归测试共 628 项通过，1 条警告。第一次运行时分词表下载受限，Azure SDK 也无法在用户目录写缓存。将 `o200k_base`、`cl100k_base` 缓存到工作区，并仅为测试进程指定临时主目录后复测通过。未修改上游测试或跳过失败用例。复核日志在同级 `.reviewpilot\baseline-confirmed.log` 及 `baseline-confirmed.xml`。唯一警告来自 AnyIO 对 pytest 将弃用的 CallSpec2 别名的引用。以下命令在专门的测试终端中运行，结束后关闭该终端即可。

```powershell
$env:USERPROFILE = [IO.Path]::GetFullPath((Join-Path $PWD '..\.tools\test-home'))
$env:HOME = $env:USERPROFILE
$env:AZURE_DEVOPS_EXT_CONFIG_DIR = Join-Path $env:USERPROFILE '.azure-devops'
New-Item -Path $env:USERPROFILE -ItemType Directory -Force | Out-Null
.\.venv\Scripts\python.exe -m pytest -q tests/unittest/test_command_registry.py tests/unittest/test_chunk_runner.py tests/unittest/test_review_large_diff_chunking.py tests/unittest/test_review_chunk_merge.py tests/unittest/test_deterministic_risk.py tests/unittest/test_review_finding_state.py tests/unittest/test_github_provider_urls_and_diffs.py --tb=short --color=no
```

## Hermes #38321 · 真实输入

[原始 PR](https://github.com/NousResearch/hermes-agent/pull/38321) 只用于开发集。已保存的快照位于 `..\.reviewpilot\snapshots\hermes-38321\efccb700\`。不执行样本源码，不把缓存或凭据提交 Git。

- base 与 merge-base 均为 `ecac659d7da3b95c9f518e5038ee29fd77bb040a`。head 为 `efccb700188240ee5fe69a861786f537146fdb9c`。比较时使用 [固定提交对](https://github.com/NousResearch/hermes-agent/compare/ecac659d7da3b95c9f518e5038ee29fd77bb040a...efccb700188240ee5fe69a861786f537146fdb9c)。
- `pr.json` 和 `pr-verify.json` 为抓取前后元数据，标题、描述、base 与 head 相同，仓库统计等可变字段有差异。`compare.json` 用于确定共同祖先。`files.json` 为完整文件清单。
- `review.diff` 为 328,280 字节，SHA-256 为 `f1551c34cbed4eec38bca48707ee90a816d94e0be70c83bd0a473fe589fdc5ec`。用 `git apply --numstat` 只解析统计，不应用补丁。三份 HEAD 文件的 `git hash-object --no-filters` 均与文件清单中 blob ID 一致。
- 快照只保存当前任务必要的文件，不是完整仓库。检索不到测试时，只能报告已查范围。禁止取用历史评论作 Agent 输入。

| 路径 | 增删 | 本地源文件 | 首例必须处理的边界 |
| --- | --- | --- | --- |
| `hermes` | +11 / −0 | `base-hermes.txt`、`head-hermes.txt` | 优先检查启动器解释器选择和重复执行保护。 |
| `.codegraph/.gitignore` | +16 / −0 | `head-gitignore.txt` | 作者已披露的独立改动。允许提示是否分开交付。 |
| `web/package-lock.json` | +8,866 / −0 | `head-web-package-lock.json` | 文件 API 未提供 patch，原始 Diff 中可见。正文折叠后仍要保留新增事实和疑点。 |

实际调用了原版的 `parse_unified_diff`、`PlainDiffGitProvider.get_diff_files` 及敏感路径匹配。三份文件都被解析，后续过滤名单包含锁文件和 gitignore，锁文件命中了敏感路径。原版也会检查未过滤清单上的敏感路径，不能据此断言原版漏报了风险。这次检查没有调用模型，不能当成原版完整评测。

**首例取证事实。** [固定版 package.json 第 6～11 行](https://github.com/NousResearch/hermes-agent/blob/ecac659d7da3b95c9f518e5038ee29fd77bb040a/package.json#L6-L11) 列出 web，原文在 `base-package.json`。同版本 [根锁文件第 21957 行](https://github.com/NousResearch/hermes-agent/blob/ecac659d7da3b95c9f518e5038ee29fd77bb040a/package-lock.json#L21957-L21962) 有 web 条目，原文在 `base-package-lock.json`。另存 `base-web-package.json`。这些事实支持询问独立锁文件是否必要。不能据此自动要求删除，也不能拿另一个版本的行号作引用。

## 本地入口与后续联网入口

本地快照命令和 [M1 复现步骤](m1.md) 已可用。联网入口 `pr-agent --pr_url <公开 PR> --json-output <结果路径> review_plan` 尚未实现。当前 [GitHub Provider](../../pr_agent/git_providers/github_provider.py#L2466-L2493) 的用户模式要求 GitHub Token，首轮先使用固定快照，确保可离线复现。快照的 `sources.json` 记录逻辑路径、来源侧、提交、Git blob 及本地文件名，加载器会核验对应关系。

通过标准为三个文件各出现一次、保留两项独立改动、只为必要疑点触发取证、引用来自同一版本、模型用量可追踪、无外部写入。若无法调用真实模型，必须显式输出规则降级与未核实状态，不能宣布端到端完成。
