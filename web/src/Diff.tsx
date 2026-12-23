import { useEffect, useMemo, useState } from 'react'
import {
  ArrowDown,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  CodeXml,
  ExternalLink,
  FileText,
  FoldVertical,
  Layers,
  LoaderCircle,
  Maximize2,
  MessageSquarePlus,
  RotateCcw,
  ShieldAlert,
  WrapText,
} from 'lucide-react'
import {
  api,
  basename,
  fileURL,
  jobPath,
  num,
  roles,
  scopes,
  statusNames,
  type Context,
  type Diff,
  type FileRow,
  type Scope,
} from './types'
import { FileIcon, Modal, ReviewStatus } from './shared'
import { fileSummary } from './insights'

type HunkLine = { kind: string; before?: number; after?: number; sign?: string; text: string }
function parse(diff: string) {
  let a = 0,
    b = 0,
    body = false
  const rows: HunkLine[] = []
  const lines = diff.split('\n')
  if (!lines.at(-1)) lines.pop()
  for (const line of lines) {
    const m = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/)
    if (m) {
      a = Number(m[1])
      b = Number(m[2])
      body = true
      rows.push({ kind: 'hunk', text: line })
      continue
    }
    if (!body || ![' ', '-', '+'].includes(line[0])) {
      rows.push({ kind: 'meta', text: line })
      continue
    }
    const sign = line[0]
    rows.push({
      kind: sign === '+' ? 'plus' : sign === '-' ? 'minus' : 'plain',
      before: sign !== '+' ? a++ : undefined,
      after: sign !== '-' ? b++ : undefined,
      sign,
      text: line.slice(1),
    })
  }
  return rows
}

const token =
  /("[^"\n]*"|'[^'\n]*'|#.*|\/\/.*|\b(?:def|class|return|for|in|from|import|as|except|if|elif|else|try|const|let|function|export|default|type|interface|new|bool|async|await|or|not|and|with|raise|pass|yield|while|finally|None|True|False|true|false|null|self|\d+)\b|[a-zA-Z_]\w*(?=\())/g
