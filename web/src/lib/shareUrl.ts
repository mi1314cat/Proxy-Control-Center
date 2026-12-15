/** Share-Service 托管的是相对路径 `/share/<token>`，要拼在**分享服务**的端口上，
 *  不是 PCC 自己的 `window.location.origin`（PCC 不托管 /share/<token>）。 */
export function absoluteShareUrl(url: string | null | undefined,
  port?: string | number | null): string {
  const raw = String(url || '').trim()
  if (!raw) return ''
  if (/^https?:\/\//.test(raw)) return raw
  const loc = typeof window !== 'undefined' ? window.location : null
  if (!loc) return raw
  const p = String(port ?? '').trim()
  const path = raw.startsWith('/') ? raw : `/${raw}`
  return p ? `${loc.protocol}//${loc.hostname}:${p}${path}`
    : `${loc.protocol}//${loc.hostname}${path}`
}
