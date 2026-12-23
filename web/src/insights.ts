import { basename, type Citation, type FileRow, type Plan } from './types'

export const neutralHints: Record<string, string> = {
  no_explicit_issue: '描述未关联 Issue',
  multiple_roots: '跨目录',
  no_test_file: '未见测试新增行',
}

// The panel already labels the selected file. Keep symbols, versions and complete sentences intact.
function factFor(plan: Plan, path: string) {
  const fact = plan.comments.facts[path]?.zh.trim()
  if (!fact) return ''
  const prefix = '`' + path + '`'
  const text = fact.startsWith(prefix) ? fact.slice(prefix.length).trim() : fact
  return text.replace(/^是本次新增的/, '新增').replace(/`([^`]+)`/g, '$1')
}

export function fileSummary(plan: Plan, file: FileRow) {
  if (!plan.snapshot_verified) return '请先重新获取文件快照，再核对变更。'
  if (plan.coverage.by_path[file.path] === 'sampled') return '增删行与代表样本一致。'

  const fact = factFor(plan, file.path)
  const reason = file.reason.trim()
  if (!reason || file.analysis === 'failed') return fact || '请查看原始补丁。'
  // For a multi-hunk change, a single helper definition or import may miss the main behavior.
  const tag = plan.comments.facts[file.path]?.tag
  const narrow = ['decl', 'invocation', 'import'].includes(tag) && file.added + file.removed > 4
  if (fact && (file.role === 'lockfile' || file.role === 'generated' || (tag !== 'file' && !narrow)))
    return fact
  return reason
    .replace(/，(?:符合|直接对应)(?:本次|当前)?[\u4e00-\u9fff]{0,8}目标。$/, '。')
    .replace(/，(?:用于验证|直接验证|需检查|需确认)[^。]+。$/, '。')
}

// Only expose citations belonging to the verified snapshot and the exact side of the comparison.
export function verified(plan: Plan, citations: Citation[] = []) {
  if (!plan.snapshot_verified) return []
  const { head_sha, base_sha, merge_base_sha } = plan.snapshot
  const versions: Record<string, string> = { head: head_sha, base: base_sha, merge_base: merge_base_sha }
  return citations.filter((c) => c.verification === 'exact_match' && c.commit_sha === versions[c.side])
}

function lockAction(plan: Plan, refs: Citation[]) {
  const target = plan.routing.dispute.paths.at(-1)
  if (!target || !target.includes('/')) return
  const lock = plan.files.find((f) => f.path === target)
  if (lock?.role !== 'lockfile' || lock.change !== 'added') return
  if (!refs.some((c) => c.side === 'head' && c.path === target)) return

  const dir = target.slice(0, target.lastIndexOf('/'))
  const name = basename(target)
  const key = JSON.stringify(dir)
  const rootEntry = refs.some(
    (c) =>
      c.path === name &&
      c.side === 'base' &&
      c.excerpt.split('\n').some((line) => {
        const text = line.trim()
        return text.startsWith(key) && /^\s*:\s*\{/.test(text.slice(key.length))
      }),
  )
  if (rootEntry) {
    return `根锁文件已记录 ${dir}，子目录又新增了锁文件，依赖版本可能不一致。请确认 CI 安装时实际使用哪一份。`
  }
  return `${dir} 新增了独立锁文件。请确认这个子包是否需要单独安装依赖。`
}

const checks: Record<string, string> = {
  bulk_outlier: '请单独核对偏离文件的补丁与代表样本有何不同。',
  workspace_lock_conflict: '请核对根目录和子目录安装时各自使用的锁文件。',
  privileged_config: '请核对权限是否超出任务所需的范围。',
  test_gap: '请核对这次行为变化对应的测试和运行记录。',
}

export function proAction(plan: Plan, refs: Citation[], selectedPath: string) {
  const d = plan.routing.dispute
  const check = checks[d.reason ?? ''] ?? '请对照原始补丁核实影响。'
  if (!refs.length || d.status === 'unverified') return '现有证据不足以确认影响。' + check

  if (d.reason === 'workspace_lock_conflict') return lockAction(plan, refs) ?? check
  if (d.reason === 'privileged_config') return '这次配置改动涉及执行权限。' + check

  if (d.focus === 'contract') {
    // The backend emits a risk item only after matching both changed signature lines to verified reads.
    const risk = plan.comments.items.find((i) => i.kind === 'risk' && d.paths.includes(i.paths[0]))
    const target = risk?.paths[0] ?? d.paths.at(-1)
    const hasPair =
      target &&
      refs.some((r) => r.path === target && r.side === 'head') &&
      refs.some((r) => r.path === target && r.side !== 'head')
    if (!target || !hasPair) return '尚未核实接口改动前后的差别。请检查调用方传参是否仍兼容。'
    if (risk) {
      const fact = factFor(plan, target)
      // The selected file's summary already names the exact annotation above this card.
      if (fact && selectedPath === target) return '新参数类型可能让旧调用报错。请对调用方运行类型检查。'
      if (fact) return fact.replace(/。$/, '') + '，旧调用可能不兼容。请对调用方运行类型检查。'
    }
    return `${basename(target)} 的接口可能有变化。请检查现有调用方是否仍兼容。`
  }
  if (d.reason === 'test_gap') return '现有证据未能确认测试覆盖了本次行为变化。' + check
  if (d.reason === 'bulk_outlier') return '这处修改与代表样本有差异。请单独检查它是否改变了原有行为。'
  return check
}
