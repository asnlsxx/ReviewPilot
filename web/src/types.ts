/// <reference types="vite/client" />
export const showcase = import.meta.env.MODE === 'showcase'
export type Ready = 'ready' | 'needs_context' | 'rework' | 'unknown'
export type Scope = 'core' | 'supporting' | 'possibly_unrelated' | 'unknown'
export type Status = 'pending' | 'reviewed' | 'needs_evidence' | 'accepted' | 'stale'
export type Tab = 'review' | 'compare' | 'benchmark'
export type Usage = {
  model_calls: number
  tool_calls: number
  input_tokens: number
  output_tokens: number
  elapsed_ms: number
  metering: string
}
export type Call = Omit<Usage, 'model_calls' | 'tool_calls'> & { stage: string; model: string }
export type Comparison = {
  full_tokens: number
  incremental_tokens: number
  saved_percent: number
  reused: string[]
  submitted: string[]
  scope_differences: { path: string; incremental: Scope; full: Scope }[]
}
export type Job = {
  id: string
  title: string
  repo: string
  pr: number
  head_sha: string | null
  status: 'queued' | 'running' | 'completed' | 'degraded' | 'failed'
  stage: string
  stages: string[]
  calls?: Call[]
  events: { stage: string; at: string; detail: string; expected_seconds: number | null }[]
  error: { code: string; retry_after: number | null } | null
  preset: string | null
  version: number
  read_only: boolean
  created_at: string
  readiness: Ready | null
  review_gate: Ready | null
  full_tokens: number | null
  comparison: Comparison | null
}
export type Citation = {
  path: string
  side: string
  commit_sha: string
  blob_sha: string
  start_line: number
  end_line: number
  verification: 'exact_match'
  excerpt: string
  read_id: string
}
export type Read = {
  tool: string
  args: Record<string, string | number>
  read_id: string | null
  origin: string
  hits?: number
  files_scanned?: number
  truncated?: boolean
  unavailable?: boolean
}
export type FileRow = {
  path: string
  previous_path?: string
  change: string
  role: string
  scope: Scope
  reason: string
  added: number
  removed: number
  analysis: string
  model_input: string
  acquisition: string
  method: 'inspect' | 'fold' | 'sample'
}
export type Group = { id: string; topic: string; paths: string[]; samples: string[]; exceptions: string[] }
export type Language = 'en' | 'zh'
export type CommentText = Record<Language, string>
export type CommentItem = CommentText & {
  kind: 'scope' | 'workspace' | 'config' | 'contract' | 'test' | 'conflict' | 'artifacts' | 'risk'
  paths: string[]
  evidence_ids: string[]
}
export type CoverageKind = 'full' | 'reused' | 'sampled' | 'folded' | 'uncovered'
export type PlanCoverage = {
  complete: boolean
  covered: number
  total: number
  counts: Record<CoverageKind, number>
  by_path: Record<string, CoverageKind>
}
export type Workspace = {
  revision: number
  scope_overrides: Record<string, Scope>
  selected_drafts: string[] | null
  draft_text: string | null
  draft_en?: string | null
  draft_language?: Language | null
}
export type Rework = {
  id: string
  kind: 'remove_change' | 'change_text' | 'add_test'
  path: string
  test_path?: string
  contains?: string
}
export type RequestRow = Rework & {
  status: string
  reason: string
  citations: Citation[]
  inventory_proof?: {
    commit_sha: string
    inventory_sha256: string
    absent_path: string
    expected_files: number
  }
}
export type Iteration = {
  revision: number
  head_sha: string
  previous_head_sha: string | null
  new_scope: string[]
  changes: Record<'added' | 'removed' | 'modified' | 'unchanged' | 'inherited' | 'stale', string[]>
  states: { path: string; status: Status; reason: string }[]
  requests: RequestRow[]
}
export type Decision = { path: string; status: Status }
export type Plan = {
  replay_path?: string
  manual_reviews?: Opinion[]
  kind: string
  run_id: string
  model_id?: string
  inventory: string
  expected_files: number
  snapshot: { repo: string; pr: number; head_sha: string; merge_base_sha: string; base_sha: string }
  files: FileRow[]
  groups: Group[]
  usage: Usage
  readiness: Ready
  review_gate: Ready
  claim_excerpt?: string | null
  comments: { language: Language; items: CommentItem[]; facts: Record<string, CommentText & { tag: string }> }
  coverage: PlanCoverage
  snapshot_verified: boolean
  workspace: Workspace
  iteration: Iteration
  warnings: string[]
  review_summary: string
  alerts: { code: string; level: string; message: string; paths: string[] }[]
  draft: { paths: string[]; evidence_ids: string[]; text: string }[]
  compression: {
    reused: string[]
    representatives: Record<string, string>
    repeated_diff_bytes_omitted: number
    total_diff_bytes: number
    incremental?: {
      mode: string
      submitted_files: string[]
      origins: Record<string, string>
      invalidated: Record<string, string>
    }
  }
  routing: {
    ledger: { stage: string; model: string | null; usage: Usage }[]
    dispute: {
      reason?: string
      paths: string[]
      status: string
      focus?: string
      risk?: string
      stop_reason?: string
      trace?: Read[]
      citations?: Citation[]
      observation?: string
      impact?: string
      uncertainty?: string
      next_step?: string
    }
  }
  evidence: {
    id: string
    claim: string
    trace: Read[]
    citations: Citation[]
    stop_reason: string
    verdict: string
    usage: Usage
  }[]
}
export type Opinion = Plan['routing'] & { path: string; created_at: string }
export type Benchmark = {
  comparisons: Record<string, Comparison>
  recorded_runs: number
  pull_requests: number
  ledger: Record<string, Usage>
  records: Record<
    string,
    {
      repo: string
      pr: number
      readiness: Ready
      review_gate: Ready | null
      job_id: string | null
      files: number
      tokens: number
    }
  >
}
export type Diff = { path: string; diff: string | null; acquisition: string; truncated: boolean }
export type Source = {
  path: string
  side: string
  commit_sha: string
  start_line: number
  end_line: number
  lines: string[]
  url: string
}
export const scopes: Record<Scope, string> = {
  core: '核心改动',
  supporting: '配套改动',
  possibly_unrelated: '疑似范围外',
  unknown: '待确认',
}
export const roles: Record<string, string> = {
  source: '源码',
  test: '测试',
  config: '配置',
  docs: '文档',
  lockfile: '锁文件',
  generated: '生成文件',
  other: '其他',
}
export const statusNames: Record<Status, string> = {
  pending: '未审阅',
  reviewed: '已亲审',
  accepted: '抽样接受',
  needs_evidence: '需补证据',
  stale: '需复审',
}
export const readiness: Record<Ready, string> = {
  ready: '可开始审阅',
  needs_context: '需补充信息',
  rework: '建议返工',
  unknown: '信息不足',
}
export const stages: Record<string, string> = {
  queued: '排队中',
  fetch: '拉取 PR',
  validate: '快照核对',
  preflight: '规则体检',
  compress: '机械压缩',
  plan: 'Flash 规划',
  investigate: '工具取证',
  arbitrate: '争议复核',
  verify: '程序化引文校验',
  reconcile: '增量复审',
  done: '分析完成',
}
export const num = (n: number) => n.toLocaleString('en-US')
export const basename = (path: string) => path.split('/').at(-1)!
export function coverage(plan: Plan, f: FileRow) {
  if (!plan.snapshot_verified) return '快照待核对'
  const kind = plan.coverage.by_path[f.path]
  if (kind === 'reused') return '复用上轮'
  if (kind === 'sampled') return '同模式抽样'
  if (kind === 'folded') return '折叠 · 仅元数据'
  if (kind === 'full') return '完整补丁'
  if (f.analysis === 'failed') return '分析失败'
  if (f.model_input === 'full_diff') return '未完成分析'
  if (f.method === 'sample') return '抽样失效'
  if (plan.compression.reused.includes(f.path)) return '复用失效'
  return (
    (
      {
        full_diff: '完整补丁',
        partial_diff: '部分补丁',
        metadata_only: '仅元数据',
        none: '未送入',
      } as Record<string, string>
    )[f.model_input] ?? '未核实'
  )
}
export const repoURL = (p: Plan) => 'https://github.com/' + p.snapshot.repo
export const fileURL = (p: Plan, f: FileRow) =>
  repoURL(p) +
  '/blob/' +
  (f.change === 'removed' ? p.snapshot.merge_base_sha : p.snapshot.head_sha) +
  '/' +
  f.path.split('/').map(encodeURIComponent).join('/')
