import { expect, type Page, test as base } from '@playwright/test'

// All mutations belong to a fresh local demo database. Only the explicitly opted-in test may start a paid job.
const root = '/api/v1/jobs'
const test = base.extend<{ online: boolean }>({
  online: [false, { option: true }],
  page: async ({ page, online }, use) => {
    const errors: string[] = []
    page.on('pageerror', (error) => errors.push(error.message))
    page.on('console', (msg) => {
      if (msg.type() === 'error') errors.push(msg.text())
    })
    page.on('response', (res) => {
      const path = new URL(res.url()).pathname
      if (path.startsWith('/api/') && res.status() >= 400) errors.push(`${path} HTTP ${res.status()}`)
    })
    if (!online) {
      await page.route('**/api/v1/jobs', async (route) => {
        if (route.request().method() === 'POST') {
          errors.push('A saved review attempted to start an online job')
          return route.abort()
        }
        return route.continue()
      })
    }
    await use(page)
    expect(errors, 'No page, console or API failures').toEqual([])
  },
})

type State = { path: string; status: string }
type Group = { id: string; paths: string[]; samples: string[]; exceptions: string[] }
type Plan = {
  snapshot: { head_sha: string; repo: string; pr: number }
  mode: string
  usage: { model_calls: number; metering: string }
  workspace: { scope_overrides: Record<string, string>; draft_text: string | null }
  files: { path: string; method: string }[]
  groups: Group[]
  iteration: { states: State[] }
}
type Job = {
  id: string
  preset: string | null
  status: string
  read_only: boolean
  events: { stage: string; detail: string }[]
}

async function readPlan(page: Page, id: string): Promise<Plan> {
  const response = await page.request.get(`${root}/${id}/plan`)
  expect(response.ok()).toBe(true)
  return response.json()
}

async function savedJob(page: Page, preset: string) {
  const { jobs } = (await (await page.request.get(root)).json()) as { jobs: Job[] }
  const job = jobs.find((item) => item.preset === preset && !item.read_only)
  if (!job) throw new Error(`No editable saved ${preset} job`)
  return job.id
}

async function save(
  page: Page,
  id: string,
  endpoint: 'decisions' | 'workspace',
  action: () => Promise<unknown>,
) {
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) => new URL(r.url()).pathname === `${root}/${id}/${endpoint}` && r.request().method() === 'POST',
    ),
    action(),
  ])
  expect(response.status()).toBe(200)
  return response.json()
}

function file(page: Page, path: string) {
  return page.locator(`[data-testid="file-row"][data-path="${path}"]`)
}

async function preset(page: Page, key: string, number: number, ready: string) {
  await page.getByTestId('preset-' + key).click()
  const workspace = page.getByTestId('workspace')
  await expect(workspace).toHaveAttribute('data-pr', String(number))
  await expect(workspace).toHaveAttribute('data-ready', ready)
  await expect(page.getByTestId('file-row').first()).toBeVisible()
}

test.beforeEach(async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('workspace')).toBeVisible()
})

test('Four recorded PRs load without model calls; Django V1 → V2 shows measured reuse', async ({ page }) => {
  await preset(page, 'goose', 2702, 'needs_context')
  await preset(page, 'autogpt', 11582, 'rework')
  await preset(page, 'hermes', 38321, 'needs_context')
  await preset(page, 'django', 19393, 'ready')

  const workspace = page.getByTestId('workspace')
  const versions = page.getByTestId('version')
  await versions.selectOption('demo-django-v1')
  await expect(workspace).toHaveAttribute('data-head', /^2e73fde2/)
  await versions.selectOption('demo-django-v2')
  await expect(workspace).toHaveAttribute('data-head', /^d26990a2/)
  await page.getByTestId('tab-compare').click()
  const compare = page.getByTestId('comparison')
  await expect(compare).toContainText(/92\.54\s*%/)
  await expect(compare).toContainText(/21,?837/)
  await expect(compare).toContainText(/1,?630/)
  await expect(compare).toContainText('26')
  await page.getByTestId('tab-benchmark').click()
  await expect(page.getByText(/Benchmark|评测看板/i).first()).toBeVisible()
  await page.getByTestId('tab-review').click()
  await expect(page.getByTestId('file-row').first()).toBeVisible()
})

