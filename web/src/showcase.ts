import type { Decision, Diff, Job, Opinion, Plan, Rework, Source, Workspace } from './types'

type Bundle = {
  plan: Plan
  diffs: Record<string, Diff>
  sources: Record<string, Source>
  manual: Record<string, Opinion>
}
type Session = Pick<Plan, 'workspace' | 'iteration' | 'review_gate'> & { replay?: string }
type Change = { expected_revision: number; head_sha: string; states: Decision[]; requests: Rework[] }

const prefix = 'reviewpilot.showcase.v1.'
const saved = (id: string) => JSON.parse(localStorage.getItem(prefix + id) ?? 'null') as Session | null
const bundles = new Map<string, Promise<Bundle>>()
let index: Promise<{jobs: Job[]}> | null = null

async function load<T>(name: string): Promise<T> {
  if (!/^(index|demo-[a-z0-9-]+)$/.test(name)) throw new Error('示例不存在。')
  const response = await fetch(import.meta.env.BASE_URL + 'showcase/' + name + '.json')
  if (!response.ok) throw new Error('示例未加载，请刷新重试。')
  return response.json()
}

function check(condition: unknown): asserts condition {
  if (!condition) throw new Error('当前审阅已更新，请重新打开案例。')
}

function applyDecision(s: Session, p: Plan, body: Change) {
  const v = s.iteration
  check(body.expected_revision === v.revision && body.head_sha === p.snapshot.head_sha)
  const touched = new Set(body.states.map(row => row.path))
  const states = new Map(v.states.map(row => [row.path, row]))
  const files = new Map(p.files.map(row => [row.path, row]))
  for (const { path, status } of body.states) {
    const target = states.get(path)
    const file = files.get(path)
    check(target && file)
    if (status === 'accepted') {
      const group = p.groups.find(g => g.paths.includes(path))
      check(group && group.samples.length && !group.exceptions.includes(path))
      check(file.method === 'sample' && ['pending', 'stale'].includes(target.status))
      check((s.workspace.scope_overrides[path] ?? file.scope) !== 'possibly_unrelated')
      check(group.samples.every(r => states.get(r)?.status === 'reviewed' && !touched.has(r)))
    }
    target.status = status
    target.reason = '本次演示中的审阅决定。'
  }
  for (const group of p.groups) {
    if (group.samples.some(r => states.get(r)?.status !== 'reviewed')) {
      for (const path of group.paths) {
        const row = states.get(path)
        if (row?.status === 'accepted') {
          row.status = 'stale'
          row.reason = '代表样本需要重新审阅。'
        }
      }
    }
  }
  for (const request of body.requests) {
    check(files.has(request.path))
    v.requests.push({ ...request, status: 'pending', citations: [], reason: '仅保存在当前浏览器。' })
  }
  v.revision++
  v.changes.stale = v.states.filter(r => r.status === 'stale').map(r => r.path)
  v.changes.inherited = v.changes.inherited.filter(r => !touched.has(r) && !v.changes.stale.includes(r))
  const pending = v.states.some(r => ['needs_evidence', 'stale'].includes(r.status)) ||
    v.requests.some(r => r.status !== 'resolved')
  s.review_gate = p.readiness === 'ready' && pending ? 'needs_context' : p.readiness
  return { iteration: v, review_gate: s.review_gate }
}

export async function replay(path: string, body?: unknown, signal?: AbortSignal): Promise<unknown> {
  const { jobs } = await (index ??= load<{jobs: Job[]}>('index').catch(error => { index = null; throw error }))
  signal?.throwIfAborted()
  if (path === '/jobs' && !body) return {
    jobs: jobs.map(j => ({ ...j, review_gate: saved(j.id)?.review_gate ?? j.review_gate })),
  }
  const [route, query] = path.split('?')
  const [, base, id, action] = route.split('/')
  const job = jobs.find(row => row.id === id)
  check(job && base === 'jobs')
  if (!bundles.has(id)) bundles.set(id, load<Bundle>(id).catch(error => { bundles.delete(id); throw error }))
  const bundle = await bundles.get(id)!
  signal?.throwIfAborted()
  const { plan: p, manual } = bundle
  const data = new URLSearchParams(query)
  const s: Session = saved(id) ?? structuredClone({
    workspace: p.workspace, iteration: p.iteration, review_gate: p.review_gate,
  })
  const persist = () => localStorage.setItem(prefix + id, JSON.stringify(s))
  if (!body) {
    if (action === 'plan') return {
      ...p, ...s, replay_path: Object.keys(manual)[0],
      manual_reviews: s.replay && manual[s.replay] ? [manual[s.replay]] : [],
    }
    if (action === 'diff') {
      const diff = bundle.diffs[data.get('path')!]
      check(diff)
      return diff
    }
    if (action === 'source') {
      const key = JSON.stringify([data.get('path'), data.get('side'), Number(data.get('start_line')), Number(data.get('end_line'))])
      const source = bundle.sources[key]
      check(source)
      return source
    }
  }
  check(!job.read_only && body)
  if (action === 'decisions') {
    const result = applyDecision(s, p, body as Change)
    persist()
    return result
  }
  if (action === 'workspace') {
    const { expected_revision, ...edits } = body as Partial<Workspace> & { expected_revision: number }
    check(s.workspace.revision === expected_revision)
    s.workspace = { ...s.workspace, ...edits, revision: expected_revision + 1 }
    persist()
    return s.workspace
  }
  if (action === 'second-opinion') {
    const file = (body as { path: string }).path
    check(Object.hasOwn(manual, file))
    s.replay = file
    persist()
    return manual[file]
  }
  throw new Error('请在本地工作台分析新的 PR。')
}
