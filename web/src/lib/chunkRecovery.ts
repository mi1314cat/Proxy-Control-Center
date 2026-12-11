/**
 * 升级后旧 chunk 失效的自愈（白屏修复第一层）。
 *
 * 症状：`index.html` 是 `no-cache`，但升级 dist 会删掉旧的 hash 资源。
 * 浏览器若还拿着旧 index.html（或旧 chunk 缓存），登录跳 Dashboard 时
 * React.lazy 会去 import `Dashboard-<旧hash>.js` → 404 →
 * "Failed to fetch dynamically imported module" → 整树卸载 → 白屏。
 *
 * 策略：
 *   1. 监听 Vite 的 `vite:preloadError`（它在 __vitePreload 预加载失败时派发）
 *      与 `unhandledrejection`（原生 import() 的 rejection）；
 *   2. 命中 chunk 加载错误 → 自动 `location.reload()` **一次**。是否"已经刷过"
 *      记在 sessionStorage 里（时间戳），60 秒窗口内不重复刷新，避免两个事件
 *      各刷一次、或服务端一直是旧 index 时无限刷新循环；
 *   3. 已经自动刷过一次还失败 → 渲染常驻的"版本已更新"友好页（纯 DOM，
 *      不依赖 React —— 此时 React 树正是崩掉的那个）。
 *
 * 这一层与 ErrorBoundary 互补：自愈负责"能救就救"，ErrorBoundary 负责
 * "救不了也绝不白屏"。
 */

/** sessionStorage 键：上次自动刷新的时间戳。 */
export const RELOAD_STAMP_KEY = 'pcc:chunk-reload-at'

/** 刷新窗口：窗口内再次失败不再自动刷新，直接显示友好页。 */
export const RELOAD_WINDOW_MS = 60_000

/** 友好页容器 id（已渲染则幂等复用）。 */
export const FALLBACK_ID = 'pcc-chunk-fallback'

/**
 * 各浏览器/打包器对"动态 import 失败"的措辞：
 *   Chrome/Edge: Failed to fetch dynamically imported module
 *   Firefox:      error loading dynamically imported module
 *   Safari:       Importing a module script failed
 *   Vite(CSS):    Unable to preload CSS for ...
 */
const CHUNK_ERROR_RE =
  /Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed|Unable to preload CSS/i

/** 本页内是否已经在刷新（防止 unhandledrejection 与 preloadError 双触发）。 */
let reloading = false

function messageOf(value: unknown): string {
  if (value == null) return ''
  if (typeof value === 'string') return value
  if (value instanceof Error) return `${value.name}: ${value.message}`
  if (typeof value === 'object') {
    const rec = value as { message?: unknown }
    if (typeof rec.message === 'string') return rec.message
  }
  try {
    return String(value)
  } catch {
    return ''
  }
}

/** 是否是"旧 chunk 已不存在"这一类错误。 */
export function isChunkLoadError(value: unknown): boolean {
  return CHUNK_ERROR_RE.test(messageOf(value))
}

function readReloadStamp(): number {
  try {
    const raw = window.sessionStorage.getItem(RELOAD_STAMP_KEY)
    const n = raw == null ? 0 : Number(raw)
    return Number.isFinite(n) ? n : 0
  } catch {
    // 隐私模式/禁用 storage：退回"本页只刷一次"的内存闸门
    return 0
  }
}

function rememberReload(): void {
  try {
    window.sessionStorage.setItem(RELOAD_STAMP_KEY, String(Date.now()))
  } catch {
    /* ignore */
  }
}

/**
 * 现在能不能自动刷新：页面存活期内只刷一次；跨页面重载看时间窗口。
 * 导出给测试用（不需要真刷新）。
 */
export function shouldAutoReload(now: number = Date.now()): boolean {
  if (reloading) return false
  const last = readReloadStamp()
  return !last || now - last > RELOAD_WINDOW_MS
}

