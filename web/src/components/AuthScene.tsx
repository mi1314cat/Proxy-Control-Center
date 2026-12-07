/**
 * 登录/改密场景外壳（Task 2）。
 *
 * 构图：左侧氛围插画（lg 以上）+ 右侧居中卡片；小屏只保留背景氛围与卡片，
 * 375px 下不横向溢出。插画**完全由 CSS/SVG 生成**：渐变、光斑、细网格、微粒，
 * 没有任何外链图片、第三方库或 AI 生图文件（版权与仓库体积都可控）。
 *
 * 可关闭：后台「登录页氛围效果」开关（站点级）+ 本页右下角「关掉背景」
 * （设备级，localStorage）。动效遵循 prefers-reduced-motion。
 */
import React, { useState } from 'react'
import { Sparkles } from 'lucide-react'
import { useStore } from '../lib/store'
import { ambientDisabledLocally, setAmbientDisabledLocally, DEFAULT_BRAND } from '../lib/theme'
import { BrandMark } from './BrandMark'

/** 微粒坐标固定（不用随机数，避免每次渲染跳动） */
const DUST: [number, number, number][] = [
  [9, 16, 0.9], [17, 33, 0.6], [23, 61, 0.8], [31, 22, 0.5], [38, 47, 0.7],
  [44, 78, 0.9], [52, 31, 0.5], [58, 12, 0.7], [63, 58, 0.6], [69, 84, 0.8],
  [74, 26, 0.5], [79, 47, 0.9], [85, 19, 0.6], [88, 68, 0.7], [93, 39, 0.5],
  [12, 87, 0.6], [27, 74, 0.5], [47, 63, 0.4], [66, 71, 0.5], [82, 90, 0.6],
]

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

/** 左侧插画位的文字部分：品牌 + 一句说明 + 四个内核名（弱化、不抢卡片）。 */
function Hero() {
  const { appearance } = useStore()
  const brand = appearance.brand || DEFAULT_BRAND
  return (
    <div className="hidden min-w-0 flex-1 flex-col justify-center px-8 lg:flex">
      <div className="animate-in max-w-sm">
        <div className="mb-4 flex items-center gap-3">
          <BrandMark size={44} />
          <div className="min-w-0">
            <div className="truncate text-[15px] font-semibold">{brand}</div>
            <div className="truncate text-[11.5px] text-muted">
              {appearance.tagline || '统一代理基础设施'}
            </div>
          </div>
        </div>
        <p className="text-[12.5px] leading-relaxed text-muted">
          一台机器一个角色。服务端管四个内核、一键部署与统一订阅；
          客户端只管本机与订阅同步。
        </p>
        <div className="mt-5 flex flex-wrap gap-1.5">
          {['Xray', 'sing-box', 'mihomo', 'Hysteria2'].map((k) => (
            <span key={k} className="tag">{k}</span>
          ))}
        </div>
      </div>
    </div>
  )
}

export function AuthScene({ children, wide = false }: {
  children: React.ReactNode
  /** 卡片宽度：登录稍宽（要放"记住我"），改密稍窄 */
  wide?: boolean
}) {
  const { appearance } = useStore()
  const [off, setOff] = useState(() => ambientDisabledLocally())
  const ambient = appearance.login_ambient && !off

  return (
    <div className="login-shell">
      {ambient && <AmbientArt />}

      <div className="relative z-10 mx-auto flex w-full max-w-6xl flex-1 items-stretch lg:items-center lg:gap-6 lg:px-10">
        <Hero />
        <div className="flex min-w-0 flex-1 items-center justify-center px-4 py-10 sm:px-6">
          <div className={`login-card w-full ${wide ? 'max-w-[392px]' : 'max-w-[380px]'}`}>
            {/* 小屏：品牌在卡片上方（lg 以上由左侧插画承担） */}
            <div className="mb-5 flex flex-col items-center gap-2 text-center lg:hidden">
              <BrandMark size={40} />
              <div className="text-[15px] font-semibold">
                {appearance.brand || DEFAULT_BRAND}
              </div>
              <div className="max-w-[18rem] text-[11.5px] leading-relaxed text-muted">
                {appearance.tagline || '统一代理基础设施'}
              </div>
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
          className="absolute bottom-2.5 right-2.5 z-20 inline-flex items-center gap-1 rounded-md
            px-2 py-1 text-[10.5px] text-muted transition-colors hover:bg-elevated hover:text-ink"
          title="只影响这台设备，可在系统设置里改站点默认">
          <Sparkles size={11} /> {off ? '打开背景' : '关掉背景'}
        </button>
      )}
    </div>
  )
}
