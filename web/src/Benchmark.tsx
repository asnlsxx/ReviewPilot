import type { ReactNode } from 'react'
import {
  ArrowUpRight,
  BookOpen,
  ChevronRight,
  CircleCheck,
  FileCheck2,
  GitCompareArrows,
  GitPullRequest,
  History,
  Layers3,
  ShieldCheck,
} from 'lucide-react'
import './benchmark.css'

const report = 'https://github.com/asnlsxx/ReviewPilot/blob/reviewpilot/docs/evaluation/README.zh-CN.md'

// These are disjoint historical cohorts. The local analysis history never changes these comparisons.
const releases = [
  {
    version: 'V1',
    count: 50,
    title: '保留已审进度',
    text: '同一条 PR 再次提交时，复用未变文件的结论。8 组复审全部减少了 Token 消耗。',
  },
  {
    version: 'V2',
    count: 20,
    title: '让审阅者决定何时用 Pro',
    text: '上一轮 4 个争议案例中，Flash 判对 4 个，自动升级判对 2 个。默认改用 Flash，保留手动复核。',
  },
  {
    version: 'V2.1',
    count: 30,
    title: '隔离风险，再抽样',
    text: '同一批文件中，敏感改动单独审。8 条正常 PR 里，无依据的返工要求从 4 条降到 1 条。',
  },
]
const lessons = [
  {
    repo: 'zitadel/oidc',
    pr: 448,
    title: '相同的类型替换，也可能碰到令牌校验',
    text: '三份 Go 文件都把 interface{} 改成 any。抽样却把令牌校验入口和普通容器都交给了同一个代表文件。这是本轮两次错误跳读的来源。',
  },
  {
    repo: 'home-assistant/core',
    pr: 118989,
    title: '只改返回类型，也可能触发函数删除提醒',
    text: '96 份文件里有 90 份触发了函数删除规则。批量改写测试夹具的返回注解时，旧签名也会显示成删除行，最终没有文件能通过抽样省读。',
  },
  {
    repo: 'tokio-rs/tokio',
    pr: 8095,
    title: '正常释放的测试，覆盖不到异常退出',
    text: '测试确认了接收端正常销毁后会释放唤醒器。审阅者还关心队列元素在析构时触发 panic 的情况，三种方案都漏掉了这条路径。',
  },
  {
    repo: 'promptfoo/promptfoo',
    pr: 2178,
    title: '看出依赖更新无关，却没说该拆哪两个文件',
    text: '工作台区分了清单里的 MUI 更新和锁文件里的 AWS SDK 刷新。评论草稿只追问用途，没有明确建议把两份依赖文件一起拆出。',
  },
  {
    repo: 'matplotlib/matplotlib',
    pr: 30815,
    title: '把测试中的 1/3 误当成文件路径',
    text: '工具读到了整数 RGB 转 HSV 的断言。预期值 1/3 中的斜杠触发了引文检查，已有的覆盖证据因此被拦下，工作台只显示未核实。',
  },
]

function Bar({
  label,
  value,
  max,
  extra = 0,
  baseline = false,
}: {
  label: string
  value: number
  max: number
  extra?: number
  baseline?: boolean
}) {
  return (
    <div className="bench-bar">
      <span>{label}</span>
      <div className="bench-track" aria-hidden="true">
        <i className={baseline ? 'bench-baseline' : undefined} style={{ width: (value / max) * 100 + '%' }} />
        {extra > 0 && <i className="bench-skip" style={{ width: (extra / max) * 100 + '%' }} />}
      </div>
      <b>
        {value.toLocaleString('en-US')}
        {extra > 0 && <span className="red"> + {extra}</span>}
      </b>
    </div>
  )
}

function QualityRow({ label, errors, red }: { label: string; errors: number; red: number }) {
  return (
    <div className="bench-bar">
      <span>{label}</span>
      <div className="bench-marks" aria-hidden="true">
        {Array.from({ length: 8 }, (_, i) => <i key={i} className={i < errors ? 'bench-error' : undefined} />)}
      </div>
      <b>{errors} 条误报</b>
      <span>{red} 条红灯</span>
    </div>
  )
}