test('History opens Click and Poetry with verified rework outcomes', async ({ page }) => {
  for (const [pr, sha] of [
    [2622, /^eddbc6ce/],
    [10801, /^cae24097/],
  ] as const) {
    await page.getByTestId('history').click()
    await page.getByTestId('history-' + pr).click()
    await expect(page.getByTestId('workspace')).toHaveAttribute('data-head', sha)
    await page.getByTestId('tab-compare').click()
    await expect(page.getByTestId('comparison')).toContainText(/已解决/)
    await page.getByTestId('tab-review').click()
  }
})

test('Plan coverage separates reused, sampled and folded patches from actual model reads', async ({
  page,
}) => {
  for (const [key, pr, gate, badge, detail] of [
    ['django', 19393, 'ready', '覆盖完整 28/28 · 复用 26', '复用上轮'],
    ['goose', 2702, 'needs_context', '覆盖完整 108/108 · 抽样 60', '同模式抽样'],
    ['hermes', 38321, 'needs_context', '覆盖完整 3/3 · 折叠 1', '折叠 · 仅元数据'],
  ] as const) {
    await preset(page, key, pr, gate)
    const coverage = page.getByTestId('coverage')
    await expect(coverage).toHaveAttribute('data-complete', 'true')
    await expect(coverage).toContainText(badge)
    await coverage.click()
    await expect(page.getByRole('dialog')).toContainText(detail)
    await expect(page.locator('.coverage-row b.amber')).toHaveCount(0)
    await page.keyboard.press('Escape')
  }
})

test('Manual Pro requires confirmation and shows an independent receipt without an online request', async ({ page }) => {
  let requests = 0
  await page.route('**/second-opinion', async (route) => {
    requests++
    const body = route.request().postDataJSON()
    expect(body.confirm_pro).toBe(true)
    expect(body.head_sha).toMatch(/^d26990a2/)
    expect(body.path).toBeTruthy()
    return route.fulfill({ json: {
      path: body.path, created_at: '2026-01-01T00:00:00Z',
      ledger: [{ stage: 'arbitrate', model: 'deepseek-v4-pro',
        usage: { model_calls: 1, tool_calls: 2, input_tokens: 102, output_tokens: 52, elapsed_ms: 250, metering: 'reported' } }],
      dispute: { status: 'unverified', paths: [body.path], stop_reason: 'budget', citations: [], trace: [] },
    } })
  })
  await preset(page, 'django', 19393, 'ready')
  const trigger = page.getByRole('button', { name: '用 Pro 复核此文件' })
  await trigger.click()
  await page.getByRole('button', { name: '取消', exact: true }).click()
  expect(requests).toBe(0)
  await trigger.click()
  await page.getByRole('button', { name: '确认付费复核' }).click()
  await expect(page.locator('.manual-opinion')).toContainText('154 Tokens')
  await expect(page.getByTestId('workspace')).toHaveAttribute('data-ready', 'ready')
  await page.getByTestId('ledger').click()
  await expect(page.locator('.ledger')).toContainText('手动 Pro 复核')
  expect(requests).toBe(1)
})

test('Pro shows a short action before detail, with verified sources and quiet metadata', async ({ page }) => {
  for (const [key, pr, action, path, summary] of [
    ['goose', 2702, /className\?: string.*类型检查/, 'ChevronDown.tsx', /className\?: string/],
    ['hermes', 38321, /根锁文件.*web.*CI/, 'package-lock.json', /锁文件.*8,866/],
  ] as const) {
    await preset(page, key, pr, 'needs_context')
    const details = page.getByTestId('pro-details')
    await expect(details).toHaveJSProperty('open', false)
    const headline = page.getByTestId('pro-action')
    await expect(headline).toHaveText(action)
    expect((await headline.innerText()).length).toBeLessThan(85)
    await expect(page.getByTestId('citation').first()).toBeVisible()
    await expect(details.locator('p').first()).toBeHidden()
    await details.locator('summary').click()
    await expect(details).toHaveJSProperty('open', true)
    await expect(details.locator('p').filter({ hasText: '证据边界' })).toBeVisible()
    await details.locator('summary').click()
    const hints = page.getByTestId('weak-hints')
    await expect(hints).toContainText('Issue')
    await expect(hints).toContainText('测试')
    await expect(hints.locator('span')).toHaveCount(key === 'hermes' ? 3 : 2)
    await expect(page.locator('.insights')).not.toContainText(/未查询 GitHub 侧栏|无法据此判断/)
    await page.locator('[data-testid="file-row"][data-path$="/' + path + '"]').click()
    await expect(page.getByTestId('file-summary')).toHaveText(summary)
    if (key === 'goose') {
      await expect(headline).toContainText('类型检查')
      await expect(headline).not.toContainText(await page.getByTestId('file-summary').innerText())
    }
  }
})

