/**
 * 子路径挂载支持。
 *
 * 服务端在挂载到 /pcc/ 时会把 index.html 的 <base href="/"> 改写成 <base href="/pcc/">，
 * 前端据此推导 API 与静态资源前缀，从而支持：
 *   - 直接访问 http://127.0.0.1:8788/
 *   - 经 Nginx 反代访问 https://host/pcc/
 * 不需要在构建期写死前缀。
 */
function detectBase(): string {
  try {
    const el = document.querySelector('base')
    const href = el?.getAttribute('href')
    if (href) {
      const p = new URL(href, window.location.origin).pathname
      return p.replace(/\/+$/, '')
    }
  } catch {
    /* ignore */
  }
  return ''
}

export const BASE = detectBase()

/** 给以 / 开头的绝对路径加上挂载前缀。 */
export function withBase(path: string): string {
  if (!BASE) return path
  if (path === BASE || path.startsWith(BASE + '/')) return path
  return BASE + (path.startsWith('/') ? path : '/' + path)
}
