import { useEffect, useRef, useState } from 'react'
import {
  ArrowRight,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  ChevronsDownUp,
  CircleCheckBig,
  CircleDashed,
  ClipboardList,
  FileDiff,
  Files,
  Filter,
  GitBranch,
  Layers,
  LockKeyhole,
  Search,
  ShieldCheck,
  TriangleAlert,
  X,
} from 'lucide-react'
import {
  api,
  basename,
  coverage,
  jobPath,
  num,
  roles,
  scopes,
  statusNames,
  type Context,
  type Decision,
  type FileRow,
  type Job,
  type Plan,
  type Rework,
  type Scope,
  type Status,
  type Tab,
  type Workspace,
} from './types'
import { FileIcon, Modal, ReviewStatus } from './shared'
import { DiffPane } from './Diff'
import { Draft, draftRows, syncDraft } from './Draft'
import { Evidence } from './Evidence'
import { Compare } from './Compare'

type Props = {
  job: Job
  initial: Plan
  initialPath?: string
  sync: React.Dispatch<React.SetStateAction<Plan | undefined>>
  notify: Context['notify']
  tab: Tab
  setTab: (t: Tab) => void
  versions: Job[]
  open: (j: Job, target?: Tab, path?: string) => void
}
type Section = { id: string; label: string; files: FileRow[]; samples: string[]; exceptions: string[] }
export function sections(plan: Plan, scope: Context['scope']) {
  const remaining = new Map(plan.files.map((f) => [f.path, f]))
  const result: Section[] = []
  function add(
    id: string,
    label: string,
    paths: string[],
    samples: string[] = [],
    exceptions: string[] = [],
  ) {
    const files: FileRow[] = []
    for (const p of paths) {
      const f = remaining.get(p)
      if (f) {
        files.push(f)
        remaining.delete(p)
      }
    }
    if (files.length) result.push({ id, label, files, samples, exceptions })
  }
  plan.groups
    .filter((g) => g.samples.length)
    .forEach((g, i) =>
      add(
        g.id,
        '机械重复 · ' + (i + 1),
        [...g.samples, ...g.exceptions, ...g.paths],
        g.samples,
        g.exceptions,
      ),
    )
  if (plan.iteration.previous_head_sha) {
    add('modified', '本轮修改', plan.iteration.changes.modified)
    add('added', '本轮新增', plan.iteration.changes.added)
  }
  const groups: Record<string, string[]> = {}
  for (const f of remaining.values()) {
    const s = scope(f)
    const k =
      s === 'supporting' ? ({ test: 'tests', docs: 'docs' } as Record<string, string>)[f.role] || s : s
    ;(groups[k] ??= []).push(f.path)
  }
  for (const [id, label] of Object.entries({
    core: scopes.core,
    possibly_unrelated: scopes.possibly_unrelated,
    unknown: scopes.unknown,
    supporting: scopes.supporting,
    tests: '配套测试',
    docs: '文档说明',
  }))
    add(id, label, groups[id] || [])
  return result
}
export function Workbench({ job, initial, initialPath, notify, tab, setTab, versions, open, sync }: Props) {
  const plan = initial
  const [workspace, setWorkspace] = useState(initial.workspace)
  const [busy, setBusy] = useState(false)
  const [saving, setSaving] = useState(false)
  const [problem, setProblem] = useState('')
  const [draft, setDraft] = useState(false)
  const [cards, setCards] = useState(false)
  const [pane, setPane] = useState('diff')
  const [path, setPath] = useState(
    () =>
      initialPath ??
      sections(initial, (f) => initial.workspace.scope_overrides[f.path] ?? f.scope)[0]?.files[0]?.path,
  )
  const queue = useRef(Promise.resolve()),
    revision = useRef(initial.workspace.revision),
    saveNo = useRef(0)
  const status: Record<string, Status> = Object.fromEntries(
    plan.iteration.states.map((r) => [r.path, r.status]),
  )
  const file = plan.files.find((f) => f.path === path) ?? plan.files[0]
  const done = Object.values(status).filter((s) => s === 'reviewed' || s === 'accepted').length
  function choose(p: string) {
    setPath(p)
    setCards(false)
    setPane('diff')
  }
  const scope = (f: FileRow) => workspace.scope_overrides[f.path] ?? f.scope
  function update(changes: Partial<Workspace>) {
    if (job.read_only || problem) return
    setWorkspace((w) => ({ ...w, ...changes }))
    setSaving(true)
    const n = ++saveNo.current
    queue.current = queue.current
      .then(async () => {
        if (revision.current < 0) return
        try {
          const result = await api<Workspace>(jobPath(job.id) + '/workspace', {
            ...changes,
            expected_revision: revision.current,
          })
          revision.current = result.revision
          if (n === saveNo.current)
            sync((old) => (old?.run_id === plan.run_id ? { ...old, workspace: result } : old))
        } catch (e) {
          revision.current = -1
          setProblem((e as Error).message + ' 本地编辑未保存，请先复制草稿。')
        }
      })
      .finally(() => {
        if (n === saveNo.current) setSaving(false)
      })
  }
  useEffect(() => {
    if (!saving) return
    const warn = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [saving])
  function setScope(s: Scope) {
    const overrides = { ...workspace.scope_overrides }
    if (file.scope === s) delete overrides[path]
    else overrides[path] = s
    update({
      scope_overrides: overrides,
      ...syncDraft(ctx, { scope: (f) => overrides[f.path] ?? f.scope, status, plan }),
    })
  }
  async function decide(states: Decision[], requests: Rework[] = []) {
    if (busy || job.read_only) return false
    setBusy(true)
    try {
      const result = await api<Pick<Plan, 'iteration' | 'review_gate'>>(jobPath(job.id) + '/decisions', {
        head_sha: plan.snapshot.head_sha,
        expected_revision: plan.iteration.revision,
        states,
        requests,
      })
      const patch = syncDraft(ctx, {
        scope,
        status: Object.fromEntries(result.iteration.states.map((s) => [s.path, s.status])),
        plan: { ...plan, ...result },
      })
      if (Object.keys(patch).length) update(patch)
      sync((old) => (old?.run_id === plan.run_id ? { ...old, ...result } : old))
      if (states.length > 1) notify('已抽样接受 ' + states.length + ' 个文件，异常文件保留独立审阅')
      if (requests.length) notify('已加入下一版本核验清单')
      return true
    } catch (e) {
      notify((e as Error).message)
      return false
    } finally {
      setBusy(false)
    }
  }
  if (tab === 'compare')
    return <Compare job={job} plan={plan} versions={versions} open={open} back={() => setTab('review')} />
  if (!file) return <div className="panel empty">此版本没有可展示的文件。{plan.warnings.join(' ')}</div>
  const ctx: Context = {
    job,
    plan,
    workspace,
    path,
    file,
    status,
    busy: busy || job.read_only,
    choose,
    scope,
    setScope,
    decide,
    update,
    notify,
    compare: () => setTab('compare'),
    openDraft: () => setDraft(true),
  }
  const groups = sections(plan, scope)
  const rows = draftRows(ctx)
  const selected = rows.filter((r) => workspace.selected_drafts?.includes(r.id) ?? true)
  return (
    <>
      {problem && (
        <div role="alert" className="banner danger">
          {problem}
        </div>
      )}
      {(!plan.snapshot_verified || job.status === 'degraded') && (
        <div className="banner">
          <TriangleAlert size={16} />
          {!plan.snapshot_verified
            ? '本地快照与记录无法核对，已暂停生成评论。请重新拉取 PR。'
            : plan.coverage.complete
              ? '部分证据未能核实，请在右侧查看具体疑点。'
              : '有文件未完整覆盖，点开覆盖详情查看原因。'}
        </div>
      )}
      <div className="workgrid panel">
        <Metrics ctx={ctx} done={done} />
        <div className="pane-switch">
          {[
            ['tree', '审阅树'],
            ['diff', '文件审阅'],
            ['evidence', '证据与分析'],
          ].map(([v, t]) => (
            <button key={v} className={pane === v ? 'active' : ''} onClick={() => setPane(v)}>
              {t}
            </button>
          ))}
        </div>
        <div className={'columns pane-' + pane}>
          <Tree ctx={ctx} groups={groups} />
          <DiffPane
            ctx={ctx}
            groups={groups}
            cards={cards}
            setCards={setCards}
            revealFile={initialPath === path}
          />
          <Evidence ctx={ctx} onManual={(review) => sync((old) => {
            if (old?.run_id !== plan.run_id) return old
            const previous = old.manual_reviews ?? []
            if (previous.some((r) => r.path === review.path && r.created_at === review.created_at)) return old
            return { ...old, manual_reviews: [...previous, review] }
          })} />
        </div>
        <footer className="work-footer flex items-center">
          <button className="draft-trigger" data-testid="open-draft" onClick={() => setDraft(true)}>
            <ClipboardList size={17} className="violet" />
            返工与补证据 <span className="count">{selected.length}</span>
            <ChevronUp size={15} />
          </button>
          <span className="divider" />
          <span className="save-indicator">
            {job.read_only ? (
              '历史只读'
            ) : problem ? (
              '未保存'
            ) : busy || saving ? (
              '正在保存…'
            ) : (
              <>
                <CircleCheckBig size={14} />
                已保存到本地
              </>
            )}
          </span>
          <button className="btn white ml-auto" onClick={() => setDraft(true)}>
            查看评论草稿 <ArrowRight size={14} />
          </button>
        </footer>
      </div>
      {draft && <Draft ctx={ctx} close={() => setDraft(false)} problem={problem} saving={saving} />}
    </>
  )
}

function Metrics({ ctx: { plan }, done }: { ctx: Context; done: number }) {
  const [show, setShow] = useState(false)
  const { complete, covered, total, counts, by_path } = plan.coverage
  const { full, reused, sampled, folded, uncovered } = counts
  const inspect = plan.files.filter((f) => f.method === 'inspect')
  const lines = (files: FileRow[]) => files.reduce((n, f) => n + f.added + f.removed, 0)
  const count = plan.files.length
  const inventoryOK = plan.snapshot_verified && plan.inventory === 'complete' && count === plan.expected_files
  const label = complete ? '覆盖完整' : !plan.snapshot_verified ? '快照待核对' : '局部覆盖'
  const shortcuts = [reused && '复用 ' + reused, sampled && '抽样 ' + sampled, folded && '折叠 ' + folded]
    .filter(Boolean)
    .join(' · ')
  const acquisition: Record<string, string> = {
    complete: '完整',
    partial: '部分获取',
    missing: '缺失',
    binary: '二进制',
  }
  const order = (f: FileRow) => ({ uncovered: 0, folded: 1, sampled: 2, reused: 3, full: 4 })[by_path[f.path]]
  return (
    <>
      <div className="metrics">
        <div>
          <Files />
          <span>原始变更</span>
          <b>{num(count)} 文件</b>
          <span className="slim">{num(lines(plan.files))} 行</span>
        </div>
        <div>
          <Filter />
          <span>建议精读</span>
          <b>{inspect.length} 文件</b>
          <span className="slim">{num(lines(inspect))} 行</span>
        </div>
        <div title="本轮模型读取了完整补丁的文件。复用、抽样和折叠单独计数。">
          <Layers />
          <span>本轮模型精读</span>
          <b>{full} 文件</b>
        </div>
        <button
          className="integrity"
          data-testid="coverage"
          data-complete={complete}
          onClick={() => setShow(true)}
          title="查看每个文件的补丁获取和处理方式"
        >
          {complete ? <ShieldCheck /> : <TriangleAlert />}
          {label} {covered}/{total}
          {shortcuts && ' · ' + shortcuts} <span className="slim">查看详情</span>
        </button>
        <div className="review-progress">
          <span>人工进度</span>
          <div>
            <i style={{ width: (count ? done / count : 0) * 100 + '%' }} />
          </div>
          <b>
            {done} <span>/ {count}</span>
          </b>
        </div>
      </div>
      {show && (
        <Modal title="覆盖详情" close={() => setShow(false)}>
          <div className="coverage">
            <p>
              {inventoryOK ? '清单拉取完整' : '清单未核齐'} {count}/{plan.expected_files} · 本轮精读 {full}
              {shortcuts && ' · ' + shortcuts}
              {uncovered > 0 && <b className="amber"> · 未完整覆盖 {uncovered}</b>}
            </p>
            <p className="muted">
              覆盖按审阅计划统计，与人工进度分开。未变文件可复用上轮判断，同模式文件由代表样本覆盖，折叠文件仅分析元数据。
            </p>
            {plan.warnings.length > 0 && (
              <details className="muted">
                <summary>查看处理记录（{plan.warnings.length}）</summary>
                {plan.warnings.map((w, i) => (
                  <p key={i}>{w}</p>
                ))}
              </details>
            )}
            <div className="coverage-row coverage-heading">
              <span>文件</span>
              <span>补丁获取</span>
              <span>模型处理</span>
            </div>
            {[...plan.files]
              .sort((a, b) => order(a) - order(b))
              .map((f) => (
                <div className="coverage-row" key={f.path}>
                  <code>{f.path}</code>
                  <span>{acquisition[f.acquisition] || '未核实'}</span>
                  <b
                    className={
                      by_path[f.path] === 'uncovered' ? 'amber' : by_path[f.path] === 'full' ? '' : 'violet'
                    }
                  >
                    {coverage(plan, f)}
                  </b>
                </div>
              ))}
          </div>
        </Modal>
      )}
    </>
  )
}

function Tree({ ctx, groups }: { ctx: Context; groups: Section[] }) {
  const { path, choose, status, decide, busy, scope, plan } = ctx
  const [search, setSearch] = useState(false)
  const [q, setQ] = useState('')
  const [closed, setClosed] = useState<string[]>([])
  const [expanded, setExpanded] = useState<string[]>([])
  const panel = useRef<HTMLDivElement>(null)
  function toggle(values: string[], id: string) {
    return values.includes(id) ? values.filter((v) => v !== id) : [...values, id]
  }
  useEffect(() => {
    const g = groups.find((g) => g.files.some((f) => f.path === path))
    if (g) {
      setClosed((c) => c.filter((v) => v !== g.id))
      if (g.files.some((f) => f.path === path && f.method === 'sample'))
        setExpanded((c) => [...new Set([...c, g.id])])
    }
  }, [path])
  // Keep navigation inside this panel even when the target is in a collapsed sample group.
  useEffect(() => {
    const list = panel.current
    const row = list?.querySelector<HTMLElement>('.tree-row.chosen')
    if (!list || !row) return
    const bounds = list.getBoundingClientRect(),
      selected = row.getBoundingClientRect()
    if (selected.top < bounds.top || selected.bottom > bounds.bottom)
      list.scrollTop += selected.top - bounds.top - (bounds.height - selected.height) / 2
  }, [path, expanded, closed, q])
  const match = (f: FileRow) => f.path.toLowerCase().includes(q.trim().toLowerCase())
  const names = new Map<string, number>()
  for (const f of plan.files) {
    const name = basename(f.path)
    names.set(name, (names.get(name) ?? 0) + 1)
  }
  return (
    <aside className="tree flex flex-col min-h-0">
      <div className="pane-title">
        <GitBranch size={17} />
        <h2>审阅树</h2>
        <span className="count">{plan.files.length}</span>
        <button
          className="icon ml-auto"
          title="查找文件"
          onClick={() => {
            setSearch(!search)
            setQ('')
          }}
        >
          <Search />
        </button>
        <button
          className="icon"
          title="折叠或展开全部"
          onClick={() => setClosed(closed.length ? [] : groups.map((g) => g.id))}
        >
          <ChevronsDownUp />
        </button>
      </div>
      {search && (
        <label className="input-wrap tree-search">
          <Search size={14} />
          <input autoFocus value={q} placeholder="按路径查找…" onChange={(e) => setQ(e.target.value)} />
          <button
            onClick={() => {
              setSearch(false)
              setQ('')
            }}
          >
            <X size={15} />
          </button>
        </label>
      )}
      <div ref={panel} className="tree-list scroll">
        {groups.map((g) => {
          const files = g.files.filter(match)
          if (!files.length) return null
          const sample = g.samples.length > 0,
            peers = files.filter((f) => f.method === 'sample'),
            others = files.filter((f) => f.method !== 'sample')
          const ready = g.samples.every((s) => status[s] === 'reviewed')
          const eligible = peers.filter(
            (f) =>
              !g.exceptions.includes(f.path) &&
              ['pending', 'stale'].includes(status[f.path]) &&
              scope(f) !== 'possibly_unrelated',
          )
          const collapsed = !q && closed.includes(g.id),
            show = q || expanded.includes(g.id)
          function row(f: FileRow) {
            const s = status[f.path],
              isSample = g.samples.includes(f.path),
              exception = g.exceptions.includes(f.path)
            const name = basename(f.path)
            const parent = (names.get(name) ?? 0) > 1 ? f.path.split('/').at(-2) || '根目录' : null
            const badge = isSample
              ? '样本'
              : exception
                ? '偏离'
                : f.method === 'fold'
                  ? '折叠'
                  : scope(f) === 'possibly_unrelated'
                    ? '范围外'
                    : null
            return (
              <button
                key={f.path}
                className={'tree-row ' + (f.path === path ? 'chosen' : '')}
                data-testid="file-row"
                data-path={f.path}
                data-status={s}
                data-method={f.method}
                data-group={g.id}
                aria-current={f.path === path ? 'true' : undefined}
                title={
                  f.path +
                  ' · ' +
                  (roles[f.role] || f.role) +
                  ' · ' +
                  scopes[scope(f)] +
                  ' · ' +
                  statusNames[s]
                }
                onClick={() => choose(f.path)}
              >
                <FileIcon path={f.path} />
                <span className="tree-label">
                  <span className="tree-name">{name}</span>
                  {parent && <small>{parent}/</small>}
                </span>
                {badge && <em className={exception || badge === '范围外' ? 'amber' : ''}>{badge}</em>}
                <ReviewStatus status={s} />
              </button>
            )
          }
          const Icon = collapsed ? ChevronRight : ChevronDown
          return (
            <section key={g.id}>
              <button
                className={'tree-heading ' + (g.id === 'possibly_unrelated' ? 'amber' : '')}
                aria-expanded={!collapsed}
                onClick={() => setClosed(toggle(closed, g.id))}
              >
                <Icon size={15} />
                {sample ? (
                  <Layers size={15} className="violet" />
                ) : g.id === 'added' || g.id === 'modified' ? (
                  <FileDiff size={15} className="violet" />
                ) : g.id === 'possibly_unrelated' ? (
                  <TriangleAlert size={15} />
                ) : (
                  <CircleDashed size={14} />
                )}
                {g.label}
                <span>{files.length}</span>
              </button>
              {!collapsed && (
                <>
                  {others.map(row)}
                  {sample && !!peers.length && (
                    <>
                      <button
                        className="peer-toggle"
                        data-testid="toggle-peers"
                        data-group={g.id}
                        onClick={() => setExpanded(toggle(expanded, g.id))}
                      >
                        {show ? <ChevronDown size={14} /> : <ChevronRight size={14} />}同模式文件 ·{' '}
                        {peers.length}
                      </button>
                      {show && peers.map(row)}
                      {!q && (
                        <button
                          className="btn batch"
                          disabled={busy || !ready || !eligible.length}
                          data-testid="batch-accept"
                          data-group={g.id}
                          onClick={() => decide(eligible.map((f) => ({ path: f.path, status: 'accepted' })))}
                        >
                          {ready ? <CheckCheck size={14} /> : <LockKeyhole size={13} />}
                          {!ready
                            ? '亲审样本后解锁批量接受'
                            : eligible.length
                              ? '批量接受 ' + eligible.length + ' 个文件'
                              : '无待接受文件'}
                        </button>
                      )}
                    </>
                  )}
                </>
              )}
            </section>
          )
        })}
        {!plan.files.some(match) && <p className="empty">没有匹配的文件</p>}
      </div>
    </aside>
  )
}
