import { useEffect, useState, type ReactNode } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  ChartColumn,
  CheckCheck,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  CircleDashed,
  CircleMinus,
  ClipboardCheck,
  Coins,
  ExternalLink,
  FileMinus2,
  FilePenLine,
  FilePlus2,
  Files,
  GitCommitHorizontal,
  GitCompareArrows,
  LoaderCircle,
  ListChecks,
  RotateCcw,
  ShieldCheck,
  Zap,
} from 'lucide-react'
import { CitationRow } from './Evidence'
import { FileIcon, Verdict } from './shared'
import {
  api,
  fileURL,
  jobPath,
  num,
  repoURL,
  scopes,
  spent,
  statusNames,
  tokens,
  type Benchmark,
  type Comparison,
  type Job,
  type Plan,
  type RequestRow,
  type Tab,
} from './types'
import './compare.css'

type Open = (j: Job, target?: Tab, path?: string) => void
type FileLink = (path: string, primary?: boolean) => ReactNode

function GitHubLink({ href, label }: { href: string; label: string }) {
  const name = '在 GitHub 查看 ' + label
  return (
    <a className="cmp-external" href={href} title={name} aria-label={name} target="_blank" rel="noreferrer">
      <ExternalLink size={13} />
    </a>
  )
}

// Both screens only consume saved artifacts. Switching to a historical version never runs a new analysis.
function useRecord<T>(url: string | null) {
  const [record, setRecord] = useState<{ url: string; data?: T; error?: string }>()
  const [attempt, retry] = useState(0)
  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    api<T>(url, undefined, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setRecord({ url, data })
      })
      .catch((e: Error) => {
        if (!controller.signal.aborted) setRecord({ url, error: e.message })
      })
    return () => controller.abort()
  }, [url, attempt])
  const current = record?.url === url ? record : undefined
  const fallback = (
    <div className="cmp-load" role="status">
      {current?.error ? (
        <>
          {current.error}
          <button
            className="btn white"
            onClick={() => {
              setRecord(undefined)
              retry((n) => n + 1)
            }}
          >
            重试
          </button>
        </>
      ) : (
        <>
          <LoaderCircle className="spin" size={18} />
          载入审阅记录…
        </>
      )}
    </div>
  )
  return { data: current?.data, fallback }
}

export function Compare({
  job,
  plan,
  versions,
  open,
  back,
}: {
  job: Job
  plan: Plan
  versions: Job[]
  open: Open
  back: () => void
}) {
  const target = plan.iteration.previous_head_sha
    ? job
    : versions
        .filter((j) => j.version > job.version && j.head_sha !== job.head_sha)
        .sort((a, b) => a.version - b.version)[0]
  const load = useRecord<Plan>(target && target.id !== job.id ? jobPath(target.id) + '/plan' : null)
  const current = target?.id === job.id ? plan : load.data
  return (
    <section data-testid="comparison" className="cmp-scroll">
      {!target || (current && !current.iteration.previous_head_sha) ? (
        <div className="panel cmp-placeholder">
          <GitCompareArrows size={28} className="violet" />
          <h2>还没有可对比的提交</h2>
          <p>作者推送新提交后，再分析同一条 PR，即可查看文件变化和返工结果。</p>
          <button className="btn white" onClick={back}>
            <ArrowLeft size={15} />
            返回工作台
          </button>
        </div>
      ) : !current ? (
        load.fallback
      ) : (
        <Revision
          key={target.id}
          plan={current}
          job={target}
          versions={versions}
          open={open}
          back={target.id === job.id ? back : () => open(target)}
        />
      )}
    </section>
  )
}

