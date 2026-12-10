/**
 * 全站**唯一**的下载实现（用户原话："我点击下载时，它有一个下载动画"）。
 *
 * 契约：`fetch → blob → a[download] → URL.revokeObjectURL` 只允许出现在这里。
 * 任何页面想下载东西（订阅片段、节点配置、日志、导出 CSV/JSON…）都调
 * `useDownload()` / `<DownloadButton>`，不要自己 `createObjectURL`：
 *   - 自己写的那几份没有进度、失败只会弹一句"失败了"、blob 也常常不 revoke；
 *   - 这里统一给出四态（idle / loading / success / error）和**能说清原因**的失败文案，
 *     AsyncButton 直接消费 `phase` / `progress`，各页面不写 spinner。
 *
 * 进度口径：
 *   - 服务端给了 `Content-Length` → 按已读字节算真实百分比（取整、最多 99）；
 *   - 没给（流式/未知长度）→ `progress = null`，按钮走 indeterminate 细条；
 *   - 纯文本（已经在内存里）→ 直接 100，不做假进度。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { withBase } from './base'

export type DownloadPhase = 'idle' | 'loading' | 'success' | 'error'

export interface DownloadRequest {
  /** 服务端地址（相对路径即可，内部会加挂载前缀） */
  url?: string
  /** 已经在内存里的文本内容（与 url 二选一；同时给时 text 优先） */
  text?: string
  /** 文件名；url 模式会被 Content-Disposition 里的名字覆盖 */
  filename?: string
  /** 文本下载的 MIME；url 模式忽略（用服务端返回的） */
  mime?: string
  /** 失败回调：文案已经是人话，调用方直接 `push('err', msg)` */
  onError?: (message: string) => void
  /** 成功回调：拿到最终落盘的文件名 */
  onSuccess?: (filename: string) => void
}

export interface DownloadHandle {
  /** 四态（`state` 是同义的别名，方便 AsyncButton 受控） */
  phase: DownloadPhase
  state: DownloadPhase
  /** 0–100；null = 长度未知（按钮走 indeterminate） */
  progress: number | null
  /** 最近一次失败的人话原因；成功/空闲时为空串 */
  error: string
  download: (req: DownloadRequest) => Promise<boolean>
  reset: () => void
}

/** 成功态停留时长：与 `AsyncButton` 的 1.2s 对齐（用户能看清对勾，又不拖沓）。 */
const SUCCESS_MS = 1200
/** 失败态停留时长：与 `AsyncButton` 的 2.5s 对齐（够读完一句原因）。 */
const ERROR_MS = 2500

/** 带人话文案的下载失败（不把 `HTTP 500` 直接甩给用户）。 */
class DownloadFailure extends Error {}

/** 服务端返回的 `{error:{message}}` 里可能已经有能看懂的话，优先用它。 */
async function serverMessage(res: Response): Promise<string> {
  try {
    const text = await res.text()
    if (!text) return ''
    try {
      const body = JSON.parse(text)
      const msg = body?.error?.message ?? body?.message ?? ''
      return typeof msg === 'string' ? msg.trim() : ''
    } catch {
      return text.trim().slice(0, 160)
    }
  } catch {
    return ''
  }
}

/** HTTP 状态 → 用户能照着做的下一步（不是"失败了"三个字）。 */
async function httpReason(res: Response): Promise<string> {
  const fromServer = await serverMessage(res)
  const status = res.status
  if (status === 401) return '登录状态已过期（401）：刷新页面重新登录后再下载'
  if (status === 403) return '当前账号没有下载这份内容的权限（403）：换管理员账号，或到「系统设置」确认角色'
  if (status === 404) return '服务端没有这份文件（404）：可能已被清理或轮转，刷新列表后再点一次'
  if (status === 408 || status === 504) return `服务端读取超时（${status}）：把行数或时间范围调小一点再试`
  if (status === 413) return `这次导出太大（413）：把范围或行数调小，导出上限是 2000 条`
  if (status === 429) return '请求太频繁（429）：等几秒再点，服务端在限流'
  if (status >= 500) {
    return `服务端处理出错（${status}）：详情见「运维中心 → 操作日志」，或稍后重试`
  }
  return fromServer
    ? `下载没有完成（${status}）：${fromServer}`
    : `下载没有完成（${status}）：服务端拒绝了这个请求`
}

/** 网络层/浏览器层异常 → 人话。 */
function networkReason(e: unknown): string {
  if (e instanceof Error && e.name === 'AbortError') return '下载已取消'
  if (e instanceof TypeError) return '连不上服务端：检查 PCC 服务是否在运行、网络是否可达'
  if (e instanceof Error && e.message) return e.message
  return '下载没有完成：浏览器或网络中途断开，重试一次'
}

