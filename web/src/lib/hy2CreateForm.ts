/** 建节点表单里几个「内核可选能力」的纯逻辑（**没有 React、没有网络**）。
 *
 *  为什么单独抽出来：这四项（端口跳跃 / ECH / 拥塞控制 / BBR profile）以前在表单里
 *  是写死的"不可设置"，现在跟着 kctl 的 capabilities 走。判定 + 校验 + 组请求体
 *  三件事必须是**纯函数**，否则「前端拦一次、后端再拦一次」就成了两套各写各的规则。
 *
 *  口径与后端 `server/pcc/hy2.py` 的 `_validate_create_options` 一一对应，
 *  规则逐条来自内核 kctl.sh（`--hop` 的 1024≤起≤止≤65535 且跨度≤10000、起点=端口；
 *  `--hop-count N` 1-100 与 `--hop` 互斥；`--ech-mode off|own|public` +
 *  `--ech-public-name`；`--congestion bbr|reno` + `--bbr-profile` 只能配 bbr）。
 *  文案是给人看的：说清"为什么"和"怎么改"。
 *
 *  前端拦的目的是"不发那个必然被内核 exit 2 拒绝的请求"，后端仍然会再拦一次
 *  （PCC 的 API 可以被直接调用，不能只靠前端）。
 */

/** capabilities 里一个可选字段的形状（后端 `create_option_fields()` 的产物）。 */
export interface CreateExtraField {
  field: string
  flag: string
  label: string
  /** 这台机器的 kctl 认不认这个开关（false = 旧 kctl，表单保持"不可设置"） */
  supported: boolean
  /** 内核对这一项的默认值（中文说明，来自 capabilities.defaults） */
  default: string
  default_on?: boolean
  values?: string[]
  /** 不支持时的人话原因（哪个开关缺了、要升级什么） */
  reason?: string
  /** 端口跳跃「填个数自动挑」（子能力：要 --hop-count + server ports free） */
  count?: {
    supported: boolean
    flag: string
    min: number
    max: number
    default: number
    /** 不能用的原因（缺哪个开关/哪条只读命令） */
    reason?: string
    free_command?: string
    free_min?: number
    free_max?: number
    source?: string
  }
  /** ECH 三模式（子能力：要 --ech-mode + --ech-public-name） */
  mode_flag?: string
  mode_supported?: boolean
  public_name_flag?: string
  public_name_supported?: boolean
  modes?: string[]
  default_mode?: string
  default_public_name?: string
  mode_reason?: string
  mode_note?: string
  constraints?: {
    min?: number
    max?: number
    span_max?: number
    /** 起点必须等于监听端口（内核规定：跳跃时主监听端口恒为区间起点） */
    start_equals_port?: boolean
    /** 面板建议区间（仅用于预填，例如 30000-31000） */
    range_hint?: string
    values?: string[]
    domain_flag?: string
    domain_re?: string
    /** ECH 的内核版本闸门（面板用真内核版本判，PCC 只展示） */
    min_engine_version?: string
    requires?: Record<string, string[]>
  }
}

export type CreateExtraFields = Record<string, CreateExtraField | undefined>

/** 端口跳跃的两种填法：填个数（主）/ 手工指定区间（高级）。 */
export type HopMode = 'count' | 'manual'

/** 表单里这几项的取值（不在这几项里的字段不归这里管）。 */
export interface CreateExtras {
  hopOn: boolean
  /** count = 只填个数由内核挑（默认）；manual = 高级里自己填起止 */
  hopMode: HopMode
  /** 要几个端口（1-100），对应 kctl --hop-count */
  hopCount: string
  hopStart: string
  hopEnd: string
  /** off | own | public（老 kctl 可能是 on | off | ''） */
  echMode: string
  echPublicName: string
  echDomain: string
  /** '' = 不设置（内核默认/自动） */
  congestion: string
  /** '' = 不设置（内核按 standard） */
  bbrProfile: string
}