function Revision({
  job,
  plan,
  versions,
  open,
  back,
}: {
  job: Job
  plan: Plan
  versions: Job[]
  open: Open
  back: () => void
}) {
  const { changes, previous_head_sha: before } = plan.iteration
  const previous = versions.find((j) => j.head_sha === before && j.version < job.version)
  const beforeCount = changes.unchanged.length + changes.modified.length + changes.removed.length
  const end = plan.snapshot.head_sha
  const files = new Map(plan.files.map((f) => [f.path, f]))
  const removed = new Set(changes.removed)
  // A file removed from the PR still has a reviewable patch in the previous snapshot.
  const fileLink: FileLink = (path, primary = false) => {
    const file = files.get(path)
    if (!file && (!removed.has(path) || !before)) return <code>{path}</code>
    const target = file ? job : previous
    const href = file
      ? fileURL(plan, file)
      : repoURL(plan) + '/blob/' + before + '/' + path.split('/').map(encodeURIComponent).join('/')
    return (
      <span className="cmp-link">
        {target ? (
          <button
            className="cmp-local"
            title={'在 V' + target.version + ' 工作台查看 ' + path}
            data-testid={primary ? 'compare-file' : undefined}
            data-path={path}
            onClick={() => open(target, 'review', path)}
          >
            <code>{path}</code>
          </button>
        ) : (
          <code>{path}</code>
        )}
        <GitHubLink href={href} label={path} />
      </span>
    )
  }
  return (
    <div className="cmp-layout">
      <div className="panel cmp-steps">
        <div className="cmp-pair">
          <button
            className="cmp-commit"
            disabled={!previous}
            onClick={() => previous && open(previous)}
            title="查看上一版审阅"
          >
            <GitCommitHorizontal size={17} />
            {previous ? 'V' + previous.version : '上一版'} <code>{before?.slice(0, 8)}</code>
          </button>
          <ArrowRight size={16} className="muted" />
          <button className="cmp-commit cmp-selected" onClick={back} title="查看本版审阅">
            <GitCommitHorizontal size={17} />V{job.version} <code>{end.slice(0, 8)}</code>
          </button>
          <span className="cmp-size">
            {beforeCount} → {plan.files.length} 个文件
          </span>
        </div>
        <div className="cmp-actions">
          <a href={repoURL(plan) + '/compare/' + before + '..' + end} target="_blank" rel="noreferrer">
            GitHub 对比 <ExternalLink size={13} />
          </a>
          <button className="btn primary" onClick={back}>
            审阅 V{job.version}
            <ArrowRight size={15} />
          </button>
        </div>
      </div>
      <div className="cmp-columns">
        <FileDelta plan={plan} job={job} fileLink={fileLink} />
        <div className="cmp-stack">
          <UsagePanel plan={plan} job={job} fileLink={fileLink} />
          <Checks plan={plan} job={job} fileLink={fileLink} />
        </div>
      </div>
    </div>
  )
}

type RevisionPanel = { plan: Plan; job: Job; fileLink: FileLink }

