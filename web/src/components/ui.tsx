import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { timeAgo } from '../lib/api'
import { copyHint, copyText } from '../lib/clipboard'
import clsx from 'clsx'

/* ------------------------------------------------------------------ primitives */
export function Card({ className, children, ...rest }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={clsx('card', className)} {...rest}>{children}</div>
}

export function CardHeader({ title, subtitle, right, icon }:
  { title: React.ReactNode; subtitle?: React.ReactNode; right?: React.ReactNode; icon?: React.ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-3 border-b border-line/70 px-4 py-3">
      <div className="flex min-w-0 items-start gap-2.5">
        {icon && <div className="mt-0.5 text-muted">{icon}</div>}
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold">{title}</div>
          {subtitle && <div className="mt-0.5 truncate text-xs text-muted">{subtitle}</div>}
        </div>
      </div>
      {right}
    </div>
  )
}

type Tone = 'neutral' | 'ok' | 'warn' | 'bad' | 'info' | 'accent'
const TONE: Record<Tone, string> = {
  neutral: 'bg-elevated text-muted border-line',
  ok: 'bg-emerald-500/12 text-emerald-500 border-emerald-500/25',
  warn: 'bg-amber-500/12 text-amber-500 border-amber-500/25',
  bad: 'bg-red-500/12 text-red-400 border-red-500/25',
  info: 'bg-sky-500/12 text-sky-400 border-sky-500/25',
  accent: 'bg-accent/12 text-accent border-accent/25',
}

export function Badge({ tone = 'neutral', children, className, dot }:
  { tone?: Tone; children: React.ReactNode; className?: string; dot?: boolean }) {
  return (
    <span className={clsx(
      'inline-flex items-center gap-1.5 rounded-md border px-1.5 py-0.5 text-[11px] font-medium leading-4',
      TONE[tone], className)}>
      {dot && <span className="h-1.5 w-1.5 rounded-full bg-current" />}
      {children}
    </span>
  )
}

export function StatusPill({ state }: { state: string | null | undefined }) {
  const s = (state ?? '').toLowerCase()
  if (!s || s === 'n/a') return <Badge tone="neutral">—</Badge>
  if (s === 'active' || s === 'running' || s === 'enabled' || s === 'succeeded')
    return <Badge tone="ok" dot>运行中</Badge>
  if (s === 'failed' || s === 'timeout') return <Badge tone="bad" dot>失败</Badge>
  if (s === 'queued' || s === 'dispatched') return <Badge tone="info" dot>排队中</Badge>
  if (s === 'running-task') return <Badge tone="info" dot>执行中</Badge>
  if (s === 'inactive' || s === 'dead' || s === 'disabled') return <Badge tone="warn" dot>已停止</Badge>
  if (s === 'cancelled') return <Badge tone="neutral" dot>已取消</Badge>
  return <Badge tone="neutral" dot>{state}</Badge>
}

export function RiskBadge({ risk }: { risk: string }) {
  if (risk === 'critical') return <Badge tone="bad">高风险</Badge>
  if (risk === 'high') return <Badge tone="warn">需确认</Badge>
  if (risk === 'medium') return <Badge tone="info">中风险</Badge>
  return <Badge tone="neutral">低风险</Badge>
}

export function ConfidenceBadge({ confidence }: { confidence: string }) {
  if (confidence === 'verified') return <Badge tone="ok">已验证</Badge>
  if (confidence === 'experimental') return <Badge tone="warn">实验性</Badge>
  return <Badge tone="bad">未验证</Badge>
}

export function ProjectMark({ projectId, name, size = 'md' }:
  { projectId: string; name?: string; size?: 'sm' | 'md' | 'lg' }) {
  const colors: Record<string, string> = {
    xray: '#8b5cf6', mihomo: '#06b6d4', 'sing-box': '#10b981',
    hysteria2: '#f59e0b', 'share-service': '#ef4444',
  }
  const label = name ?? projectId
  const dim = size === 'sm' ? 'h-5 w-5 text-[10px]' : size === 'lg' ? 'h-10 w-10 text-sm' : 'h-7 w-7 text-[11px]'
  return (
    <span className={clsx('inline-flex shrink-0 items-center justify-center rounded-md font-bold text-white', dim)}
      style={{ backgroundColor: colors[projectId] ?? '#64748b' }}>
      {label.replace(/[^A-Za-z]/g, '').slice(0, 2).toUpperCase() || '?'}
    </span>
  )
}

export function Spinner({ className }: { className?: string }) {
  return (
    <svg className={clsx('h-4 w-4 animate-spin', className)} viewBox="0 0 24 24" fill="none">
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity=".2" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  )
}

