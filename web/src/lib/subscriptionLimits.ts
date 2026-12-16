/** 订阅新建/修改的 TTL 与次数口径（与 CLI 的安全默认一致）。
 *
 *  CLI：默认 30 天 / 20 次；TTL / 次数必须 > 0；永久/不限次必须显式
 *  `--permanent --yes`（服务端再用 `confirm=subscribe.permanent` 确认）。
 *  Web 这里做同一件事：0/负数/空值不静默变成永久，永久要先勾选再确认。
 */
export const DEFAULT_SUBSCRIPTION_TTL_DAYS = 30
export const DEFAULT_SUBSCRIPTION_MAX_SYNCS = 20
export const PERMANENT_SUBSCRIPTION_CONFIRM = 'subscribe.permanent'

export type SubscriptionLimitPayload =
  | {
    ok: true
    ttl_days: number
    max_syncs: number
    permanent: boolean
    /** 只有永久/不限次才带；后端用它核对"确实显式确认过"。 */
    confirm?: string
  }
  | { ok: false; error: string }

/** 把表单值变成请求体。永久的显式选项也必须同时带确认令牌，绝不靠 0 静默。 */
export function buildSubscriptionLimits(input: {
  ttlDays: string
  maxSyncs: string
  permanent: boolean
}): SubscriptionLimitPayload {
  if (input.permanent) {
    return {
      ok: true,
      ttl_days: 0,
      max_syncs: 0,
      permanent: true,
      confirm: PERMANENT_SUBSCRIPTION_CONFIRM,
    }
  }
  const ttlRaw = String(input.ttlDays ?? '').trim()
  const maxRaw = String(input.maxSyncs ?? '').trim()
  const ttl = Number(ttlRaw)
  const max = Number(maxRaw)
  if (!ttlRaw || !Number.isFinite(ttl) || ttl <= 0) {
    return { ok: false, error: '有效期必须是正数（天）；要永久保存，请勾选「永久 / 不限次」并确认' }
  }
  if (!maxRaw || !Number.isInteger(max) || max <= 0) {
    return { ok: false, error: '最大成功同步次数必须是正整数；要不限次，请勾选「永久 / 不限次」并确认' }
  }
  return { ok: true, ttl_days: ttl, max_syncs: max, permanent: false }
}