function FileDelta({ plan, job, fileLink }: RevisionPanel) {
  const { changes, states, new_scope } = plan.iteration
  const status = new Map(states.map((s) => [s.path, s]))
  const inherited = new Set(changes.inherited)
  const stale = new Set(changes.stale)
  const added = new Set(changes.added)
  const unchanged = new Set(changes.unchanged)
  const flagged = new Set(new_scope)
  const reused = new Set(Object.keys(plan.compression.incremental?.origins ?? {}))
  const submitted = new Set(plan.compression.incremental?.submitted_files)
  // An unchanged patch may still be stale if the evidence or the representative has changed.
  const groups = [
    ['需复审', changes.stale, RotateCcw, 'amber'],
    ['新增文件', changes.added.filter((p) => !stale.has(p)), FilePlus2, 'violet'],
    ['已修改', changes.modified.filter((p) => !stale.has(p)), FilePenLine, 'amber'],
    ['继承人工决定', changes.inherited, CheckCheck, 'green'],
    ['已移出 PR', changes.removed, FileMinus2, 'red'],
    ['其余未变文件', changes.unchanged.filter((p) => !inherited.has(p) && !stale.has(p)), Files, 'muted'],
  ] as const

  return (
    <section className="panel cmp-card">
      <h2 className="cmp-heading">
        <GitCompareArrows size={17} />
        文件变化
        <span className="cmp-aside">
          共 {plan.files.length} 个文件 · {unchanged.size} 个未变
        </span>
      </h2>
      <div className="cmp-stats">
        {(
          [
            [inherited.size, '继承决定', 'green'],
            [stale.size, '需复审', 'amber'],
            [added.size, '新增文件', 'violet'],
            [changes.removed.length, '已移除', 'muted'],
          ] as const
        ).map(([count, label, tone]) => (
          <div key={label}>
            <b className={tone}>{count}</b>
            {label}
          </div>
        ))}
      </div>
      {new_scope.length > 0 && (
        <div className="cmp-warning">
          <CircleAlert size={15} />
          <div>
            <b>新增 {new_scope.length} 处疑似范围外改动</b>
            {new_scope.map((path) => (
              <div key={path}>{fileLink(path)}</div>
            ))}
          </div>
        </div>
      )}
      {groups.map(
        ([label, paths, Icon, tone]) =>
          paths.length > 0 && (
            <details className="cmp-group" key={label} open={label !== '其余未变文件' && paths.length <= 10}>
              <summary>
                <ChevronRight size={14} className="cmp-expand" />
                <Icon size={15} className={tone} />
                {label}
                <span className="cmp-count">{paths.length}</span>
              </summary>
              {paths.map((path) => {
                const state = status.get(path)
                return (
                  <div key={path} className="cmp-file">
                    <FileIcon path={path} />
                    <div className="cmp-path">
                      {fileLink(path, true)}
                      {flagged.has(path) && <span className="amber">疑似范围外</span>}
                      {stale.has(path) && (
                        <p>
                          {unchanged.has(path)
                            ? '补丁未变 · '
                            : added.has(path)
                              ? '新增路径 · '
                              : '文件变动 · '}
                          {state?.reason}
                        </p>
                      )}
                    </div>
                    <div className="cmp-file-tags">
                      {reused.has(path) ? (
                        <span className="violet">模型复用</span>
                      ) : submitted.has(path) ? (
                        <span>重新规划</span>
                      ) : null}
                      {state && <span title={state.reason}>{statusNames[state.status]}</span>}
                    </div>
                  </div>
                )
              })}
            </details>
          ),
      )}
      <p className="cmp-note">
        {inherited.size} 个未变文件沿用了上轮审阅决定。
        {job.preset ? '本例的上轮人工决定来自模拟审阅。' : ''}
      </p>
    </section>
  )
}

function Bars({ result }: { result: Comparison }) {
  const max = Math.max(result.full_tokens, result.incremental_tokens, 1)
  return (
    <div className="cmp-bars">
      {(
        [
          ['全量重规划', result.full_tokens],
          ['增量规划', result.incremental_tokens],
        ] as const
      ).map(([label, n]) => (
        <div key={label}>
          <span>{label}</span>
          <div className="cmp-track">
            <i style={{ width: (n / max) * 100 + '%' }} />
          </div>
          <b>{num(n)}</b>
        </div>
      ))}
    </div>
  )
}

