/**
 * 「外观与品牌」设置卡（Task 1 + Task 4）。
 *
 * 设计要点：
 *   - 主色 = 7 个预设色板（Tailwind 语义色名）+ 自定义 hex；色板值是后端的
 *     `prefs.PALETTES`，前端只负责渲染，避免两套真源。
 *   - 对比度校验：本地即时算（和后端同一规则），<4.5:1 提示「文字可能看不清」
 *     并给出建议值；后端还有一道硬门槛（<2:1 直接拒绝）。
 *   - 变更即时生效：点色板/切模式/开关氛围立刻落 CSS 变量（store 里做乐观更新），
 *     失败自动回滚并 toast；品牌名/副标题要显式「保存」。
 *   - Logo 存数据目录，仓库里不留文件；上传前先在浏览器侧卡大小与类型。
 *   - **伪装（Task 4）**：伪装预设一键替换品牌名/副标题/登录页文案；登录页角色
 *     开关；登录页文案单行输入（留空 = 用预设）。取值真源在后端
 *     `prefs.MASK_PRESETS`，这里只渲染下拉、不维护第二套文案。
 */
import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Check, Eye, ImagePlus, Palette, RotateCcw, Sparkles, Trash2, TriangleAlert,
} from 'lucide-react'
import { api, type Appearance, type ThemeMode } from '../lib/api'
import { useStore, type AppearancePatch } from '../lib/store'
import {
  mascotEnabled, maskPresetOf, previewContrast,
  MASK_PRESETS_FALLBACK, type AppearanceFull, type MaskPreset, type MaskPresetInfo,
} from '../lib/theme'
import { withBase } from '../lib/base'
import { Badge, Card, CardHeader, Field, Help, Spinner, Toggle, useToast } from './ui'

const MODE_LABEL: Record<ThemeMode, string> = {
  light: '浅色',
  dark: '深色',
  system: '跟随系统',
}
const MAX_LOGO = 200 * 1024

interface Palette { id: string; label: string; hex: string; dark_hex: string }

/**
 * 未登录可见文案里不应该出现的词（与后端 `prefs.EXPOSED_TERMS` 同一份清单）。
 * **故意写在设置卡里**：这张卡只属于懒加载的 Settings chunk，不会跟着登录页
 * 首屏下发——否则"暴露词清单"本身就会把一串敏感词塞进登录 bundle。
 * 只用来提醒管理员，不改写输入；验收以后端与 tests/test_appearance.py 为准。
 */
const EXPOSED_TERMS = [
  'proxy', '代理', '节点', '内核', '订阅', 'control center', '翻墙',
  '机场', 'vpn', 'clash', 'xray', 'sing-box', 'mihomo', 'hysteria',
]

/** 返回这些文案里命中的暴露词。 */
function findExposedTerms(...texts: (string | null | undefined)[]): string[] {
  const blob = texts.filter(Boolean).join(' ').toLowerCase()
  return EXPOSED_TERMS.filter((t) => blob.includes(t.toLowerCase()))
}

/** 登录页文案输入框的回显值：管理员自己填的那一行（空串 = 用预设）。 */
function savedHint(a: Appearance): string {
  return (a as AppearanceFull).login_hint_custom ?? ''
}

/**
 * 补丁类型：`AppearancePatch` 只声明了 Task 1 的字段；Task 4 的三个字段走后端
 * 同一个接口（`PUT /api/system/appearance`）。就三个字段，不值得去改公共类型。
 */
type ExtraPatch = AppearancePatch & {
  mask_preset?: MaskPreset
  login_mascot?: boolean
  login_hint?: string
}

