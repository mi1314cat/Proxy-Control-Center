/**
 * 全局错误边界（白屏修复第二层）。
 *
 * 为什么必须有：`App.tsx` 里路由页面是 `React.lazy` + `Suspense`，
 * Suspense 只处理"还在加载"，**不处理加载失败**；懒加载 chunk 404（升级后
 * 旧 hash 被删）或任何页面渲染异常都会让 React 卸载整棵树 → 纯白屏。
 *
 * 行为：
 *   - 渲染异常 → 显示错误摘要（可折叠）+「刷新页面」+「复制错误信息」，
 *     并提示"若刚升级过，请强制刷新(Ctrl+Shift+R)"；
 *   - 动态 import 失败（chunk 404）→ 交给 chunkRecovery 统一自愈：
 *     能自动刷新就刷新一次，否则显示"版本已更新"友好页（不再重复渲染一套）。
 */
import React from 'react'
import { handleChunkError, isChunkLoadError } from '../lib/chunkRecovery'

interface Props {
  children?: React.ReactNode
}

interface State {
  error: Error | null
  componentStack: string
  copied: boolean
}

function errorText(error: Error, componentStack: string): string {
  const stack = error.stack || `${error.name}: ${error.message}`
  return [
    `PCC Web 渲染异常`,
    `时间：${new Date().toISOString()}`,
    `地址：${window.location.href}`,
    `浏览器：${navigator.userAgent}`,
    '',
    stack,
    componentStack ? `\n组件栈：${componentStack}` : '',
  ].join('\n')
}

async function copyPlainText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    /* 落到 execCommand 兜底 */
  }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.style.cssText = 'position:fixed;top:-1000px;opacity:0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    return ok
  } catch {
    return false
  }
}

export default class ErrorBoundary extends React.Component<Props, State> {
  state: State = { error: null, componentStack: '', copied: false }

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error }
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    this.setState({ componentStack: info.componentStack || '' })
    // chunk 404 不是"渲染 bug"，走统一自愈（自动刷新一次 / 版本已更新页）
    if (isChunkLoadError(error)) handleChunkError(error)
  }

  private onReload = (): void => {
    window.location.reload()
  }

  private onCopy = (): void => {
    const { error, componentStack } = this.state
    if (!error) return
    void copyPlainText(errorText(error, componentStack)).then((ok) => {
      if (ok) this.setState({ copied: true })
    })
  }

  render(): React.ReactNode {
    const { error, componentStack, copied } = this.state
    if (!error) return this.props.children

    // chunk 加载失败：chunkRecovery 已经渲染了"版本已更新"整页，这里不要再叠一套
    if (isChunkLoadError(error)) return null

    const summary = `${error.name || 'Error'}: ${error.message || '(无错误信息)'}`

    return (
      <div className="flex min-h-screen items-center justify-center bg-bg p-6 text-ink">
        <div className="w-full max-w-2xl rounded-xl border border-line bg-surface p-6 shadow-lg">
          <h1 className="text-[17px] font-semibold">页面出错了，但数据没有丢</h1>
          <p className="mt-2 text-[13px] text-muted">
            这是前端渲染异常，不影响服务端。先刷新页面；如果刚升级过，请强制刷新
            <span className="mx-1 rounded bg-elevated px-1.5 py-0.5 font-mono text-[12px]">
              Ctrl+Shift+R
            </span>
            （macOS：⌘+Shift+R）。
          </p>

          <details className="mt-4 rounded-lg border border-line bg-bg/40 p-3" open>
            <summary className="cursor-pointer select-none text-[12.5px] font-medium">
              错误摘要
            </summary>
            <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-all font-mono text-[11.5px] leading-relaxed text-danger">
              {summary}
              {componentStack ? `\n\n组件栈：${componentStack}` : ''}
            </pre>
          </details>

          <div className="mt-4 flex flex-wrap items-center gap-2">
            <button type="button" onClick={this.onReload}
              className="rounded-lg bg-accent px-4 py-2 text-[13px] font-semibold text-white hover:opacity-90">
              刷新页面
            </button>
            <button type="button" onClick={this.onCopy}
              className="rounded-lg border border-line bg-surface px-4 py-2 text-[13px] font-medium hover:bg-elevated">
              {copied ? '已复制' : '复制错误信息'}
            </button>
          </div>

          <p className="mt-4 text-[11.5px] text-muted">
            若刷新后仍复现，请把「复制错误信息」的内容反馈给维护者；日志里通常能看到具体是哪个资源加载失败。
          </p>
        </div>
      </div>
    )
  }
}