test('English PRs open in English, with bilingual patch facts and no speculative Django request', async ({
  page,
}) => {
  for (const [key, pr, gate, en, zh] of [
    ['django', 19393, 'ready', /^$/, /^$/],
    ['autogpt', 11582, 'rework', /next.*15\.4\.7.*15\.4\.8/, /next.*15\.4\.7.*15\.4\.8/],
    ['goose', 2702, 'needs_context', /className\?: string.*type check/, /className\?: string.*类型检查/],
    [
      'hermes',
      38321,
      'needs_context',
      /web\/package-lock\.json.*workspace.*install command/,
      /工作区.*安装命令/,
    ],
  ] as const) {
    await preset(page, key, pr, gate)
    const id = await savedJob(page, key)
    await page.getByTestId('open-draft').click()
    const text = page.getByTestId('draft-text')
    const english = page.getByTestId('draft-lang-en')
    await expect(english).toHaveAttribute('aria-pressed', 'true')
    await expect(text).toHaveValue(en)
    await expect(text).not.toHaveValue(/[\u3400-\u9fff]/)
    await save(page, id, 'workspace', () => page.getByTestId('draft-lang-zh').click())
    await expect(text).toHaveValue(zh)
    await expect(text).not.toHaveValue(/涉及关键配置|已核对|是否需要一起交付|若可独立发布/)
    await save(page, id, 'workspace', () => english.click())
    await expect(text).toHaveValue(en)
    await page.keyboard.press('Escape')
  }
})

