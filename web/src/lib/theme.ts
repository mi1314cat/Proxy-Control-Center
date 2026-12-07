/**
 * 外观主题：把后端算好的 CSS 变量落到 :root，并解析 浅色 / 深色 / 跟随系统。
 *
 * 约定（不要各自发明第二套）：
 *   - 主色的唯一真源在后端 `prefs.PALETTES`，前端只消费 `appearance.vars`；
 *   - 设备级覆盖写 `pcc-theme`（侧栏开关），站点默认值来自 `appearance.mode`；
 *   - 首屏变量由服务端注入 index.html（CSP 禁内联脚本），这里只做"变更即时生效"。
 */
import type { Appearance, ThemeMode } from './api'

export const THEME_KEY = 'pcc-theme'
export const AMBIENT_OFF_KEY = 'pcc-ambient-off'
export const DEFAULT_BRAND = 'Proxy Control Center'

/**
 * 首屏兜底外观：与后端默认主题（indigo / 浅色）逐字节一致。
 * 真正生效的那份由 `GET /api/site` 返回；这里只是"接口还没回来时不闪"。
 */
export const FALLBACK_APPEARANCE: Appearance = {
  primary: 'indigo',
  primary_hex: '#4f46e5',
  mode: 'light',
  brand: DEFAULT_BRAND,
  tagline: '统一代理基础设施',
  login_ambient: true,
  logo_url: null,
  logo: null,
  vars: {
    light: {
      '--accent': '79 70 229',
      '--accent-soft': '238 242 255',
      '--accent-ink': '67 56 202',
      '--pcc-primary': '#4f46e5',
    },
    dark: {
      '--accent': '129 140 248',
      '--accent-soft': '30 32 56',
      '--accent-ink': '165 180 252',
      '--pcc-primary': '#818cf8',
    },
  },
  contrast: { ok: true, ratio: 5.87, on_primary_white: 6.29, warning: null, suggestion: null },
}

export type ResolvedMode = 'light' | 'dark'
export type ModeOverride = ResolvedMode | null

/** 与 index.css 的 --bg 一致，对比度提示用 */
export const MODE_BG: Record<ResolvedMode, [number, number, number]> = {
  light: [246, 247, 249],
  dark: [12, 14, 18],
}

const DARK_QUERY = '(prefers-color-scheme: dark)'

export function prefersDark(): boolean {
  try {
    return window.matchMedia(DARK_QUERY).matches
  } catch {
    return false
  }
}

export function readOverride(): ModeOverride {
  try {
    const v = localStorage.getItem(THEME_KEY)
    return v === 'dark' || v === 'light' ? v : null
  } catch {
    return null
  }
}

export function writeOverride(v: ModeOverride): void {
  try {
    if (v) localStorage.setItem(THEME_KEY, v)
    else localStorage.removeItem(THEME_KEY)
  } catch {
    /* 隐私模式下 localStorage 可能抛错，忽略 */
  }
}

export function ambientDisabledLocally(): boolean {
  try {
    return localStorage.getItem(AMBIENT_OFF_KEY) === '1'
  } catch {
    return false
  }
}

export function setAmbientDisabledLocally(off: boolean): void {
  try {
    if (off) localStorage.setItem(AMBIENT_OFF_KEY, '1')
    else localStorage.removeItem(AMBIENT_OFF_KEY)
  } catch {
    /* ignore */
  }
}

/** 站点默认模式 + 设备覆盖 → 实际生效的模式。 */
export function resolveMode(siteMode: ThemeMode, override: ModeOverride): ResolvedMode {
  if (override) return override
  if (siteMode === 'system') return prefersDark() ? 'dark' : 'light'
  return siteMode === 'dark' ? 'dark' : 'light'
}

/** 只落主色相关变量（不含暗色类切换）。 */
export function applyAccentVars(appearance: Appearance | null | undefined, mode: ResolvedMode): void {
  const root = document.documentElement
  const vars = appearance?.vars?.[mode]
  if (!vars) return
  for (const [k, v] of Object.entries(vars)) root.style.setProperty(k, v)
}

