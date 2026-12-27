import { createRoot } from 'react-dom/client'
import { useEffect, useState, useRef, useCallback } from 'react'
import {
  ArrowRight,
  ChartColumn,
  ChevronDown,
  CircleHelp,
  Clock3,
  ExternalLink,
  GitCompareArrows,
  GitCommitHorizontal,
  History,
  Layers,
  LoaderCircle,
  Moon,
  PanelLeft,
  RotateCcw,
  Search,
  Sun,
  X,
  Check,
  TriangleAlert,
  GitPullRequest,
} from 'lucide-react'
import { api, explain, isDone, jobPath, showcase, stages, type Job, type Tab, type Plan } from './types'
import { Brand, Modal, Verdict } from './shared'
import { Workbench } from './Workbench'
import { BenchmarkView } from './Compare'
import './style.css'
import Benchmark from './Benchmark'
import './showcase.css'

const repo = 'https://github.com/asnlsxx/ReviewPilot'
const jobKey = showcase ? 'reviewpilot.showcase.job' : 'reviewpilot.job'
const themeKey = showcase ? 'reviewpilot.showcase.theme' : 'theme'

const demos = [
  ['django', 'Django', '19393'],
  ['goose', 'Goose', '2702'],
  ['autogpt', 'AutoGPT', '11582'],
  ['hermes', 'Hermes', '38321'],
  ...(showcase ? [['parcel', 'Parcel Relay', '1']] : []),
]
const tabs = [
  ['review', '审阅工作台', PanelLeft],
  ['compare', '版本对比', GitCompareArrows],
  ['benchmark', '评测看板', ChartColumn],
] as const
const current = (list: Job[], key: string) =>
  list.filter((j) => j.preset === key && isDone(j)).sort((a, b) => b.version - a.version)[0]

