import { useState, type FormEvent } from 'react'
import {
  Check,
  ChevronDown,
  ChevronUp,
  ClipboardCheck,
  Copy,
  Eye,
  FilePenLine,
  GitPullRequest,
  Link2,
  LoaderCircle,
  Plus,
  RotateCcw,
  Square,
  SquareCheckBig,
} from 'lucide-react'
import {
  basename,
  showcase,
  repoURL,
  type Citation,
  type CommentText as Text,
  type Context,
  type Language,
  type Rework,
  type Workspace,
} from './types'
import { FileIcon, Modal } from './shared'
import './draft.css'

type Row = {
  id: string
  kind: string
  paths: string[]
  text: Text
  legacy?: string
  href?: string
  location?: string
}
type Source = Pick<Context, 'plan' | 'scope' | 'status'>
const kinds = { add_test: '补充回归测试', change_text: '新增指定内容', remove_change: '移除文件改动' }
const labels = {
  scope: '改动范围',
  workspace: '工作区依赖',
  config: '配置改动',
  contract: '声明冲突',
  test: '回归测试',
  conflict: '合并冲突',
  artifacts: '构建产物',
  risk: '接口契约',
}
const fields = { zh: 'draft_text', en: 'draft_en' } as const
const languages = ['en', 'zh'] as const