function applyModeClass(mode: ResolvedMode): void {
  const root = document.documentElement
  root.classList.toggle('dark', mode === 'dark')
  root.classList.toggle('pcc-mode-dark', mode === 'dark')
  root.style.colorScheme = mode
}

/** 把外观整体应用一次：颜色变量 + 暗色类 + 浏览器标签标题。 */
export function applyAppearance(appearance: Appearance | null | undefined,
  override: ModeOverride = readOverride()): ResolvedMode {
  const mode = resolveMode(appearance?.mode ?? 'light', override)
  applyModeClass(mode)
  applyAccentVars(appearance, mode)
  if (appearance?.brand) document.title = appearance.brand
  else document.title = DEFAULT_BRAND
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) {
    const hex = appearance?.primary_hex || '#4f46e5'
    meta.setAttribute('content', mode === 'dark' ? '#0c0e12' : hex)
  }
  return mode
}

/** 跟随系统时，系统切换要实时跟随。返回取消订阅函数。 */
export function watchSystemMode(onChange: () => void): () => void {
  try {
    const mq = window.matchMedia(DARK_QUERY)
    const handler = () => onChange()
    mq.addEventListener('change', handler)
    return () => mq.removeEventListener('change', handler)
  } catch {
    return () => {}
  }
}

/* --------------------------------------------------------------- 对比度（预览用） */
const HEX_RE = /^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/

export function hexToRgb(value: string): [number, number, number] | null {
  const m = HEX_RE.exec((value || '').trim())
  if (!m) return null
  let h = m[1]
  if (h.length === 3) h = h.split('').map((c) => c + c).join('')
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]
}

export function rgbToHex(rgb: [number, number, number]): string {
  const p = rgb.map((v) => Math.max(0, Math.min(255, Math.round(v))))
  return `#${p.map((v) => v.toString(16).padStart(2, '0')).join('')}`
}

function channel(v: number): number {
  const c = v / 255
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
}

export function luminance(rgb: [number, number, number]): number {
  return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2])
}

export function contrast(a: [number, number, number], b: [number, number, number]): number {
  const la = luminance(a)
  const lb = luminance(b)
  const hi = Math.max(la, lb)
  const lo = Math.min(la, lb)
  return Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100
}

function nudge(rgb: [number, number, number], mode: ResolvedMode, steps: number): [number, number, number] {
  const target: [number, number, number] = mode === 'light' ? [0, 0, 0] : [255, 255, 255]
  let out: [number, number, number] = [...rgb]
  for (let i = 0; i < steps; i++) {
    out = out.map((v, idx) => Math.round(v + (target[idx] - v) * 0.08)) as [number, number, number]
  }
  return out
}

/** 与后端 `prefs.suggest_primary` 同一规则：同色系微调到达 4.5:1。 */
export function suggestPrimary(hex: string, modes: ResolvedMode[], min = 4.5): string | null {
  const rgb = hexToRgb(hex)
  if (!rgb) return null
  for (let step = 1; step <= 40; step++) {
    for (const m of ['light', 'dark'] as ResolvedMode[]) {
      const cand = nudge(rgb, m, step)
      if (modes.every((mm) => contrast(cand, MODE_BG[mm]) >= min)) return rgbToHex(cand)
    }
  }
  return null
}

export interface PreviewContrast {
  ok: boolean
  ratio: number
  onWhite: number
  suggestion: string | null
}

/** 设置页在本地即时预览对比度（最终以后端返回为准）。 */
export function previewContrast(hex: string, mode: ThemeMode): PreviewContrast | null {
  const rgb = hexToRgb(hex)
  if (!rgb) return null
  const modes: ResolvedMode[] = mode === 'system' ? ['light', 'dark'] : [mode === 'dark' ? 'dark' : 'light']
  const ratio = Math.min(...modes.map((m) => contrast(rgb, MODE_BG[m])))
  return {
    ok: ratio >= 4.5,
    ratio,
    onWhite: contrast(rgb, [255, 255, 255]),
    suggestion: ratio >= 4.5 ? null : suggestPrimary(hex, modes),
  }
}