function UsagePanel({ plan, job, fileLink }: RevisionPanel) {
  const result = job.comparison
  const incremental = plan.compression.incremental
  const reused = result?.reused.length ?? Object.keys(incremental?.origins ?? {}).length
  const sent = result?.submitted.length ?? incremental?.submitted_files.length
  return (
    <section className="panel cmp-card">
      <h2 className="cmp-heading">
        <Zap size={17} />
        规划成本
        <span className="cmp-aside">{result ? '同一提交实测' : '本次用量'} · Token</span>
      </h2>
      <div className="cmp-usage">
        <div className="cmp-hero">
          <div>
            <b className="violet">
              {reused}
              <small> / {plan.files.length}</small>
            </b>
            <span>模型复用文件{sent !== undefined ? ' · 本次发送 ' + sent + ' 个' : ''}</span>
          </div>
          {result ? (
            <div>
              <b className={result.saved_percent >= 0 ? 'green' : 'amber'}>
                {Math.abs(result.saved_percent).toFixed(2)}%
              </b>
              <span>Token {result.saved_percent >= 0 ? '节省' : '增加'}</span>
            </div>
          ) : (
            <div>
              <b>{num(tokens(plan.usage))}</b>
              <span>{plan.usage.metering === 'reported' ? '实测' : '估算'} Token</span>
            </div>
          )}
        </div>
        {result ? (
          <Bars result={result} />
        ) : (
          <p className="cmp-caption">未运行同版本全量对照，不估算节省比例。</p>
        )}
      </div>
      {result && (
        <div className="cmp-note">
          {result.scope_differences.length ? (
            <>
              <div className="cmp-inline">
                <CircleAlert size={14} className="amber" />
                <strong>{result.scope_differences.length} 处范围分类差异</strong>
              </div>
              {result.scope_differences.map((d) => (
                <div key={d.path}>
                  {fileLink(d.path)}
                  <div>增量 · {scopes[d.incremental]}　全量 · {scopes[d.full]}</div>
                </div>
              ))}
            </>
          ) : (
            <span className="cmp-inline">
              <CircleCheck size={14} className="green" />
              全量与增量的范围分类一致
            </span>
          )}
        </div>
      )}
    </section>
  )
}

const requestNames = { add_test: '补充测试', remove_change: '撤回改动', change_text: '补充指定文本' }
const outcomes: Record<string, string> = {
  resolved: '已解决',
  partial: '部分解决',
  unresolved: '未解决',
  open: '待下轮核验',
}

function RequestCheck({ job, row, fileLink }: { job: Job; row: RequestRow; fileLink: FileLink }) {
  const proof = row.inventory_proof
  const Icon = row.status === 'resolved' ? CircleCheck : row.status === 'open' ? CircleDashed : CircleMinus
  return (
    <div className="cmp-check">
      <div className="cmp-inline">
        <strong>{requestNames[row.kind]}</strong>
        <span
          className={
            'cmp-inline ' +
            (row.status === 'resolved' ? 'green' : row.status === 'unresolved' ? 'red' : 'amber')
          }
        >
          <Icon size={14} />
          {outcomes[row.status] ?? '未核验'}
        </span>
      </div>
      {fileLink(row.path)}
      {row.test_path && row.test_path !== row.path && <div>测试 · {fileLink(row.test_path)}</div>}
      {row.contains && <code>目标 · {row.contains}</code>}
      <p>{row.reason}</p>
      {proof && (
        <details className="cmp-proof">
          <summary>
            <ShieldCheck size={14} />
            完整清单已核验 · {proof.expected_files} 个文件
            <ChevronRight size={14} className="cmp-expand" />
          </summary>
          <code>未出现 · {proof.absent_path}</code>
          <code>Commit · {proof.commit_sha}</code>
          <code>SHA-256 · {proof.inventory_sha256}</code>
        </details>
      )}
      {row.citations
        .filter((c) => c.verification === 'exact_match')
        .map((c, i) => (
          <CitationRow key={i} job={job} cite={c} />
        ))}
    </div>
  )
}

function Checks({ plan, job, fileLink }: RevisionPanel) {
  const current = plan.iteration.requests.filter((r) => r.status === 'open')
  const previous = plan.iteration.requests.filter((r) => r.status !== 'open')
  const resolved = previous.filter((r) => r.status === 'resolved').length
  return (
    <section className="panel cmp-card">
      <h2 className="cmp-heading">
        <ClipboardCheck size={17} />
        上轮返工核验
        {previous.length > 0 && (
          <span className="cmp-aside">
            {resolved} / {previous.length} 已解决
          </span>
        )}
      </h2>
      {previous.length === 0 && <p className="cmp-caption cmp-pad">上一轮没有确认的返工项。</p>}
      {previous.map((r) => (
        <RequestCheck key={r.id} job={job} row={r} fileLink={fileLink} />
      ))}
      {current.length > 0 && <p className="cmp-note">本轮新增 {current.length} 项，等待下次提交后核验。</p>}
    </section>
  )
}