function code(text: string) {
  const marker = '`'.repeat(1 + Math.max(0, ...(text.match(/`+/g) ?? []).map((m) => m.length)))
  const pad = text.startsWith('`') || text.endsWith('`') ? ' ' : ''
  return marker + pad + text + pad + marker
}

function instruction(r: Rework): Text {
  if (r.kind === 'remove_change') {
    return { en: 'Could you leave this file out of the PR?', zh: '能把这个文件的改动移出这次 PR 吗？' }
  }
  if (r.kind === 'change_text') {
    return {
      en: 'Could you add ' + code(r.contains!) + ' here?',
      zh: '这里能补上 ' + code(r.contains!) + ' 吗？',
    }
  }
  const path = r.test_path ? code(r.test_path) : ''
  const literal = r.contains ? code(r.contains) : ''
  return {
    en:
      'Could you add a regression test' +
      (path ? ' in ' + path : '') +
      (literal ? ' with an assertion using ' + literal : ' that fails before this change') +
      '?',
    zh:
      '能' +
      (path ? '在 ' + path + ' 里' : '') +
      (literal ? '补个回归用例，用 ' + literal + ' 断言结果吗？' : '补个改动前会失败的回归用例吗？'),
  }
}

function question(outside: boolean, needs: boolean): Text {
  if (outside && needs)
    return {
      en: 'Could you split this out or share a test that shows why this PR needs it?',
      zh: '能把这项改动拆出去，或贴个用例说明为什么这次必须一起改吗？',
    }
  if (outside)
    return {
      en: 'Could you split this out if it can ship separately?',
      zh: '如果可以独立合并，能单独提个 PR 吗？',
    }
  return {
    en: 'Could you share the command you ran and the result?',
    zh: '能贴一下验证这项改动用的命令和结果吗？',
  }
}

function manualText({ plan }: Source, paths: string[], ask: Text): Text {
  const fact = paths.length === 1 ? plan.comments.facts[paths[0]] : undefined
  const names = paths.map(code)
  return {
    en: (fact?.en || 'This PR also changes ' + names.join(', ') + '.') + ' ' + ask.en,
    zh: (fact?.zh || '这次还改了 ' + names.join('、') + '。') + ask.zh,
  }
}

function attachSource(row: Row, plan: Context['plan'], citations: Citation[]) {
  const exact = citations.filter((c) => c.verification === 'exact_match')
  const direct = exact.filter((c) => row.paths.includes(c.path))
  const cite = direct.find((c) => c.side === 'head') ?? direct[0] ?? exact[0]
  if (!cite) return
  const path = cite.path
    .split('/')
    .map((part) => encodeURIComponent(part).replace(/\(/g, '%28').replace(/\)/g, '%29'))
    .join('/')
  row.location = 'L' + cite.start_line + (cite.end_line !== cite.start_line ? '-L' + cite.end_line : '')
  row.href = repoURL(plan) + '/blob/' + cite.commit_sha + '/' + path + '#' + row.location
}

export function draftRows(ctx: Source): Row[] {
  const { plan, scope, status } = ctx
  if (!plan.snapshot_verified) return []
  const files = new Map(plan.files.map((f) => [f.path, f]))
  const evidence = new Map(plan.evidence.map((e) => [e.id, e]))
  const open = new Map<string, Rework[]>()
  const groupedRemovals = new Set<string>()
  for (const r of plan.iteration.requests) {
    if (r.status === 'resolved') continue
    const requests = open.get(r.path) ?? []
    requests.push(r)
    open.set(r.path, requests)
  }
  const rows: Row[] = []
  // The original item order is stable across languages and previous workspace selections.
  for (const [i, item] of plan.comments.items.entries()) {
    let paths = item.paths
    let text: Text = item
    if (item.kind === 'scope') {
      paths = paths.filter((p) => {
        const file = files.get(p)
        return file && scope(file) === 'possibly_unrelated'
      })
      if (!paths.length) continue
      if (paths.length !== item.paths.length) text = manualText(ctx, paths, question(true, false))
    }
    const row: Row = {
      id: 'plan:' + i,
      paths,
      text,
      kind: labels[item.kind],
      legacy: plan.draft[i]?.text,
    }
    // One generated package folder may have a removal condition for each file.
    // Keep the individual checks in revision history without repeating the same comment.
    if (
      item.kind === 'artifacts' &&
      paths.every((p) => open.get(p)?.some((r) => r.kind === 'remove_change'))
    ) {
      paths.forEach((p) => groupedRemovals.add(p))
      row.kind = '下轮核验'
    }
    const citations = item.evidence_ids.flatMap((id) => evidence.get(id)?.citations ?? [])
    if (item.kind === 'risk' && !citations.length) {
      citations.push(...(plan.routing.dispute.citations ?? []).filter((c) => paths.includes(c.path)))
    }
    attachSource(row, plan, citations)
    rows.push(row)
  }
  for (const f of plan.files) {
    const path = f.path
    const grouped = groupedRemovals.has(path)
    const requests = (open.get(path) ?? []).filter((r) => !grouped || r.kind !== 'remove_change')
    if (grouped && !requests.length) continue
    const outside = scope(f) === 'possibly_unrelated' && f.scope !== 'possibly_unrelated'
    const needs = status[path] === 'needs_evidence'
    if (!outside && !needs && !requests.length) continue
    // Keep the original manual ID for the first request. Additional conditions get their own short comments.
    const actions = requests.length ? requests.map(instruction) : [question(outside, needs)]
    actions.forEach((ask, index) => {
      rows.push({
        id: index ? 'request:' + requests[index].id : 'manual:' + path,
        paths: [path],
        text: manualText(ctx, [path], ask),
        kind: requests.length ? '下轮核验' : '人工标记',
      })
    })
  }
  return rows
}

const linkText = (r: Row, lang: Language) => (lang === 'en' ? 'Source' : '原文') + ' · ' + r.location
const link = (r: Row, lang: Language) => '[' + linkText(r, lang) + '](' + r.href + ')'
const line = (r: Row, lang: Language, text = r.text[lang]) =>
  '- [ ] ' + text + (r.href ? ' ' + link(r, lang) : '')
const markdown = (rows: Row[], lang: Language) => rows.map((r) => line(r, lang)).join('\n')
const selected = (rows: Row[], ids: string[] | null) => {
  if (ids === null) return rows
  const include = new Set(ids)
  return rows.filter((r) => include.has(r.id))
}

// Change intact generated lines only. Keep handwritten paragraphs in their original language.
function reconcile(before: Row[], after: Row[], text: string, lang: Language) {
  const previous = markdown(before, lang)
  const generated = markdown(after, lang)
  if (previous === generated) return text
  if (text === previous) return null
  if (!previous && text.startsWith('\n')) return generated + text
  if (previous && text.startsWith(previous + '\n')) return generated + text.slice(previous.length)
  const existing = new Map<string, string>()
  for (const row of before) {
    existing.set(line(row, lang), row.id)
    if (lang === 'zh' && row.legacy) existing.set(line(row, lang, row.legacy), row.id)
  }
  const next = new Map(after.map((r) => [r.id, line(r, lang)]))
  const oldIds = new Set(before.map((r) => r.id))
  const output: string[] = []
  let insertAt = 0
  for (const original of text.split('\n')) {
    const id = existing.get(original)
    if (id === undefined) {
      output.push(original)
      continue
    }
    if (next.has(id)) output.push(next.get(id)!)
    insertAt = output.length
  }
  const additions = after.filter((r) => !oldIds.has(r.id)).map((r) => line(r, lang))
  output.splice(insertAt, 0, ...additions.filter((value) => !output.includes(value)))
  const result = output.join('\n')
  return result === generated ? null : result
}

function reconcileBoth(workspace: Workspace, before: Row[], after: Row[]) {
  const updates: Partial<Workspace> = {}
  for (const lang of languages) {
    const key = fields[lang]
    const text = workspace[key]
    if (text == null) continue
    const value = reconcile(before, after, text, lang)
    if (value !== text) updates[key] = value
  }
  return updates
}

export function syncDraft(ctx: Context, next: Source): Partial<Workspace> {
  const { workspace } = ctx
  const ids = workspace.selected_drafts
  if (ids === null && workspace.draft_text == null && workspace.draft_en == null) return {}
  const before = draftRows(ctx)
  const after = draftRows(next)
  const oldIds = new Set(before.map((b) => b.id))
  const newIds =
    ids === null ? null : after.filter((r) => ids.includes(r.id) || !oldIds.has(r.id)).map((r) => r.id)
  const updates = reconcileBoth(workspace, selected(before, ids), selected(after, newIds))
  if (JSON.stringify(newIds) !== JSON.stringify(ids)) updates.selected_drafts = newIds
  return updates
}

function NextReview({ ctx, locked }: { ctx: Context; locked: boolean }) {
  const { path, plan } = ctx
  const [form, setForm] = useState(false)
  const [kind, setKind] = useState<Rework['kind']>(
    ctx.scope(ctx.file) === 'possibly_unrelated' ? 'remove_change' : 'add_test',
  )
  const [contains, setContains] = useState('')
  const [testPath, setTestPath] = useState('')
  const [feedback, setFeedback] = useState('')
  const test = kind === 'add_test' ? testPath.trim() : ''
  const literal = kind === 'remove_change' ? '' : contains.trim()
  const request = {
    kind,
    path,
    ...(test ? { test_path: test } : {}),
    ...(literal ? { contains: literal } : {}),
  }
  const duplicate = plan.iteration.requests.some(
    (r) =>
      r.status !== 'resolved' &&
      r.kind === kind &&
      r.path === path &&
      r.test_path === request.test_path &&
      r.contains === request.contains,
  )
  const badTest =
    !!test &&
    (!/(?:^|\/)(?:__tests__|tests?|specs?)\/|(?:^|\/)test_|[._-](?:test|spec)\./i.test(test) ||
      test.split('/').some((part) => !part || part === '.' || part === '..') ||
      /[\\:]/.test(test))
  const hint = badTest
    ? '请填写仓库内的测试路径，例如 tests/test_main.py。'
    : duplicate
      ? '这条条件已在核验清单中。'
      : kind === 'remove_change'
        ? '核对该文件和重命名记录是否已移出改动清单。'
        : kind === 'change_text'
          ? '核对文件新增行是否包含指定文本。'
          : '核对新增的测试和断言，执行结果仍需人工确认。'
  async function submit(e: FormEvent) {
    e.preventDefault()
    if (locked || ctx.busy || badTest || duplicate || (kind === 'change_text' && !literal)) return
    const ok = await ctx.decide(
      [{ path, status: 'needs_evidence' }],
      [{ ...request, id: 'review-' + crypto.randomUUID() }],
    )
    setFeedback(ok ? (showcase ? '已保存在本浏览器，历史快照不会重新分析。' : '已记录，下一版本将自动核验。') : '暂时无法记录，请核对条件和当前版本。')
    if (ok) {
      setForm(false)
      setContains('')
      setTestPath('')
    }
  }
  return (
    <div className="rp-next">
      <button
        className="rp-next-toggle"
        type="button"
        disabled={locked}
        aria-expanded={form}
        data-testid="recheck-open"
        onClick={() => {
          setForm(!form)
          setFeedback('')
        }}
      >
        <GitPullRequest size={15} />
        设置下轮核验条件{form ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
      </button>
      {feedback && <p role="status">{feedback}</p>}
      {form && (
        <form className="rp-next-form" onSubmit={submit}>
          <div title={path} className="rp-next-file">
            <FileIcon path={path} />
            <code>{path}</code>
          </div>
          <select
            aria-label="核验条件"
            value={kind}
            onChange={(e) => setKind(e.target.value as Rework['kind'])}
          >
            {Object.entries(kinds).map(([k, v]) => (
              <option value={k} key={k}>
                {v}
              </option>
            ))}
          </select>
          {kind === 'add_test' && (
            <input
              aria-label="测试文件路径"
              maxLength={512}
              value={testPath}
              onChange={(e) => setTestPath(e.target.value)}
              placeholder="测试文件路径（可选）"
            />
          )}
          {kind !== 'remove_change' && (
            <input
              aria-label="核验文本"
              required={kind === 'change_text'}
              maxLength={240}
              value={contains}
              placeholder={kind === 'change_text' ? '新增行中应包含的文本' : '测试中应包含的文本（可选）'}
              onChange={(e) => setContains(e.target.value)}
            />
          )}
          <p className={badTest || duplicate ? 'amber' : ''}>{hint}</p>
          <button
            className="btn white"
            type="submit"
            data-testid="recheck-submit"
            disabled={ctx.busy || badTest || duplicate || (kind === 'change_text' && !literal)}
          >
            {ctx.busy ? <LoaderCircle className="spin" size={14} /> : <Plus size={14} />}
            标为需补证据并加入清单
          </button>
        </form>
      )}
    </div>
  )
}

function Preview({ value, rows, lang }: { value: string; rows: Row[]; lang: Language }) {
  const links = new Map(rows.filter((r) => r.href).map((r) => [link(r, lang), r]))
  return (
    <div className="rp-draft-preview" data-testid="draft-preview" lang={lang}>
      {value.split('\n').map((raw, i) => {
        const task = raw.match(/^- \[([ xX])\] /)
        const content = task ? raw.slice(task[0].length) : raw
        return (
          <div className={task ? 'rp-preview-task' : ''} key={i}>
            {task && (task[1] === ' ' ? <Square size={15} /> : <SquareCheckBig size={15} />)}
            <div>
              {content
                .split(
                  /(`[^`]+`|\*\*[^*]+\*\*|\[(?:原文|Source) · L[\dL-]+\]\(https:\/\/github\.com\/[^)]+\))/g,
                )
                .map((part, n) => {
                  const source = links.get(part)
                  if (source)
                    return (
                      <a key={n} href={source.href} target="_blank" rel="noreferrer">
                        {linkText(source, lang)}
                      </a>
                    )
                  if (part.startsWith('`') && part.endsWith('`') && part.length > 1)
                    return <code key={n}>{part.slice(1, -1)}</code>
                  if (part.startsWith('**') && part.endsWith('**')) return <b key={n}>{part.slice(2, -2)}</b>
                  return part
                })}
            </div>
          </div>
        )
      })}
    </div>
  )
}

