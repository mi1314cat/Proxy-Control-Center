import React, {
  forwardRef, useEffect, useImperativeHandle, useRef, useState,
} from 'react'
import clsx from 'clsx'
import { copyHint, copyText } from '../lib/clipboard'
import { RotateCcw } from 'lucide-react'
import { Terminal as XTerm } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import { fitTerminal } from '../lib/terminalFit'
import { withBase } from '../lib/base'
import { Spinner } from './ui'

/* ------------------------------------------------------------------ types */
/** 服务端升级成功后下发的第一条 text 帧。 */
export interface PtyHello {
  t: 'hello'
  session: string
  action: string
  pid: number
  cols: number
  rows: number
}

export type TerminalStatus = 'connecting' | 'connected' | 'closed'

export interface TerminalCopyResult {
  ok: boolean
  chars: number
}

/** 页面通过 ref 调用：清屏 / 复制 / 聚焦 / 重新 fit / 断开 / 全屏。 */
export interface TerminalHandle {
  clear: () => void
  copy: () => Promise<TerminalCopyResult>
  focus: () => void
  fit: () => void
  disconnect: () => void
  fullscreen: () => Promise<boolean>
}

export interface TerminalProps {
  /** 创建会话时后端返回的 ws 路径（已带一次性 ticket）。 */
  wsUrl: string
  onExit?: (code: number) => void
  onError?: (msg: string) => void
  /** hello 帧回调：页面用它展示真实 pid / cols / rows。 */
  onHello?: (hello: PtyHello) => void
  /** 连接状态变化（页面顶部工具栏 / 底部状态栏使用）。 */
  onStatusChange?: (status: TerminalStatus) => void
  /** fit 之后的真实 cols/rows。 */
  onResize?: (cols: number, rows: number) => void
  /** 断线横幅上的「重新连接」；由页面负责创建一条全新会话。 */
  onReconnect?: () => void
  reconnectBusy?: boolean
  /** 全屏目标：默认是控制台自身，页面可传整个工作区以便保留底部操作栏。 */
  fullscreenTarget?: React.RefObject<HTMLElement>
  /** 字号（px）：页面工具栏的「字体大小」用它，改动只影响显示，不重开会话。 */
  fontSize?: number
}

const THEME = {
  background: '#0a0c12',
  foreground: '#d7dce6',
  cursor: '#818cf8',
  cursorAccent: '#0a0c12',
  selectionBackground: '#33415588',
  black: '#1e222e',
  red: '#f87171',
  green: '#4ade80',
  yellow: '#fbbf24',
  blue: '#60a5fa',
  magenta: '#c084fc',
  cyan: '#22d3ee',
  white: '#e2e8f0',
  brightBlack: '#64748b',
  brightRed: '#fca5a5',
  brightGreen: '#86efac',
  brightYellow: '#fde68a',
  brightBlue: '#93c5fd',
  brightMagenta: '#d8b4fe',
  brightCyan: '#67e8f9',
  brightWhite: '#f8fafc',
}

const FONT_STACK =
  'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace'

/** 常见信号：退出码 128+N 时补一个可读的信号名。 */
function signalHint(code: number): string {
  if (code < 129 || code > 128 + 31) return ''
  const sig = code - 128
  const names: Record<number, string> = {
    1: 'SIGHUP', 2: 'SIGINT', 3: 'SIGQUIT', 6: 'SIGABRT',
    9: 'SIGKILL', 13: 'SIGPIPE', 15: 'SIGTERM',
  }
  return names[sig] ? `（${names[sig]}）` : `（信号 ${sig}）`
}

