# ReviewPilot

[English](README.md) · **简体中文**

**一个 PR 改了上百个文件，先看哪几个？** ReviewPilot 把重复修改归到一起，把夹在其中的异常改动留给你亲审。作者再次推送后，你可以接着上次的进度看，只复查受影响的文件。

**[在线体验工作台 ↗](https://asnlsxx.github.io/ReviewPilot/)**　·　**[查看 GitHub Actions 实际审阅评论 ↗](https://github.com/asnlsxx/reviewpilot-demo/pull/1#issuecomment-7997843087)**　·　[打开评测看板](https://asnlsxx.github.io/ReviewPilot/#benchmark)

[![Goose 的 108 个改动文件中，左侧审阅树标出偏离文件，中间展示类型变化，右侧可展开源码证据。](design/images/workbench.png)](https://asnlsxx.github.io/ReviewPilot/#review/goose/1)

## 从一次真实审阅开始

- **[Goose · 108 个文件](https://asnlsxx.github.io/ReviewPilot/#review/goose/1)**　批量清理 React 导入时，混入了一处参数类型变动。先看 `ChevronDown.tsx`，再亲审代表文件 `AgentHeader.tsx`，就能批量接受同类改动。偏离文件仍需单独审阅。
- **[Parcel Relay · 两次提交](https://asnlsxx.github.io/ReviewPilot/#compare/parcel/2)**　第一次缺少回归测试，第二次补上两条断言。[同一条 GitHub 评论](https://github.com/asnlsxx/reviewpilot-demo/pull/1)记录了复审结果。还可以对照[一条测试齐全的小修复](https://github.com/asnlsxx/reviewpilot-demo/pull/2)。
- **[Django](https://asnlsxx.github.io/ReviewPilot/#compare/django/2)** 看哪些文件沿用了上轮结论，**[AutoGPT](https://asnlsxx.github.io/ReviewPilot/#review/autogpt/1)** 对照作者原话和实际改动，**[Hermes](https://asnlsxx.github.io/ReviewPilot/#review/hermes/1)** 从锁文件证据生成可编辑的中英双语评论。

在线版回放五个公开案例的精选 Diff 和历史取证结果，无需账号或密钥。审阅进度只保存在当前浏览器，可随时重置。

## 工作原理

![从固定提交读取补丁，生成阅读计划，通过只读工具核对证据，再按文件保留审阅进度。](design/images/review-flow.zh-CN.svg)

ReviewPilot 基于 [PR-Agent](https://github.com/The-PR-Agent/pr-agent) 开发，新增的 `/review_plan` 与原有 `/review` 独立运行。Flash 规划阅读顺序，按需调用受限的只读工具。对有争议的文件，你可以手动请 Pro 复核。每条代码引文都要回到对应提交逐字核对，是否接受改动由你决定。

## 三轮评测告诉我们什么

**三轮共 100 条公开 PR，样本互不重叠。** 每轮使用一批新样本，版本之间只在同一批快照上比较。

| 评测 | 要回答的问题 | 结果 |
| --- | --- | --- |
| V1 · 50 条 | 第二次审阅省多少？ | 8 组跨提交复审相比全量重算，Token 总量减少 **58.02%**。继承 50 份审阅决定，**0 次错继承**。 |
| V2 · 20 条 | 重复改动能放心抽样吗？ | **90/368** 个文件可由代表样本覆盖，22 个已标注偏离全部保留。大部分收益集中在一条 PR。 |
| V2.1 · 30 条 | 少看了多少文件，又错跳了多少？ | 8 条批量改动中可少精读 **113/405 个文件（27.90%）**，**26/26 个偏离全部保留**。另有 2 个文件被错误建议跳过，Flash 直出为 95 个。 |
| V2.1 · 同轮 | 会给正常 PR 添多少麻烦？ | **1/8** 收到无依据的返工要求，**0** 次红灯。Flash 直出为 **4/8** 和 **4** 次红灯。本轮结构化引文 **39/39 逐字原位匹配**。 |

在 4 个争议案例里，只用 Flash 判对 4 个，自动升级 Pro 判对 2 个。我们据此把 Pro 改成按需手动复核，把产品重心放在帮人安排审阅。V2.1 保留的 26 个偏离中，仅 3 个被明确识别。它只命中 1/8 的测试缺口，6 个范围与契约问题均未完整命中。39 条引文中有 12 条能独立支撑完整结论。**绿灯表示可以开始审阅，合并前仍需人工判断。**

[评测方法、失败案例与离线复算](docs/evaluation/README.zh-CN.md) · [演示 PR 的运行记录](docs/actions/results.md)

## 本地启动

准备好 Git、[uv](https://docs.astral.sh/uv/) 和带 npm 的 Node.js 22.14 及以上版本。

```sh
git clone https://github.com/asnlsxx/ReviewPilot.git
cd ReviewPilot
uv sync --locked --python 3.12
```

**Windows** 运行 `.\start-reviewpilot.cmd`。**macOS 或 Linux** 运行以下命令。

```sh
npm ci --prefix web
npm run build --prefix web
uv run --locked python -m uvicorn pr_agent.reviewpilot.api:app --host 127.0.0.1 --port 8765 --workers 1
```

打开[本地工作台](http://127.0.0.1:8765)，仅供本机访问。要分析新的公开 PR，请在启动前设置环境变量 `DEEPSEEK_API_KEY`。可选配只读 `GITHUB_TOKEN` 提高拉取额度。在线推理会将选中的 PR 内容发送至 DeepSeek。仅需规则体检时，可在 CLI 中使用 `--rules-only` 跳过推理。

**接入 GitHub Actions**　[复制工作流](docs/actions/reviewpilot.yml)，将审核过的完整提交号设为仓库变量 `REVIEWPILOT_SHA`，把 `DEEPSEEK_API_KEY` 存为 Actions Secret。示例仅处理仓库所有者在本仓库发起的 PR。[接入说明、权限边界与审阅记录导入 →](docs/actions/README.md)

[MIT 许可](LICENSE) · [上游历史与设计来源](docs/PROVENANCE.md) · [演示案例版权声明](web/showcase/THIRD_PARTY_NOTICES.txt)
