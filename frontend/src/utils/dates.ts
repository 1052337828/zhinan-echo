/**
 * 和「今天」有关的日期工具。
 * 界面上出现的示例日期（建议 chips、新手引导里预填的例句）都在运行时算，保证永远是将来的一天——
 * 写死在代码里的日期过一阵就会变成「过去的日期」，演示时智能体会直接拒绝。
 */

const DAY_MS = 24 * 60 * 60 * 1000

/** 只保留日期（去掉时分秒） */
export function startOfDay(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate())
}

export function addDays(d: Date, n: number): Date {
  const r = startOfDay(d)
  r.setDate(r.getDate() + n)
  return r
}

/** M月D日 */
export function monthDay(d: Date): string {
  return `${d.getMonth() + 1}月${d.getDate()}日`
}

/** YYYY-MM-DD（表单里的日期输入框用） */
export function isoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/**
 * 下一周的周 X（0 = 周日 … 6 = 周六）。
 * 和后端 dateparse 的口径一致：「下周X」一定是下一周的 X，所以永远在将来。
 */
export function nextWeekday(weekday: number, from: Date = new Date()): Date {
  const monday = addDays(from, -((from.getDay() + 6) % 7))
  // 参数用的是 JS 的星期编号（0 = 周日）；换算成「周一之后第几天」再加一周
  return addDays(monday, 7 + ((weekday + 6) % 7))
}

/** 距 from 有几天（按自然日算，不看时刻） */
export function daysBetween(from: Date, to: Date): number {
  return Math.round((startOfDay(to).getTime() - startOfDay(from).getTime()) / DAY_MS)
}

/** 相对说法：今天 / 明天 / N 天后 / 已过去 N 天 */
export function relativeDay(d: Date, from: Date = new Date()): string {
  const n = daysBetween(from, d)
  if (n === 0) return '今天'
  if (n === 1) return '明天'
  if (n === 2) return '后天'
  if (n === -1) return '昨天'
  return n > 0 ? `${n} 天后` : `已过去 ${-n} 天`
}

// ───────── 示例句子（日期在运行时生成） ─────────

/** 「记一条 DDL」的例句：下周三 晚上 10 点 */
export function exampleDdlText(): string {
  return '帮我记一下：算法作业下周三晚上10点截止'
}

/** 「生成复习计划」的例句：约 20 天后的一天，写成 M月D日 */
export function exampleExamText(now: Date = new Date()): string {
  return `我${monthDay(addDays(now, 20))}考数据结构，帮我生成复习计划`
}

/** 「M月D日 HH:mm」 */
export function monthDayTime(iso: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (isNaN(d.getTime())) return iso
  return `${monthDay(d)} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
