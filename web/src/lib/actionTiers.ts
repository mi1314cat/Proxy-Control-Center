/** 动作列表的三档语义 —— **纯函数**，不依赖 React，可以在 node 里直接跑（测试用）。
 *
 *  用户原话："区域与区域之间、功能与功能之间，这些东西都要很直观。"
 *  所以列表里每一条动作要当场回答三件事：叫什么 · 点下去会发生什么 · 有没有危险。
 *
 *  分档完全由 manifest 的真值算出来（`risk` + 是否交互式），不按动作名写死：
 *    日常 daily     —— 非交互、risk low/medium：点一下在网页里就做完；
 *    高级 advanced  —— 非交互、risk high/critical：会写配置、要二次确认；
 *    应急 emergency —— 交互式（内核自己的菜单）：PCC 不代答，点一下只是打开那个菜单。
 *
 *  这个文件只管"怎么分、怎么说"；按钮长什么样、点了怎么分派仍由页面决定。
 */

export type ActionTier = 'daily' | 'advanced' | 'emergency'

/** 分档只需要清单里的这两个字段（不要求完整的 ActionDef，方便测试与复用）。 */
export interface TierAction {
  risk: string
  description?: string
}

export function actionTier(a: TierAction, isPty: boolean): ActionTier {
  if (isPty) return 'emergency'
  return a.risk === 'high' || a.risk === 'critical' ? 'advanced' : 'daily'
}

/** 三档的标题与一句解释（唯一一份：列表分区与折叠标题共用，不各写一句）。 */
export const TIER_META: Record<ActionTier, { title: string; note: string }> = {
  daily: { title: '日常', note: '在网页里直接执行，做完有结果与日志' },
  advanced: { title: '高级（会改配置）', note: '写入内核配置，执行前要二次确认' },
  emergency: { title: '应急（原生菜单）', note: '打开内核自己的菜单逐项选择' },
}

/** risk →「点下去会发生什么」的前半句。只描述**风险等级对应的后果与确认门槛**，
 *  不替某个具体动作下结论（清单里 low 也可能写文件，例如备份）。 */
export const RISK_EFFECT: Record<string, string> = {
  low: '低风险：直接执行，做完回读状态',
  medium: '中风险：会写文件或改配置，执行后回读结果',
  high: '高风险：会重启服务或短暂断流，执行前要确认',
  critical: '极高风险：可能中断全部连接，执行前要确认',
}

/** 清单里的 description 是写给维护者的，允许出现"终端 / PTY"这类开发期口径；
 *  用户界面上只呈现操作口径。这里做一次**最小中性化**：
 *    · 开发期词汇换成用户能理解的说法；
 *    · 去掉 Markdown 的 `**`（这一行是纯文本，不经过 RichText）。
 *  只改"呈现"，不改清单本身 —— manifest 仍然是内核语义的唯一真源。 */
const WORD_FIXES: [RegExp, string][] = [
  [/终端面板|终端里面板/g, '面板'],
  [/终端里/g, '内核菜单里'],
  [/终端/g, '菜单'],
  [/\bPTY\b/gi, '交互式菜单'],
  [/\*\*/g, ''],
]

export function userFacingText(text?: string): string {
  let s = String(text ?? '')
  if (!s) return ''
  for (const [re, to] of WORD_FIXES) s = s.replace(re, to)
  return s.replace(/\s+/g, ' ').trim()
}

/** 一行副标题的极限长度：清单里有的 description 长达两三百字，整段铺进列表会把
 *  行高撑爆。截到第一个句号内的前 `max` 个字，全文留给 `title` 提示。 */
export function clampSentence(text: string, max = 64): string {
  const s = String(text ?? '').trim()
  if (!s) return ''
  const firstSentence = s.split(/(?<=[。；;！!？?])/)[0]?.trim() || s
  if (firstSentence.length <= max) return firstSentence
  const cut = firstSentence.slice(0, max)
  const stop = Math.max(cut.lastIndexOf('，'), cut.lastIndexOf(','))
  return `${(stop > max * 0.5 ? cut.slice(0, stop) : cut).trim()}…`
}

/** 动作行副标题 = manifest 的 risk（会动什么）+ manifest 的 description（具体做什么）。
 *  两段都来自清单，不在这里为某一个动作写死句子。 */
export function actionEffect(a: TierAction, isPty: boolean): string {
  const desc = clampSentence(userFacingText(a.description || ''))
  if (isPty) {
    return desc
      ? `交互式菜单：打开内核自己的菜单逐项选择 · ${desc}`
      : '交互式菜单：打开内核自己的菜单逐项选择'
  }
  const base = RISK_EFFECT[a.risk] ?? RISK_EFFECT.low
  return desc ? `${base} · ${desc}` : base
}
