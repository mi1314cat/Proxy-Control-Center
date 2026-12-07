/**
 * 外观主题：把后端算好的 CSS 变量落到 :root，并解析 浅色 / 深色 / 跟随系统。
 *
 * 约定（不要各自发明第二套）：
 *   - 主色的唯一真源在后端 `prefs.PALETTES`，前端只消费 `appearance.vars`；
 *   - 设备级覆盖写 `pcc-theme`（侧栏开关），站点默认值来自 `appearance.mode`；
 *   - 首屏变量由服务端注入 index.html（CSP 禁内联脚本），这里只做"变更即时生效"。
 *
 * 注意：本文件会被 store.tsx 同步引入 → **必然进首屏 chunk**，所以这里不放
 * "暴露词清单"之类会自我打脸的常量（那份清单放在懒加载的 AppearanceCard 里）。
 *
 * 伪装（Task 4）：默认品牌/副标题/登录页文案的中性取值与后端 `prefs.MASK_PRESETS`
 * 保持一致；这里的常量只是"接口还没回来时不闪"的兜底，真源仍在后端。
 */
import type { Appearance, ThemeMode } from './api'

export const THEME_KEY = 'pcc-theme'
export const AMBIENT_OFF_KEY = 'pcc-ambient-off'

/* ------------------------------------------------------------------ 中性默认文案 */
/** 默认品牌名：一个普通内部管理后台的名字，不带任何业务语义。 */
export const DEFAULT_BRAND = 'Console'
/** 默认副标题（侧栏底部/左侧插画位）。 */
export const DEFAULT_TAGLINE = '内部管理后台'
/** 默认登录页那一句说明：只说"怎么登录"，不说"这是什么"。 */
export const DEFAULT_LOGIN_HINT = '请使用分配给你的账号登录'

/** 伪装预设（id 与顺序由后端 `prefs.MASK_PRESETS` 定义，这里只做类型与兜底）。 */
export type MaskPreset = 'neutral' | 'ops' | 'blank'

export interface MaskPresetInfo {
  id: MaskPreset
  label: string
  hint: string
  brand: string
  tagline: string
  login_hint: string
}

/** 后端接口还没回来时下拉里先显示这份（取值与后端逐字一致）。 */
export const MASK_PRESETS_FALLBACK: MaskPresetInfo[] = [
  { id: 'neutral', label: '内部后台', hint: '最像普通内部系统的默认口径',
    brand: 'Console', tagline: '内部管理后台', login_hint: '请使用分配给你的账号登录' },
  { id: 'ops', label: '运维平台', hint: '运维/巡检口径，适合本来就有一套内部系统的环境',
    brand: 'Ops Console', tagline: '运维平台', login_hint: '请使用运维账号登录' },
  { id: 'blank', label: '极简无文案', hint: '只留品牌名，不写任何说明',
    brand: 'Console', tagline: '', login_hint: '' },
]

/**
 * `Appearance` 在 `api.ts` 里只声明了 Task 1 的字段；Task 4 新增的三个字段
 * （伪装预设 / 登录页角色 / 登录页文案）由后端同一份 payload 返回，
 * 前端在本地补一层类型，避免为了三个字段去改公共类型文件。
 */
export interface AppearanceExtras {
  mask_preset?: MaskPreset
  login_mascot?: boolean
  /** 登录页实际显示的那一句（留空回退到预设后仍会有值） */
  login_hint?: string
  /** 管理员自己填的那一行；空串 = 用预设（设置页输入框回显用） */
  login_hint_custom?: string
}

export type AppearanceFull = Appearance & AppearanceExtras

/** 登录页角色默认开（只有显式 false 才关）。 */
export function mascotEnabled(appearance: Appearance | null | undefined): boolean {
  return (appearance as AppearanceExtras | null | undefined)?.login_mascot !== false
}

/** 当前生效的伪装预设（未知值按默认 neutral）。 */
export function maskPresetOf(appearance: Appearance | null | undefined): MaskPreset {
  const id = (appearance as AppearanceExtras | null | undefined)?.mask_preset
  return id && MASK_PRESETS_FALLBACK.some((p) => p.id === id) ? id : 'neutral'
}

/**
 * 登录页那一句文案：存的非空就用存的；留空回落到预设那一句
 * （`blank` 预设本身就是空 → 什么都不显示）。与后端 `appearance_info` 同规则。
 */
export function loginHintOf(appearance: Appearance | null | undefined): string {
  const saved = (appearance as AppearanceExtras | null | undefined)?.login_hint
  if (saved && saved.trim()) return saved.trim()
  const preset = MASK_PRESETS_FALLBACK.find((p) => p.id === maskPresetOf(appearance))
  return preset ? preset.login_hint : DEFAULT_LOGIN_HINT
}

/** 侧栏/登录页用的副标题：留空就是留空，不乱补默认值。 */
export function taglineOf(appearance: Appearance | null | undefined): string {
  return (appearance?.tagline ?? '').trim()
}

/**
 * 首屏兜底外观：与后端默认主题（indigo / 浅色）逐字节一致。
 * 真正生效的那份由 `GET /api/site` 返回；这里只是"接口还没回来时不闪"。
 */
export const FALLBACK_APPEARANCE: AppearanceFull = {
  primary: 'indigo',
  primary_hex: '#4f46e5',
  mode: 'light',
  brand: DEFAULT_BRAND,
  tagline: DEFAULT_TAGLINE,
  login_ambient: true,
  login_mascot: true,
  login_hint: DEFAULT_LOGIN_HINT,
  mask_preset: 'neutral',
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