/** 纯 DOM 的"版本已更新"页：不依赖 React，任何时刻都能显示。 */
export function renderVersionUpdatedPage(): void {
  if (document.getElementById(FALLBACK_ID)) return

  const page = document.createElement('div')
  page.id = FALLBACK_ID
  page.setAttribute('role', 'alert')
  page.style.cssText = [
    'position:fixed', 'inset:0', 'z-index:2147483647',
    'display:flex', 'align-items:center', 'justify-content:center',
    'padding:24px', 'box-sizing:border-box',
    'background:#0f1117', 'color:#e5e7eb',
    'font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,'
      + '"Helvetica Neue","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif',
  ].join(';')

  const card = document.createElement('div')
  card.style.cssText = [
    'max-width:520px', 'width:100%', 'box-sizing:border-box',
    'background:#171a23', 'border:1px solid #2b3040', 'border-radius:12px',
    'padding:28px 26px', 'box-shadow:0 12px 40px rgba(0,0,0,.45)',
  ].join(';')

  const title = document.createElement('h1')
  title.textContent = '版本已更新'
  title.style.cssText = 'margin:0 0 10px;font-size:18px;font-weight:600;color:#f3f4f6'

  const desc = document.createElement('p')
  desc.textContent =
    '控制中心刚完成升级，浏览器里缓存的是旧版本页面，它引用的资源文件（assets）已经被新版本替换，所以页面加载失败了。'
  desc.style.cssText = 'margin:0 0 8px;color:#c3c8d4'

  const note = document.createElement('p')
  note.textContent = '已尝试自动刷新一次；如果仍停在这里，请点下面的按钮再刷新一遍。'
  note.style.cssText = 'margin:0 0 18px;color:#8b93a7;font-size:12.5px'

  const btn = document.createElement('button')
  btn.type = 'button'
  btn.textContent = '立即刷新'
  btn.style.cssText = [
    'appearance:none', 'border:0', 'border-radius:8px', 'cursor:pointer',
    'padding:9px 18px', 'font-size:13.5px', 'font-weight:600',
    'color:#fff', 'background:#4f46e5',
  ].join(';')
  // 不用内联 onclick：CSP 是 script-src 'self'，内联事件处理器会被拦掉
  btn.addEventListener('click', () => window.location.reload())

  const tip = document.createElement('p')
  tip.textContent = '若刚升级过仍打不开，请强制刷新：Ctrl+Shift+R（macOS：⌘+Shift+R）。'
  tip.style.cssText = 'margin:14px 0 0;color:#8b93a7;font-size:12px'

  card.appendChild(title)
  card.appendChild(desc)
  card.appendChild(note)
  card.appendChild(btn)
  card.appendChild(tip)
  page.appendChild(card)
  document.body.appendChild(page)
}

/**
 * 自动刷新：**唯一**的自动刷新入口。
 * 返回 true 表示已经发起刷新；false 表示本页/窗口内已经刷过，不能再刷。
 */
function autoReloadOnce(): boolean {
  if (!shouldAutoReload()) return false
  reloading = true
  rememberReload()
  window.location.reload()
  return true
}

/**
 * 统一入口：命中 chunk 错误后要么自动刷新一次，要么显示友好页。
 * ErrorBoundary 也调用它，保证两条捕获路径的行为完全一致。
 */
export function handleChunkError(reason?: unknown): void {
  if (reloading) return
  // 留一条可复制的线索：控制台能看到是哪个 chunk 失败（生产环境也应如此）
  console.warn('[pcc] 前端资源加载失败，尝试自愈：', reason)
  if (autoReloadOnce()) return
  renderVersionUpdatedPage()
}

/** 在 React 挂载前装好监听（main.tsx 顶部调用）。 */
export function installChunkRecovery(): void {
  window.addEventListener('vite:preloadError', (event) => {
    // Vite 默认会把错误再抛出去（控制台红字 + 触发 unhandledrejection），
    // 这里已经接管恢复，阻止默认行为避免重复处理。
    event.preventDefault()
    handleChunkError((event as Event & { payload?: unknown }).payload)
  })

  window.addEventListener('unhandledrejection', (event) => {
    if (!isChunkLoadError(event.reason)) return
    event.preventDefault()
    handleChunkError(event.reason)
  })
}