export const tokens = (u: Pick<Usage, 'input_tokens' | 'output_tokens'>) => u.input_tokens + u.output_tokens
export const spent = (u: Pick<Usage, 'elapsed_ms'>) => (u.elapsed_ms / 1000).toFixed(2) + ' s'
export const isDone = (job: Job) => job.status === 'completed' || job.status === 'degraded'
const problems: Record<string, string> = {
  rate_limited: 'GitHub 请求限流，请稍后重试或检查本地只读令牌。',
  not_found: '没有找到公开 PR，请核对仓库和编号。',
  forbidden: 'GitHub 拒绝访问该 PR。',
  private: '只支持公开仓库中的 PR。',
  invalid_token: 'GitHub 令牌无效，请检查本地环境变量。',
  invalid_url: '请输入 GitHub 公开 PR 链接，例如 https://github.com/django/django/pull/19393',
  invalid_request: '输入无效，请核对内容。',
  network: '暂时无法连接 GitHub，请稍后重试。',
  timeout: '请求超时，请稍后重试。',
  redirect: '请使用仓库当前的 GitHub 链接。',
  inventory_limit: '文件数超过清单上限，已停止分析。',
  too_large: '变更体积超出安全上限。',
  inconsistent_snapshot: '核对时发现版本或文件清单不一致，请重新拉取。',
  queue_full: '分析队列已满，请稍后再试。',
  already_running: '此 PR 正在分析中。',
  review_busy: '已有分析在运行，请在它结束后再发起复核。',
  opinion_unavailable: '当前文件缺少完整补丁或未通过安全检查，无法发起复核。',
  analysis_failed: '分析中断，请在历史记录中查看详情。',
  interrupted: '服务重启中断了任务，请重新分析。',
  unknown_job: '没有找到这条审阅记录。',
  stale_revision: '版本已更新，请刷新后再操作。',
  stale_or_invalid_decision: '未能保存。请核对样本与当前版本后重试。',
}
export function explain(code?: string) {
  return (code && problems[code]) || '请求未完成，请检查本地服务后重试。'
}
export async function api<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  if (showcase) return (await (await import('./showcase')).replay(path, body, signal)) as T
  const r = await fetch('/api/v1' + path, {
    signal,
    ...(body
      ? { method: 'POST', body: JSON.stringify(body), headers: { 'Content-Type': 'application/json' } }
      : {}),
  })
  const j = await r.json().catch(() => null)
  if (!r.ok)
    throw new Error(
      r.status === 409 && !problems[j?.detail] ? '当前记录已更新，请刷新后再试。' : explain(j?.detail),
    )
  return j
}
export const jobPath = (id: string) => '/jobs/' + encodeURIComponent(id)
export type Context = {
  job: Job
  plan: Plan
  path: string
  file: FileRow
  status: Record<string, Status>
  workspace: Workspace
  choose: (path: string) => void
  busy: boolean
  update: (changes: Partial<Workspace>) => void
  decide: (states: Decision[], requests?: Rework[]) => Promise<boolean>
  notify: (message: string) => void
  compare: () => void
  openDraft: () => void
  scope: (f: FileRow) => Scope
  setScope: (scope: Scope) => void
}
