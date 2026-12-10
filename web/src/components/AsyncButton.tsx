/**
 * 异步按钮的四态：`idle → loading → success（1.2s 回落）→ error（2.5s 回落）`。
 *
 * 用户原话："我点击下载时，它有一个下载动画；最好做得清爽一点。"
 * 全站的异步动作只允许用这一个按钮（各页面**禁止**自己写 spinner）：
 *
 *   <AsyncButton onAction={async () => { await api.post(...) }}>启动</AsyncButton>
 *
 * 几个硬约定（都和"不清爽"的旧毛病对着干）：
 *   1. loading 时**宽度不变**：原按钮文案留在原位但不可见（invisible），
 *      转圈绝对定位盖在上面 —— 工具栏不会因为按钮变窄而跳一下。
 *   2. loading 时 `disabled` + `pointer-events:none`，连点不会打两次请求。
 *   3. success 只闪一下对勾（默认 1.2s）；error 抖一下（240ms）+ 红边，
 *      留 2.5s 让人看清，然后自己回落 —— 不需要用户去关。
 *   4. `progress` 传了就是下载类按钮：底部一条 2px 细进度条。数字 = 真实进度，
 *      `null` = 不确定进度（30% 宽度来回滑，1.2s 一轮）。
 *   5. `onAction` 返回 `false` 表示"用户取消了/没有执行"：直接回到 idle，
 *      **不**闪对勾（比如确认弹窗点了取消）。
 *
 * 外部受控：下载按钮传 `state={useDownload().phase}` 时，四态由 hook 驱动，
 * 本组件只负责画（宽度、图标、进度条、无障碍属性）。
 */
import React, { useCallback, useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import { AlertCircle, Check } from 'lucide-react'
import { Spinner } from './ui'

export type AsyncPhase = 'idle' | 'loading' | 'success' | 'error'

export type AsyncButtonVariant =
  | 'primary'
  | 'outline'
  | 'ghost'
  | 'danger'
  | 'danger-outline'
  | 'danger-ghost'

const VARIANT_CLASS: Record<AsyncButtonVariant, string> = {
  primary: 'btn-primary',
  outline: 'btn-outline',
  ghost: 'btn-ghost',
  danger: 'btn-danger',
  'danger-outline': 'btn-danger-outline',
  'danger-ghost': 'btn-danger-ghost',
}

export interface AsyncButtonProps {
  children?: React.ReactNode
  /** 左侧图标（统一 14px / 16px 两档，见 `iconSize`） */
  icon?: React.ReactNode
  variant?: AsyncButtonVariant
  size?: 'md' | 'sm'
  className?: string
  disabled?: boolean
  title?: string
  type?: 'button' | 'submit' | 'reset'
  'aria-label'?: string
  /** 同步点击（不产生异步动作的按钮，不必用本组件） */
  onClick?: React.MouseEventHandler<HTMLButtonElement>
  /** 异步动作；返回 `false` = 用户取消/no-op，不闪成功 */
  onAction?: () => void | boolean | Promise<void | boolean>
  /** 受控四态（下载 hook 用）；不传则内部管理 */
  state?: AsyncPhase
  /** 传了才画底部细进度条；`null` = indeterminate */
  progress?: number | null
  /** success 态的文案（默认沿用 children） */
  successLabel?: React.ReactNode
  /** error 态的文案（默认沿用 children） */
  errorLabel?: React.ReactNode
  successMs?: number
  errorMs?: number
  /** 图标尺寸：按钮内 14，大按钮 16 */
  iconSize?: number
  /** onAction 抛错时回调（一般是 push('err', message)） */
  onError?: (e: unknown) => void
}

const DEFAULT_SUCCESS_MS = 1200
const DEFAULT_ERROR_MS = 2500

export function AsyncButton({
  children, icon, variant = 'outline', size = 'sm', className,
  disabled, title, type = 'button', onClick, onAction, state, progress,
  successLabel, errorLabel, successMs = DEFAULT_SUCCESS_MS,
  errorMs = DEFAULT_ERROR_MS, iconSize = 14, onError, ...rest
}: AsyncButtonProps) {
  const [innerPhase, setInnerPhase] = useState<AsyncPhase>('idle')
  const [errorTitle, setErrorTitle] = useState('')
  const timer = useRef<number | undefined>(undefined)
  const alive = useRef(true)

  const phase: AsyncPhase = state ?? innerPhase
  const busy = phase === 'loading'
  const phaseRef = useRef(phase)
  phaseRef.current = phase

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      if (timer.current) window.clearTimeout(timer.current)
    }
  }, [])

  const later = useCallback((fn: () => void, ms: number) => {
    if (timer.current) window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => { if (alive.current) fn() }, ms)
  }, [])

  const handleClick = useCallback((e: React.MouseEvent<HTMLButtonElement>) => {
    onClick?.(e)
    if (!onAction || e.defaultPrevented) return
    if (phaseRef.current === 'loading') return
    if (timer.current) window.clearTimeout(timer.current)
    setErrorTitle('')
    setInnerPhase('loading')
    void (async () => {
      try {
        const result = await onAction()
        if (!alive.current) return
        if (result === false) {
          setInnerPhase('idle')
          return
        }
        setInnerPhase('success')
        later(() => setInnerPhase('idle'), successMs)
      } catch (err) {
        if (!alive.current) return
        setErrorTitle(err instanceof Error ? err.message : '')
        setInnerPhase('error')
        onError?.(err)
        later(() => setInnerPhase('idle'), errorMs)
      }
    })()
  }, [onClick, onAction, later, successMs, errorMs, onError])

  const showBar = busy && progress !== undefined
  const pct = progress == null ? null : Math.max(2, Math.min(100, progress))

  return (
    <button
      type={type}
      className={clsx(
        'async-btn', VARIANT_CLASS[variant], size === 'sm' && 'btn-sm',
        phase !== 'idle' && `is-${phase}`, className,
      )}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      aria-live="polite"
      title={phase === 'error' && errorTitle ? errorTitle : title}
      data-state={phase}
      onClick={handleClick}
      {...rest}
    >
      <span className="relative inline-flex items-center justify-center gap-1.5">
        {phase === 'loading' ? (
          <>
            {/* 隐形占位：撑住 idle 时的宽度，loading 不改变按钮尺寸 */}
            <span className="invisible inline-flex items-center gap-1.5" aria-hidden="true">
              {icon}{children}
            </span>
            <span className="absolute inset-0 inline-flex items-center justify-center">
              <Spinner size={iconSize} />
            </span>
          </>
        ) : phase === 'success' ? (
          <>
            <Check size={iconSize} aria-hidden="true" />
            {successLabel ?? children}
          </>
        ) : phase === 'error' ? (
          <>
            <AlertCircle size={iconSize} aria-hidden="true" />
            {errorLabel ?? children}
          </>
        ) : (
          <>
            {icon}
            {children}
          </>
        )}
      </span>
      {showBar && (
        <span className={clsx('async-bar', pct == null && 'is-indeterminate')} aria-hidden="true">
          <i style={pct == null ? undefined : { width: `${pct}%` }} />
        </span>
      )}
    </button>
  )
}

export default AsyncButton
