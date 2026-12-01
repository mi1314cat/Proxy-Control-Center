import React, { useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import { Terminal as XTerm } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'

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

export interface TerminalProps {
  /** 创建会话时后端返回的 ws 路径（已带一次性 ticket）。 */
  wsUrl: string
  onExit?: (code: number) => void
  onError?: (msg: string) => void
  /** hello 帧回调：页面用它展示真实 pid / cols / rows。 */
  onHello?: (hello: PtyHello) => void
}

type Status = 'connecting' | 'connected' | 'closed'

const STATUS_UI: Record<Status, { label: string; dot: string }> = {
  connecting: { label: '连接中', dot: 'bg-amber-400 live-dot' },
  connected: { label: '已连接', dot: 'bg-emerald-500 live-dot' },
  closed: { label: '会话已结束', dot: 'bg-red-500' },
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

/* ------------------------------------------------------------------ component */
export default function Terminal({ wsUrl, onExit, onError, onHello }: TerminalProps) {
  const hostRef = useRef<HTMLDivElement | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const cbRef = useRef({ onExit, onError, onHello })
  cbRef.current = { onExit, onError, onHello }

  const [status, setStatus] = useState<Status>('connecting')
  const [exitCode, setExitCode] = useState<number | null>(null)
  const [message, setMessage] = useState('')

  useEffect(() => {
    const host = hostRef.current
    if (!host) return

    let disposed = false
    let gotExit = false
    let resizeTimer: number | undefined
    let raf = 0

    setStatus('connecting')
    setExitCode(null)
    setMessage('')

    const term = new XTerm({
      theme: THEME,
      fontFamily: FONT_STACK,
      fontSize: 13,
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

    const fitNow = () => {
      if (disposed) return
      try {
        const dims = fit.proposeDimensions()
        if (dims && dims.cols > 1 && dims.rows > 1) fit.fit()
      } catch {
        /* 容器还没布局好（隐藏/零尺寸）时忽略 */
      }
    }
    fitNow()
    raf = window.requestAnimationFrame(fitNow)

    const sendResize = () => {
      const ws = wsRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN) return
      ws.send(JSON.stringify({ t: 'resize', cols: term.cols, rows: term.rows }))
    }

    const ro = new ResizeObserver(() => {
      if (resizeTimer) window.clearTimeout(resizeTimer)
      resizeTimer = window.setTimeout(() => {
        fitNow()
        sendResize()
      }, 80)
    })
    ro.observe(host)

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
        url = new URL(wsUrl, window.location.href)
      } catch {
        setStatus('closed')
        setMessage('终端地址无效')
        cbRef.current.onError?.('终端地址无效')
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
        if (disposed) return
        setStatus('connected')
        fitNow()
        sendResize()
      }

      ws.onmessage = (ev: MessageEvent) => {
        if (disposed) return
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
            fitNow()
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
        if (disposed) return
        setStatus('closed')
        setMessage('终端连接异常')
        cbRef.current.onError?.('终端连接异常，会话已结束')
      }

      ws.onclose = () => {
        if (disposed) return
        setStatus('closed')
        if (!gotExit) setMessage('连接已断开')
      }
    }, 0)

    return () => {
      disposed = true
      window.clearTimeout(connectTimer)
      if (resizeTimer) window.clearTimeout(resizeTimer)
      window.cancelAnimationFrame(raf)
      ro.disconnect()
      dataSub.dispose()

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
    }
  }, [wsUrl])

  const ui = STATUS_UI[status]

  return (
    <div className="flex h-full min-h-0 w-full flex-col bg-[#0a0c12]">
      {/* 连接状态条 */}
      <div className="flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1 border-b border-line/60 px-3 py-1.5">
        <span className={clsx('h-1.5 w-1.5 rounded-full', ui.dot, status === 'closed' && 'bg-red-500')} />
        <span
          className={clsx(
            'text-[11px] font-medium',
            status === 'connected' ? 'text-emerald-400' : status === 'closed' ? 'text-red-400' : 'text-amber-400',
          )}
        >
          {ui.label}
        </span>
        {status === 'connected' && <span className="font-mono text-[10px] text-muted/70">{wsUrl.split('?')[0]}</span>}
        {status === 'closed' && exitCode !== null && (
          <span className="font-mono text-[10.5px] text-muted">退出码 {exitCode}</span>
        )}
        <span className="ml-auto hidden text-[10px] text-muted/70 sm:inline">点击终端区域后可直接键入</span>
      </div>

      {/* 断线提示：不清屏、不遮挡输出 */}
      {status === 'closed' && (
        <div className="flex shrink-0 flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-red-500/25 bg-red-500/10 px-3 py-1.5 text-[11.5px] leading-relaxed text-red-300">
          <span className="font-medium">会话已结束</span>
          {exitCode !== null && <span>· 退出码 {exitCode}</span>}
          {message && <span>· {message}</span>}
        </div>
      )}

      <div className="relative min-h-0 flex-1">
        <div ref={hostRef} className="h-full w-full overflow-hidden" />
        {status === 'connecting' && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 bg-[#0a0c12]/80 text-[11.5px] text-slate-400">
            <span className="inline-block h-3 w-3 animate-spin rounded-full border border-slate-500 border-t-transparent" />
            正在连接终端…
          </div>
        )}
      </div>
    </div>
  )
}
