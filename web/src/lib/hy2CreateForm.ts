/** 建节点表单里四个「内核可选能力」的纯逻辑（**没有 React、没有网络**）。
 *
 *  为什么单独抽出来：这四项（端口跳跃 / ECH / 拥塞控制 / BBR profile）以前在表单里
 *  是写死的"不可设置"，现在跟着 kctl 的 capabilities 走。判定 + 校验 + 组请求体
 *  三件事必须是**纯函数**，否则「前端拦一次、后端再拦一次」就成了两套各写各的规则。
 *
 *  口径与后端 `server/pcc/hy2.py` 的 `_validate_create_options` 一一对应，
 *  规则逐条来自内核 kctl.sh:1332-1372（`--hop` 的 1024≤起≤止≤65535 且跨度≤10000、
 *  起点=端口；`--ech on|off` + `--ech-domain`；`--congestion bbr|reno` +
 *  `--bbr-profile` 只能配 bbr）。文案是给人看的：说清"为什么"和"怎么改"。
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

/** 表单里这四项的取值（不在这四项里的字段不归这里管）。 */
export interface CreateExtras {
  hopOn: boolean
  hopStart: string
  hopEnd: string
  echOn: boolean
  echDomain: string
  /** '' = 不设置（内核默认/自动） */
  congestion: string
  /** '' = 不设置（内核按 standard） */
  bbrProfile: string
}

/** `--hop` 的兜底约束（与 kctl.sh:1337-1340 同源；capabilities 读到就以它为准）。 */
export const HOP_FALLBACK = { min: 1024, max: 65535, spanMax: 10000 }

/** 枚举兜底（kctl.sh:32-34 的用法行；capabilities 的 note 里解析得到就以它为准）。 */
export const CONGESTION_FALLBACK = ['bbr', 'reno']
export const BBR_PROFILE_FALLBACK = ['standard', 'aggressive', 'conservative']

function limitsOf(field?: CreateExtraField) {
  const c = field?.constraints ?? {}
  return {
    min: c.min ?? HOP_FALLBACK.min,
    max: c.max ?? HOP_FALLBACK.max,
    spanMax: c.span_max ?? HOP_FALLBACK.spanMax,
  }
}

function valuesOf(field: CreateExtraField | undefined, fallback: string[]) {
  const v = field?.values?.length ? field.values : (field?.constraints?.values ?? [])
  return v.length ? v : fallback
}

/** 端口跳跃区间的校验（关着就永远通过）。返回中文错误，空数组＝没问题。 */
export function checkHop(x: CreateExtras, port: string, field?: CreateExtraField): string[] {
  if (!x.hopOn) return []
  const errs: string[] = []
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
  // ★ 联动校验：起点必须等于监听端口。内核规定「跳跃时主监听端口恒为区间起点」
  //   （kctl.sh:1341-1344，不一致直接 exit 2），所以这里要拦住并说清怎么改。
  const portNum = Number(port.trim())
  if (/^\d+$/.test(port.trim()) && start !== portNum) {
    errs.push(`端口跳跃的起点必须等于监听端口：内核规定跳跃时主监听端口恒为区间起点，`
      + `起点和端口不一致会被内核 exit 2 拒绝。现在端口是 ${portNum}、跳跃起点是 ${start}`
      + ` —— 把起点改成 ${portNum}，或把端口改成 ${start}`)
  }
  return errs
}

/** ECH 的校验（开关 + 可选外层域名）。 */
export function checkEch(x: CreateExtras, field?: CreateExtraField): string[] {
  const errs: string[] = []
  const domain = x.echDomain.trim()
  if (!domain) {
    if (x.echOn) {
      // 外层域名可以不填（内核默认 = 伪装域名），但要说出来，别让人以为漏了
      return []
    }
    return errs
  }
  if (!x.echOn) {
    errs.push('填了 ECH 外层域名就要把 ECH 打开（内核的 --ech-domain 只与 --ech on 一起用）')
  }
  const re = field?.constraints?.domain_re
  if (re && !new RegExp(re).test(domain)) {
    errs.push(`ECH 外层域名不合法：只允许字母/数字/点/短横线，首尾必须是字母或数字（例如 cloudflare.com）`)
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

/** 这四项里**这台机器支持且用户真的填了**的才算请求参数。
 *
 *  这样即使前端被改坏（或用户拿旧页面连着新后端），也不会把旧 kctl 不认的开关
 *  发出去；范围外的值一个都不带（内核自己走默认）。
 */
export function buildExtrasBody(x: CreateExtras, fields?: CreateExtraFields):
Record<string, unknown> {
  const f = fields ?? {}
  const body: Record<string, unknown> = {}
  const hop = x.hopOn && f.hop?.supported !== false
  if (hop && x.hopStart.trim() && x.hopEnd.trim()) {
    body.hop = `${x.hopStart.trim()}-${x.hopEnd.trim()}`
  }
  if (f.ech?.supported !== false) {
    if (x.echOn) body.ech = 'on'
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