function highlight(text: string) {
  if (text.length > 1200) return text
  return text.split(token).map((s, i) => {
    if (!(i % 2)) return s
    const kind = /^['"]/.test(s)
      ? 'string'
      : /^(#|\/\/)/.test(s)
        ? 'comment'
        : /^\d|^self$/.test(s)
          ? 'literal'
          : /^(?!def$|if$|for$)[A-Z_a-z]\w*$/.test(s) && !keyword.has(s)
            ? 'func'
            : 'keyword'
    return (
      <span key={i} className={'syntax-' + kind}>
        {s}
      </span>
    )
  })
}
const keyword = new Set(
  'def class return for in from import as except if elif else try const let function export default type interface new bool async await or not and with raise pass yield while finally None True False true false null'.split(
    ' ',
  ),
)

function Patch({
  jobId,
  file,
  wrap,
  headers,
  revealFile,
}: {
  jobId: string
  file: FileRow
  wrap: boolean
  headers: boolean
  revealFile: boolean
}) {
  const [reveal, setReveal] = useState(revealFile || file.method !== 'fold')
  const [result, setResult] = useState<Diff>()
  const [problem, setProblem] = useState('')
  const [limit, setLimit] = useState(400)
  useEffect(() => {
    if (!reveal) return
    const cancel = new AbortController()
    api<Diff>(jobPath(jobId) + '/diff?' + new URLSearchParams({ path: file.path }), undefined, cancel.signal)
      .then(setResult)
      .catch((e) => {
        if (!cancel.signal.aborted) setProblem(e.message)
      })
    return () => cancel.abort()
  }, [jobId, file.path, reveal])
  const rows = useMemo(() => {
    const parsed = parse(result?.diff || '')
    const first = parsed.findIndex((r) => r.kind === 'hunk')
    return !headers && first > 0 ? parsed.slice(first) : parsed
  }, [result, headers])
  if (!reveal)
    return (
      <div className="diff-empty">
        <FoldVertical />
        <h3>已折叠 {num(file.added + file.removed)} 行变更</h3>
        <p>文件仍参与范围核验，折叠不会改变审阅状态。</p>
        <button className="btn white" onClick={() => setReveal(true)}>
          展开原始 Diff
        </button>
      </div>
    )
  if (problem || !result?.diff)
    return (
      <div className="diff-empty">
        {!problem && !result ? (
          <LoaderCircle className="spin" />
        ) : (
          problem || '未获取文本补丁，可能为二进制文件、纯重命名或缺失的变更。请前往 GitHub 核对。'
        )}
      </div>
    )
  return (
    <div
      className={'diff-scroll scroll ' + (wrap ? 'wrapped' : '')}
      data-testid="diff-content"
      tabIndex={0}
      aria-label="原始文件变更"
    >
      {(result.truncated || result.acquisition !== 'complete') && (
        <div className="banner">当前补丁不完整，请前往 GitHub 核对完整变更。</div>
      )}
      <pre className="patch">
        {rows.slice(0, limit).map((r, i) => (
          <div key={i} className={'line ' + r.kind}>
            {!r.sign ? (
              <span>{r.text}</span>
            ) : (
              <>
                <span className="ln">{r.before}</span>
                <span className="ln">{r.after}</span>
                <span className="sign">{r.sign}</span>
                <span className="code">{highlight(r.text)}</span>
              </>
            )}
          </div>
        ))}
      </pre>
      {rows.length > limit && (
        <button className="btn more" onClick={() => setLimit(limit + 500)}>
          继续展开 · 剩余 {num(rows.length - limit)} 行
        </button>
      )}
    </div>
  )
}
type Sections = { id: string; label: string; files: FileRow[]; samples: string[]; exceptions: string[] }[]
export function DiffPane({
  ctx,
  groups,
  cards,
  setCards,
  revealFile,
}: {
  ctx: Context
  groups: Sections
  cards: boolean
  setCards: (v: boolean) => void
  revealFile: boolean
}) {
  const { path, job, file, status, busy, decide, choose, scope, setScope } = ctx
  const [wrap, setWrap] = useState(() => window.innerWidth < 1100)
  const [headers, setHeaders] = useState(false)
  const [wide, setWide] = useState(false)
  const s = status[path]
  const files = groups.flatMap((g) => g.files)
  const index = files.findIndex((f) => f.path === path)
  const group = groups.find((g) => g.files.includes(file))
  const exception = group?.exceptions.includes(path)
  const method = exception
    ? '偏离 · 单独审阅'
    : group?.samples.includes(path)
      ? '代表样本'
      : { inspect: '逐项审阅', sample: '同模式抽样', fold: '默认折叠' }[file.method]
  const title = (
    <div className="file-line flex items-center gap-2">
      <FileIcon path={path} />
      <code className="file-path" data-testid="diff-path" title={path}>
        <span>{path.slice(0, path.length - basename(path).length)}</span>
        <b>{basename(path)}</b>
      </code>
      <div className="file-stat ml-auto">
        <span>+{num(file.added)}</span> <span>−{num(file.removed)}</span>
      </div>
      <a
        href={fileURL(ctx.plan, file)}
        className="icon"
        title="在 GitHub 中打开文件"
        target="_blank"
        rel="noreferrer"
      >
        <ExternalLink />
      </a>
    </div>
  )
  const panel = (
    <>
      <div className="diff-head pane-title">
        <div className="seg">
          <button
            data-testid="show-diff"
            className={!cards ? 'selected' : ''}
            onClick={() => setCards(false)}
          >
            <CodeXml size={15} />
            文件 Diff
          </button>
          <button className={cards ? 'selected' : ''} onClick={() => setCards(true)}>
            <Layers size={14} />
            分组概览
          </button>
        </div>
        <div className="flex ml-auto items-center gap-1">
          {!cards && (
            <button
              aria-pressed={headers}
              title="显示原始 Git 文件头"
              aria-label="显示原始 Git 文件头"
              className="icon"
              onClick={() => setHeaders(!headers)}
            >
              <FileText />
            </button>
          )}
          {!cards && (
            <button
              aria-pressed={wrap}
              title="自动换行"
              aria-label="自动换行"
              className="icon"
              onClick={() => setWrap(!wrap)}
            >
              <WrapText />
            </button>
          )}
          {!wide && (
            <button className="icon" title="放大" aria-label="放大" onClick={() => setWide(true)}>
              <Maximize2 />
            </button>
          )}
        </div>
      </div>
      {!cards ? (
        <>
          {title}
          <Patch
            key={path}
            jobId={job.id}
            file={file}
            wrap={wrap}
            headers={headers}
            revealFile={revealFile}
          />
          <div className="file-actions">
            <button
              className="icon"
              title="上一个文件"
              disabled={!index}
              onClick={() => choose(files[index - 1].path)}
            >
              <ArrowUp />
            </button>
            <span className="muted text-xs">
              {index + 1} / {files.length}
            </span>
            <button
              className="icon"
              title="下一个文件"
              disabled={index === files.length - 1}
              onClick={() => choose(files[index + 1].path)}
            >
              <ArrowDown />
            </button>
            <button
              className={'btn white ml-auto ' + (s === 'needs_evidence' ? 'flagged' : '')}
              disabled={busy}
              data-testid="needs-evidence"
              onClick={() =>
                decide([{ path, status: s === 'needs_evidence' ? 'pending' : 'needs_evidence' }])
              }
            >
              <MessageSquarePlus size={15} />
              {s === 'needs_evidence' ? '撤回补证' : '需补证据'}
            </button>
            <button
              data-testid="mark-reviewed"
              disabled={busy}
              className={'btn ' + (s === 'reviewed' ? 'reviewed-button' : 'primary')}
              onClick={() => decide([{ path, status: s === 'reviewed' ? 'pending' : 'reviewed' }])}
            >
              {s === 'reviewed' ? (
                <>
                  <RotateCcw size={14} />
                  撤销已审
                </>
              ) : (
                <>
                  <Check size={16} />
                  标记已审
                </>
              )}
            </button>
          </div>
        </>
      ) : (
        <div className="group-cards scroll">
          {groups.map((g) => (
            <section key={g.id}>
              <h3>
                <Layers size={16} />
                {g.label}
                <span className="count">{g.files.length}</span>
              </h3>
              {!!g.samples.length && (
                <p>
                  亲审 {g.samples.length} 个代表样本后，可接受其余同模式文件。{g.exceptions.length}{' '}
                  项偏离需单独确认。
                </p>
              )}
              {g.files.map((f) => (
                <button key={f.path} onClick={() => choose(f.path)}>
                  <span>
                    <FileIcon path={f.path} />
                    <code>{f.path}</code>
                    {g.exceptions.includes(f.path) && <ShieldAlert size={15} className="amber" />}
                    <ReviewStatus status={status[f.path]} />
                    <ChevronRight size={14} />
                  </span>
                  <p>{fileSummary(ctx.plan, f)}</p>
                </button>
              ))}
            </section>
          ))}
        </div>
      )}
    </>
  )
  return (
    <section className="diff-pane">
      {wide ? (
        <Modal title="变更预览" wide close={() => setWide(false)}>
          <div className="wide-diff">{panel}</div>
        </Modal>
      ) : (
        panel
      )}
      <div id="file-labels" className="file-labels">
        <span className="pill">{roles[file.role] || file.role}</span>
        <label
          className={'scope-label select-label ' + (scope(file) === 'possibly_unrelated' ? 'warning' : '')}
          title={'原始判断 · ' + scopes[file.scope]}
        >
          {scopes[scope(file)]}
          {scope(file) !== file.scope ? ' *' : ''}
          <ChevronDown size={13} />
          <select
            data-testid="scope-select"
            aria-label="修正文件范围"
            disabled={job.read_only}
            value={scope(file)}
            onChange={(e) => setScope(e.target.value as Scope)}
          >
            {Object.entries(scopes).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <span className={'pill ' + (exception ? 'amber' : '')}>{method}</span>
        <span className="state-text">
          <ReviewStatus status={s} />
          {statusNames[s]}
        </span>
      </div>
    </section>
  )
}