export default function Benchmark({ children }: { children?: ReactNode }) {
  return (
    <main className="bench cmp-benchmark" data-testid="benchmark" aria-labelledby="bench-title">
      <div className="bench-wrap">
        <div className="bench-top">
          <div>
            <h1 id="bench-title">100 条公开 PR，三轮独立评测</h1>
            <p>三轮样本互不重叠，版本表现只在同一批 PR 内比较。</p>
          </div>
          <a className="btn bench-doc" href={report} target="_blank" rel="noreferrer">
            <BookOpen size={15} /> 完整评测报告 <ArrowUpRight size={15} />
          </a>
        </div>

        <div className="bench-grid">
          <section className="panel bench-card" data-testid="benchmark-incremental">
            <h2><GitCompareArrows />增量复审<small>V1 · 8 组提交</small></h2>
            <p className="bench-value"><strong>58.02%</strong>复审 Token 节省率</p>
            <div className="bench-plot">
              <p>同一提交的输入和输出 Token 总计</p>
              <Bar label="全量重算" value={52669} max={52669} baseline />
              <Bar label="增量复审" value={22110} max={52669} />
            </div>
            <footer>
              <b><CircleCheck />0 次错误继承</b>
              <p>保留 50 份审阅决定，12 份标记为需复审，另有 5 个新增文件待审。</p>
            </footer>
          </section>

          <section className="panel bench-card" data-testid="benchmark-sampling">
            <h2><Layers3 />批量改动抽样<small>V2.1 · 8 条 PR</small></h2>
            <p className="bench-value"><strong>27.90%</strong>有效省读 113 / 405 个文件</p>
            <div className="bench-plot">
              <p className="bench-key">
                <span>有效省读</span>
                <span>错误跳读</span>
                <span>单位为文件</span>
              </p>
              <Bar label="V2.1" value={113} extra={2} max={405} />
              <Bar label="Flash 直出" value={272} extra={95} max={405} />
            </div>
            <footer>
              <b><ShieldCheck />26 / 26 个偏离文件全部保留</b>
              <p>直出跳过了其中 14 个。V2.1 另有 2 个错误跳读建议，其中 1 个涉及敏感接口。</p>
            </footer>
          </section>

          <section className="panel bench-card" data-testid="benchmark-quality">
            <h2><FileCheck2 />误报与引文<small>V2.1 · 8 条正常 PR</small></h2>
            <p className="bench-value"><strong>1 <em>/ 8</em></strong>收到无依据的返工要求</p>
            <div className="bench-plot">
              <p>每格代表一条 PR，着色表示误报</p>
              <QualityRow label="V2.1" errors={1} red={0} />
              <QualityRow label="Flash 直出" errors={4} red={4} />
            </div>
            <footer>
              <b><CircleCheck />100% 引文与原文逐字一致</b>
              <p>本轮 30 条 PR 中共引用 39 段代码，其中 12 段能独立支撑对应的完整判断。</p>
            </footer>
          </section>
        </div>

        <section className="panel bench-evolution" data-testid="benchmark-history">
          <h2>评测如何改变了 ReviewPilot</h2>
          <ol>
            {releases.map(({ version, count, title, text }) => (
              <li key={version}>
                <div><b>{version}</b><span>{count} 条 PR</span></div>
                <h3>{title}</h3>
                <p>{text}</p>
              </li>
            ))}
          </ol>
          <div className="bench-lessons">
            <h3>仍需人工判断的地方</h3>
            <p>
              最近一轮中，V2.1 发现了 8 个测试缺口中的 1 个，对 6 个范围与契约问题都没给出完整处置建议。绿灯只表示可以开始审阅。
            </p>
            {lessons.map(({ repo, pr, title, text }) => (
              <details key={repo} data-testid="benchmark-lessons">
                <summary>
                  <ChevronRight size={15} />
                  <span>{title}</span>
                  <small>{repo} #{pr}</small>
                </summary>
                <div>
                  <p>{text}</p>
                  <a href={`https://github.com/${repo}/pull/${pr}`} target="_blank" rel="noreferrer">
                    <GitPullRequest size={13} /> 在 GitHub 查看 PR <ArrowUpRight size={14} />
                  </a>
                </div>
              </details>
            ))}
          </div>
        </section>
        {children && (
          <details className="bench-local" data-testid="benchmark-local">
            <summary><History size={16} />本机历史对照<ChevronRight size={15} /></summary>
            {children}
          </details>
        )}
      </div>
    </main>
  )
}