test('With no saved language, the editor honors a Chinese-language plan in both views', async ({ page }) => {
  // Stub only the language decision. Chinese, mixed and quoted PR text are exercised by the backend.
  await page.route('**/api/v1/jobs/demo-hermes/plan', async (route) => {
    const response = await route.fetch()
    const plan = await response.json()
    plan.comments.language = 'zh'
    plan.workspace.draft_language = null
    await route.fulfill({ response, json: plan })
  })
  await preset(page, 'hermes', 38321, 'needs_context')
  await page.getByTestId('open-draft').click()
  await expect(page.getByTestId('draft-lang-zh')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByTestId('draft-text')).toHaveValue(/工作区.*安装命令/)
  await page.getByRole('button', { name: '预览', exact: true }).click()
  const modal = page.getByRole('dialog')
  await expect(modal.getByRole('link', { name: /原文.*L6/ })).toHaveAttribute('href', /package\.json#L6-L11$/)
  await save(page, 'demo-hermes', 'workspace', () => page.getByTestId('draft-lang-en').click())
  await expect(modal.getByRole('link', { name: /Source.*L6/ })).toHaveAttribute(
    'href',
    /package\.json#L6-L11$/,
  )
  await page.getByTestId('copy-draft').click()
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toMatch(/workspace.*install command.*Source/)
})

test('Handwritten notes in each language survive selection changes and reload', async ({ page }) => {
  await preset(page, 'autogpt', 11582, 'rework')
  const id = await savedJob(page, 'autogpt')
  const text = page.getByTestId('draft-text')
  const switchTo = (lang: string) =>
    save(page, id, 'workspace', () => page.getByTestId('draft-lang-' + lang).click())
  await page.getByTestId('open-draft').click()
  const edit = async (note: string) => {
    const before = await text.inputValue()
    await save(page, id, 'workspace', () => text.fill(before + '\n\n' + note))
    return before + '\n\n' + note
  }
  const en = await edit('Please also check the build.')
  await switchTo('zh')
  const zh = await edit('也请检查构建结果。')
  const toggle = () => save(page, id, 'workspace', () => page.getByTestId('draft-item').first().click())
  await toggle()
  await expect(text).not.toHaveValue(zh)
  await expect(text).toHaveValue(/也请检查构建结果。$/)
  await toggle()
  await expect(text).toHaveValue(zh)
  await page.reload()
  await page.getByTestId('open-draft').click()
  await expect(text).toHaveValue(zh)
  await switchTo('en')
  await expect(text).toHaveValue(en)
})

test('Goose requires a reviewed representative and accepts only its eligible peers', async ({ page }) => {
  await preset(page, 'goose', 2702, 'needs_context')
  const id = await savedJob(page, 'goose')
  const before = await readPlan(page, id)
  expect(before.files).toHaveLength(108)
  const group = before.groups.find((g) => g.samples.some((s) => s.endsWith('/AgentHeader.tsx')))!
  const representative = group.samples[0]!
  const sample = file(page, representative)
  const accept = page.locator(`[data-testid="batch-accept"][data-group="${group.id}"]`)
  await expect(sample, 'Use a fresh isolated database for the guard check').toHaveAttribute(
    'data-status',
    'pending',
  )
  await expect(accept).toBeDisabled()
  await sample.click()
  await page.getByTestId('show-diff').click()
  await expect(page.getByTestId('diff-content')).toContainText('import React')
  await save(page, id, 'decisions', () => page.getByTestId('mark-reviewed').click())
  await expect(sample).toHaveAttribute('data-status', 'reviewed')
  await expect(accept).toBeEnabled()
  await save(page, id, 'decisions', () => accept.click())

  const peers = before.files
    .filter((f) => group.paths.includes(f.path) && f.method === 'sample')
    .map((f) => f.path)
  expect(peers).toHaveLength(53)
  const after = await readPlan(page, id)
  const accepted = after.iteration.states.filter((s) => s.status === 'accepted').map((s) => s.path)
  expect(accepted.sort()).toEqual(peers.sort())
  for (const path of before.groups.flatMap((g) => g.exceptions)) {
    expect(after.iteration.states.find((s) => s.path === path)?.status).toBe('pending')
  }
  await page.reload()
  await expect(sample).toHaveAttribute('data-status', 'reviewed')
  const outlier = group.exceptions.find((p) => p.endsWith('/ChevronDown.tsx'))!
  await expect(file(page, outlier)).toHaveAttribute('data-status', 'pending')
  if (!(await file(page, peers[0]!).isVisible())) {
    await page.locator(`[data-testid="toggle-peers"][data-group="${group.id}"]`).click()
  }
  await expect(file(page, peers[0]!)).toHaveAttribute('data-status', 'accepted')
})

test('Hermes verifies original lines, persists scope and human state, and copies the selected Markdown', async ({
  page,
}) => {
  await preset(page, 'hermes', 38321, 'needs_context')
  const id = await savedJob(page, 'hermes')
  await page.getByTestId('citation').first().click()
  const source = page.getByTestId('citation-source').first()
  await expect(source).toContainText('workspaces')
  await expect(source).toContainText('web')
  await page.getByTestId('citation').first().click()

  await file(page, 'hermes').click()
  await save(page, id, 'decisions', () => page.getByTestId('needs-evidence').click())
  await expect(file(page, 'hermes')).toHaveAttribute('data-status', 'needs_evidence')
  await save(page, id, 'workspace', () => page.getByTestId('scope-select').selectOption('possibly_unrelated'))
  expect((await readPlan(page, id)).workspace.scope_overrides.hermes).toBe('possibly_unrelated')

  const draft = page.getByTestId('draft-text')
  if (!(await draft.isVisible())) await page.getByTestId('open-draft').click()
  const items = page.getByTestId('draft-item')
  await expect(items).toHaveCount(3)
  const first = items.first()
  const original = await draft.inputValue()
  await save(page, id, 'workspace', () => first.click())
  await expect(draft).not.toHaveValue(original)
  await save(page, id, 'workspace', () => first.click())
  await expect(draft).toHaveValue(original)
  const edited = original + '\n\n请附上工作区的安装验证记录。'
  await save(page, id, 'workspace', async () => {
    await draft.fill(edited)
    await draft.blur()
  })
  await page.getByTestId('copy-draft').click()
  await expect
    .poll(() => page.evaluate(async () => (await navigator.clipboard.readText()).replace(/\r\n/g, '\n')))
    .toBe(edited)
  await page.reload()
  await expect(file(page, 'hermes')).toHaveAttribute('data-status', 'needs_evidence')
  await file(page, 'hermes').click()
  await expect(page.getByTestId('scope-select')).toHaveValue('possibly_unrelated')
  if (!(await draft.isVisible())) await page.getByTestId('open-draft').click()
  await expect(draft).toHaveValue(edited)
})

test('Snapshots preserve folded diffs, outlier evidence, and the read-only V1 guard', async ({ page }) => {
  await preset(page, 'hermes', 38321, 'needs_context')
  await file(page, 'web/package-lock.json').click()
  await expect(page.getByText('已折叠 8,866 行变更')).toBeVisible()
  await page.getByRole('button', { name: '展开原始 Diff' }).click()
  await expect(page.getByTestId('diff-content')).toContainText('lockfileVersion')
  await preset(page, 'goose', 2702, 'needs_context')
  const exception = page.locator('[data-path$="/ChevronDown.tsx"]')
  await exception.click()
  await expect(page.getByTestId('diff-content')).toContainText('className?: string')
  await page.getByTestId('ledger').click()
  await expect(page.getByRole('dialog')).toContainText('deepseek-v4-pro')
  await expect(page.getByRole('dialog')).toContainText('read_diff')
  await page.keyboard.press('Escape')
  await preset(page, 'django', 19393, 'ready')
  await page.getByTestId('version').selectOption('demo-django-v1')
  await expect(page.getByTestId('mark-reviewed')).toBeDisabled()
  await expect(page.getByTestId('scope-select')).toBeDisabled()
})

test('AutoGPT separates coverage from inventory and shows the exact author claim', async ({ page }) => {
  await preset(page, 'autogpt', 11582, 'rework')
  const badge = page.getByTestId('coverage')
  await expect(badge).toHaveAttribute('data-complete', 'false')
  await expect(badge).toContainText('局部覆盖 16/17')
  await expect(page.getByText('输入完整', { exact: true })).toHaveCount(0)
  await badge.click()
  const details = page.getByRole('dialog')
  await expect(details).toContainText('清单拉取完整 17/17')
  await expect(details).toContainText('本轮精读 15 · 折叠 1 · 未完整覆盖 1')
  await expect(details.locator('.coverage-row b.amber')).toHaveCount(1)
  await expect(details.locator('.coverage-row').nth(1)).toContainText('sheets.py')
  await expect(details.locator('.coverage-row').filter({ hasText: 'sheets.py' })).toContainText('部分补丁')
  await expect(details.locator('.coverage-row').filter({ hasText: 'pnpm-lock.yaml' })).toContainText(
    '仅元数据',
  )
  await page.keyboard.press('Escape')
  const quote = page.getByTestId('claim-excerpt')
  await expect(quote).toHaveText('- **Docs-only change** - No code modifications or breaking changes')
  await page.getByTestId('claim-toggle').click()
  await expect(quote).toBeHidden()
  await page.getByTestId('claim-toggle').click()
  await page.locator('.claim-files button').filter({ hasText: 'sheets.py' }).click()
  await expect(page.getByTestId('diff-path')).toContainText('sheets.py')
  await expect(page.getByTestId('diff-content')).toBeVisible()
  await preset(page, 'django', 19393, 'ready')
  await expect(badge).toContainText('覆盖完整 28/28 · 复用 26')
  await page.getByTestId('version').selectOption('demo-django-v1')
  await expect(badge).toHaveAttribute('data-complete', 'true')
  await expect(badge).toContainText('覆盖完整 26/26')
})

for (const width of [1280, 1061]) {
  test('Footer, navigation and independently scrolling panes at ' + width + ' × 750', async ({ page }) => {
    await page.setViewportSize({ width, height: 750 })
    const bounds = () =>
      page.evaluate(() => {
        const box = (sel: string) => document.querySelector(sel)!.getBoundingClientRect()
        return {
          nav: box('.navbar').bottom,
          entry: box('.entry').top,
          entryBottom: box('.entry').bottom,
          pageHeight: document.documentElement.scrollHeight,
          offset: window.scrollY,
        }
      })
    async function checkFooter() {
      const footer = page.locator('.work-footer')
      await expect(footer).toBeInViewport({ ratio: 1 })
      await expect(page.getByRole('button', { name: '查看评论草稿' })).toBeInViewport({ ratio: 1 })
      const rect = await footer.boundingBox()
      expect(rect!.y + rect!.height).toBeLessThanOrEqual(750)
    }
    await checkFooter()
    await preset(page, 'autogpt', 11582, 'rework')
    await checkFooter()
    const fixed = await bounds()
    expect(fixed.pageHeight).toBe(750)
    expect(fixed.entry).toBeGreaterThanOrEqual(fixed.nav)
    expect(fixed.offset).toBe(0)
    for (const sel of ['.insights-scroll', '.cmp-benchmark']) {
      if (sel === '.cmp-benchmark') await page.getByTestId('tab-benchmark').click()
      const scroll = page.locator(sel)
      if (sel === '.cmp-benchmark') await expect(page.getByTestId('benchmark-row')).toHaveCount(18)
      await scroll.hover()
      await page.mouse.wheel(0, 1820)
      await expect.poll(() => scroll.evaluate((el) => el.scrollTop)).toBeGreaterThan(0)
      expect(await bounds()).toEqual(fixed)
      expect((await scroll.boundingBox())!.y).toBeGreaterThanOrEqual(fixed.entryBottom)
    }
    await page.getByTestId('tab-review').click()
    await checkFooter()
    await preset(page, 'goose', 2702, 'needs_context')
    await checkFooter()
    const labels = page.locator('.tree-label')
    await expect(labels.first()).toBeVisible()
    expect(
      await labels.evaluateAll((els) => els.every((el) => el.scrollWidth <= el.clientWidth + 1)),
    ).toBeTruthy()
  })
}

test('Effective gate in history, benchmark and detail agrees for stale Click and Poetry revisions', async ({
  page,
}) => {
  for (const [code, pr] of [
    ['poetry', '10801'],
    ['click', '2622'],
  ]) {
    await page.getByTestId('history').click()
    const history = page.getByTestId('history-' + pr)
    await expect(history.locator('.verdict')).toHaveText('需补充信息')
    await history.click()
    await expect(page.getByTestId('workspace')).toHaveAttribute('data-ready', 'needs_context')
    await expect(page.locator('.pr-title .verdict')).toHaveText('需补充信息')
    await page.getByTestId('tab-benchmark').click()
    await page.getByTestId('benchmark-local').locator('summary').first().click()
    const row = page.locator('[data-job="demo-' + code + '-v2"][data-run="v2"]')
    await expect(row.locator('.verdict')).toHaveText('需补充信息')
    await expect(page.locator('[data-job="demo-' + code + '-v2"][data-run="full"] .verdict')).toHaveText(
      '需补充信息',
    )
    await expect(page.locator('.cmp-benchmark')).not.toContainText(
      /poetry-v1|click-full|zod-missing|M3\.5|M6|尚未开始/,
    )
    await row.getByTestId('benchmark-open').click()
    await expect(page.getByTestId('version')).toHaveValue('demo-' + code + '-v2')
    await expect(page.locator('.pr-title .verdict')).toHaveText('需补充信息')
    await expect(page.getByTestId('diff-content')).toBeVisible()
  }
})

test('A delayed history response cannot undo a newer tab selection', async ({ page }) => {
  const plan = '**/api/v1/jobs/demo-django-v2/plan'
  let release!: () => void
  const hold = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route(
    plan,
    async (route) => {
      await hold
      await route.continue()
    },
    { times: 1 },
  )
  await page.getByTestId('history').click()
  const request = page.waitForRequest(plan)
  await page.getByTestId('history-19393').click()
  await request
  await page.getByTestId('tab-compare').click()
  release()
  await expect(page.locator('main.workspace')).not.toHaveClass(/loading/)
  await expect(page.getByTestId('comparison')).toBeVisible()
})

test('Revision files open their exact local patches and bring the corresponding tree rows into view', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1061, height: 750 })
  for (const [pr, path, job] of [
    ['19393', 'django/test/selenium.py', 'demo-django-v2'],
    ['19393', 'tests/middleware/test_csp.py', 'demo-django-v2'],
    ['10801', 'tests/publishing/test_uploader.py', 'demo-poetry-v2'],
    ['2622', 'src/click.egg-info/PKG-INFO', 'demo-click-v1'],
  ]) {
    await page.getByTestId('history').click()
    await page.getByTestId('history-' + pr).click()
    await expect(page.getByTestId('workspace')).toHaveAttribute('data-pr', pr)
    await page.getByTestId('tab-compare').click()
    const button = page.locator('[data-testid="compare-file"][data-path="' + path + '"]')
    await expect(button.locator('..').locator('a')).toHaveAttribute('href', /^https:\/\/github.com\//)
    await button.click()
    await expect(page.getByTestId('version')).toHaveValue(job)
    await expect(page.getByTestId('diff-path')).toHaveAttribute('title', path)
    await expect(file(page, path)).toHaveAttribute('aria-current', 'true')
    await expect(file(page, path)).toBeInViewport({ ratio: 0.99 })
    await expect(page.getByTestId('diff-content')).toContainText('@@')
  }
  expect(page.context().pages()).toHaveLength(1)
})

