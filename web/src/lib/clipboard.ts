/** 剪贴板：局域网 http 页面不是安全上下文，navigator.clipboard 会被拒绝。
 *  这里统一做降级（textarea + execCommand），失败时返回 false 让调用方提示，
 *  不再把「浏览器拒绝了剪贴板访问」直接甩给用户。 */
export async function copyText(text: string): Promise<boolean> {
  if (!text) return false
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    /* 落到兼容方案 */
  }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.top = '-1000px'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    ta.setSelectionRange(0, ta.value.length)
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    if (ok) return true
  } catch {
    /* ignore */
  }
  return false
}

export function copyHint(ok: boolean): string {
  if (ok) return '已复制到剪贴板'
  return '这个页面不是 https，浏览器不允许直接写剪贴板；已选中文本，请按 Ctrl+C 复制'
}

/** 兜底：选中元素文本，提示用户手动复制。 */
export function selectElementText(el: Element | null): void {
  if (!el) return
  const range = document.createRange()
  range.selectNodeContents(el)
  const sel = window.getSelection()
  sel?.removeAllRanges()
  sel?.addRange(range)
}
