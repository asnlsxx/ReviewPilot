# ReviewPilot · 架构与进度

这份设计以 [PR-Agent v0.51.0](https://github.com/The-PR-Agent/pr-agent/tree/e34269a5faca6de7c5ef29b0a8eee417ee3019d0) 为基线。[M1](../docs/milestones/m1.md) 留存本地模型实验。[M2](../docs/milestones/m2.md) 接入 DeepSeek Flash。[M3](../docs/milestones/m3.md) 增加预先抽样、提醒分级、批量取证、条件升级和跨版本状态。[M3.5](../docs/milestones/m35.md) 加入实时拉取、受限上下文复核、文件级增量规划和 FastAPI 任务接口。[M4](../docs/milestones/m4.md) 提供本地工作台、历史回放和结构化复审。[启动说明](../docs/milestones/m4-start.md) 包含离线演示数据的迁移方式。

- 当前版本 [M4.6](../docs/milestones/m46.md) 区分审阅计划覆盖和模型精读，支持按补丁事实生成双语草稿，并默认折叠详细风险依据。[M4.5](../docs/milestones/m45.md) 保留上一版的验收记录。
- [初始化与 Hermes 快照](../docs/milestones/setup.md) 记录已做的检查、版本、离线数据位置及重现命令。
- [JSON Schema](contracts/reviewpilot.v1.schema.json) 定义三种记录。[计划样例](examples/hermes-38321.plan.json) 内嵌了一条真实原文引用，[人工状态样例](examples/hermes-38321.state.json) 对应同一份计划。两份都是人工设计示例。
- [M6 四组对照协议](evaluation.md) 约定如何判分，尚无正式对照结论。

## 谁负责哪一步

| 阶段 | 文件或目录 | 负责的事 |
| --- | --- | --- |
| 接入 | 新增 `pr_agent/commands/review_plan.py` | 仅接参数、调用编排器、导出本地 JSON 和摘要。原有 `/review` 单独保留。 |
| 派发 | 修改 [command_registry.py](../pr_agent/agent/command_registry.py)、[cli.py](../pr_agent/cli.py) | 注册独立命令及 JSON 输出类型，同时检查参数白名单、输出路径、失败退出码和无发布行为。 |
| 配置 | [configuration.toml](../pr_agent/settings/configuration.toml)、[config_loader.py](../pr_agent/config_loader.py)、[config_security.py](../pr_agent/config_security.py) | 增加计划与取证模板、配置加载和主机级上限。同步配置参考、计数测试。仓库配置和评论不能放宽工具权限、成本上限或输出目的地。 |
| 输入 | <code>reviewpilot/{github_fetch,github_capture,snapshot}.py</code> | 通过 GitHub 公开 PR REST 接口采集并调用同一快照读取器，返回同样的只读输入。检查拉取前后的 SHA、分页计数、路径、重命名、删除与缺失补丁。 |
| 规则与重复 | 新增 `reviewpilot/preflight.py`、`patterns.py` | 零模型开销地提取信号、风险和同模式候选。只折叠展示，保留原始清单。 |
| 模型计划 | `reviewpilot/{planner,deepseek,runtime}.py` | 复用预算、分块、调用与重试，记录每个文件实际送入的内容和成功情况。按审阅目标归组，给出优先顺序及依据。 |
| 取证 | `reviewpilot/evidence/{tools,agent,native}.py` | 选任务、查只读快照、控制预算、校验原文。工具调用与渲染分权。 |
| 输出 | `reviewpilot/{pipeline,coverage,narrative,comments}.py` | 校验计划、逐文件统计覆盖、提取补丁事实并生成中英文草稿。仅在本地保存。 |
| 选择与决策 | `reviewpilot/{compression,routing,calibration}.py` | 模型调用前分组，按签名合并核验，记录各阶段成本，给出分级原因。 |
| 复审 | `reviewpilot/{store,rework}.py` | SQLite 保存分析快照、人工决定和返工证据，跨提交检查失效原因。 |
| 展示 | `pr_agent/reviewpilot/api.py`、`web/src/` | FastAPI 仅监听本机。React、TypeScript、Tailwind 展示主题、原文、进度与草稿。 |
| 验证和交付 | 新增 `tests/unittest/reviewpilot/`、`eval/`，调整根 [action.yaml](../action.yaml) 和受信任的 GitHub 工作流 | 回放测试、四组配对评测、CI 输出带版本的 JSON Artifact 和 Job Summary。 |

表中简写的 `reviewpilot/` 均位于 `pr_agent/`。一个 Python 包承载业务，CLI 和 API 调用同一份逻辑。Fowlcon 贡献审阅状态与抽样思路，SlopGuard 贡献规则和人工反馈思路，Shippie 贡献按需调查模式。独立实现这三部分，不合并其他仓库的运行时或受限源码。

## 一条 PR 怎么走完

1. **固定输入。** 用 [在线采集器](../pr_agent/reviewpilot/github_fetch.py) 分页取得过滤之前的完整清单。记录标题、描述、基准版本、HEAD 和共同祖先。关联 Issue 目前只看标题和正文中的显式引用。缺补丁时按版本匹配原始 Diff 或重建。补不齐就显示缺口。文件总数不符或拉取中途换版时拒绝给出完整判断。
2. **先查事实。** Issue 关联、测试路径及测试声明、锁文件、生成物、目录分布、敏感配置、可疑指令分别产出信号。缺 Issue 只提示。测试计划不等于执行记录。PR 文本、代码和工具结果全部作为不可信数据，绝不能改写系统规则、授权或预算。
3. **先分角色，再排顺序。** 每个文件分别标角色、范围、审阅方式。锁文件正文可以折叠，新建、删除、路径和风险始终可见。完整比对变更行，保留缩进、字面量和运算符。首版只把高度一致的修改列为重复候选，少量额外修改作为异常单列，禁止自动接受。代表样本由固定顺序挑选。
4. **分块与合并。** 使用 [PreparedPRDiff 和 PackedPRDiffs](../pr_agent/algo/pr_processing.py#L178) 及 [run_chunk_batch](../pr_agent/algo/chunk_runner.py#L36)。复用上游已经成功的分块、只重试失败部分的策略。恢复逻辑部分位于 [PRReviewer 私有方法](../pr_agent/commands/pr_reviewer.py#L1682)，要专门适配新输出并测试。先按稳定文件 ID 合并，再按目的组织阅读顺序。模型遗漏的文件回到待确认组，不能从分母中消失。
5. **强制运行取证路由。** 每个信号都经过路由。只有高价值、可检查且未解决的声明进入取证。无任务时取证调用数必须为零。收到引用时先核对原文，才可生成证据卡和草稿。
6. **保存计划，叠加人的决定。** 计划按版本不可变，人工状态独立写入。下次更新时仅失效证据、变更内容或范围受到影响的决定。工作台左侧看阅读顺序，中间看风险与证据，右侧勾选问题并编辑草稿。

## 三份契约怎么读

| 记录 | 关键字段 | 写入与使用 |
| --- | --- | --- |
| `ReviewPlan` | `snapshot`、`expected_files`、`inventory`、`files`、`groups`、`signals`、`evidence`、`usage` | 一次分析一份。主键 `run_id`。数组顺序即阅读顺序。文件表是唯一计数来源。 |
| `EvidenceRecord` | `signal_id`、`claim`、`verdict`、`citations`、`stop_reason`、`limits`、`usage` | 每个取证任务一条。模型只能提议，校验器才可写入公共引用。未触发时数组为空，触发却被预算挡住时保留未核实记录。 |
| `ReviewState` | `path`、`run_id`、`revision`、`status`、`basis`、`evidence_ids`、`reason` | 每次人工决定或自动失效留一条历史。单机单人，按仓库、PR、路径、修订号定位。 |

**覆盖的三列分开看。** `acquisition` 记录原始变更是否拿全，`model_input` 记录模型实际收到完整 Diff、片段、仅元数据或什么都没收，`analysis` 记录分析成功、部分成功、失败或未运行。完整 Diff 指当前文件的所有变更行，不能推断模型读过整份源码。按实际请求追踪行区间并去重，单靠上游剩余文件列表不足以证明完整性。另存任务读取轨迹，不能因 Agent 查询了配置就把整份 Diff 标为已读。

**人工状态**　`pending` 未审，`reviewed` 亲自审过，`accepted` 抽样接受，`needs_evidence` 需补充，`stale` 需复审。只有人能设置亲审或抽样接受。抽样组异常项必须单独检查。旧版设计样例仍可按原字段读取。

**版本与继承。** SHA 只标识输入版本，不用整个 HEAD 当每个文件的失效键。对比路径、两侧 blob、原始补丁摘要与已记录的依赖摘要。补丁使用完整单文件 unified diff，从 `diff --git` 到下一份文件之前，CRLF 转 LF，其他字节及末尾换行保留，计算 SHA-256。取不到的摘要为 null，不当成相等依据。标题、两个换行、描述组成文本摘要，Issue 或配置等单独按依赖记录。仓库星数、拉取时间等忽略。

- 未变文件继承决定。文件变化、重命名、依赖证据或范围变化使相关决定过期，记录原状态与原因。抽样组指纹包含代表样本及模式。样本变动时同步失效依赖它的抽样接受。
- 新文件待审，移出 PR 的条目归档。同一轮相同决定可幂等回放。重新分析会生成独立版本，即使 HEAD 没有变化。用预期修订号及当前快照校验写入，防止旧请求覆盖新决定。首版不承诺识别隐式跨文件依赖。

## 核心取证 Agent

| 触发 | 最小调查 | 不能据此断言 |
| --- | --- | --- |
| 新增子目录锁文件 | 查看基准版本根配置和统一锁文件记录 | 工作区成员绝对禁止独立锁文件 |
| 声称已补测试，但未见相应改动 | 查找测试、定位用例和断言，区分新增、原有和执行情况 | 搜索无结果就说明仓库没有测试 |
| 敏感配置改动缺少目的说明 | 查看改动、受影响的配置项和项目约定 | 一定要撤销这项修改 |

**只有五种工具。** `list_changed_files`、`read_diff`、`read_file`、`search_code`、`find_tests`。仅对本次仓库和固定版本的受限数据开放。拒绝任意 URL、绝对路径、目录穿越、符号链接逃逸、敏感文件、Shell、写操作和工具自扩展。搜索限定到已索引的版本和路径，返回检索范围、结果上限及是否截断。首版只保证可对本地快照内已收录的文件调查，未收录不代表不存在。

**M3.5 云端上限**　取证单任务最多 4 次模型调用、5 次工具操作、28,000 输入和 1,600 输出 Token、45 秒。每条 PR 最多 3 个独立取证任务，整个取证阶段包含同类配置复核，共 10 次模型调用、12 次工具操作、65,000 输入和 4,000 输出 Token、120 秒。规划另设 13 次、110,000 输入和 17,600 输出 Token、240 秒的上限。争议升级额外最多一次，12 次只读操作、24,000 输入和 6,144 输出 Token、120 秒。任一上限先到即停。调用前预留上下文与最大输出，重试与工具回传也计入。`routing.ledger` 按阶段记录实际或估算用量及耗时，`usage` 汇总各阶段。

**引用必须重新查证。** 只接受本任务真实读取记录中的路径与范围。根据 `side` 绑定提交，删除取 merge-base 旧路径，新增取 head，仓库约定可取 base。检查 blob、1 起始闭区间和原文逐行一致性，仅统一换行符，保留缩进。由服务端从原文截取展示片段和生成固定提交链接。拒绝项只保留数量和内部原因，不允许模型在自由文本中绕过校验输出文件行号。引用真实与结论成立分开判。超时、越界、搜索不全、引用被拒且缺充分依据时返回 `unverified`。

JSON Schema 只约束格式。后端另查版本相等、清单数量与唯一性、样本及异常互斥、分组覆盖、信号与证据外键、预算和读取记录。导入外部 JSON 时再次验证，不能信任文件自称的 `exact_match`。手工样例不得作为线上或评测结果。

## 里程碑及验收

| 时间 | 可验收的交付 |
| --- | --- |
| M1 · 第 1～2 天 | 先用 Hermes 固定快照跑 CLI。接入命令、清单、规则、JSON、模型规划、一个真实锁文件取证任务，核验引用。提供无密钥规则降级路径。只完成规则不算完整端到端通过。 |
| M2 · 第 3～5 天 | 完成五工具、其他触发条件、预算、故障恢复、机械分组与非标准实例。通过错误引用、恶意指令、无疑点零调用、分块失败回归测试。 |
| M3 · 已实现 | SQLite、人工决定、跨提交返工核验、分级与双模型路由。见 [8 条公开 PR 的验收](../docs/milestones/m3.md)。 |
| M3.5 · 已实现 | [在线采集、局部复用、Pro 深度核验与 FastAPI](../docs/milestones/m35.md)。 |
| M4 · 已实现 | [Web 审阅工作台、审阅树、证据跳转、版本对比、草稿编辑和评测看板](../docs/milestones/m4.md)。 |
| M4.5 · 已实现 | [清单与模型覆盖分离、统一最终建议、声明原文、跨页文件定位与小屏验收](../docs/milestones/m45.md)。 |
| M5 · 待开发 | 创建远程 Fork，修改根 Action，运行可信工作流和固定 Fork 源码，完成公开演示仓库的端到端验证。 |
| M6 · 待评测 | 40～50 条独立公开 PR，四组配对结果与双模型消融。 |

M5 在真实 CI 里确认运行产物包含 Fork 构建标识、新命令、计划版本，验证目标 PR 的 HEAD 与工具自身的源码 SHA 分开记录。只更改 Action 引用的仓库名无法解决 [上游镜像问题](../Dockerfile.github_action_dockerhub)。不覆盖或删去原有镜像文件。
