/**
 * 登录/改密场景外壳（Task 2 + Task 4）。
 *
 * 构图：左侧氛围插画（lg 以上）+ 右侧居中卡片；小屏只保留背景氛围与卡片，
 * 375px 下不横向溢出。插画**完全由 CSS/SVG 生成**：渐变、光斑、细网格、微粒，
 * 没有任何外链图片、第三方库或 AI 生图文件（版权与仓库体积都可控）。
 *
 * Task 4（反侦察）：
 *   - 左侧原本是一段"这台机器管什么 + 四个产品名标签"，等于把用途写在门口。
 *     现在**整段删掉**，只留品牌名 + 副标题 + 一句中性的登录提示
 *     （三者都可被后台设置覆盖，见 `prefs.MASK_PRESETS`）。
 *   - 角色 mascot 是**纯 SVG + CSS** 画出来的抽象形象（圆头 + 身体剪影 + 面部
 *     面板 + 一根小天线），不参考任何第三方角色，不引入任何图片或依赖；
 *     动效只有漂浮 / 呼吸 / 眨眼三种，`prefers-reduced-motion` 下全部静止。
 *   - 角色只出现在 lg 以上的左侧插画位：375px 下它根本不渲染，因此不存在
 *     遮挡表单或横向溢出的可能。
 *
 * 可关闭：后台「登录页氛围效果」/「登录页角色」两个开关（站点级）+ 本页右下角
 * 「关掉背景」（设备级，localStorage）。
 */
import React, { useState } from 'react'
import { Sparkles } from 'lucide-react'
import { useStore } from '../lib/store'
import {
  ambientDisabledLocally, setAmbientDisabledLocally, DEFAULT_BRAND,
  loginHintOf, mascotEnabled, taglineOf,
} from '../lib/theme'
import { BrandMark } from './BrandMark'

/** 微粒坐标固定（不用随机数，避免每次渲染跳动） */
const DUST: [number, number, number][] = [
  [9, 16, 0.9], [17, 33, 0.6], [23, 61, 0.8], [31, 22, 0.5], [38, 47, 0.7],
  [44, 78, 0.9], [52, 31, 0.5], [58, 12, 0.7], [63, 58, 0.6], [69, 84, 0.8],
  [74, 26, 0.5], [79, 47, 0.9], [85, 19, 0.6], [88, 68, 0.7], [93, 39, 0.5],
  [12, 87, 0.6], [27, 74, 0.5], [47, 63, 0.4], [66, 71, 0.5], [82, 90, 0.6],
]

/**
 * 角色自带动效（不写进 index.css：这份样式只属于登录场景，组件内一次性注入）。
 *
 * 三条动效都很轻，且**只动 transform / opacity**（不触发重排）：
 *   pcc-mascot-float    6s   整体上下漂 9px
 *   pcc-mascot-breathe  5.2s 头/身体缩放 1 → 1.045（呼吸）
 *   pcc-mascot-blink    7.6s 眼睛偶尔眨一下（96%–98% 压扁）
 */