/** `--hop` 的兜底约束（与 kctl.sh 同源；capabilities 读到就以它为准）。 */
export const HOP_FALLBACK = { min: 1024, max: 65535, spanMax: 10000 }

/** 「要几个端口」的兜底（kctl --hop-count 的上限就是 100）。 */
export const HOP_COUNT_FALLBACK = { min: 1, max: 100, default: 10 }

/** 枚举兜底（capabilities 的 note 里解析得到就以它为准）。 */
export const CONGESTION_FALLBACK = ['bbr', 'reno']
export const BBR_PROFILE_FALLBACK = ['standard', 'aggressive', 'conservative']
export const ECH_MODES_FALLBACK = ['off', 'own', 'public']

function limitsOf(field?: CreateExtraField) {
  const c = field?.constraints ?? {}
  return {
    min: c.min ?? HOP_FALLBACK.min,
    max: c.max ?? HOP_FALLBACK.max,
    spanMax: c.span_max ?? HOP_FALLBACK.spanMax,
  }
}

function countLimitsOf(field?: CreateExtraField) {
  const c = field?.count
  return {
    min: c?.min ?? HOP_COUNT_FALLBACK.min,
    max: c?.max ?? HOP_COUNT_FALLBACK.max,
    def: c?.default ?? HOP_COUNT_FALLBACK.default,
  }
}

function valuesOf(field: CreateExtraField | undefined, fallback: string[]) {
  const v = field?.values?.length ? field.values : (field?.constraints?.values ?? [])
  return v.length ? v : fallback
}

/** 这台机器的 kctl 能不能"填个数自动挑"（缺 --hop-count 或 server ports free 就 false）。 */
export function hopCountSupported(field?: CreateExtraField): boolean {
  return !!field?.count?.supported
}

/** 端口跳跃区间的校验（关着就永远通过）。返回中文错误，空数组＝没问题。 */
export function checkHop(x: CreateExtras, port: string, field?: CreateExtraField): string[] {
  if (!x.hopOn) return []
  const errs: string[] = []
  // ---- 主路径：只填个数，让内核挑连续空闲区间 ----
  if (x.hopMode === 'count' && hopCountSupported(field)) {
    const raw = x.hopCount.trim()
    const { min, max } = countLimitsOf(field)
    if (!raw) return [`「要几个端口」要填个数（默认 ${countLimitsOf(field).def}，范围 ${min}-${max}）`]
    if (!/^\d+$/.test(raw)) return ['「要几个端口」必须是纯数字（例如 10）']
    const n = Number(raw)
    if (n < min || n > max) {
      errs.push(`「要几个端口」要在 ${min}-${max} 之间，现在是 ${n}`
        + '（内核 --hop-count 的上限就是 100：整段都要在安全组/防火墙放行）')
    }
    // 起点必须等于端口：自动挑选会把端口设成区间起点；用户又手改了端口时这里拦住。
    const portNum = Number(port.trim())
    if (!/^\d+$/.test(port.trim()) || !portNum) {
      errs.push('端口还没填：端口跳跃的主监听端口 = 区间起点，必须先有一个端口')
    }
    return errs
  }
  // ---- 高级路径：手工指定区间 ----
  const { min, max, spanMax } = limitsOf(field)
  const startRaw = x.hopStart.trim()
  const endRaw = x.hopEnd.trim()
  if (!startRaw || !endRaw) {
    return ['端口跳跃要填起点和终点（起点必须等于监听端口）']
  }
  if (!/^\d+$/.test(startRaw) || !/^\d+$/.test(endRaw)) {
    return ['端口跳跃的起点/终点必须是纯数字（例如 30000-31000）']
  }
  const start = Number(startRaw)
  const end = Number(endRaw)
  if (start < min) {
    errs.push(`端口跳跃起点要 ≥${min}（更低的端口是系统保留/需要特权，内核会 exit 2 拒绝）`)
  }
  if (start > end) errs.push(`端口跳跃的起点不能大于终点：现在是 ${start}-${end}，起点才是主监听端口`)
  if (end > max) errs.push(`端口跳跃的终点要 ≤${max}：${end}`)
  if (end - start > spanMax) {
    errs.push(`端口跳跃跨度最多 ${spanMax} 个端口，现在是 ${end - start} 个`
      + '（整段都要在安全组/防火墙放行，开太大撑不住）')
  }
  // ★ 联动校验：起点必须等于监听端口。内核规定「跳跃时主监听端口恒为区间起点」，
  //   不一致直接 exit 2，所以这里要拦住并说清怎么改。
  const portNum = Number(port.trim())
  if (/^\d+$/.test(port.trim()) && start !== portNum) {
    errs.push(`端口跳跃的起点必须等于监听端口：内核规定跳跃时主监听端口恒为区间起点，`
      + `起点和端口不一致会被内核 exit 2 拒绝。现在端口是 ${portNum}、跳跃起点是 ${start}`
      + ` —— 把起点改成 ${portNum}，或把端口改成 ${start}`)
  }
  return errs
}

