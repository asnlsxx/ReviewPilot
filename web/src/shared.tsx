import { useEffect, useRef, type ReactNode } from 'react'
import {
  AlertTriangle,
  Check,
  CheckCheck,
  Circle,
  CircleAlert,
  CircleCheck,
  FileCode2,
  FileJson2,
  FileText,
  HelpCircle,
  LockKeyhole,
  Package,
  RotateCcw,
  X,
} from 'lucide-react'
import { readiness, statusNames, type Ready, type Status } from './types'

export function Brand({ name }: { name: string }) {
  if (name === 'parcel') return <Package size={17} className="violet" />
  if (name === 'django') return <span className="dj">dj</span>
  if (name === 'goose')
    return (
      <svg viewBox="0 0 24 24" fill="none" width="19" height="19" aria-hidden>
        <path
          d="M2 15c3 0 6-4 10-2 2 0 2-3 1-6-1-6 7-7 7-1l3 1-4 2c-2 3 2 8-3 11-4 2-13 0-14-5Z"
          stroke="currentColor"
          strokeWidth="1.7"
          fill="var(--surface)"
        />
        <path d="M5 15c4-1 6-2 9 1-4 4-7 2-9-1Z" fill="currentColor" />
        <circle cx="17.7" cy="5.5" r="1" fill="currentColor" />
      </svg>
    )
  if (name === 'autogpt')
    return (
      <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden>
        <path fill="#348ae7" d="M12 1 1 21h6L15 6Z" />
        <path fill="#644bd8" d="M15 8 9 19l5-2 3 5h6Z" />
      </svg>
    )
  if (name === 'hermes')
    return (
      <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden>
        <path fill="#ec8631" d="m1 3 21 3-4 4-13-1zm4 8 12 1-4 4-6-1zm4 6 5 1-3 4z" />
      </svg>
    )
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor" aria-hidden>
      <path d="M12 .7A11.6 11.6 0 0 0 8.34 23.3c.58.11.8-.25.8-.56l-.02-2.17c-3.24.7-3.92-1.38-3.92-1.38-.53-1.35-1.3-1.7-1.3-1.7-1.06-.73.08-.71.08-.71 1.17.08 1.78 1.2 1.78 1.2 1.05 1.79 2.73 1.27 3.4.97.11-.76.42-1.27.75-1.57-2.59-.29-5.3-1.29-5.3-5.75 0-1.27.45-2.31 1.19-3.13-.12-.3-.51-1.48.11-3.08 0 0 .98-.32 3.2 1.2a11.1 11.1 0 0 1 5.82 0c2.21-1.52 3.19-1.2 3.19-1.2.63 1.6.23 2.78.12 3.08a4.5 4.5 0 0 1 1.19 3.13c0 4.47-2.73 5.45-5.32 5.74.42.36.79 1.07.79 2.16l-.02 3.2c0 .31.22.68.8.56A11.6 11.6 0 0 0 12 .7Z" />
    </svg>
  )
}

export function FileIcon({ path }: { path: string }) {
  const ext = path.split('.').at(-1)
  if (ext === 'py')
    return (
      <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden>
        <path
          fill="#3576ae"
          d="M11.8 1C6.7 1 6.5 2.4 6.5 5.5V7H12v1H4.3C2 8 1 10 1 13c0 2 .7 5 3.4 5h1.1v-2.8c0-2.2 1.7-4 4-4h5.2c1.7 0 3-1.3 3-3V4.6C17.7 2 15.9 1 11.8 1ZM9 3.2A1 1 0 1 1 9 5.3 1 1 0 0 1 9 3.2Z"
        />
        <path
          fill="#f5bc35"
          d="M12.2 23c5.1 0 5.3-1.4 5.3-4.5V17H12v-1h7.7C22 16 23 14 23 11c0-2-.7-5-3.4-5h-1.1v2.8c0 2.2-1.7 4-4 4H9.3c-1.7 0-3 1.3-3 3v3.6c0 2.6 1.8 3.6 5.9 3.6Zm2.8-2.2a1 1 0 1 1 0-2.1 1 1 0 0 1 0 2.1Z"
        />
      </svg>
    )
  if (ext === 'ts' || ext === 'tsx') return <b className="ts">TS</b>
  if (path.includes('lock')) return <LockKeyhole size={15} className="muted" />
  if (ext === 'json' || ext === 'toml') return <FileJson2 size={16} className="amber" />
  if (ext === 'md' || ext === 'txt' || ext === 'rst') return <FileText size={16} className="muted" />
  return <FileCode2 size={16} className="blue" />
}
export function ReviewStatus({ status }: { status: Status }) {
  const Icon = {
    reviewed: CircleCheck,
    accepted: CheckCheck,
    pending: Circle,
    stale: RotateCcw,
    needs_evidence: CircleAlert,
  }[status]
  return (
    <span className={'status ' + status} title={statusNames[status]}>
      <Icon size={status === 'pending' ? 13 : 15} />
    </span>
  )
}
export function Verdict({ value }: { value: Ready }) {
  const Icon = { ready: CircleCheck, needs_context: AlertTriangle, rework: CircleAlert, unknown: HelpCircle }[
    value
  ]
  return (
    <span className={'verdict ' + value}>
      <Icon size={14} />
      {readiness[value]}
    </span>
  )
}
export function Modal({
  title,
  children,
  close,
  wide = false,
}: {
  title: string
  children: ReactNode
  close: () => void
  wide?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current!
    d.showModal()
    return () => d.close()
  }, [])
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={close}
      onClick={(e) => {
        if (e.target === e.currentTarget) close()
      }}
      className={wide ? 'wide' : ''}
    >
      <div className="modal-content">
        <div className="modal-heading flex items-center justify-between">
          <h2>{title}</h2>
          <button aria-label="关闭" className="icon" onClick={close}>
            <X size={18} />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  )
}
export function Verified() {
  return (
    <span className="verified">
      <Check size={12} />
      已校验
    </span>
  )
}