test('Readable tool calls and horizontally scrollable verified lines', async ({ page }) => {
  await page.setViewportSize({ width: 1061, height: 750 })
  await preset(page, 'goose', 2702, 'needs_context')
  await page.getByTestId('ledger').click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).not.toContainText(/bulk_outlier|\{"path":|\{"side":/)
  await expect(dialog.getByTestId('tool-args').first()).toContainText('.tsx')
  await page.keyboard.press('Escape')
  await preset(page, 'hermes', 38321, 'needs_context')
  await page.getByTestId('citation').first().click()
  const source = page.getByTestId('citation-source').first()
  await source.getByLabel('向右滚动源码').click()
  await expect.poll(() => source.locator('pre').evaluate((pre) => pre.scrollLeft)).toBeGreaterThan(0)
  await source.getByLabel('向左滚动源码').click()
  await expect.poll(() => source.locator('pre').evaluate((pre) => pre.scrollLeft)).toBe(0)
})

test('A reviewer can send a structured condition to the next revision and retain it on reload', async ({
  page,
}) => {
  await preset(page, 'django', 19393, 'ready')
  const id = await savedJob(page, 'django')
  await page.getByRole('button', { name: '分组概览' }).click()
  await page.locator('.group-cards button').first().click()
  await page.getByTestId('open-draft').click()
  await page.getByTestId('recheck-open').click()
  await page.getByLabel('核验条件', { exact: true }).selectOption('add_test')
  await page.getByLabel('核验文本').fill('assertEqual')
  await save(page, id, 'decisions', () => page.getByTestId('recheck-submit').click())
  await expect(page.getByTestId('draft-text')).toHaveValue(/regression test.*assertEqual/)
  await save(page, id, 'workspace', () => page.getByTestId('draft-lang-zh').click())
  await expect(page.getByTestId('draft-text')).toHaveValue(/回归用例.*assertEqual/)
  await page.reload()
  await expect(page.locator('.pr-title .verdict')).toHaveText('需补充信息')
  await page.getByTestId('open-draft').click()
  await expect(page.getByTestId('draft-text')).toHaveValue(/回归用例.*assertEqual/)
})

test.describe('Online analysis', () => {
  test.use({ online: true })
  test.skip(!process.env.PR_URL, 'Set PR_URL explicitly to authorize an online analysis')

  test('PR_URL runs one new public pull request through the full workflow', async ({ page }) => {
    const url = process.env.PR_URL
    test.setTimeout(660_000)
    const match = url!.match(/^https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/pull\/(\d+)\/?$/)
    if (!match) throw new Error('PR_URL must be a public GitHub PR URL')
    await page.getByTestId('pr-url').fill(url!)
    const [created] = await Promise.all([
      page.waitForResponse((r) => new URL(r.url()).pathname === root && r.request().method() === 'POST'),
      page.getByTestId('analyze').click(),
    ])
    expect(created.status()).toBe(202)
    const { id }: Job = await created.json()
    await expect(page.getByTestId('progress')).toBeVisible()
    const job = async (): Promise<Job> => (await page.request.get(root + '/' + id)).json()
    await expect
      .poll(async () => (await job()).status, {
        timeout: 620_000,
        intervals: [250, 500, 1_000, 2_000],
      })
      .toMatch(/^(failed|degraded|completed)$/)
    const terminal = await job()
    expect(terminal.status).toBe('completed')
    expect(terminal.events.length).toBeGreaterThan(4)
    expect(terminal.events.some((event) => event.detail.length > 0)).toBe(true)
    const plan = await readPlan(page, id)
    expect(plan.snapshot.repo.toLowerCase()).toBe(match[1]!.toLowerCase())
    expect(plan.snapshot.pr).toBe(Number(match[2]))
    expect(plan.mode).toBe('replay')
    expect(plan.usage.model_calls).toBeGreaterThan(0)
    expect(plan.usage.metering).toBe('reported')
    await expect(page.getByTestId('workspace')).toHaveAttribute('data-head', plan.snapshot.head_sha)
    await expect(page.getByTestId('file-row').first()).toBeVisible()
  })
})