/** `Content-Disposition` → 文件名（含 RFC 5987 的 `filename*=UTF-8''…`）。 */
function filenameFromDisposition(header: string | null): string {
  if (!header) return ''
  const star = /filename\*=UTF-8''([^;]+)/i.exec(header)
  if (star?.[1]) {
    try { return decodeURIComponent(star[1].trim().replace(/^"|"$/g, '')) } catch { /* 继续 */ }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header)
  return plain?.[1] ? plain[1].trim() : ''
}

/** 读响应体并回报进度；没有长度时回调 `null`（交给 indeterminate）。 */
async function readWithProgress(
  res: Response,
  onProgress: (pct: number | null) => void,
): Promise<Blob> {
  const type = res.headers.get('Content-Type') || 'application/octet-stream'
  const len = Number(res.headers.get('Content-Length') || 0)
  if (!res.body || !Number.isFinite(len) || len <= 0) {
    onProgress(null)
    return await res.blob()
  }
  const reader = res.body.getReader()
  const chunks: Uint8Array[] = []
  let got = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    if (value) {
      chunks.push(value)
      got += value.byteLength
      onProgress(Math.min(99, Math.round((got / len) * 100)))
    }
  }
  return new Blob(chunks as BlobPart[], { type })
}

/**
 * 把 blob 变成一次浏览器下载。**这是全仓库唯一允许调用
 * `URL.createObjectURL` / `URL.revokeObjectURL` 的地方。**
 *
 * `a` 必须挂到 body 再 click（Firefox 对游离节点不触发下载）；
 * revoke 延后 1s，避免 Safari 还没读完 blob 就被回收。
 */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename || 'download.bin'
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** 下载 hook：持有四态、进度与失败原因，配 `<DownloadButton>` 使用。 */
export function useDownload(): DownloadHandle {
  const [phase, setPhase] = useState<DownloadPhase>('idle')
  const [progress, setProgress] = useState<number | null>(null)
  const [error, setError] = useState('')
  const phaseRef = useRef<DownloadPhase>('idle')
  const busyRef = useRef(false)
  const timer = useRef<number | undefined>(undefined)
  const alive = useRef(true)

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      if (timer.current) window.clearTimeout(timer.current)
    }
  }, [])

  const move = useCallback((next: DownloadPhase) => {
    phaseRef.current = next
    setPhase(next)
  }, [])

  const reset = useCallback(() => {
    if (timer.current) window.clearTimeout(timer.current)
    busyRef.current = false
    setProgress(null)
    setError('')
    move('idle')
  }, [move])

  const download = useCallback(async (req: DownloadRequest): Promise<boolean> => {
    if (busyRef.current) return false
    busyRef.current = true
    if (timer.current) window.clearTimeout(timer.current)
    setError('')
    setProgress(req.text !== undefined ? 100 : null)
    move('loading')

    try {
      let blob: Blob
      let name = req.filename || 'download.bin'

      if (req.text !== undefined) {
        const mime = req.mime || 'text/plain'
        blob = new Blob([req.text], { type: mime.includes('charset') ? mime : `${mime};charset=utf-8` })
      } else if (req.url) {
        const res = await fetch(withBase(req.url), {
          method: 'GET',
          credentials: 'same-origin',
          cache: 'no-store',
        })
        if (!res.ok) throw new DownloadFailure(await httpReason(res))
        name = filenameFromDisposition(res.headers.get('Content-Disposition')) || name
        blob = await readWithProgress(res, (pct) => {
          if (alive.current) setProgress(pct)
        })
      } else {
        throw new DownloadFailure('这次没有可下载的内容：等页面把数据读出来再点')
      }

      saveBlob(blob, name)
      if (!alive.current) return true
      setProgress(100)
      move('success')
      timer.current = window.setTimeout(() => {
        busyRef.current = false
        if (alive.current) move('idle')
      }, SUCCESS_MS)
      req.onSuccess?.(name)
      return true
    } catch (e) {
      const reason = e instanceof DownloadFailure
        ? e.message
        : e instanceof Error && e.name === 'AbortError'
          ? '下载已取消'
          : networkReason(e)
      if (alive.current) {
        setError(reason)
        move('error')
        timer.current = window.setTimeout(() => {
          busyRef.current = false
          if (alive.current) move('idle')
        }, ERROR_MS)
      }
      req.onError?.(reason)
      return false
    }
  }, [move])

  return { phase, state: phase, progress, error, download, reset }
}
