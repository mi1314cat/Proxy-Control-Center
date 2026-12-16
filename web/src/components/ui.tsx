import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link } from 'react-router-dom'
import { Info } from 'lucide-react'
import { timeAgo } from '../lib/api'
import { copyHint, copyText } from '../lib/clipboard'
import clsx from 'clsx'
import { KernelIcon } from './KernelIcon'

/* ==========================================================================
   基础组件库（PCC 2.0 设计系统）
   语义色统一走 ok / warn / danger / info token，浅色模式下不再用荧光色。
   ========================================================================== */

export function Card({ className, children, ...rest }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={clsx('card', className)} {...rest}>{children}</div>
}

export function CardHeader({ title, subtitle, right, icon, dense, help }:
  { title: React.ReactNode; subtitle?: React.ReactNode; right?: React.ReactNode
    icon?: React.ReactNode; dense?: boolean; help?: HelpSpec }) {
  return (
    // 标题区两档只差 4px（8 / 12），落在 4/8/12/16 间距体系上；
    // 标题与正文统一 4px（mt-1），不再一半 2px 一半 4px。
    <div className={clsx('flex items-start justify-between gap-3 border-b border-line px-4',
      dense ? 'py-2' : 'py-3')}>
      <div className="flex min-w-0 items-start gap-2">
        {icon && <div className="mt-[3px] shrink-0 text-muted">{icon}</div>}
        <div className="min-w-0">
          <div className="flex min-w-0 items-center gap-1.5">
            <div className="truncate text-[13.5px] font-semibold">{title}</div>
            {help && <Help {...help} />}
          </div>
          {subtitle && <div className="mt-1 truncate text-[11.5px] text-muted">{subtitle}</div>}
        </div>
      </div>
      {right && <div className="shrink-0">{right}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ 页面骨架 */
export function PageHeader({ title, subtitle, actions, badge, help }:
  { title: React.ReactNode; subtitle?: React.ReactNode
    actions?: React.ReactNode; badge?: React.ReactNode; help?: HelpSpec }) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <h1 className="truncate">{title}</h1>
          {help && <Help {...help} />}
          {badge}
        </div>
        {subtitle && <div className="mt-1 truncate text-[12px] text-muted">{subtitle}</div>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ 标签页 */
export function Tabs<T extends string>({ tabs, value, onChange, className }:
  { tabs: { id: T; label: React.ReactNode; badge?: React.ReactNode }[]
    value: T; onChange: (v: T) => void; className?: string }) {
  return (
    <div className={clsx('flex gap-1 overflow-x-auto border-b border-line scroll-thin', className)}>
      {tabs.map((t) => (
        <button key={t.id} onClick={() => onChange(t.id)}
          className={clsx(
            'relative -mb-px flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2.5',
            'text-[13px] font-medium transition-colors',
            value === t.id
              ? 'border-accent text-accent'
              : 'border-transparent text-muted hover:text-ink')}>
          {t.label}
          {t.badge}
        </button>
      ))}
    </div>
  )
}

/* ------------------------------------------------------------------ 徽标 */
type Tone = 'neutral' | 'ok' | 'warn' | 'bad' | 'info' | 'accent'
const TONE: Record<Tone, string> = {
  neutral: 'bg-elevated text-muted border-line',
  ok: 'bg-ok-soft text-ok border-ok/25',
  warn: 'bg-warn-soft text-warn border-warn/25',
  bad: 'bg-danger-soft text-danger border-danger/25',
  info: 'bg-info-soft text-info border-info/25',
  accent: 'bg-accent-soft text-accent-ink border-accent/25',
}

export function Badge({ tone = 'neutral', children, className, dot, title }:
  { tone?: Tone; children: React.ReactNode; className?: string; dot?: boolean
    title?: string }) {
  return (
    <span title={title} className={clsx(
      'inline-flex items-center gap-1.5 rounded-md border px-1.5 py-0.5 text-[11px] font-medium leading-4',
      TONE[tone], className)}>
      {dot && <span className="h-1.5 w-1.5 rounded-full bg-current" />}
      {children}
    </span>
  )
}

export function StatusPill({ state }: { state: string | null | undefined }) {
  const s = (state ?? '').toLowerCase()
  if (!s || s === 'n/a') return <Badge tone="neutral">未知</Badge>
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
  return <KernelIcon projectId={projectId} name={name} size={size} />
}

/** 转圈图标：尺寸两档（14 = 按钮内，16 = 独立加载态）。
 *  以前页面里 12/13/14/16 四种尺寸混用，视觉上"一会大一会小"。 */
export function Spinner({ className, size = 16 }: { className?: string; size?: number }) {
  return (
    <svg className={clsx('animate-spin', className)} viewBox="0 0 24 24" fill="none"
      style={{ width: size, height: size }} aria-hidden="true">
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity=".18" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  )
}

export function EmptyState({ icon, title, hint, action, compact }:
  { icon?: React.ReactNode; title: string; hint?: string
    action?: React.ReactNode; compact?: boolean }) {
  return (
    <div className={clsx('flex flex-col items-center justify-center gap-2 text-center',
      compact ? 'px-4 py-8' : 'px-6 py-14')}>
      {icon && <div className="mb-0.5 rounded-full bg-elevated p-2.5 text-faint">{icon}</div>}
      <div className="flex items-center justify-center gap-1.5">
        <div className="text-[13px] font-medium">{title}</div>
        {/* hint 是解释性文字：收进标题旁的「?」，点开才看，不常驻占版面 */}
        {hint && <Help what={hint} />}
      </div>
      {action && <div className="mt-2">{action}</div>}
    </div>
  )
}

/** 统一的加载态：整页 / 整卡都用它，免得每个页面自己写一遍高度与文案。
 *  `label` 写"在等什么"（读取本机状态 / 读取隧道状态…），不写"请稍候"。 */
export function LoadingState({ label, compact }:
  { label: string; compact?: boolean }) {
  return (
    <div className={clsx('flex items-center justify-center gap-2.5 text-[12.5px] text-muted',
      compact ? 'h-16' : 'h-40')}>
      <Spinner /> {label}
    </div>
  )
}

/** 统一的"这条路上没有东西"空态：**必须**说清为什么没有 + 下一步做什么。
 *
 *  与 `EmptyState` 的分工：`EmptyState` 是"这一块本来就没有内容"的轻量占位
 *  （说明收进标题旁的「?」）；`BlankState` 给用户可能以为坏了的空态
 *  （未安装 / 没有数据 / 读不到），原因与下一步直接写在脸上。两者共用
 *  同一套图标圈与标题排版，视觉一致，只是信息量不同。 */
export function BlankState({ icon, title, reason, next, action, compact }:
  { icon?: React.ReactNode; title: string; reason?: string; next?: string
    action?: React.ReactNode; compact?: boolean }) {
  return (
    <div className={clsx('flex flex-col items-center justify-center gap-1.5 text-center',
      compact ? 'px-4 py-8' : 'px-6 py-12')}>
      {icon && <div className="mb-1 rounded-full bg-elevated p-2.5 text-faint">{icon}</div>}
      <div className="text-[13px] font-medium">{title}</div>
      {reason && <div className="max-w-md text-[11.5px] leading-relaxed text-muted">{reason}</div>}
      {next && <div className="max-w-md text-[11.5px] leading-relaxed text-faint">{next}</div>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ 表单 */
export function Field({ label, hint, children, required }:
  // label 允许 ReactNode：表单格子旁边要能挂「说明」按钮（中继向导的每一格都有）
  { label: React.ReactNode; hint?: string; children: React.ReactNode; required?: boolean }) {
  return (
    <label className="block">
      <div className="mb-1.5 flex items-center gap-1 text-[11.5px] font-medium text-muted">
        {label}{required && <span className="text-danger">*</span>}
        {/* hint 只出一个小「?」：默认不出字，点开才看（API 不变，调用点照旧写 hint="…"） */}
        {hint && <Help what={hint} />}
      </div>
      {children}
    </label>
  )
}

export function Toggle({ checked, onChange, label }:
  { checked: boolean; onChange: (v: boolean) => void; label?: string }) {
  return (
    <button type="button" onClick={() => onChange(!checked)}
      className={clsx('relative h-5 w-9 shrink-0 rounded-full transition-colors focus-ring',
        checked ? 'bg-accent' : 'bg-line-strong')} aria-pressed={checked} aria-label={label}>
      <span className={clsx('absolute top-0.5 h-4 w-4 rounded-full bg-white shadow-sm transition-all',
        checked ? 'left-[18px]' : 'left-0.5')} />
    </button>
  )
}

/** 进度条：只过渡宽度（300ms，见 index.css 的 `.motion-bar`）。
 *  以前是 `transition-all 500ms`，进度跳一格整条都在做缓动，看着发飘。 */
export function Progress({ value, tone = 'accent' }:
  { value: number; tone?: 'accent' | 'ok' | 'warn' | 'bad' }) {
  const color = tone === 'ok' ? 'bg-ok' : tone === 'bad' ? 'bg-danger'
    : tone === 'warn' ? 'bg-warn' : 'bg-accent'
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-line" role="progressbar"
      aria-valuenow={Math.round(value)} aria-valuemin={0} aria-valuemax={100}>
      <div className={clsx('motion-bar h-full rounded-full', color)}
        style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
    </div>
  )
}

/* ------------------------------------------------------------------ 弹窗 */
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
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-ink/25 p-4 backdrop-blur-[2px] sm:p-10"
      onClick={onClose}>
      <div className={clsx('animate-in w-full rounded-2xl border border-line bg-surface shadow-xl', w)}
        onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <div className="text-[13.5px] font-semibold">{title}</div>
          <button className="btn-ghost btn-sm" onClick={onClose} aria-label="关闭">✕</button>
        </div>
        <div className="max-h-[72vh] overflow-y-auto px-4 py-4 scroll-thin">{children}</div>
        {footer && <div className="flex justify-end gap-2 border-t border-line bg-elevated/40 px-4 py-3">{footer}</div>}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ 功能说明 */
/** 标题旁的小「?」：默认不显示任何文字，点开才弹出这一段说明。
 *
 *  文案口径（产品硬指标）：
 *    - 只**客观描述这一项是什么 / 会做什么**，一句到底；
 *    - 不写"为什么我们这么做"、不写开发期的取舍与历史；
 *    - 每条 ≤2 句，一个没参与过开发的人读完就能用。
 *  `when` / `risk` / `source` 都是可选的：只有确实需要提醒时才传。
 */
export interface HelpSpec {
  /** 说明的标题（缺省就写「说明」） */
  name?: string
  /** 这一项是什么、点下去会发生什么（必填，1-2 句） */
  what: string
  /** 使用前要注意的一条（可选，1 句） */
  when?: string
  /** 风险（可选，1 句） */
  risk?: string
  /** 来源章节（可选；只有文案来自内核自己的说明书时才传） */
  source?: string
}

/** 把文案里的 `**强调**` 渲染成真正的粗体。
 *
 *  历史包袱：大量说明文字是照内核文档抄来的，里面带着 Markdown 的 `**xxx**`。
 *  以前这些字符串被直接塞进 <p>，用户看到的是字面星号。这里做一个最小渲染器，
 *  只认 `**…**` 一种记号——够用、不用引入 Markdown 依赖、也不会把用户数据当 HTML。
 */
export function RichText({ text, className }: { text?: string; className?: string }) {
  if (!text) return null
  const parts = String(text).split(/(\*\*[^*]+\*\*)/g)
  return (
    <span className={className}>
      {parts.map((part, i) =>
        part.length > 4 && part.startsWith('**') && part.endsWith('**')
          ? <b key={i} className="font-semibold text-ink">{part.slice(2, -2)}</b>
          : <React.Fragment key={i}>{part}</React.Fragment>,
      )}
    </span>
  )
}

export function Help({ name, what, when, risk, source }: HelpSpec) {
  const [open, setOpen] = useState(false)
  const label = name || '说明'
  return (
    <>
      <button type="button" aria-haspopup="dialog" aria-expanded={open}
        aria-label={`${label}：点开看说明`}
        onClick={(e) => { e.preventDefault(); e.stopPropagation(); setOpen(true) }}
        title={`${label}：点开看说明`}
        className="inline-flex h-[15px] w-[15px] shrink-0 items-center justify-center rounded-full
          border border-line bg-elevated text-[10px] font-semibold leading-none text-muted
          transition-colors hover:border-accent hover:text-accent">
        ?
      </button>
      {/* 弹窗挂到 body：Field 的根是 <label>，弹窗留在里面点一下会顺带激活表单控件 */}
      {open && createPortal(
        <Modal open onClose={() => setOpen(false)} title={
          <span className="flex items-center gap-2"><Info size={13} className="text-accent" /> {label}</span>
        } footer={<button className="btn-primary btn-sm" onClick={() => setOpen(false)}>知道了</button>}>
          <div className="space-y-3 text-[12px] leading-relaxed">
            <p className="text-muted"><RichText text={what} /></p>
            {when && (
              <section>
                <div className="mb-1 text-[11px] font-semibold text-warn">注意</div>
                <p className="text-muted"><RichText text={when} /></p>
              </section>
            )}
            {risk && (
              <section className="rounded-lg border border-danger/25 bg-danger-soft/40 px-2.5 py-2">
                <div className="mb-1 text-[11px] font-semibold text-danger">风险</div>
                <p className="text-muted"><RichText text={risk} /></p>
              </section>
            )}
            {source && (
              <div className="text-[10.5px] text-faint">
                来源：内核自己的中文功能说明书 <span className="font-mono">{source}</span>
              </div>
            )}
          </div>
        </Modal>, document.body)}
    </>
  )
}

/* ------------------------------------------------------------------ 提示 */
/** 一条 toast 里可选的**动作**：一句文字 + 一个落点。
 *
 *  为什么需要它：用户说"简单操作失败时别把我丢进控制台，给个提示就行"——
 *  于是失败 toast 必须自带「查看日志」（跳到工作区日志 Tab），而不是让用户
 *  自己回忆去哪个页面看 journalctl。`to` 是路由地址（React Router `Link` 语义），
 *  `onClick` 用于"就地切 Tab"这种不必改路由的场景；两者都给时以 `to` 为准。
 */
export interface ToastAction { label: string; to?: string; onClick?: () => void }
/** 三种语义 + 一个中性（`info` 是历史调用点：模块被"重新导出"这类无成败的信息）。 */
export type ToastKind = 'ok' | 'err' | 'warn' | 'info'
type Toast = { id: number; kind: ToastKind; msg: string; action?: ToastAction }
const ToastCtx = createContext<{ push: (k: ToastKind, m: string, a?: ToastAction) => void }>(
  { push: () => {} })
export const useToast = () => useContext(ToastCtx)

/** Toast 统一口径：右上角滑入 180ms、3s 自动消失、最多同时 3 条。
 *  超出的从**最旧**那条开始丢（新提示更重要），不做无限堆叠把页面盖住。 */
const TOAST_TTL_MS = 3000
const TOAST_MAX = 3

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<Toast[]>([])
  const push = useCallback((kind: ToastKind, msg: string, action?: ToastAction) => {
    const id = Date.now() + Math.random()
    setItems((v) => [...v, { id, kind, msg, action }].slice(-TOAST_MAX))
    setTimeout(() => setItems((v) => v.filter((t) => t.id !== id)), TOAST_TTL_MS)
  }, [])
  const value = useMemo(() => ({ push }), [push])
  return (
    <ToastCtx.Provider value={value}>
      {children}
      <div className="pointer-events-none fixed right-4 top-4 z-[60] flex w-[min(92vw,24rem)] flex-col gap-2"
        aria-live="polite" aria-atomic="false">
        {items.map((t) => (
          <div key={t.id} className={clsx(
            'toast-in pointer-events-auto flex items-start gap-2 rounded-xl border px-3 py-2.5 text-[12.5px] shadow-lg',
            t.kind === 'ok' ? 'border-ok/30 bg-ok-soft text-ok'
              : t.kind === 'err' ? 'border-danger/30 bg-danger-soft text-danger'
                : t.kind === 'warn' ? 'border-warn/30 bg-warn-soft text-warn'
                  : 'border-line bg-surface text-ink')}>
            <span className="mt-px text-[11px]">{t.kind === 'ok' ? '✓'
              : t.kind === 'err' ? '✕' : t.kind === 'warn' ? '!' : 'ℹ'}</span>
            <span className="min-w-0 break-words leading-relaxed">
              {t.msg}
              {t.action?.label && (t.action.to ? (
                <Link to={t.action.to} className="ml-1.5 whitespace-nowrap font-medium underline">
                  {t.action.label}
                </Link>
              ) : (
                <button type="button" className="ml-1.5 whitespace-nowrap font-medium underline"
                  onClick={t.action.onClick}>
                  {t.action.label}
                </button>
              ))}
            </span>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  )
}

/* ------------------------------------------------------------------ 杂项 */
export function KV({ k, v, mono }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <div className="flex items-start justify-between gap-4 py-1.5">
      <div className="shrink-0 text-[11.5px] text-muted">{k}</div>
      <div className={clsx('min-w-0 break-all text-right text-[12px]', mono && 'font-mono text-[11px]')}>{v}</div>
    </div>
  )
}

export function HostLinkBadge({ online, lastScanAt, transport, reason }:
  { online: boolean; lastScanAt?: number | null; transport?: string | null; reason?: string | null }) {
  if (online) return <Badge tone="ok" dot>{transport === 'ssh' ? '可执行' : '本机'}</Badge>
  if (lastScanAt) return <Badge tone="info" dot>待刷新（{timeAgo(lastScanAt)}）</Badge>
  return <Badge tone="bad" dot>未连接</Badge>
}

export function CopyButton({ text, label = '复制', className, title, children }: {
  text: string; label?: string; className?: string; title?: string
  children?: React.ReactNode
}) {
  const { push } = useToast()
  return (
    <button type="button" className={className ?? 'btn-outline btn-sm'} title={title}
      aria-label={title || label || '复制'} onClick={async () => {
        try {
          const ok = await copyText(text)
          push(ok ? 'ok' : 'info', copyHint(ok))
        } catch {
          push('err', '浏览器拒绝了剪贴板访问')
        }
      }}>{children ?? label}</button>
  )
}

export function SectionTitle({ children, right, help }:
  { children: React.ReactNode; right?: React.ReactNode; help?: HelpSpec }) {
  return (
    <div className="mb-3 flex items-center justify-between">
      <div className="flex items-center gap-1.5">
        <h2 className="tracking-tight">{children}</h2>
        {help && <Help {...help} />}
      </div>
      {right}
    </div>
  )
}

/** 统计块：首页与概览页共用，保证视觉一致。 */
export function StatCard({ label, value, unit, sub, ratio, icon, tone = 'accent' }:
  { label: string; value: React.ReactNode; unit?: string; sub?: React.ReactNode
    ratio?: number | null; icon?: React.ReactNode
    tone?: 'accent' | 'ok' | 'warn' | 'bad' }) {
  const ratioTone = (v: number) => (v >= 90 ? 'bad' : v >= 75 ? 'warn' : 'ok')
  return (
    <div className="card p-4">
      <div className="flex items-center justify-between">
        <div className="text-[11.5px] font-medium text-muted">{label}</div>
        {icon && <div className="text-faint">{icon}</div>}
      </div>
      <div className="mt-2 flex items-baseline gap-1">
        <span className="text-[22px] font-semibold leading-none tabular-nums tracking-tight">{value}</span>
        {unit && <span className="text-[12px] text-muted">{unit}</span>}
      </div>
      {sub && <div className="mt-1.5 truncate text-[11px] text-faint">{sub}</div>}
      {ratio != null && (
        <div className="mt-2.5">
          <Progress value={ratio} tone={tone === 'accent' ? ratioTone(ratio) : tone} />
        </div>
      )}
    </div>
  )
}

/** 顶部工具条：搜索 + 筛选 + 操作按钮，表格页统一用它。 */
export function Toolbar({ children, right }:
  { children?: React.ReactNode; right?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-2">
      <div className="flex flex-wrap items-center gap-2">{children}</div>
      {right && <div className="flex items-center gap-2">{right}</div>}
    </div>
  )
}

/** 行内操作容器：默认隐形，行 hover / 键盘聚焦才浮出（触屏常显）。
 *
 *  为什么：一屏十行的表格，每行五个按钮 = 五十个图标同时喊话，页面很吵。
 *  操作本身没消失（Tab 仍可到达、hover 即显），只是不再常驻占视线。
 *  样式在 index.css 的 `.row-actions`（含 `prefers-reduced-motion` 与触屏分支）。 */
export function RowActions({ children, className }:
  { children: React.ReactNode; className?: string }) {
  return <div className={clsx('row-actions', className)}>{children}</div>
}

/** 统一的图标按钮（28×28，图标 14px）。危险动作用 `danger`，颜色走语义 token。 */
export function IconAction({ title, onClick, children, danger, disabled, className }:
  { title: string; onClick?: React.MouseEventHandler<HTMLButtonElement>
    children: React.ReactNode; danger?: boolean; disabled?: boolean; className?: string }) {
  return (
    <button type="button" title={title} aria-label={title} disabled={disabled}
      onClick={onClick}
      className={clsx('btn-ghost btn-sm icon-action focus-ring',
        danger && 'is-danger', className)}>
      {children}
    </button>
  )
}


/** 用户头像：预设配色 + 可选文字（不存图片，避免上传与存储风险）。 */
const AVATAR_BG: Record<string, string> = {
  accent: 'bg-accent text-white',
  ok: 'bg-ok text-white',
  warn: 'bg-warn text-white',
  info: 'bg-info text-white',
  danger: 'bg-danger text-white',
  violet: 'bg-tag-violet text-white',
  slate: 'bg-tag-slate text-white',
}

export function Avatar({ name, avatar, size = 26 }: {
  name?: string
  avatar?: { preset?: string; text?: string } | null
  size?: number
}) {
  const preset = avatar?.preset && AVATAR_BG[avatar.preset] ? avatar.preset : 'accent'
  const label = (avatar?.text || name || '?').trim().slice(0, 2).toUpperCase() || '?'
  return (
    <span className={clsx('inline-flex items-center justify-center rounded-full font-semibold',
      AVATAR_BG[preset])}
      style={{ height: size, width: size, fontSize: Math.max(10, Math.round(size * 0.42)) }}>
      {label}
    </span>
  )
}