/** ECH 的校验（三模式 off|own|public + 幌子域名 + 发布域名）。 */
export function checkEch(x: CreateExtras, field?: CreateExtraField): string[] {
  const errs: string[] = []
  const mode = (x.echMode || '').trim()
  const domain = x.echDomain.trim()
  const pn = x.echPublicName.trim()
  const modes = field?.modes?.length ? field.modes : ECH_MODES_FALLBACK
  const isOff = !mode || mode === 'off' || mode === 'off(关闭)'
  if (!isOff && !modes.includes(mode)) {
    errs.push(`ECH 模式只能是 ${modes.join(' / ')}（这台机器的 kctl 支持的就是这些）`)
  }
  if (mode === 'public' && !domain) {
    errs.push('ECH 的 public 模式必须填「发布域名」：它的 HTTPS/SVCB 记录里要有本节点的 ech=，'
      + '否则内核 exit 2 拒绝创建（要自己发布，不能借用 Cloudflare 的公开 ECH）')
  }
  const re = field?.constraints?.domain_re
  const test = (v: string) => !re || new RegExp(re).test(v)
  if (domain) {
    if (isOff) errs.push('填了 ECH 发布域名就要把 ECH 模式选成 own 或 public')
    else if (!test(domain)) {
      errs.push('ECH 发布域名不合法：只允许字母/数字/点/短横线，首尾必须是字母或数字')
    }
  }
  if (pn) {
    if (isOff) errs.push('填了 ECH 幌子域名就要把 ECH 打开（own 或 public）')
    else if (!test(pn)) {
      errs.push(`ECH 幌子域名不合法：${pn} —— 它只是给中间设备看的外层明文 SNI，`
        + '填一个可解析的域名即可（例如 bing.com）')
    }
  }
  return errs
}

/** 拥塞控制 + BBR profile 的校验（profile 只能配 bbr，配 reno 内核 exit 2）。 */
export function checkCongestionSemantics(x: CreateExtras,
  congestionField?: CreateExtraField, profileField?: CreateExtraField): string[] {
  const errs: string[] = []
  const cong = x.congestion.trim()
  const profile = x.bbrProfile.trim()
  const congValues = valuesOf(congestionField, CONGESTION_FALLBACK)
  const profileValues = valuesOf(profileField, BBR_PROFILE_FALLBACK)
  if (cong && !congValues.includes(cong)) {
    errs.push(`拥塞控制只能选 ${congValues.join(' / ')}（留空＝不设置，走内核默认）`)
  }
  if (profile && !profileValues.includes(profile)) {
    errs.push(`BBR profile 只能选 ${profileValues.join(' / ')}`)
  }
  if (profile && cong !== 'bbr') {
    errs.push('BBR profile 只能和拥塞控制 bbr 一起用（内核只认 bbr+profile；'
      + `现在拥塞控制是${cong ? cong : '「不设置」'}，reno 带 profile 会被内核 exit 2 拒绝）`)
  }
  return errs
}