const MASCOT_CSS = `
.pcc-mascot { position: relative; width: 164px; height: 176px; max-width: 100%; }
.pcc-mascot-halo {
  position: absolute; left: 50%; top: 58%; width: 232px; height: 232px;
  transform: translate(-50%, -50%); border-radius: 999px;
  background: radial-gradient(circle, rgb(var(--accent) / 0.26), transparent 66%);
  filter: blur(16px); opacity: .9; pointer-events: none;
  animation: pcc-mascot-halo 6.4s ease-in-out infinite;
}
.pcc-mascot-svg { display: block; width: 100%; height: 100%; overflow: visible; }
.pcc-mascot-float {
  animation: pcc-mascot-float 6s ease-in-out infinite alternate;
  will-change: transform;
}
.pcc-mascot-head, .pcc-mascot-body {
  transform-box: fill-box; transform-origin: 50% 100%;
  animation: pcc-mascot-breathe 5.2s ease-in-out infinite;
}
.pcc-mascot-body { animation-delay: -0.2s; }
.pcc-mascot-eyes {
  transform-box: fill-box; transform-origin: 50% 50%;
  animation: pcc-mascot-blink 7.6s ease-in-out infinite;
}
.pcc-mascot-tip { animation: pcc-mascot-tip 4.4s ease-in-out infinite; }
.pcc-mascot-shadow { fill: rgb(var(--ink) / 0.13); }
.pcc-mascot-face { fill: rgb(var(--surface)); }
.pcc-mascot-ink { fill: rgb(var(--ink)); }
.pcc-mascot-smile {
  fill: none; stroke: rgb(var(--ink) / 0.45); stroke-width: 1.8;
  stroke-linecap: round;
}
.pcc-mascot-tip-dot { fill: rgb(var(--accent)); }
@keyframes pcc-mascot-float {
  from { transform: translate3d(0, 2px, 0); }
  to { transform: translate3d(0, -7px, 0); }
}
@keyframes pcc-mascot-breathe {
  0%, 100% { transform: scale(1, 1); }
  50% { transform: scale(1.025, 1.045); }
}
@keyframes pcc-mascot-blink {
  0%, 93%, 100% { transform: scaleY(1); }
  96%, 98% { transform: scaleY(0.12); }
}
@keyframes pcc-mascot-halo {
  0%, 100% { opacity: .62; transform: translate(-50%, -50%) scale(0.96); }
  50% { opacity: .95; transform: translate(-50%, -50%) scale(1.04); }
}
@keyframes pcc-mascot-tip {
  0%, 100% { opacity: .45; }
  50% { opacity: 1; }
}
@media (prefers-reduced-motion: reduce) {
  .pcc-mascot-halo, .pcc-mascot-float, .pcc-mascot-head, .pcc-mascot-body,
  .pcc-mascot-eyes, .pcc-mascot-tip { animation: none !important; }
  .pcc-mascot-eyes { transform: none; }
}
`

/**
 * 抽象角色：圆头 + 身体剪影 + 面部面板 + 一根小天线。
 *
 * 全部是基础几何图形（circle / rect / path / ellipse），没有引用任何第三方
 * 角色形象，也没有任何位图、外链或新依赖；颜色只吃
 * `--accent` / `--accent-ink` / `--surface` / `--ink` 四个语义变量，
 * 换主色、切换深浅色都跟着变。
 */
function AnimeMascot() {
  return (
    <div className="pcc-mascot" aria-hidden="true">
      <span className="pcc-mascot-halo" />
      <svg className="pcc-mascot-svg" viewBox="0 0 120 128" role="presentation"
        focusable="false">
        <defs>
          <linearGradient id="pcc-mascot-grad" x1="0" y1="0" x2="0.7" y2="1">
            <stop offset="0" style={{ stopColor: 'rgb(var(--accent))' }} />
            <stop offset="1" style={{ stopColor: 'rgb(var(--accent-ink))' }} />
          </linearGradient>
        </defs>

        <g className="pcc-mascot-float">
          {/* 地面投影：让"漂浮"有参照物 */}
          <ellipse className="pcc-mascot-shadow" cx="60" cy="119" rx="16" ry="3" />

          {/* 身体剪影：一个胶囊矩形，最简 */}
          <rect className="pcc-mascot-body" x="38" y="64" width="44" height="48"
            rx="22" fill="url(#pcc-mascot-grad)" opacity="0.92" />

          {/* 天线：一根小光点，唯一"会闪"的部件 */}
          <circle className="pcc-mascot-tip-dot" cx="60" cy="15" r="3.1" />
          <circle className="pcc-mascot-tip-dot pcc-mascot-tip" cx="60" cy="15" r="6"
            opacity="0.28" />

          {/* 头 */}
          <circle className="pcc-mascot-head" cx="60" cy="45" r="25.5"
            fill="url(#pcc-mascot-grad)" />

          {/* 面部面板 + 眼睛 + 微笑 */}
          <rect className="pcc-mascot-face" x="42" y="35" width="36" height="24"
            rx="12" opacity="0.96" />
          <g className="pcc-mascot-eyes">
            <circle className="pcc-mascot-ink" cx="52.5" cy="46" r="2.7" />
            <circle className="pcc-mascot-ink" cx="67.5" cy="46" r="2.7" />
          </g>
          <path className="pcc-mascot-smile" d="M55.5 52.4q4.5 3.6 9 0" />
        </g>
      </svg>
    </div>
  )
}