export function BenchmarkView({ jobs, open }: { jobs: Job[]; open: Open }) {
  const { data, fallback } = useRecord<Benchmark>('/benchmark')
  return (
    <main className="cmp-scroll cmp-benchmark">
      <div className="cmp-layout">
        <div className="cmp-title">
          <h1>
            <ChartColumn size={21} className="violet" />
            评测看板
          </h1>
          {data && (
            <span>
              {data.pull_requests} 条公开 PR　/　{data.recorded_runs} 次分析
            </span>
          )}
        </div>
        {data ? <BenchResults data={data} jobs={jobs} open={open} /> : fallback}
      </div>
    </main>
  )
}

type BenchmarkRecord = Benchmark['records'][string]
const runNames = {
  standard: '常规审阅',
  v1: 'V1 · 首次审阅',
  v2: 'V2 · 增量复审',
  full: 'V2 · 全量对照',
  missing: '模拟补丁缺失',
}
const reviewNotes = [
  {
    key: 'hermes',
    title: '建议过强',
    note: '两份锁文件同时存在，无法据此断定必须删除其中一份。草稿改为询问独立安装意图。',
  },
  {
    key: 'python-sdk',
    title: '引文不相关',
    note: '首次检索匹配到注释。调整排序后找到日志测试，仍无法证明初始化顺序。复测用量另计。',
  },
]

function runKind(key: string) {
  if (key.endsWith('-v1')) return 'v1'
  if (key.endsWith('-v2')) return 'v2'
  if (key.endsWith('-full')) return 'full'
  if (key.endsWith('-missing')) return 'missing'
  return 'standard'
}

function PullRequestLink({
  record,
  job,
  open,
  table = false,
}: {
  record: BenchmarkRecord
  job?: Job
  open: Open
  table?: boolean
}) {
  const label = record.repo + ' #' + record.pr
  const href = 'https://github.com/' + record.repo + '/pull/' + record.pr
  return (
    <span className="cmp-link">
      {job ? (
        <>
          <button
            className="cmp-local"
            data-testid={table ? 'benchmark-open' : 'benchmark-case'}
            title={'在工作台查看 ' + label + ' · V' + job.version}
            onClick={() => open(job, 'review')}
          >
            {label}
          </button>
          <GitHubLink href={href} label={label} />
        </>
      ) : (
        <a className="cmp-github" href={href} target="_blank" rel="noreferrer" title="在 GitHub 查看 PR">
          {label} <ExternalLink size={13} />
        </a>
      )}
    </span>
  )
}

