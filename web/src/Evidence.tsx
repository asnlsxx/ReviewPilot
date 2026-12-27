import { useEffect, useRef, useState } from 'react'
import {
  Activity,
  ArrowDownRight,
  ArrowRight,
  BookOpen,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  CodeXml,
  ExternalLink,
  FileSearch,
  Info,
  ListTree,
  LoaderCircle,
  ReceiptText,
  ShieldCheck,
  Sparkles,
  TriangleAlert,
  Zap,
} from 'lucide-react'
import {
  api,
  showcase,
  basename,
  coverage,
  jobPath,
  num,
  repoURL,
  roles,
  spent,
  stages,
  tokens,
  type Citation,
  type Context,
  type Job,
  type Opinion,
  type Plan,
  type Read,
  type Source,
} from './types'
import { Modal, Verified } from './shared'
import { fileSummary, neutralHints, proAction, verified } from './insights'
import './evidence.css'

const sides: Record<string, string> = { head: '当前提交', base: '目标分支', merge_base: '共同祖先' }
const reasons: Record<string, string> = {
  bulk_outlier: '批量修改中有文件偏离代表样本',
  workspace_lock_conflict: '新增的独立锁文件可能与工作区配置冲突',
  privileged_config: '配置变更涉及敏感权限',
  test_gap: '关键逻辑发生变化，测试声明仍缺少证据',
}
const stops: Record<string, string> = {
  budget: '已达到取证预算上限',
  policy_block: '读取受到安全策略限制',
  read_error: '无法读取所需原文',
  insufficient_evidence: '已抓取的内容不足以支持结论',
  invalid_reference: '引文未通过原文校验',
  inconsistent_judgment: '风险判断与结论不一致',
  timeout: '取证超时',
  missing_key: '未配置模型密钥',
  unauthorized: '模型服务认证失败',
  insufficient_balance: '模型账户余额不足',
  forbidden: '模型服务拒绝请求',
  model_not_found: '所选模型不可用',
  rate_limited: '模型服务限流',
  model_error: '未获得有效的模型回复',
  disabled: '本次未启用模型核验',
}
const tools: Record<string, string> = {
  list_changed_files: '列出变更文件',
  read_diff: '读取补丁',
  read_file: '读取原文',
  search_code: '检索代码',
  find_tests: '查找测试文件',
}
const focus: Record<string, string> = {
  contract: '接口契约',
  dependency: '依赖关系',
  permissions: '权限',
  behavior: '行为变化',
  tests: '测试',
  formatting: '格式',
  uncertain: '影响待确认',
}
const risks: Record<string, string> = { high: '高风险', medium: '中风险', low: '低风险', unknown: '风险未定' }
function disputeLabel(plan: Plan) {
  const model = plan.routing.ledger.find((row) => row.stage === 'arbitrate')?.model
  return model?.endsWith('-pro') ? 'Pro' : 'Flash'
}
const metering: Record<string, string> = {
  reported: '服务商回报',
  estimated: '本地估算',
  not_run: '未调用模型',
}
const stopText = (reason?: string) => (reason && stops[reason]) || '暂未获得可核验的结论'
const lines = (start: number, end: number) => (start === end ? `第 ${start} 行` : `第 ${start}–${end} 行`)

