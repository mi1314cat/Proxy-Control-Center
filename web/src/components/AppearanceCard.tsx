/**
 * 「外观与品牌」设置卡（Task 1）。
 *
 * 设计要点：
 *   - 主色 = 7 个预设色板（Tailwind 语义色名）+ 自定义 hex；色板值是后端的
 *     `prefs.PALETTES`，前端只负责渲染，避免两套真源。
 *   - 对比度校验：本地即时算（和后端同一规则），<4.5:1 提示「文字可能看不清」
 *     并给出建议值；后端还有一道硬门槛（<2:1 直接拒绝）。
 *   - 变更即时生效：点色板/切模式/开关氛围立刻落 CSS 变量（store 里做乐观更新），
 *     失败自动回滚并 toast；品牌名/副标题要显式「保存」。
 *   - Logo 存数据目录，仓库里不留文件；上传前先在浏览器侧卡大小与类型。
 */
import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Check, ImagePlus, Palette, RotateCcw, Sparkles, Trash2, TriangleAlert } from 'lucide-react'
import { api, type Appearance, type ThemeMode } from '../lib/api'
import { useStore } from '../lib/store'
import { previewContrast } from '../lib/theme'
import { withBase } from '../lib/base'
import { Badge, Card, CardHeader, Field, Spinner, Toggle, useToast } from './ui'

const MODE_LABEL: Record<ThemeMode, string> = {
  light: '浅色',
  dark: '深色',
  system: '跟随系统',
}
const MAX_LOGO = 200 * 1024

interface Palette { id: string; label: string; hex: string; dark_hex: string }

export function AppearanceCard() {
  const { me, appearance, updateAppearance, setLocalAppearance } = useStore()
  const { push } = useToast()
  const isAdmin = me?.user.role === 'admin'

  const [palettes, setPalettes] = useState<Palette[]>([])
  const [hex, setHex] = useState(appearance.primary_hex)
  const [brand, setBrand] = useState(appearance.brand)
  const [tagline, setTagline] = useState(appearance.tagline)
  const [busy, setBusy] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement | null>(null)

  // 色板清单只有管理员接口给；拿不到就用当前主色凑一个（不影响保存）
  useEffect(() => {
    if (!isAdmin) return
    let alive = true
    api.get<{ appearance: Appearance; modes: string[] }>('/api/system/appearance')
      .then((r) => { if (alive) setPalettes(r.appearance.palettes ?? []) })
      .catch(() => { /* 设置页其它信息照常显示 */ })
    return () => { alive = false }
  }, [isAdmin])

  useEffect(() => { setHex(appearance.primary_hex) }, [appearance.primary_hex])
  useEffect(() => { setBrand(appearance.brand) }, [appearance.brand])
  useEffect(() => { setTagline(appearance.tagline) }, [appearance.tagline])

  // 本地即时对比度预览（和后端 prefs.contrast_report 同一规则）
  const preview = useMemo(() => previewContrast(hex, appearance.mode), [hex, appearance.mode])

  const guard = async (label: string, patch: Parameters<typeof updateAppearance>[0],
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
  const applyBrand = () => guard('brand', { brand, tagline }, '品牌信息已保存')
  const toggleAmbient = (v: boolean) => guard('ambient', { login_ambient: v },
    v ? '登录页氛围效果已打开' : '登录页氛围效果已关闭')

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
          <div className="mt-1 text-[10.5px] leading-relaxed text-faint">
            这里是站点默认值；侧栏的月亮/太阳开关只覆盖当前浏览器（设备级）。
          </div>
        </div>

        {/* ------------------------------------------------ 品牌名 / 副标题 */}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="品牌名" hint="侧栏顶部、登录页标题、浏览器标签都用它；留空恢复默认">
            <input className="input" value={brand} disabled={!isAdmin}
              onChange={(e) => setBrand(e.target.value)}
              placeholder="Proxy Control Center" maxLength={64} />
          </Field>
          <Field label="副标题 / 一句话说明" hint="显示在登录页与侧栏底部；可留空">
            <input className="input" value={tagline} disabled={!isAdmin}
              onChange={(e) => setTagline(e.target.value)}
              placeholder="统一代理基础设施" maxLength={96} />
          </Field>
        </div>
        <div className="flex items-center gap-2">
          <button className="btn-primary btn-sm" disabled={!isAdmin || busy === 'brand'}
            onClick={() => void applyBrand()}>
            {busy === 'brand' ? <Spinner /> : null} 保存品牌信息
          </button>
          <span className="text-[10.5px] text-faint">
            清空品牌名 → 自动回退「Proxy Control Center」
          </span>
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
      </div>
    </Card>
  )
}