function AmbientArt() {
  return (
    <div className="login-ambient" aria-hidden="true">
      <div className="login-ambient-base" />
      <div className="login-blob login-blob-a" />
      <div className="login-blob login-blob-b" />
      <div className="login-blob login-blob-c" />
      <div className="login-grid" />
      <svg className="login-dust" viewBox="0 0 100 100" preserveAspectRatio="none">
        {DUST.map(([x, y, r], i) => (
          <circle key={i} cx={x} cy={y} r={r * 0.35}
            style={{ fill: 'rgb(var(--accent))', opacity: 0.55 }} />
        ))}
      </svg>
    </div>
  )
}

/**
 * 左侧插画位（lg 以上）：角色（可关）+ 品牌名 + 副标题 + 一句中性提示。
 *
 * **这里不写任何业务说明**：功能说明只出现在登录之后的页面里。
 */
function Hero({ hint: hintOverride }: { hint?: string }) {
  const { appearance } = useStore()
  const brand = appearance.brand || DEFAULT_BRAND
  const tagline = taglineOf(appearance)
  const hint = hintOverride || loginHintOf(appearance)
  const mascot = mascotEnabled(appearance)

  return (
    <div className="hidden min-w-0 flex-1 flex-col justify-center px-8 lg:flex">
      <div className="animate-in max-w-sm">
        {mascot && <div className="mb-7 pl-1"><AnimeMascot /></div>}
        <div className="flex items-center gap-3">
          <BrandMark size={40} />
          <div className="min-w-0">
            <div className="truncate text-[15px] font-semibold">{brand}</div>
            {tagline && (
              <div className="truncate text-[11.5px] text-muted">{tagline}</div>
            )}
          </div>
        </div>
        {hint && (
          <p className="mt-4 text-[12.5px] leading-relaxed text-muted">{hint}</p>
        )}
      </div>
    </div>
  )
}

export function AuthScene({ children, wide = false, hint }: {
  children: React.ReactNode
  /** 卡片宽度：登录稍宽（要放"记住我"），改密稍窄 */
  wide?: boolean
  /** 覆盖左侧那句"怎么登录"的提示：强制改密页要明确说"登录已成功，还差一步"，
   *  否则和登录页共用同一句"请使用分配给你的账号登录"，用户会以为还停在登录页。 */
  hint?: string
}) {
  const { appearance } = useStore()
  const [off, setOff] = useState(() => ambientDisabledLocally())
  const ambient = appearance.login_ambient && !off
  const tagline = taglineOf(appearance)

  return (
    <div className="login-shell">
      <style>{MASCOT_CSS}</style>
      {ambient && <AmbientArt />}

      <div className="relative z-10 mx-auto flex w-full max-w-6xl flex-1 items-stretch lg:items-center lg:gap-6 lg:px-10">
        <Hero hint={hint} />
        <div className="flex min-w-0 flex-1 items-center justify-center px-4 py-10 sm:px-6">
          <div className={`login-card w-full ${wide ? 'max-w-[392px]' : 'max-w-[380px]'}`}>
            {/* 小屏：品牌在卡片上方（lg 以上由左侧插画承担，这里不重复渲染角色） */}
            <div className="mb-5 flex flex-col items-center gap-2 text-center lg:hidden">
              <BrandMark size={40} />
              <div className="text-[15px] font-semibold">
                {appearance.brand || DEFAULT_BRAND}
              </div>
              {tagline && (
                <div className="max-w-[18rem] text-[11.5px] leading-relaxed text-muted">
                  {tagline}
                </div>
              )}
            </div>
            {children}
          </div>
        </div>
      </div>

      {appearance.login_ambient && (
        <button
          type="button"
          onClick={() => {
            const next = !off
            setOff(next)
            setAmbientDisabledLocally(next)
          }}
          data-keep className="absolute bottom-2.5 right-2.5 z-20 inline-flex items-center gap-1 rounded-md
            px-2 py-1 text-[10.5px] text-muted transition-colors hover:bg-elevated hover:text-ink"
          title="只影响这台设备，可在系统设置里改站点默认">
          <Sparkles size={11} /> {off ? '打开背景' : '关掉背景'}
        </button>
      )}
    </div>
  )
}