export function AppearanceCard() {
  const { me, appearance, updateAppearance, setLocalAppearance } = useStore()
  const { push } = useToast()
  const isAdmin = me?.user.role === 'admin'

  const [palettes, setPalettes] = useState<Palette[]>([])
  const [maskPresets, setMaskPresets] = useState<MaskPresetInfo[]>(MASK_PRESETS_FALLBACK)
  const [hex, setHex] = useState(appearance.primary_hex)
  const [brand, setBrand] = useState(appearance.brand)
  const [tagline, setTagline] = useState(appearance.tagline)
  // 登录页文案：编辑的是"管理员自己填的那一行"（空 = 用预设）
  const [hint, setHint] = useState(savedHint(appearance))
  const [busy, setBusy] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement | null>(null)

  // 色板/预设清单只有管理员接口给；拿不到就用兜底清单（不影响保存）
  useEffect(() => {
    if (!isAdmin) return
    let alive = true
    api.get<{ appearance: Appearance & { mask_presets?: MaskPresetInfo[] } }>(
      '/api/system/appearance')
      .then((r) => {
        if (!alive) return
        setPalettes(r.appearance.palettes ?? [])
        if (r.appearance.mask_presets?.length) setMaskPresets(r.appearance.mask_presets)
      })
      .catch(() => { /* 设置页其它信息照常显示 */ })
    return () => { alive = false }
  }, [isAdmin])

  useEffect(() => { setHex(appearance.primary_hex) }, [appearance.primary_hex])
  useEffect(() => { setBrand(appearance.brand) }, [appearance.brand])
  useEffect(() => { setTagline(appearance.tagline) }, [appearance.tagline])
  // 后端回包里的"自定义值"变了才同步（含"清空后回到预设"）
  const savedHintValue = savedHint(appearance)
  useEffect(() => { setHint(savedHintValue) }, [appearance.brand, savedHintValue])

  const mask = maskPresetOf(appearance)
  const mascotOn = mascotEnabled(appearance)
  const preset = maskPresets.find((p) => p.id === mask) ?? MASK_PRESETS_FALLBACK[0]
  const resolvedHint = (appearance as AppearanceFull).login_hint ?? ''
  // 未登录可见的三段文案里有没有暴露词（只在设置页提醒，不改写用户输入）
  const leaked = useMemo(
    () => findExposedTerms(brand, tagline, resolvedHint),
    [brand, tagline, resolvedHint])

  // 本地即时对比度预览（和后端 prefs.contrast_report 同一规则）
  const preview = useMemo(() => previewContrast(hex, appearance.mode), [hex, appearance.mode])

  const guard = async (label: string, patch: ExtraPatch,
    okMsg: string) => {
    setBusy(label)
    try {
      const warning = await updateAppearance(patch)
      if (warning) push('info', warning)     // 存下去了，但可读性有问题
      else push('ok', okMsg)
      return true
    } catch (e) {
      // store 已经回滚到上一个值，这里只负责提示
      push('err', e instanceof Error ? e.message : String(e))
      return false
    } finally {
      setBusy(null)
    }
  }

  const pickPalette = (id: string) => guard(`primary:${id}`, { primary: id }, '主色已更新')
  const applyHex = () => guard('hex', { primary: 'custom', primary_hex: hex }, '自定义主色已应用')
  const pickMode = (mode: ThemeMode) => guard('mode', { mode }, `主题已切换为${MODE_LABEL[mode]}`)
  const applyBrand = () => guard('brand', { brand, tagline, login_hint: hint },
    '品牌信息与登录页文案已保存')
  const toggleAmbient = (v: boolean) => guard('ambient', { login_ambient: v },
    v ? '登录页氛围效果已打开' : '登录页氛围效果已关闭')
  const toggleMascot = (v: boolean) => guard('mascot', { login_mascot: v },
    v ? '登录页角色已显示' : '登录页角色已关闭')

  /** 伪装预设：一键替换品牌名/副标题/登录页文案（后端落库，仍可再手改）。 */
  const pickMask = async (id: MaskPreset) => {
    const presetLabel = MASK_PRESETS_FALLBACK.find((p) => p.id === id)?.label ?? id
    // 三个输入框靠 store 回包里的 appearance.* 变化自动同步，这里不用手动清空
    await guard(`mask:${id}`, { mask_preset: id }, `已套用「${presetLabel}」预设`)
  }

  const reset = async () => {
    setBusy('reset')
    try {
      const warning = await updateAppearance({ primary: 'indigo', mode: 'light', login_ambient: true })
      setHex('#4f46e5')
      if (warning) push('info', warning)
      else push('ok', '已恢复默认外观（靛蓝 · 浅色）')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const uploadLogo = async (file: File) => {
    if (file.size > MAX_LOGO) { push('err', `Logo 不能超过 ${MAX_LOGO / 1024}KB`); return }
    if (!/image\/(png|svg\+xml)/.test(file.type)) { push('err', '只支持 PNG 或 SVG'); return }
    setBusy('logo')
    try {
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const fr = new FileReader()
        fr.onload = () => resolve(String(fr.result || ''))
        fr.onerror = () => reject(new Error('读取文件失败'))
        fr.readAsDataURL(file)
      })
      const r = await api.post<{ appearance: Appearance }>('/api/system/appearance/logo',
        { data: dataUrl })
      setLocalAppearance(r.appearance)
      push('ok', 'Logo 已更新')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const removeLogo = async () => {
    setBusy('logo-del')
    try {
      const r = await api.del<{ appearance: Appearance }>('/api/system/appearance/logo')
      setLocalAppearance(r.appearance)
      push('ok', 'Logo 已移除')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const toneOk = preview?.ok ?? true

  return (
    <Card>
      <CardHeader title="外观与品牌" icon={<Palette size={13} />}
        subtitle={isAdmin ? '主色、主题模式、品牌名与 Logo —— 改动即时生效'
          : '仅管理员可修改'} />

      <div className="space-y-5 p-4">
        {/* ------------------------------------------------ 主色 */}
        <div>
          <div className="mb-1.5 text-[11.5px] font-medium text-muted">主色</div>
          <div className="flex flex-wrap gap-2">
            {palettes.map((p) => (
              <button key={p.id} type="button" disabled={!isAdmin}
                onClick={() => void pickPalette(p.id)}
                title={`${p.label} ${p.hex}`}
                className={`group relative flex items-center gap-2 rounded-lg border px-2 py-1.5
                  text-[11.5px] transition-colors disabled:opacity-60
                  ${appearance.primary === p.id
                    ? 'border-accent text-ink'
                    : 'border-line text-muted hover:border-line-strong hover:text-ink'}`}>
                <span className="h-4 w-4 rounded-full ring-1 ring-black/10"
                  style={{ backgroundColor: p.hex }} />
                {p.label}
                {appearance.primary === p.id && <Check size={11} className="text-accent" />}
                {busy === `primary:${p.id}` && <Spinner className="h-3 w-3" />}
              </button>
            ))}
            {palettes.length === 0 && (
              <span className="text-[11px] text-faint">（色板清单加载中…）</span>
            )}
          </div>

          {/* 自定义 hex */}
          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <input type="color" value={preview ? hex : '#4f46e5'} disabled={!isAdmin}
              onChange={(e) => setHex(e.target.value)}
              className="h-8 w-10 cursor-pointer rounded-md border border-line bg-surface p-0.5"
              aria-label="选择自定义主色" />
            <input className="input max-w-[120px] font-mono" value={hex} disabled={!isAdmin}
              onChange={(e) => setHex(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') void applyHex() }}
              placeholder="#4f46e5" aria-label="自定义主色 hex" />
            <button className="btn-outline btn-sm" disabled={!isAdmin || busy === 'hex'}
              onClick={() => void applyHex()}>
              {busy === 'hex' ? <Spinner /> : null} 应用自定义色
            </button>
            {busy === 'reset'
              ? <Spinner className="ml-1" />
              : (
                <button className="btn-ghost btn-sm" disabled={!isAdmin} onClick={() => void reset()}>
                  <RotateCcw size={12} /> 恢复默认外观
                </button>
              )}
          </div>

          {/* 对比度校验 */}
          {preview && (
            <div className={`mt-2 rounded-lg border px-2.5 py-2 text-[11px] leading-relaxed
              ${toneOk ? 'tone-ok tone-panel' : 'tone-warn tone-panel'}`}>
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                {toneOk ? <Check size={11} /> : <TriangleAlert size={11} />}
                <span>
                  与背景对比度 <b>{preview.ratio}:1</b>
                  {toneOk ? '（达到 4.5:1，正文可读）' : '（低于 4.5:1，文字可能看不清）'}
                </span>
                <span className="text-[10.5px] opacity-80">
                  白字压在主色上 {preview.onWhite}:1
                </span>
                {!toneOk && preview.suggestion && (
                  <button type="button" className="btn-outline btn-sm"
                    onClick={() => setHex(preview.suggestion as string)}>
                    用建议值 {preview.suggestion}
                  </button>
                )}
              </div>
            </div>
          )}
        </div>

        {/* ------------------------------------------------ 主题模式 */}
        <div>
          <div className="mb-1.5 text-[11.5px] font-medium text-muted">主题模式</div>
          <div className="flex flex-wrap gap-1.5">
            {(['light', 'dark', 'system'] as ThemeMode[]).map((m) => (
              <button key={m} type="button" disabled={!isAdmin}
                onClick={() => void pickMode(m)}
                className={`rounded-lg border px-3 py-1.5 text-[11.5px] transition-colors
                  disabled:opacity-60
                  ${appearance.mode === m
                    ? 'border-accent bg-accent-soft text-accent-ink'
                    : 'border-line text-muted hover:border-line-strong hover:text-ink'}`}>
                {MODE_LABEL[m]}
              </button>
            ))}
            {busy === 'mode' && <Spinner className="ml-1 mt-2" />}
          </div>
          <div className="mt-1 flex items-center gap-1 text-[10.5px] text-faint">
            站点默认值
            <Help what="这里是站点默认主题。侧栏的月亮/太阳开关只覆盖当前浏览器这一台设备。" />
          </div>
        </div>

        {/* ------------------------------------------------ 品牌名 / 副标题 */}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="品牌名" hint="侧栏顶部、登录页标题、浏览器标签都用它；留空恢复默认">
            <input className="input" value={brand} disabled={!isAdmin}
              onChange={(e) => setBrand(e.target.value)}
              placeholder="Console" maxLength={64} />
          </Field>
          <Field label="副标题 / 一句话说明" hint="显示在登录页与侧栏底部；可留空">
            <input className="input" value={tagline} disabled={!isAdmin}
              onChange={(e) => setTagline(e.target.value)}
              placeholder="内部管理后台" maxLength={96} />
          </Field>
        </div>
        <div className="flex items-center gap-2">
          <button className="btn-primary btn-sm" disabled={!isAdmin || busy === 'brand'}
            onClick={() => void applyBrand()}>
            {busy === 'brand' ? <Spinner /> : null} 保存品牌信息
          </button>
          <span className="text-[10.5px] text-faint">
            清空品牌名 → 自动回退「Console」
          </span>
        </div>

        {/* ------------------------------------------------ 伪装（Task 4） */}
        <div className="border-t border-line pt-3">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5 text-[12px] font-medium">
                <Eye size={12} className="text-accent" /> 登录页伪装
              </div>
              <div className="mt-0.5 flex items-center gap-1 text-[10.5px] text-muted">
                改的是没登录的人看到的那三句话
                <Help what="选一套预设会替换下面三段文案，让**没登录的人**只看到一个普通内部管理后台；管理页内部的术语不受影响。" />
              </div>
            </div>
            <div className="flex items-center gap-2">
              {busy === 'mask' && <Spinner />}
              <Badge tone="neutral">{preset.label}</Badge>
            </div>
          </div>

          <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
            {maskPresets.map((p) => (
              <button key={p.id} type="button" disabled={!isAdmin}
                onClick={() => void pickMask(p.id)}
                title={p.hint}
                className={`rounded-lg border px-3 py-1.5 text-[11.5px] transition-colors
                  disabled:opacity-60
                  ${mask === p.id
                    ? 'border-accent bg-accent-soft text-accent-ink'
                    : 'border-line text-muted hover:border-line-strong hover:text-ink'}`}>
                {p.label}
                {mask === p.id && <Check size={11} className="ml-1.5 inline text-accent" />}
                {busy === `mask:${p.id}` && <Spinner className="ml-1.5 inline" />}
              </button>
            ))}
          </div>
          <div className="mt-1 text-[10.5px] leading-relaxed text-faint">
            {preset.hint}（品牌名 <span className="mono">{preset.brand}</span>
            {preset.tagline ? ` · 副标题 ${preset.tagline}` : ' · 无副标题'}）
          </div>

          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <Field label="登录页文案（单行）"
              hint="登录页标题下面那一句；留空就用预设里的那一句">
              <input className="input" value={hint} disabled={!isAdmin}
                onChange={(e) => setHint(e.target.value)}
                placeholder={preset.login_hint || '（极简：不显示这一句）'} maxLength={96} />
            </Field>
            <div className="flex flex-col justify-end gap-1 pb-0.5">
              <div className="text-[11.5px] font-medium text-muted">登录页实际显示</div>
              <div className="rounded-lg border border-line bg-elevated px-2.5 py-2 text-[11.5px]
                leading-relaxed text-muted">
                {resolvedHint || '（不显示说明文字）'}
              </div>
            </div>
          </div>

          {leaked.length > 0 && (
            <div className="tone-warn tone-panel mt-2.5 rounded-lg border px-2.5 py-2
              text-[11px] leading-relaxed">
              <TriangleAlert size={11} className="mr-1 inline" />
              未登录可见的文案里有 <b>{leaked.join(' / ')}</b>，
              看到登录页就能猜出用途。建议换掉（不会自动改写你的输入）。
            </div>
          )}
        </div>

        {/* ------------------------------------------------ Logo */}
        <div>
          <div className="mb-1.5 text-[11.5px] font-medium text-muted">Logo</div>
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg border border-line bg-elevated">
              {appearance.logo_url
                ? <img src={withBase(appearance.logo_url)} alt="logo" className="h-8 w-8 object-contain" />
                : <ImagePlus size={15} className="text-faint" />}
            </div>
            <div className="min-w-0 text-[10.5px] leading-relaxed text-muted">
              {appearance.logo
                ? <>已上传 <span className="mono">{appearance.logo.file}</span>（{(appearance.logo.size / 1024).toFixed(1)}KB）· 存放在数据目录，不进仓库</>
                : <>PNG / SVG，≤200KB；存放在数据目录，不进仓库</>}
            </div>
            <div className="flex items-center gap-1.5">
              <input ref={fileRef} type="file" accept="image/png,image/svg+xml" className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0]
                  if (f) void uploadLogo(f)
                }} />
              <button className="btn-outline btn-sm" disabled={!isAdmin || busy === 'logo'}
                onClick={() => fileRef.current?.click()}>
                {busy === 'logo' ? <Spinner /> : <ImagePlus size={12} />} 上传
              </button>
              {appearance.logo_url && (
                <button className="btn-ghost btn-sm" disabled={!isAdmin || busy === 'logo-del'}
                  onClick={() => void removeLogo()}>
                  {busy === 'logo-del' ? <Spinner /> : <Trash2 size={12} />} 移除
                </button>
              )}
            </div>
          </div>
        </div>

        {/* ------------------------------------------------ 登录页氛围 */}
        <div className="flex items-start justify-between gap-3 border-t border-line pt-3">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 text-[12px] font-medium">
              <Sparkles size={12} className="text-accent" /> 登录页氛围效果
            </div>
            <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
              纯 CSS/SVG 的渐变与光斑（本地生成，无外链图片）。默认打开；
              单台设备也可以在登录页右下角临时关掉。
            </div>
          </div>
          <div className="flex items-center gap-2">
            {busy === 'ambient' && <Spinner />}
            <Badge tone={appearance.login_ambient ? 'ok' : 'neutral'}>
              {appearance.login_ambient ? '已开启' : '已关闭'}
            </Badge>
            <Toggle checked={appearance.login_ambient} label="登录页氛围效果"
              onChange={(v) => { if (isAdmin) void toggleAmbient(v) }} />
          </div>
        </div>

        {/* ------------------------------------------------ 登录页角色 */}
        <div className="flex items-start justify-between gap-3 border-t border-line pt-3">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 text-[12px] font-medium">
              <Sparkles size={12} className="text-accent" /> 登录页角色
            </div>
            <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
              纯 SVG/CSS 画的抽象小角色（漂浮 + 呼吸 + 偶尔眨眼，无外链图片、
              无第三方素材、无新依赖）。默认打开；关掉就回到纯氛围背景。
              只在桌面宽屏左侧插画位出现，手机端不渲染，不会遮挡表单。
            </div>
          </div>
          <div className="flex items-center gap-2">
            {busy === 'mascot' && <Spinner />}
            <Badge tone={mascotOn ? 'ok' : 'neutral'}>
              {mascotOn ? '已开启' : '已关闭'}
            </Badge>
            <Toggle checked={mascotOn} label="登录页角色"
              onChange={(v) => { if (isAdmin) void toggleMascot(v) }} />
          </div>
        </div>
      </div>
    </Card>
  )
}