type Props = { ctx: Context; close: () => void; problem: string; saving: boolean }
export function Draft({ ctx, close, problem, saving }: Props) {
  const { workspace, job, update } = ctx
  // Old workspaces used draft_text for Chinese. Surface that edit before applying the PR language default.
  const [lang, setLang] = useState<Language>(
    workspace.draft_language ?? (workspace.draft_text != null ? 'zh' : ctx.plan.comments.language),
  )
  const [preview, setPreview] = useState(false)
  const [copied, setCopied] = useState<string | null>(null)
  const [copyProblem, setCopyProblem] = useState(false)
  const [undo, setUndo] = useState<Partial<Record<Language, { original: string; generated: string }>>>({})
  const locked = ctx.busy || !!problem
  const rows = draftRows(ctx),
    active = selected(rows, workspace.selected_drafts)
  const key = fields[lang]
  const automatic = markdown(active, lang)
  const value = workspace[key] ?? automatic
  const edited = workspace[key] != null
  const restore = undo[lang]?.generated === automatic ? undo[lang]?.original : undefined
  const all = rows.length === active.length
  function choose(next: Row[]) {
    setUndo({})
    update({
      selected_drafts: next.map((r) => r.id),
      ...reconcileBoth(workspace, active, next),
    })
  }
  function switchLanguage(next: Language) {
    if (next === lang) return
    setLang(next)
    setCopied(null)
    setCopyProblem(false)
    if (!job.read_only && !problem) update({ draft_language: next })
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(value)
      setCopyProblem(false)
    } catch {
      setCopyProblem(true)
      setPreview(false)
      requestAnimationFrame(() =>
        document.querySelector<HTMLTextAreaElement>('[data-testid="draft-text"]')?.select(),
      )
    }
  }
  return (
    <Modal wide title="返工与补证据" close={close}>
      <div className="rp-draft">
        <div className="rp-draft-columns">
          <section className="rp-draft-list">
            <div className="rp-draft-tools">
              <h3>待确认事项</h3>
              <span className="rp-draft-count">
                {active.length} / {rows.length}
              </span>
              {!!rows.length && !locked && (
                <button onClick={() => choose(all ? [] : rows)}>{all ? '全不选' : '全选'}</button>
              )}
            </div>
            <div className="rp-draft-items">
              {!rows.length && (
                <div className="rp-draft-empty">
                  <ClipboardCheck size={24} />
                  <b>暂时没有返工项</b>
                  <p>可将文件标为「需补证据」，或为当前文件添加下轮核验条件。</p>
                </div>
              )}
              {rows.map((row) => {
                const checked = active.includes(row)
                return (
                  <label className={'rp-draft-option' + (checked ? ' is-active' : '')} key={row.id}>
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={locked}
                      data-testid="draft-item"
                      data-id={row.id}
                      aria-label={row.kind + ' ' + row.paths.join('、')}
                      onChange={() => choose(rows.filter((r) => (r === row ? !checked : active.includes(r))))}
                    />
                    <span className="rp-draft-body">
                      <span className="rp-draft-label" title={row.paths.join('\n')}>
                        <strong>{row.paths.length ? basename(row.paths[0]) : '本次改动'}</strong>
                        {row.paths.length > 1 && <span>+{row.paths.length - 1}</span>}
                        <small
                          className={row.href ? 'green' : row.id.startsWith('manual:') ? 'violet' : 'muted'}
                        >
                          {row.href && <Link2 size={12} />}
                          {row.kind}
                        </small>
                      </span>
                      <span className="rp-draft-description">{row.text.zh.replaceAll('`', '')}</span>
                    </span>
                  </label>
                )
              })}
            </div>
            {!job.read_only && <NextReview ctx={ctx} locked={locked} />}
          </section>
          <section className="rp-draft-editor">
            <div className="rp-draft-tools rp-editor-tools">
              <h3>评论草稿</h3>
              <div className="rp-draft-switch rp-lang-switch" role="group" aria-label="评论语言">
                {languages.map((language) => (
                  <button
                    key={language}
                    data-testid={'draft-lang-' + language}
                    aria-pressed={lang === language}
                    onClick={() => switchLanguage(language)}
                  >
                    {language === 'en' ? 'EN' : '中文'}
                  </button>
                ))}
              </div>
              <div className="rp-draft-switch" role="group" aria-label="显示方式">
                <button aria-pressed={!preview} onClick={() => setPreview(false)}>
                  <FilePenLine size={14} />
                  编辑
                </button>
                <button aria-pressed={preview} onClick={() => setPreview(true)}>
                  <Eye size={14} />
                  预览
                </button>
              </div>
            </div>
            {preview ? (
              <Preview key={lang} value={value} rows={rows} lang={lang} />
            ) : (
              <textarea
                key={lang}
                lang={lang}
                data-testid="draft-text"
                aria-label="Markdown 评论草稿"
                spellCheck={false}
                readOnly={locked}
                value={value}
                maxLength={200000}
                placeholder="勾选左侧事项，或在这里写下你的审阅意见…"
                onChange={(e) => {
                  setUndo({ ...undo, [lang]: undefined })
                  setCopied(null)
                  update({
                    [key]: e.target.value === automatic ? null : e.target.value,
                    draft_language: lang,
                  })
                }}
              />
            )}
            <div className="rp-draft-meta">
              <span>{edited ? '已手写修改 · 仅同步未改写的条目' : '两种语言共享勾选，手写内容分别保留'}</span>
              {(edited || restore !== undefined) && !locked && (
                <button
                  onClick={() => {
                    setUndo({
                      ...undo,
                      [lang]: edited ? { original: value, generated: automatic } : undefined,
                    })
                    update({ [key]: edited ? null : restore, draft_language: lang })
                  }}
                >
                  <RotateCcw size={12} />
                  {edited ? '按清单重建' : '撤销重建'}
                </button>
              )}
            </div>
          </section>
        </div>
        <div className="rp-draft-footer">
          <span className={problem || copyProblem ? 'amber' : 'muted'} role="status">
            {problem ||
              (copyProblem && '已选中文本，请手动复制。') ||
              (job.read_only ? '历史只读' : saving ? '正在保存…' : '已保存到本地 · 不会发布到 GitHub')}
          </span>
          <button className="btn white" onClick={close}>
            关闭
          </button>
          <button className="btn primary" data-testid="copy-draft" disabled={!value.trim()} onClick={copy}>
            {copied === value ? (
              <>
                <Check size={15} />
                已复制
              </>
            ) : (
              <>
                <Copy size={15} />
                复制 Markdown
              </>
            )}
          </button>
        </div>
      </div>
    </Modal>
  )
}