export function EmptyState({ icon, title, hint, action }:
  { icon?: React.ReactNode; title: string; hint?: string; action?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-6 py-14 text-center">
      {icon && <div className="mb-1 rounded-full bg-elevated p-3 text-muted">{icon}</div>}
      <div className="text-sm font-medium">{title}</div>
      {hint && <div className="max-w-md text-xs leading-relaxed text-muted">{hint}</div>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ form controls */
export function Field({ label, hint, children, required }:
  { label: string; hint?: string; children: React.ReactNode; required?: boolean }) {
  return (
    <label className="block">
      <div className="mb-1.5 flex items-center gap-1 text-xs font-medium text-muted">
        {label}{required && <span className="text-red-400">*</span>}
      </div>
      {children}
      {hint && <div className="mt-1 text-[11px] leading-relaxed text-muted/80">{hint}</div>}
    </label>
  )
}

export function Toggle({ checked, onChange, label }:
  { checked: boolean; onChange: (v: boolean) => void; label?: string }) {
  return (
    <button type="button" onClick={() => onChange(!checked)}
      className={clsx('relative h-5 w-9 shrink-0 rounded-full transition-colors focus-ring',
        checked ? 'bg-accent' : 'bg-line')} aria-pressed={checked} aria-label={label}>
      <span className={clsx('absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all',
        checked ? 'left-[18px]' : 'left-0.5')} />
    </button>
  )
}

export function Progress({ value, tone = 'accent' }: { value: number; tone?: 'accent' | 'ok' | 'bad' }) {
  const color = tone === 'ok' ? 'bg-emerald-500' : tone === 'bad' ? 'bg-red-500' : 'bg-accent'
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-line">
      <div className={clsx('h-full rounded-full transition-all duration-300', color)}
        style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
    </div>
  )
}

/* ------------------------------------------------------------------ modal */
export function Modal({ open, onClose, title, children, footer, width = 'md' }:
  { open: boolean; onClose: () => void; title: React.ReactNode; children: React.ReactNode
    footer?: React.ReactNode; width?: 'sm' | 'md' | 'lg' | 'xl' }) {
  useEffect(() => {
    if (!open) return
    const h = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [open, onClose])
  if (!open) return null
  const w = { sm: 'max-w-md', md: 'max-w-xl', lg: 'max-w-3xl', xl: 'max-w-5xl' }[width]
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/55 p-4 backdrop-blur-sm sm:p-8">
      <div className={clsx('animate-in w-full rounded-xl border border-line bg-surface shadow-2xl', w)}
        onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <div className="text-sm font-semibold">{title}</div>
          <button className="btn-ghost btn-sm" onClick={onClose} aria-label="关闭">✕</button>
        </div>
        <div className="max-h-[70vh] overflow-y-auto px-4 py-4 scroll-thin">{children}</div>
        {footer && <div className="flex justify-end gap-2 border-t border-line px-4 py-3">{footer}</div>}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ toast */
type Toast = { id: number; kind: 'ok' | 'err' | 'info'; msg: string }
const ToastCtx = createContext<{ push: (k: Toast['kind'], m: string) => void }>({ push: () => {} })
export const useToast = () => useContext(ToastCtx)

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<Toast[]>([])
  const push = useCallback((kind: Toast['kind'], msg: string) => {
    const id = Date.now() + Math.random()
    setItems((v) => [...v, { id, kind, msg }])
    setTimeout(() => setItems((v) => v.filter((t) => t.id !== id)), kind === 'err' ? 7000 : 3800)
  }, [])
  const value = useMemo(() => ({ push }), [push])
  return (
    <ToastCtx.Provider value={value}>
      {children}
      <div className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[min(92vw,26rem)] flex-col gap-2">
        {items.map((t) => (
          <div key={t.id} className={clsx(
            'animate-in pointer-events-auto flex items-start gap-2 rounded-lg border px-3 py-2.5 text-sm shadow-xl backdrop-blur',
            t.kind === 'ok' ? 'border-emerald-500/30 bg-emerald-500/12 text-emerald-200'
              : t.kind === 'err' ? 'border-red-500/35 bg-red-500/14 text-red-200'
                : 'border-line bg-elevated text-ink')}>
            <span className="mt-0.5 text-xs">{t.kind === 'ok' ? '✓' : t.kind === 'err' ? '✕' : 'ℹ'}</span>
            <span className="min-w-0 break-words leading-relaxed">{t.msg}</span>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  )
}

/* ------------------------------------------------------------------ misc */
export function KV({ k, v, mono }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <div className="flex items-start justify-between gap-4 py-1.5">
      <div className="shrink-0 text-xs text-muted">{k}</div>
      <div className={clsx('min-w-0 break-all text-right text-xs', mono && 'font-mono text-[11.5px]')}>{v}</div>
    </div>
  )
}


/** 主机可达性的三态展示：只有"从未连通"才用红色，避免把"5 分钟没扫描"
 *  这种正常状态显示成离线，让客户端机器看起来到处是红的。 */
export function HostLinkBadge({ online, lastScanAt, transport, reason }:
  { online: boolean; lastScanAt?: number | null; transport?: string | null; reason?: string | null }) {
  if (online) return <Badge tone="ok" dot>{transport === 'ssh' ? '可执行' : '本机'}</Badge>
  if (lastScanAt) {
    return <Badge tone="info" dot>待刷新（{timeAgo(lastScanAt)}）</Badge>
  }
  return <Badge tone="bad" dot>未连接</Badge>
}

export function CopyButton({ text, label = '复制' }: { text: string; label?: string }) {
  const { push } = useToast()
  return (
    <button className="btn-outline btn-sm" onClick={async () => {
      try {
        const ok = await copyText(text)
        push(ok ? 'ok' : 'info', copyHint(ok))
      } catch {
        push('err', '浏览器拒绝了剪贴板访问')
      }
    }}>{label}</button>
  )
}

export function SectionTitle({ children, right }:
  { children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <div className="mb-3 flex items-center justify-between">
      <h2 className="text-sm font-semibold tracking-tight">{children}</h2>
      {right}
    </div>
  )
}