/* ------------------------------------------------------------------ component */
const Terminal = forwardRef<TerminalHandle, TerminalProps>(function Terminal(
  {
    wsUrl, onExit, onError, onHello, onStatusChange, onResize,
    onReconnect, reconnectBusy, fullscreenTarget, fontSize = 13,
  },
  ref,
) {
  const rootRef = useRef<HTMLDivElement | null>(null)
  const hostRef = useRef<HTMLDivElement | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const termRef = useRef<XTerm | null>(null)
  const fitRef = useRef<FitAddon | null>(null)
  const fitNowRef = useRef<() => void>(() => {})
  const manualCloseRef = useRef(false)
  const cbRef = useRef({ onExit, onError, onHello, onStatusChange, onResize })
  cbRef.current = { onExit, onError, onHello, onStatusChange, onResize }
  /* 字号走 ref 读初值：改字号只调 term.options，**不**重建控制台/会话。
     放进创建 effect 的依赖里会让每次调字号都断线重连，那就不是"字体大小"了。 */
  const fontRef = useRef(fontSize)
  fontRef.current = fontSize

  const [status, setStatus] = useState<TerminalStatus>('connecting')
  const [exitCode, setExitCode] = useState<number | null>(null)
  const [message, setMessage] = useState('')

  /* ---------------------------------------------------------------- lifecycle */
  useEffect(() => {
    const host = hostRef.current
    if (!host) return

    let disposed = false
    let gotExit = false
    let resizeTimer: number | undefined
    let raf = 0
    manualCloseRef.current = false

    setStatus('connecting')
    setExitCode(null)
    setMessage('')

    const term = new XTerm({
      theme: THEME,
      fontFamily: FONT_STACK,
      fontSize: fontRef.current,
      lineHeight: 1.2,
      letterSpacing: 0,
      cursorBlink: true,
      cursorStyle: 'bar',
      scrollback: 5000,
      convertEol: false,
      allowTransparency: false,
      macOptionIsMeta: true,
      rightClickSelectsWord: true,
      smoothScrollDuration: 0,
    })
    const fit = new FitAddon()
    term.loadAddon(fit)
    term.open(host)
    termRef.current = term
    fitRef.current = fit

    /** 只在容器真的具备宽高时 fit；ResizeObserver 的每次回调都走这里。 */
    const doFit = () => {
      if (disposed) return
      const rect = host.getBoundingClientRect()
      fitTerminal(fit, rect.width, rect.height)
    }
    fitNowRef.current = doFit

    /* 先等一帧让 flex/grid 布局结算，再首次 fit，避免拿到 0 高度。 */
    raf = window.requestAnimationFrame(() => {
      doFit()
      raf = window.requestAnimationFrame(doFit)
    })

    /** ResizeObserver 可能高频触发：合并到 60ms 一次，避免 fit 抖动。 */
    const scheduleFit = () => {
      if (disposed) return
      if (resizeTimer) window.clearTimeout(resizeTimer)
      resizeTimer = window.setTimeout(() => {
        resizeTimer = undefined
        doFit()
      }, 60)
    }

    const ro = new ResizeObserver(scheduleFit)
    ro.observe(host)
    /* 全屏切换 / 浏览器缩放 / 侧栏折叠不一定改变 host 的 border-box，
       窗口 resize 作为兜底（ResizeObserver 仍是主路径）。 */
    window.addEventListener('resize', scheduleFit)
    if (document.fonts?.ready) {
      void document.fonts.ready.then(() => {
        if (!disposed) scheduleFit()
      })
    }

    const sendResize = () => {
      const ws = wsRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN) return
      ws.send(JSON.stringify({ t: 'resize', cols: term.cols, rows: term.rows }))
    }

    /* fit 只要真的改变了行列数就会触发 onResize —— 统一从这里同步给后端。 */
    const sizeSub = term.onResize(({ cols, rows }) => {
      cbRef.current.onResize?.(cols, rows)
      sendResize()
    })

    const dataSub = term.onData((data) => {
      const ws = wsRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN) return
      ws.send(JSON.stringify({ t: 'input', data }))
    })

    /* 延迟一拍再建连：StrictMode 的「挂载→卸载→重挂载」不会白白烧掉一次性 ticket。 */
    const connectTimer = window.setTimeout(() => {
      if (disposed) return
      let url: URL
      try {
        /* 子路径挂载：<base href> 不参与 new URL() 解析，必须显式补前缀。
           服务端返回的 ws 路径现在已带前缀，withBase 是幂等的（已带就不再拼）。 */
        url = new URL(withBase(wsUrl), window.location.href)
      } catch {
        setStatus('closed')
        setMessage('控制台地址无效')
        cbRef.current.onError?.('控制台地址无效')
        return
      }
      url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'

      let ws: WebSocket
      try {
        ws = new WebSocket(url.toString(), 'pcc.pty.v1')
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e)
        setStatus('closed')
        setMessage(`无法建立 WebSocket：${msg}`)
        cbRef.current.onError?.(msg)
        return
      }
      ws.binaryType = 'arraybuffer'
      wsRef.current = ws

      ws.onopen = () => {
        if (disposed || wsRef.current !== ws) return
        setStatus('connected')
        doFit()
        sendResize()
      }

      ws.onmessage = (ev: MessageEvent) => {
        if (disposed || wsRef.current !== ws) return
        /* 控制帧一律是 text：hello / exit */
        if (typeof ev.data === 'string') {
          let msg: unknown
          try {
            msg = JSON.parse(ev.data)
          } catch {
            return
          }
          if (!msg || typeof msg !== 'object') return
          const frame = msg as { t?: string; code?: number }
          if (frame.t === 'hello') {
            setStatus('connected')
            cbRef.current.onHello?.(msg as PtyHello)
            doFit()
            sendResize()
          } else if (frame.t === 'exit') {
            gotExit = true
            const code = typeof frame.code === 'number' ? frame.code : 0
            setExitCode(code)
            setStatus('closed')
            cbRef.current.onExit?.(code)
          }
          return
        }
        /* PTY 原始输出就是 binary：直接写进 term，保留 ANSI 颜色 */
        if (ev.data instanceof ArrayBuffer) {
          term.write(new Uint8Array(ev.data))
        } else if (ev.data instanceof Blob) {
          void ev.data.arrayBuffer().then((buf) => {
            if (!disposed) term.write(new Uint8Array(buf))
          })
        }
      }

      ws.onerror = () => {
        if (disposed || wsRef.current !== ws) return
        setStatus('closed')
        setMessage((prev) => prev || '控制台连接异常')
        cbRef.current.onError?.('控制台连接异常，会话已结束')
      }

      ws.onclose = () => {
        if (disposed || wsRef.current !== ws) return
        setStatus('closed')
        if (!gotExit && !manualCloseRef.current) {
          setMessage((prev) => prev || '连接已断开')
        }
      }
    }, 0)

    return () => {
      disposed = true
      window.clearTimeout(connectTimer)
      if (resizeTimer) window.clearTimeout(resizeTimer)
      window.cancelAnimationFrame(raf)
      window.removeEventListener('resize', scheduleFit)
      ro.disconnect()
      dataSub.dispose()
      sizeSub.dispose()

      const ws = wsRef.current
      wsRef.current = null
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        try {
          if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ t: 'close' }))
          ws.close()
        } catch {
          /* 已断开 */
        }
      }
      try {
        term.dispose()
      } catch {
        /* 已释放 */
      }
      termRef.current = null
      fitRef.current = null
    }
  }, [wsUrl])

  /* 字号变化：改 xterm 的 options 再重新 fit（会话/WS 完全不动）。 */
  useEffect(() => {
    const term = termRef.current
    if (!term) return
    if (term.options.fontSize === fontSize) return
    term.options.fontSize = fontSize
    fitNowRef.current()
  }, [fontSize])

  /* ---------------------------------------------------------------- handle */
  useImperativeHandle(ref, () => ({
    clear: () => {
      const term = termRef.current
      if (!term) return
      term.clear()
      term.focus()
    },
    copy: async () => {
      const term = termRef.current
      if (!term) return { ok: false, chars: 0 }
      let text = term.getSelection()
      if (!text) {
        /* 没有选区时复制整个回滚缓冲：用 xterm 的 buffer API，而不是 innerText。 */
        const buf = term.buffer.active
        const lines: string[] = []
        for (let i = 0; i < buf.length; i++) {
          const line = buf.getLine(i)
          if (line) lines.push(line.translateToString(true))
        }
        while (lines.length && !lines[lines.length - 1].trim()) lines.pop()
        text = lines.join('\n')
      }
      if (!text) return { ok: false, chars: 0 }
      try {
        const ok = await copyText(text)
        if (!ok) throw new Error(copyHint(false))
        return { ok: true, chars: text.length }
      } catch {
        return { ok: false, chars: text.length }
      }
    },
    focus: () => termRef.current?.focus(),
    fit: () => fitNowRef.current(),
    disconnect: () => {
      manualCloseRef.current = true
      const ws = wsRef.current
      if (ws) {
        try {
          if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ t: 'close' }))
          ws.close()
        } catch {
          /* 已断开 */
        }
      }
      setMessage('已断开控制台（服务端会话 可能仍在运行）')
      setStatus('closed')
    },
    fullscreen: async () => {
      const target = fullscreenTarget?.current ?? rootRef.current
      if (!target) return false
      try {
        if (document.fullscreenElement) {
          await document.exitFullscreen()
          return false
        }
        await target.requestFullscreen()
        fitNowRef.current()
        return true
      } catch {
        return false
      }
    },
  }), [fullscreenTarget])

  /* 状态变化同步给页面（顶部工具栏 / 底部状态栏）。 */
  useEffect(() => {
    cbRef.current.onStatusChange?.(status)
  }, [status])

  const closed = status === 'closed'
  const connecting = status === 'connecting'

  return (
    <div ref={rootRef} className="flex h-full min-h-0 w-full flex-col bg-code-bg">
      {/* 断线/连接横幅：在文档流里，不遮挡控制台内容 */}
      {connecting && (
        <div className="tone-warn tone-panel flex shrink-0 items-center gap-2 border-b px-3 py-1.5 text-[11.5px]">
          <span className="border-warn/60 inline-block h-3 w-3 shrink-0 animate-spin rounded-full border border-t-transparent" />
          正在连接控制台…
        </div>
      )}
      {closed && (
        <div className="tone-danger tone-panel flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1 border-b px-3 py-1.5 text-[11.5px] leading-relaxed">
          <span className="font-medium">{exitCode === null ? '连接已断开' : '会话已结束'}</span>
          {exitCode !== null && (
            <span className="font-mono text-[11px]">退出码 {exitCode}{signalHint(exitCode)}</span>
          )}
          {message && <span className="min-w-0 truncate opacity-90">· {message}</span>}
          {onReconnect && (
            <button
              type="button"
              className="tone-danger btn-outline btn-sm ml-auto shrink-0 hover:bg-danger/15"
              onClick={onReconnect}
              disabled={reconnectBusy}
              title="结束当前会话并创建一条全新的 会话"
            >
              {reconnectBusy ? <Spinner className="h-3 w-3" /> : <RotateCcw size={12} />}
              重新连接
            </button>
          )}
        </div>
      )}

      {/* 控制台本体：占据剩余高度，内部不滚动（xterm 自己管理缓冲） */}
      <div data-testid="terminal-surface" className="relative min-h-0 flex-1 overflow-hidden">
        <div ref={hostRef} className="h-full w-full overflow-hidden" />
      </div>
    </div>
  )
})

export default Terminal