function SourceCode({ data, cite }: { data: Source; cite: Citation }) {
  const box = useRef<HTMLPreElement>(null)
  const [overflow, setOverflow] = useState(false)
  useEffect(() => {
    const el = box.current!
    const observer = new ResizeObserver(() => setOverflow(el.scrollWidth > el.clientWidth + 1))
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  function move(direction: number) {
    const el = box.current!
    // Round once so a right/left pair returns to exactly the same column.
    const step = Math.round(el.clientWidth * 0.75)
    el.scrollLeft = Math.max(0, el.scrollLeft + direction * step)
  }
  return (
    <div data-testid="citation-source" className="source">
      <a href={data.url} target="_blank" rel="noreferrer" title="在 GitHub 查看此版本的原文">
        <code>{data.path}</code>
        <ExternalLink size={14} />
      </a>
      {overflow && (
        <div className="source-controls">
          <span>横向滚动查看完整代码</span>
          <button aria-label="向左滚动源码" onClick={() => move(-1)}>
            <ChevronLeft size={15} />
          </button>
          <button aria-label="向右滚动源码" onClick={() => move(1)}>
            <ChevronRight size={15} />
          </button>
        </div>
      )}
      <pre
        ref={box}
        tabIndex={0}
        aria-label={`${data.path} 原文，已高亮${lines(cite.start_line, cite.end_line)}`}
      >
        <span className="source-lines">
          {data.lines.map((line, i) => {
            const n = data.start_line + i
            return (
              <span key={n} className={n >= cite.start_line && n <= cite.end_line ? 'lit' : ''}>
                <i>{n}</i>
                <code>{line}</code>
              </span>
            )
          })}
        </span>
      </pre>
    </div>
  )
}

export function CitationRow({ job, cite }: { job: Job; cite: Citation }) {
  const [show, setShow] = useState(false)
  const [data, setData] = useState<Source>()
  const [error, setError] = useState('')
  async function toggle() {
    setShow(!show)
    if (show || data) return
    const { path, side, start_line, end_line } = cite
    setError('')
    try {
      setData(
        await api<Source>(
          jobPath(job.id) +
            '/source?' +
            new URLSearchParams({ path, side, start_line: String(start_line), end_line: String(end_line) }),
        ),
      )
    } catch {
      setError('当前快照未通过复核，请重新获取。')
    }
  }
  return (
    <div className="reference">
      <button
        data-testid="citation"
        className="citation-row"
        onClick={toggle}
        aria-expanded={show}
        title={cite.path}
      >
        <span>
          <CodeXml size={14} />
          <code className="truncate">{basename(cite.path)}</code>
          <Verified />
          {show ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </span>
        <small>
          {sides[cite.side] || '固定版本'} · {cite.commit_sha.slice(0, 7)} ·{' '}
          {lines(cite.start_line, cite.end_line)}
        </small>
        {!show && <code className="excerpt">{cite.excerpt}</code>}
      </button>
      {show &&
        (data ? (
          <SourceCode data={data} cite={cite} />
        ) : (
          <div className="empty">{error || <LoaderCircle className="spin" />}</div>
        ))}
    </div>
  )
}

function ToolStep({ step, number }: { step: Read; number: number }) {
  const { path, side, start_line: start, end_line: end, query } = step.args
  return (
    <div className="tool-row">
      <b>{number}</b>
      <div>
        <div className="tool-name">
          <strong>{tools[step.tool] || '只读操作'}</strong>
          <code>{step.tool}</code>
          <span>
            {step.origin === 'verifier' ? '程序复核' : '模型调用'}
            {step.read_id && ' · ' + step.read_id}
          </span>
        </div>
        <div className="tool-args" data-testid="tool-args">
          {path && <code>{path}</code>}
          {query && (
            <span>
              关键词 <code>{query}</code>
            </span>
          )}
          {side && <span>{sides[side] || '固定版本'}</span>}
          {typeof start === 'number' && typeof end === 'number' && <span>{lines(start, end)}</span>}
          {step.tool === 'list_changed_files' && <span>本次 PR 的文件清单</span>}
          {step.files_scanned !== undefined && <span>检索了 {step.files_scanned} 个文件</span>}
          {step.hits !== undefined && <span>命中 {step.hits} 处</span>}
          {step.unavailable && <span className="amber">无法读取</span>}
          {step.truncated && <span className="amber">结果已截断</span>}
        </div>
      </div>
    </div>
  )
}

function Ledger({ ctx: { plan, job }, close }: { ctx: Context; close: () => void }) {
  const ledger = plan.routing.ledger
  const pro = plan.routing.dispute
  const traces = [
    ...plan.evidence
      .filter((e) => e.trace.length)
      .map((e) => ({ title: e.claim || stopText(e.stop_reason), trace: e.trace })),
    ...(pro.trace?.length ? [{ title: disputeLabel(plan) + ' 上下文取证', trace: pro.trace }] : []),
    ...(showcase ? [] : plan.manual_reviews ?? []).map(r => ({ title: '手动 Pro · ' + r.path, trace: r.dispute.trace ?? [] })),
  ]
  return (
    <Modal title="模型用量与只读取证轨迹" close={close}>
      <div className="ledger">
        <h3>
          路由账单{' '}
          <span>
            {num(tokens(plan.usage))} Tokens · {spent(plan.usage)}
          </span>
        </h3>
        <div className="usage-list">
          {ledger.map(({ stage, usage: u, model }) => (
            <div key={stage}>
              <div>
                <b>{stages[stage] || '其他核验'}</b>
                <span>{u.model_calls ? model : '未调用模型'}</span>
              </div>
              <div>
                <span>
                  {u.model_calls} 次推理 · {u.tool_calls} 次工具
                </span>
                <span>
                  输入 {num(u.input_tokens)} · 输出 {num(u.output_tokens)} · {spent(u)}
                  {u.metering === 'estimated' && '（估算）'}
                </span>
              </div>
            </div>
          ))}
        </div>
        {!!pro.reason && (
          <p className="muted">复核依据 · {reasons[pro.reason] || '关键变更需要进一步核实'}</p>
        )}
        {!showcase && !!plan.manual_reviews?.length && <>
          <h3>手动 Pro 复核 <span>独立计费，未计入自动分析</span></h3>
          <div className="usage-list">
            {plan.manual_reviews.map(({ path, created_at, ledger }) => {
              const { usage: u, model } = ledger[0]
              return <div key={created_at + path}>
                <div><b title={path}>{basename(path)}</b><span>{model}</span></div>
                <div><span>{u.model_calls} 次推理 · {u.tool_calls} 次工具</span>
                  <span>输入 {num(u.input_tokens)} · 输出 {num(u.output_tokens)} · {spent(u)}
                    {u.metering === 'estimated' && '（估算）'}</span></div>
              </div>
            })}
          </div>
        </>}
        {job.calls?.length ? (
          <>
            <h3>逐次调用</h3>
            <div className="usage-list">
              {job.calls.map((c, i) => (
                <div key={i}>
                  <div>
                    <b>
                      #{i + 1} {c.model}
                    </b>
                    <span>{stages[c.stage] || '其他核验'}</span>
                  </div>
                  <div>
                    <span>
                      输入 {num(c.input_tokens)} · 输出 {num(c.output_tokens)}
                    </span>
                    <span>
                      {spent(c)} · {metering[c.metering] || '用量来源未记录'}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </>
        ) : (
          <p className="muted">此记录没有逐次调用明细，以上用量为阶段合计。</p>
        )}
        <h3>
          工具轨迹 <span>仅读取已抓取的快照</span>
        </h3>
        {!traces.length && <p className="muted">这次分析没有工具读取记录。</p>}
        {traces.map((t, i) => (
          <section key={i}>
            <p className="trace-heading">{t.title}</p>
            {t.trace.map((r, k) => (
              <ToolStep key={k} number={k + 1} step={r} />
            ))}
          </section>
        ))}
        {!job.preset && (
          <>
            <h3>任务阶段</h3>
            {job.events.map((e, i) => (
              <div key={i} className="event">
                <code>{new Date(e.at).toLocaleTimeString()}</code>
                {e.detail}
              </div>
            ))}
          </>
        )}
      </div>
    </Modal>
  )
}

function ClaimComparison({ ctx, paths }: { ctx: Context; paths: string[] }) {
  const { plan, choose, file } = ctx
  const files = new Map(plan.files.map((f) => [f.path, f]))
  return (
    <details className="claim-comparison" open>
      <summary data-testid="claim-toggle">
        <ChevronRight size={14} />
        PR 声明原文与 {paths.length} 个文件
      </summary>
      {plan.claim_excerpt ? (
        <blockquote data-testid="claim-excerpt">{plan.claim_excerpt}</blockquote>
      ) : (
        <p>快照中没有可核对的声明原文，请查看 GitHub 上的 PR。</p>
      )}
      <a href={repoURL(plan) + '/pull/' + plan.snapshot.pr} target="_blank" rel="noreferrer">
        在 GitHub 查看当前 PR <ExternalLink size={12} />
      </a>
      <div className="claim-files">
        {paths.map((path) => {
          const row = files.get(path)
          return (
            <button
              key={path}
              title={path}
              aria-label={'查看 ' + path + ' 的变更'}
              aria-current={file.path === path ? 'true' : undefined}
              disabled={!row}
              onClick={() => choose(path)}
            >
              <code className="truncate">{basename(path)}</code>
              {row && (
                <span>
                  {roles[row.role] || '其他'} · +{num(row.added)} −{num(row.removed)}
                </span>
              )}
              <ArrowRight size={12} />
            </button>
          )
        })}
      </div>
    </details>
  )
}

function ProInsight({ ctx, citations }: { ctx: Context; citations: Citation[] }) {
  const { plan, choose } = ctx
  const d = plan.routing.dispute
  const unverified = d.status === 'unverified' || !citations.length
  const notes = [
    ['模型观察', d.observation],
    ['可能影响', d.impact],
    ['证据边界', d.uncertainty],
    ['模型建议', d.next_step],
  ]
  return (
    <section className="pro-proof">
      <h4>
        <span>{disputeLabel(plan)}</span> 重点核验
        {d.focus && <small>{focus[d.focus] || '影响待确认'}</small>}
        {unverified ? (
          <b className="amber">未核实</b>
        ) : (
          d.risk && <small className={'risk-' + d.risk}>{risks[d.risk] || '风险未定'}</small>
        )}
      </h4>
      <p data-testid="pro-action" className="pro-action">
        {proAction(plan, citations, ctx.file.path)}
      </p>
      {d.paths.map((path) => (
        <button key={path} className="jump" onClick={() => choose(path)} title={path}>
          {basename(path)} <ArrowRight size={12} />
        </button>
      ))}
      <details data-testid="pro-details" className="pro-details">
        <summary>
          <ChevronRight size={14} />
          查看完整推理与证据边界
        </summary>
        {unverified && <p className="amber">{stopText(d.stop_reason)}</p>}
        {plan.snapshot_verified &&
          notes.map(
            ([label, value]) =>
              value && (
                <p key={label}>
                  <b>{label}</b> {value}
                </p>
              ),
          )}
      </details>
    </section>
  )
}

type ManualProps = { ctx: Context; onManual: (review: Opinion) => void }

function ManualOpinion({ ctx, onManual }: ManualProps) {
  const { plan, file, job, notify } = ctx
  const [confirm, setConfirm] = useState(false)
  const [running, setRunning] = useState(false)
  if (!plan.snapshot_verified || !plan.manual_reviews || file.acquisition !== 'complete') return null
  if (showcase && file.path !== plan.replay_path) return null
  const last = plan.manual_reviews.filter((row) => row.path === file.path).at(-1)
  const d = last?.dispute
  const refs = verified(plan, d?.citations)
  const usage = last?.ledger[0].usage
  const complete = (d?.status === 'check' || d?.status === 'informational') && refs.length > 0
  async function request() {
    if (running) return
    setRunning(true)
    setConfirm(false)
    try {
      const review = await api<Opinion>(jobPath(job.id) + '/second-opinion', {
        head_sha: plan.snapshot.head_sha, path: file.path, confirm_pro: true,
      })
      onManual(review)
      notify(showcase ? '已载入历史 Pro 复核，没有新调用' :
        basename(file.path) + ' · ' + (review.dispute.status === 'unverified' ? '未能核实' : '复核完成'))
    } catch (e) {
      notify((e as Error).message)
    } finally {
      setRunning(false)
    }
  }
  return <div className="manual-opinion">
    {d && usage && <>
      <b>{showcase ? '历史 Pro 复核' : 'Pro 手动复核'} · {complete ? (d.status === 'check' ? '建议核对' : '供参考') : '未核实'}</b>
      <p>{complete ? [d.observation, d.next_step].join(' ') : stopText(d.stop_reason)}</p>
      {complete && <details className="pro-details">
        <summary><ChevronRight size={14}/>影响与证据边界</summary>
        <p>{d.impact}</p><p>{d.uncertainty}</p>
        {refs.map((ref) => <CitationRow key={ref.read_id} job={job} cite={ref} />)}
      </details>}
      <small>{showcase ? '历史用量 · 无额外调用' : '单独计费'} · {usage.metering === 'estimated' && '约 '}{num(tokens(usage))} Tokens · {spent(usage)}</small>
    </>}
    {!complete && !running && <button className="text-link" onClick={() => showcase ? void request() : setConfirm(true)}>
      <Sparkles size={14} />{showcase ? '回放历史 Pro 复核 · 无额外调用' : d ? '重试 Pro 复核' : '用 Pro 复核此文件'}
    </button>}
    {running && <span role="status"><LoaderCircle size={14} className="spin" /> 复核中，最长约 3 分钟</span>}
    {confirm && <Modal title="单独使用 DeepSeek Pro" close={() => setConfirm(false)}>
      <div className="manual-confirm">
        <code>{file.path}</code>
        <p>将当前快照中的改动和相关上下文发送给 DeepSeek，最多调用一次 Pro。单独计费，不会修改原审阅结果或进度。</p>
        <button className="text-link" onClick={() => setConfirm(false)}>取消</button>
        <button className="btn primary" onClick={request}>确认付费复核</button>
      </div>
    </Modal>}
  </div>
}

export function Evidence({ ctx, onManual }: ManualProps) {
  const { file, job, plan, choose, compare } = ctx
  const [ledger, setLedger] = useState(false)
  const d = plan.routing.dispute,
    c = job.comparison
  const hasDispute = !['not_needed', 'disabled'].includes(d.status)
  const blockers = plan.alerts.filter((a) => a.level === 'blocker')
  const hints = plan.alerts.filter((a) => a.level !== 'blocker' && neutralHints[a.code])
  const alerts = plan.alerts.filter(
    (a) => a.level !== 'blocker' && !neutralHints[a.code] && !(hasDispute && a.code === 'dispute'),
  )
  const proCitations = verified(plan, d.citations)
  const alertText: Record<string, string> = {
    critical_config: '检查配置变化对构建或运行的影响。',
    sensitive_path: '确认这些敏感文件是否需要改动。',
    scope_review: '这些改动与 PR 的目标有关吗？',
    pattern_exception: '这些文件和代表样本不同，请单独看。',
    independent_changes: '作者提到了独立改动，可考虑拆分。',
    limited_coverage: '请手动查看未完整覆盖的文件。',
    new_nested_lockfile: '子目录新增了独立锁文件。',
  }
  const records = plan.evidence.map((e) => ({ ...e, citations: verified(plan, e.citations) }))
  const traceCount = plan.evidence.reduce((n, e) => n + e.trace.length, 0) + (d.trace?.length || 0)
  const refs = records.reduce((n, e) => n + e.citations.length, proCitations.length)
  const jump = (paths: string[]) =>
    paths.map((p) => (
      <button key={p} className="jump" onClick={() => choose(p)} title={p}>
        {basename(p)} <ArrowRight size={12} />
      </button>
    ))
  return (
    <aside className="insights">
      <div className="pane-title">
        <Sparkles size={17} className="violet" />
        <h2>审阅洞察</h2>
        <button data-testid="ledger" className="text-link ml-auto" onClick={() => setLedger(true)}>
          <ReceiptText size={15} />
          调用明细
        </button>
      </div>
      <div className="insights-scroll scroll">
        {blockers.map((a) => (
          <section className="blocker" key={a.code}>
            <h3>
              <TriangleAlert size={15} />
              阻断 · {a.code === 'docs_contract' ? '声明冲突' : '合并冲突'}
            </h3>
            <p>{a.message}</p>
            {a.code === 'docs_contract' ? (
              <ClaimComparison ctx={ctx} paths={a.paths} />
            ) : (
              jump(a.paths.slice(0, 3))
            )}
          </section>
        ))}
        <section className="reason" key={file.path}>
          <h3>
            <BookOpen size={15} />
            文件摘要<span>{coverage(plan, file)}</span>
          </h3>
          <p data-testid="file-summary">{fileSummary(plan, file)}</p>
          <ManualOpinion ctx={ctx} onManual={onManual} />
        </section>
        {hasDispute && !(showcase && plan.manual_reviews?.some(r => r.path === file.path)) &&
          <ProInsight ctx={ctx} citations={proCitations} />}
        {c && (
          <section className="savings">
            <h3>
              <Zap size={16} />
              增量复审
              <button onClick={compare}>
                查看对比 <ArrowRight size={13} />
              </button>
            </h3>
            <div className="savings-number">
              {c.saved_percent > 0 && <ArrowDownRight size={25} />}
              <b>{Math.abs(c.saved_percent).toFixed(2)}%</b>
              <span>Token {c.saved_percent >= 0 ? '节省' : '增加'}</span>
            </div>
            {(
              [
                ['全量规划', c.full_tokens],
                ['增量复审', c.incremental_tokens],
              ] as const
            ).map(([label, n]) => (
              <div className="token-row" key={label}>
                <span>{label}</span>
                <div>
                  <i style={{ width: (n / Math.max(c.full_tokens, c.incremental_tokens, 1)) * 100 + '%' }} />
                </div>
                <b>{num(n)}</b>
              </div>
            ))}
            <div className="reuse-note">
              复用 {c.reused.length} / {plan.files.length} 个文件的判断
            </div>
          </section>
        )}
        {(plan.evidence.length > 0 || hasDispute) && (
          <section className="proof">
            <h3>
              <ShieldCheck size={16} className="green" />
              证据核验<span>{refs} 条引文</span>
            </h3>
            {records.map((e) => (
              <div key={e.id}>
                <p>
                  {e.verdict === 'supported' && e.citations.length > 0 ? (
                    e.claim
                  ) : (
                    <>
                      <b className="amber">未核实 · </b>
                      {stopText(e.stop_reason)}
                    </>
                  )}
                </p>
                {e.citations.map((r, i) => (
                  <CitationRow key={i} job={job} cite={r} />
                ))}
              </div>
            ))}
            {proCitations.map((r, i) => (
              <CitationRow key={i} job={job} cite={r} />
            ))}
          </section>
        )}
        {!!alerts.length && (
          <section className="alerts">
            <h3>
              <FileSearch size={16} />
              体检提示<span>{alerts.length} 项</span>
            </h3>
            {alerts.map((a, i) => (
              <div key={i}>
                {a.level === 'info' ? (
                  <Info size={15} className="blue" />
                ) : (
                  <TriangleAlert size={15} className="amber" />
                )}
                <div>
                  {alertText[a.code] ?? a.message}
                  {!!a.paths.length && <div>{jump(a.paths.slice(0, 2))}</div>}
                </div>
              </div>
            ))}
          </section>
        )}
        {hints.length > 0 && (
          <section className="weak-hints" data-testid="weak-hints" aria-label="其他提示">
            {hints.map((a) => (
              <span key={a.code}>{neutralHints[a.code]}</span>
            ))}
          </section>
        )}
        <section className="trail">
          <h3>
            <ListTree size={16} />
            取证轨迹
          </h3>
          <button onClick={() => setLedger(true)}>
            <Activity size={15} />
            {traceCount ? traceCount + ' 次只读操作' : '本轮未触发工具取证'}
            <ChevronRight size={14} />
          </button>
          <span>
            {plan.usage.model_calls} 次推理 · {num(tokens(plan.usage))} Tokens · {spent(plan.usage)}
          </span>
        </section>
      </div>
      {ledger && <Ledger ctx={ctx} close={() => setLedger(false)} />}
    </aside>
  )
}
