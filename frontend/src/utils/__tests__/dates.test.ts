/**
 * 示例日期必须在运行时生成：无论「今天」是哪一天，例句里的日期都要是将来的某一天。
 * （曾经写死的「8月20号」过了 8 月 20 号之后会被智能体当成过去的日期拒掉。）
 */
import { describe, expect, it } from 'vitest'
import { addDays, daysBetween, exampleDdlText, exampleExamText, monthDay, monthDayTime, nextWeekday, relativeDay } from '../dates'

/** 把例句里的「M月D日」按后端的口径解析：取最近一个不早于今天的这一天 */
function resolve(text: string, now: Date): Date {
  const m = /(\d{1,2})月(\d{1,2})日/.exec(text)
  if (!m) throw new Error('例句里没有 M月D日：' + text)
  const month = Number(m[1]), day = Number(m[2])
  for (const year of [now.getFullYear(), now.getFullYear() + 1]) {
    const d = new Date(year, month - 1, day)
    if (d.getMonth() === month - 1 && d.getDate() === day && d >= addDays(now, 0)) return d
  }
  throw new Error('解析不出来')
}

describe('示例句子里的日期', () => {
  it('例句里没有写死的月份日期', () => {
    expect(exampleDdlText()).not.toMatch(/\d{1,2}月\d{1,2}[号日]/)
    expect(exampleDdlText()).toContain('下周三')
  })

  it('考试例句的日期约 20 天后，跨月、跨年也对', () => {
    // 从 2024-01-01 起连续 800 天，每一天都当作「今天」
    for (let k = 0; k < 800; k += 7) {
      const now = new Date(2024, 0, 1, 15, 20)
      now.setDate(now.getDate() + k)
      const text = exampleExamText(now)
      expect(text).toBe(`我${monthDay(addDays(now, 20))}考数据结构，帮我生成复习计划`)
      const target = resolve(text, now)
      expect(daysBetween(now, target)).toBe(20)
    }
  })

  it('跨年的例子：12 月 20 日说「1月9日」指下一年', () => {
    const now = new Date(2026, 11, 20)
    const text = exampleExamText(now)
    expect(text).toBe('我1月9日考数据结构，帮我生成复习计划')
    expect(resolve(text, now).getFullYear()).toBe(2027)
  })
})

describe('日期工具', () => {
  it('下周三一定是下一周的周三（3～9 天后，口径与后端一致）', () => {
    for (let k = 0; k < 28; k++) {
      const now = addDays(new Date(2026, 10, 26), k)
      const d = nextWeekday(3, now)
      expect(d.getDay()).toBe(3)                     // 是周三
      const diff = daysBetween(now, d)
      expect(diff).toBeGreaterThanOrEqual(3)         // 本周周日说「下周三」：3 天后
      expect(diff).toBeLessThanOrEqual(9)            // 本周一说「下周三」：9 天后
      expect(d.getTime()).toBeGreaterThan(now.getTime() - 1)
    }
  })

  it('addDays 跨月进位', () => {
    expect(monthDay(addDays(new Date(2026, 11, 28), 6))).toBe('1月3日')
    expect(monthDay(addDays(new Date(2024, 1, 27), 2))).toBe('2月29日')
  })

  it('相对说法', () => {
    const now = new Date(2026, 10, 26, 23, 30)
    expect(relativeDay(addDays(now, 0), now)).toBe('今天')
    expect(relativeDay(addDays(now, 1), now)).toBe('明天')
    expect(relativeDay(addDays(now, 2), now)).toBe('后天')
    expect(relativeDay(addDays(now, 5), now)).toBe('5 天后')
    expect(relativeDay(addDays(now, -3), now)).toBe('已过去 3 天')
  })

  it('M月D日 HH:mm', () => {
    expect(monthDayTime('2026-11-28T22:00:00')).toBe('11月28日 22:00')
    expect(monthDayTime('')).toBe('')
    expect(monthDayTime('随便')).toBe('随便')
  })
})