function BenchResults({ data, jobs, open }: { data: Benchmark; jobs: Job[]; open: Open }) {
  const byId = new Map(jobs.map((j) => [j.id, j]))
  const findJob = (record: BenchmarkRecord) => (record.job_id ? byId.get(record.job_id) : undefined)
  const notes = reviewNotes.filter(({ key }) => data.records[key])
  const ledger = Object.entries(data.ledger)
  const total = ledger.reduce((sum, [, u]) => sum + tokens(u), 0)
  const comparisons = Object.entries(data.comparisons).sort(([, a], [, b]) => b.full_tokens - a.full_tokens)
  return (
    <>
      <div className="cmp-columns">
        <section className="panel cmp-card">
          <h2 className="cmp-heading">
            <GitCompareArrows size={17} />
            同一提交的全量与增量对照
            <span className="cmp-aside">输入 + 输出 Token</span>
          </h2>
          {comparisons.map(([key, result]) => {
            const record = data.records[key + '-v2'] ?? data.records[key + '-full']
            if (!record) return null
            const job = findJob(record)
            return (
              <div className="cmp-run" key={key}>
                <div className="cmp-inline">
                  <PullRequestLink record={record} job={job} open={open} />
                  <strong className={result.saved_percent >= 0 ? 'green' : 'amber'}>
                    {result.saved_percent >= 0 ? '节省' : '增加'} {Math.abs(result.saved_percent).toFixed(2)}%
                  </strong>
                </div>
                <div className="cmp-inline cmp-caption">
                  <span>
                    复用 {result.reused.length} 个文件 · 发送 {result.submitted.length} 个文件 ·{' '}
                    {result.scope_differences.length} 处分类差异
                  </span>
                  {job && job.version > 1 && (
                    <button className="cmp-compare" onClick={() => open(job, 'compare')}>
                      版本对比 <ArrowRight size={13} />
                    </button>
                  )}
                </div>
                <Bars result={result} />
              </div>
            )
          })}
          <p className="cmp-note">
            每组使用同一提交和相同的上轮审阅决定。条形长度仅在组内比较，节省比例只代表本次运行。
          </p>
        </section>
        <div className="cmp-stack">
          <section className="panel cmp-card">
            <h2 className="cmp-heading">
              <Coins size={17} />
              模型账单<span className="cmp-aside">共 {num(total)} Token</span>
            </h2>
            {ledger.map(([name, u]) => (
              <div className="cmp-run" key={name}>
                <div className="cmp-inline">
                  <strong>{name}</strong>
                  <b>{num(tokens(u))} Token</b>
                </div>
                <div className="cmp-track">
                  <i style={{ width: (tokens(u) / Math.max(total, 1)) * 100 + '%' }} />
                </div>
                <p className="cmp-caption">
                  输入 {num(u.input_tokens)} · 输出 {num(u.output_tokens)}
                </p>
                <p className="cmp-caption">
                  {u.model_calls} 次模型调用 · {u.tool_calls} 次工具调用 · 累计 {spent(u)}
                </p>
              </div>
            ))}
          </section>
          {notes.length > 0 && (
            <section className="panel cmp-card">
              <h2 className="cmp-heading">
                <CircleAlert size={16} className="amber" />
                误判复盘
              </h2>
              {notes.map(({ key, title, note }) => {
                const record = data.records[key]
                return (
                  <div key={key} className="cmp-run">
                    <div className="cmp-inline">
                      <PullRequestLink record={record} job={findJob(record)} open={open} />
                      <span className="muted">{title}</span>
                    </div>
                    <p className="cmp-caption">{note}</p>
                  </div>
                )
              })}
            </section>
          )}
        </div>
      </div>
      <details className="panel cmp-records" open>
        <summary className="cmp-heading">
          <ListChecks size={17} />
          评测明细
          <span className="cmp-count">{data.recorded_runs}</span>
          <ChevronRight size={15} className="cmp-expand" />
        </summary>
        <div className="cmp-table-wrap">
          <table>
            <thead>
              <tr>
                <th>公开 PR</th>
                <th>分析方式</th>
                <th>文件</th>
                <th>Token</th>
                <th>最终建议</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(data.records).map(([key, record]) => {
                const job = findJob(record)
                const kind = runKind(key)
                const gate = record.review_gate ?? job?.review_gate ?? 'unknown'
                return (
                  <tr key={key} data-testid="benchmark-row" data-job={record.job_id ?? ''} data-run={kind}>
                    <td>
                      <PullRequestLink record={record} job={job} open={open} table />
                    </td>
                    <td data-label="分析方式">
                      {runNames[kind]}
                      {job && kind === 'full' && (
                        <span className="cmp-related">仅账单 · 打开同一提交的审阅详情</span>
                      )}
                    </td>
                    <td data-label="文件">{num(record.files)}</td>
                    <td data-label="Token">{num(record.tokens)}</td>
                    <td data-label="最终建议">
                      <Verdict value={gate} />
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
        <p className="cmp-note">
          Token 为每次分析记录的输入与输出总量。最终建议优先显示同一提交在工作台中的最新审阅结果。
        </p>
      </details>
    </>
  )
}