function App() {
  const [jobs, setJobs] = useState<Job[]>([])
  const [job, setJob] = useState<Job>()
  const [plan, setPlan] = useState<Plan>()
  const [destination, setDestination] = useState<{ id: number; path?: string }>({ id: 0 })
  const [url, setUrl] = useState('')
  const [processing, setProcessing] = useState<Job>()
  const [loading, setLoading] = useState(true)
  const [creating, setCreating] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [tab, showTab] = useState<Tab>('review')
  const requestedTab = useRef<Tab>('review')
  function saveRoute(next: Tab, j?: Job) {
    if (!showcase || !j) return
    const hash = next === 'benchmark' ? '#benchmark' : '#' + next + '/' + j.preset + '/' + j.version
    if (location.hash !== hash) history.pushState(null, '', hash)
  }
  function setTab(next: Tab) {
    // The last navigation wins, even when the previous PR is still loading.
    requestedTab.current = next
    showTab(next)
    saveRoute(next, job)
  }
  const [modal, setModal] = useState<'history' | 'help'>()
  const [dark, setDark] = useState(localStorage.getItem(themeKey) === 'dark')
  const input = useRef<HTMLInputElement>(null)
  const seq = useRef(0)
  const toastTimer = useRef(0)
  function notify(text: string) {
    setNotice(text)
    window.clearTimeout(toastTimer.current)
    toastTimer.current = window.setTimeout(() => setNotice(''), 3000)
  }
  const open = useCallback(async (j: Job, target: Tab = 'review', path?: string, navigating = false) => {
    setError('')
    setModal(undefined)
    if (!isDone(j)) {
      if (j.status === 'failed') setError(explain(j.error?.code))
      else setProcessing(j)
      return
    }
    const n = ++seq.current
    requestedTab.current = target
    setLoading(true)
    try {
      const data = await api<Plan>(jobPath(j.id) + '/plan')
      if (seq.current !== n) return
      if (path && !data.files.some((f) => f.path === path)) {
        setError('此版本没有所选文件，请重新选择版本。')
        return
      }
      setDestination({ id: n, path: path ?? (showcase ? data.replay_path : undefined) })
      setJob(j)
      setPlan(data)
      showTab(requestedTab.current)
      if (!navigating) saveRoute(requestedTab.current, j)
      localStorage.setItem(jobKey, j.id)
      document.title = `${j.repo} #${j.pr} · ReviewPilot`
    } catch (e) {
      if (n === seq.current) setError((e as Error).message)
    } finally {
      if (n === seq.current) setLoading(false)
    }
  }, [])
  const list = useCallback(async () => {
    const { jobs } = await api<{ jobs: Job[] }>('/jobs')
    setJobs(jobs)
    return jobs
  }, [])
  useEffect(() => {
    function navigate(rows: Job[]) {
      const [route, preset, version] = showcase ? location.hash.slice(1).split('/') : []
      const first =
        rows.find((j) => preset && j.preset === preset && j.version === Number(version) && isDone(j)) ||
        (preset && current(rows, preset)) ||
        rows.find((j) => j.id === localStorage.getItem(jobKey) && isDone(j)) ||
        current(rows, showcase ? 'goose' : 'django') || rows.find(isDone)
      if (first) void open(first, route === 'benchmark' || route === 'compare' ? route : 'review', undefined, true)
      else setLoading(false)
    }
    const back = () => void list().then(navigate).catch(e => setError(e.message))
    if (showcase) window.addEventListener('popstate', back)
    list()
      .then((rows) => {
        navigate(rows)
        const busy = rows.find((j) => j.status === 'running' || j.status === 'queued')
        if (busy) setProcessing(busy)
      })
      .catch((e) => {
        setLoading(false)
        setError(e.message)
      })
    return () => window.removeEventListener('popstate', back)
  }, [list, open])
  // A decision can change the effective gate without a new run or a page refresh.
  useEffect(() => {
    if (!job || !plan) return
    setJobs((rows) =>
      rows.map((row) => (row.id === job.id ? { ...row, review_gate: plan.review_gate } : row)),
    )
  }, [job?.id, plan?.review_gate])
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    localStorage.setItem(themeKey, dark ? 'dark' : 'light')
  }, [dark])
  useEffect(() => {
    const fn = (e: KeyboardEvent) => {
      if (
        e.key === '/' &&
        !document.querySelector('dialog[open]') &&
        !/INPUT|TEXTAREA|SELECT/.test((e.target as Element).tagName)
      ) {
        e.preventDefault()
        input.current?.focus()
      }
    }
    document.addEventListener('keydown', fn)
    return () => document.removeEventListener('keydown', fn)
  }, [])
  const tracking = processing?.id
  useEffect(() => {
    if (!tracking) return
    let canceled = false,
      timer = 0
    async function poll() {
      try {
        const state = await api<Job>(jobPath(tracking!))
        if (canceled) return
        setProcessing(state)
        if (isDone(state) || state.status === 'failed') {
          const rows = await list()
          if (canceled) return
          setProcessing(undefined)
          if (isDone(state)) {
            await open(rows.find((j) => j.id === state.id) ?? state)
            notify(state.status === 'completed' ? '分析完成，已保存至历史记录' : '分析完成，部分内容未能核实')
          } else
            setError(
              explain(state.error?.code) +
                (state.error?.retry_after ? ` 请在 ${state.error.retry_after} 秒后重试。` : ''),
            )
        } else timer = window.setTimeout(poll, 520)
      } catch (e) {
        if (!canceled) {
          setProcessing(undefined)
          setError((e as Error).message)
        }
      }
    }
    void poll()
    return () => {
      canceled = true
      clearTimeout(timer)
    }
  }, [tracking, list, open])
  async function analyze() {
    if (!url.trim()) {
      input.current?.focus()
      return
    }
    if (
      !/^https:\/\/github\.com\/[\w-]+\/[\w.-]+\/pull\/[1-9]\d*(?:\/(?:files|commits|changes|checks))?\/?(?:[?#].*)?$/i.test(
        url.trim(),
      )
    ) {
      setError(explain('invalid_url'))
      return
    }
    setError('')
    setCreating(true)
    try {
      const response = await api<Job>('/jobs', { pr_url: url.trim() })
      setProcessing(response)
      setUrl('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setCreating(false)
    }
  }
  const versions = jobs
    .filter(
      (x) =>
        job &&
        x.repo.toLowerCase() === job.repo.toLowerCase() &&
        x.pr === job.pr &&
        x.preset === job.preset &&
        isDone(x),
    )
    .sort((a, b) => b.version - a.version)
  const compareJob = versions.find((j) => j.version > 1)
  return (
    <>
      <header className="navbar">
        <div className="shell flex items-center h-full">
          <button className="logo" onClick={() => setTab('review')}>
            <img src={import.meta.env.BASE_URL + 'pilot.svg'} width="32" alt="" />
            ReviewPilot
          </button>
          <nav className="navlinks flex h-full">
            {tabs.map(([id, name, Icon]) => (
              <button
                key={id}
                className={tab === id ? 'active' : ''}
                data-testid={'tab-' + id}
                onClick={() => setTab(id)}
              >
                <Icon size={17} />
                {name}
              </button>
            ))}
          </nav>
          <div className="util ml-auto flex items-center">
            {showcase && <button className="history-link reset-showcase" data-testid="reset-demo" aria-label="重置演示状态"
              title="重置演示状态" onClick={() => {
                for (const key of Object.keys(localStorage)) {
                  if (key.startsWith('reviewpilot.showcase.')) localStorage.removeItem(key)
                }
                history.replaceState(null, '', location.pathname)
                location.reload()
              }}><RotateCcw size={16}/><span>重置演示</span></button>}
            <button
              className="history-link"
              data-testid="history"
              aria-label="历史记录"
              onClick={() => {
                setModal('history')
                list().catch((e) => setError(e.message))
              }}
            >
              <History size={17} />
              <span>历史记录</span>
            </button>
            <span className="divider" />
            <button className="icon" aria-label="切换配色" title="切换配色" onClick={() => setDark(!dark)}>
              {dark ? <Sun /> : <Moon />}
            </button>
            <button className="icon" aria-label="帮助" title="帮助" onClick={() => setModal('help')}>
              <CircleHelp />
            </button>
          </div>
        </div>
      </header>
      <div className="shell page">
        <div className={'entry flex items-center' + (showcase ? ' demo-entry' : '')}>
          {showcase ? (
            <div className="demo-intro">
              <span className="preview-mark"><Layers size={16}/>免费体验</span>
              <span>切换真实案例，操作仅保存在浏览器</span>
              <a href={repo + '/blob/reviewpilot/README.zh-CN.md#本地启动'} target="_blank" rel="noreferrer">
                本地分析新 PR <ExternalLink size={13}/>
              </a>
            </div>
          ) : <form
            className="flex gap-2 flex-1 min-w-0"
            onSubmit={(e) => {
              e.preventDefault()
              void analyze()
            }}
          >
            <label className="input-wrap min-w-0 flex-1">
              <Brand name="github" />
              <input
                aria-label="GitHub PR 链接"
                data-testid="pr-url"
                ref={input}
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="粘贴 GitHub PR 链接…"
              />
              {url ? (
                <button type="button" aria-label="清空" onClick={() => setUrl('')}>
                  <X size={15} />
                </button>
              ) : (
                <kbd>/</kbd>
              )}
            </label>
            <button disabled={!!processing || creating} data-testid="analyze" className="btn primary">
              {processing || creating ? (
                <>
                  <LoaderCircle size={16} className="spin" />
                  分析中
                </>
              ) : (
                <>
                  分析 PR <ArrowRight size={16} />
                </>
              )}
            </button>
          </form>}
          <span className="divider" />
          <div className="demos flex items-center">
            {!showcase && <span className="muted text-xs shrink-0">示例</span>}
            {demos.map(([id, name, number]) => {
              const j = current(jobs, id)
              return (
                <button
                  data-testid={'preset-' + id}
                  key={id}
                  aria-pressed={job?.preset === id}
                  disabled={!j}
                  className={'demo ' + (job?.preset === id ? 'active' : '')}
                  title={j?.title || '未找到本地快照'}
                  onClick={() => j && open(j)}
                >
                  <Brand name={id} />
                  {name} <span>#{number}</span>
                </button>
              )
            })}
          </div>
        </div>
        {error && (
          <div className="banner danger" role="alert">
            <TriangleAlert size={16} />
            {error}
            <button className="ml-auto" onClick={() => setError('')}>
              <X size={16} />
            </button>
          </div>
        )}
        {processing && <Progress job={processing} />}
        {tab === 'benchmark' ? (
          <Benchmark>{!showcase && <BenchmarkView jobs={jobs} open={open} />}</Benchmark>
        ) : job && plan ? (
          <main
            data-testid="workspace"
            data-pr={job.pr}
            data-head={plan.snapshot.head_sha}
            data-ready={plan.review_gate}
            className={loading ? 'workspace loading' : 'workspace'}
          >
            <div className="pr-head flex items-center justify-between gap-4">
              <div className="min-w-0">
                <div className="pr-title flex items-center">
                  <GitPullRequest size={22} className="violet" />
                  <a
                    className="repo"
                    href={`https://github.com/${job.repo}/pull/${job.pr}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <span className="repo-owner">
                      {job.repo.split('/')[0]} <span className="slash">/</span>{' '}
                    </span>
                    {job.repo.split('/')[1]} <span className="pr-num">#{job.pr}</span>{' '}
                    <ExternalLink size={15} />
                  </a>
                  <Verdict value={plan.review_gate} />
                  {job.read_only && <span className="pill">历史只读</span>}
                </div>
                <div title={job.title} className="pr-description truncate">
                  {job.title}
                </div>
              </div>
              <div className="flex gap-3 items-center shrink-0 revision-actions">
                {loading && <LoaderCircle size={16} className="spin" />}
                <label className="version select-label">
                  <GitCommitHorizontal size={17} />
                  <span>V{job.version}</span>
                  <code>{plan.snapshot.head_sha.slice(0, 8)}</code>
                  <ChevronDown size={14} />
                  <select
                    data-testid="version"
                    value={job.id}
                    aria-label="选择版本"
                    onChange={(e) => {
                      const j = versions.find((j) => j.id === e.target.value)
                      if (j) open(j, tab)
                    }}
                  >
                    {versions.map((j) => (
                      <option key={j.id} value={j.id}>
                        V{j.version} · {j.head_sha?.slice(0, 8)}
                        {j.read_only ? '（历史）' : '（当前）'}
                      </option>
                    ))}
                  </select>
                </label>
                {tab === 'review' && compareJob && (
                  <button className="btn white" onClick={() => setTab('compare')}>
                    <GitCompareArrows size={16} />
                    对比版本
                  </button>
                )}
              </div>
            </div>
            <Workbench
              key={destination.id}
              initialPath={destination.path}
              job={job}
              initial={plan}
              sync={setPlan}
              notify={notify}
              tab={tab}
              setTab={setTab}
              versions={versions}
              open={open}
            />
          </main>
        ) : (
          <div className="empty-page">
            {loading ? (
              <>
                <LoaderCircle size={22} className="spin" />
                载入已保存的审阅…
              </>
            ) : (
              <>
                <Layers size={32} />
                <h2>开始一次 PR 审阅</h2>粘贴公开 PR 链接或选择一个可用案例。
              </>
            )}
          </div>
        )}
      </div>
      {modal === 'history' && <HistoryView jobs={jobs} close={() => setModal(undefined)} open={open} />}
      {modal === 'help' && (
        <Modal title="使用 ReviewPilot" close={() => setModal(undefined)}>
          <div className="help">
            <h3>开始审阅</h3>
            {showcase ? <p>
              本站回放五个已保存的公开 PR。打开 Goose 看类型变动，切换 Django 或 Parcel Relay 对比两次提交。
              在 Hermes 中试写双语评论。<a className="text-link" href={repo} target="_blank" rel="noreferrer">在本地分析新的 PR</a>
            </p> : <p>
              按 / 输入公开 PR 地址。在线分析会向 DeepSeek 发送 PR
              描述与选取的代码片段。示例和历史记录直接读取本地快照。
            </p>}
            <h3>机械抽样</h3>
            <p>先亲审代表样本，才能批量接受同模式文件。与样本有差异的文件必须单独核对。</p>
            <h3>版本对比</h3>
            <p>对照模型复用与人工继承。绿灯表示可以开始审阅。引文校验只确认原文存在，风险结论仍由你判断。</p>
            <h3>数据保存在本机</h3>
            {showcase ? <p>审阅进度和草稿只保存在此浏览器，重置会清除演示中的编辑。Pro 展示历史结果，不会调用模型。
              <a className="text-link" target="_blank" rel="noreferrer" href={import.meta.env.BASE_URL + 'showcase/THIRD_PARTY_NOTICES.txt'}>示例来源与许可</a>
            </p> : <p>审阅决定与评论草稿自动保存到 SQLite。复制后由你选择是否发布，工作台不会写入 GitHub。</p>}
          </div>
        </Modal>
      )}
      {notice && (
        <div className="toast" role="status">
          <Check size={16} />
          {notice}
        </div>
      )}
    </>
  )
}

function Progress({ job }: { job: Job }) {
  const i = Object.keys(stages).indexOf(job.stage)
  const event = job.events.at(-1)
  return (
    <div className="progress" data-testid="progress" role="status">
      <div className="flex items-center gap-2">
        <LoaderCircle size={17} className="spin violet" />
        <b>
          {job.repo} #{job.pr}
        </b>
        <span>{event?.detail || stages[job.stage]}</span>
      </div>
      <div className="steps">
        {Object.entries(stages).map(([key, name], n) => (
          <span key={key} className={i === n ? 'active' : n < i && job.stages.includes(key) ? 'done' : ''}>
            {n < i && job.stages.includes(key) ? <Check size={12} /> : <i />}
            {name}
          </span>
        ))}
      </div>
    </div>
  )
}

function HistoryView({ jobs, close, open }: { jobs: Job[]; close: () => void; open: (j: Job) => void }) {
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState<string[]>([])
  const rows = jobs.filter((j) =>
    (j.repo + ' ' + j.pr + ' ' + j.title).toLowerCase().includes(query.trim().toLowerCase()),
  )
  const buckets = new Map<string, Job[]>()
  rows.forEach((j) => {
    const k = j.repo + '-' + j.pr + '-' + (j.preset ?? 'live')
    buckets.set(k, [...(buckets.get(k) || []), j])
  })
  return (
    <Modal title="历史记录" close={close}>
      <div className="history-body">
        <label className="input-wrap">
          <Search size={16} />
          <input
            placeholder="搜索仓库、编号或标题"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        <div className="history-list">
          {[...buckets].map(([k, items]) => {
            items.sort((a, b) => b.version - a.version)
            const j = items[0]
            return (
              <div key={k}>
                <div className="flex gap-2 items-center">
                  <button
                    className="history-row"
                    data-testid={j.preset ? 'history-' + j.pr : 'live-' + j.id}
                    onClick={() => open(j)}
                  >
                    <Brand name={j.preset || 'github'} />
                    <span className="flex-1 min-w-0">
                      <b>
                        {j.repo} #{j.pr}
                      </b>
                      <span className="truncate block">
                        {j.title || (j.error ? explain(j.error.code) : stages[j.stage])}
                      </span>
                    </span>
                    {j.review_gate ? (
                      <Verdict value={j.review_gate} />
                    ) : (
                      <span>{j.status === 'failed' ? '失败' : stages[j.stage]}</span>
                    )}
                  </button>
                  {items.length > 1 ? (
                    <button
                      className="btn white"
                      onClick={() =>
                        setExpanded((old) => (old.includes(k) ? old.filter((x) => x !== k) : [...old, k]))
                      }
                    >
                      {items.length} 版本 <ChevronDown size={13} />
                    </button>
                  ) : (
                    <span className="history-single">V{j.version}</span>
                  )}
                </div>
                {expanded.includes(k) &&
                  items.map((it) => (
                    <button key={it.id} className="version-row" onClick={() => open(it)}>
                      <Clock3 size={13} />V{it.version} <code>{it.head_sha?.slice(0, 8)}</code>
                      {it.status === 'failed'
                        ? '分析失败'
                        : !isDone(it)
                          ? stages[it.stage]
                          : it.read_only
                            ? '历史快照'
                            : '当前版本'}
                      {it.review_gate && <Verdict value={it.review_gate} />}
                    </button>
                  ))}
              </div>
            )
          })}
          {!rows.length && <p className="empty">找不到匹配的记录</p>}
        </div>
      </div>
    </Modal>
  )
}
createRoot(document.getElementById('root')!).render(<App />)