/** 三个校验的合体：表单提交前调一次，非空就不发请求。 */
export function checkCreateExtras(x: CreateExtras, port: string,
  fields?: CreateExtraFields): string[] {
  const f = fields ?? {}
  return [
    ...checkHop(x, port, f.hop),
    ...checkEch(x, f.ech),
    ...checkCongestionSemantics(x, f.congestion, f.bbr_profile),
  ]
}

/** 这些项里**这台机器支持且用户真的填了**的才算请求参数。
 *
 *  这样即使前端被改坏（或用户拿旧页面连着新后端），也不会把旧 kctl 不认的开关
 *  发出去；范围外的值一个都不带（内核自己走默认）。
 *
 *  端口跳跃的优先级（用户明确要求）：**填个数优先传 `hop_count`**（内核自动挑），
 *  只有「高级：手工指定区间」才传 `hop`；两者永远只出现一个。
 */
export function buildExtrasBody(x: CreateExtras, fields?: CreateExtraFields):
Record<string, unknown> {
  const f = fields ?? {}
  const body: Record<string, unknown> = {}
  const hopOk = f.hop?.supported !== false
  if (hopOk && x.hopOn) {
    if (x.hopMode === 'count' && hopCountSupported(f.hop) && x.hopCount.trim()) {
      body.hop_count = Number(x.hopCount.trim())
    } else if (x.hopStart.trim() && x.hopEnd.trim()) {
      body.hop = `${x.hopStart.trim()}-${x.hopEnd.trim()}`
    }
  }
  const echField = f.ech
  if (echField?.supported !== false) {
    const mode = (x.echMode || '').trim()
    if (mode && mode !== 'off') {
      // 三模式优先（内核 --ech-mode），老 kctl 只有 on|off 时走下面的 ech='on'
      if (echField?.mode_supported) body.ech_mode = mode === 'on' ? 'own' : mode
      else body.ech = 'on'
      if (x.echPublicName.trim() && (echField?.public_name_supported || !echField?.mode_supported)) {
        body.ech_public_name = x.echPublicName.trim()
      }
    }
    if (x.echDomain.trim()) {
      body.ech_domain = x.echDomain.trim()
      body.ech = 'on'
    }
  }
  if (x.congestion.trim() && f.congestion?.supported !== false) {
    body.congestion = x.congestion.trim()
  }
  if (x.bbrProfile.trim() && f.bbr_profile?.supported !== false) {
    body.bbr_profile = x.bbrProfile.trim()
  }
  return body
}

/** 面板建议的跳跃区间（`range_hint` 形如 "30000-31000"）里有多少跨度，用来预填终点。 */
export function hintSpan(field?: CreateExtraField): number {
  const hint = field?.constraints?.range_hint ?? '30000-31000'
  const m = /^(\d+)\s*-\s*(\d+)$/.exec(hint.trim())
  if (!m) return 1000
  const span = Number(m[2]) - Number(m[1])
  return span > 0 ? span : 1000
}

/** 打开端口跳跃时的预填：起点=端口（内核要求），终点=起点+面板建议跨度（不越界）。 */
export function defaultHop(port: string, field?: CreateExtraField): { hopStart: string; hopEnd: string } {
  const { max } = limitsOf(field)
  const start = /^\d+$/.test(port.trim()) ? Number(port.trim()) : 30000
  const end = Math.min(start + hintSpan(field), max)
  return { hopStart: String(start), hopEnd: String(Math.max(end, start)) }
}

/** 区间字符串 → {start,end}（给预览/联动用）。 */
export function parseRange(range: string): { start: number; end: number } | null {
  const m = /^(\d+)\s*-\s*(\d+)$/.exec((range || '').trim())
  if (!m) return null
  const start = Number(m[1])
  const end = Number(m[2])
  if (!(start > 0) || end < start) return null
  return { start, end }
}
