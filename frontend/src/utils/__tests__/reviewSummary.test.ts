import { describe, expect, it } from 'vitest'
import { summarizeReviewDay } from '../../components/viewUtils'

describe('summarizeReviewDay', () => {
  it('区分新学知识点与回顾任务', () => {
    const s = summarizeReviewDay([
      { chapter: '第1章 绪论', section: '基本概念', point: '时间复杂度' },
      { chapter: '第1章 绪论', section: '基本概念', point: '空间复杂度' },
      { chapter: '第1章 绪论', section: '基本概念', point: '渐近记号', review: true },
    ])
    expect(s).toMatchObject({
      learn: 2,
      review: 1,
      filler: 0,
      fillerOnly: false,
      label: '2 个知识点 · 1 次回顾',
    })
  })

  it('只有新学或只有回顾时分别只显示对应项', () => {
    expect(summarizeReviewDay([
      { chapter: '第2章', point: '链表' },
    ]).label).toBe('1 个知识点')

    expect(summarizeReviewDay([
      { chapter: '第2章', point: '链表', review: true },
      { chapter: '第2章', point: '栈', review: true },
    ]).label).toBe('2 次回顾')
  })

  it('预热日、机动日、考前回顾日不计入知识点', () => {
    const warmup = summarizeReviewDay([
      { chapter: '预热', section: '浏览课件', point: '浏览《第1章》的课件' },
    ])
    expect(warmup).toMatchObject({ learn: 0, review: 0, filler: 1, fillerOnly: true, label: '预热' })

    const buffer = summarizeReviewDay([
      { chapter: '缓冲', section: '机动时间', point: '补上没完成的任务' },
    ])
    expect(buffer).toMatchObject({ learn: 0, review: 0, filler: 1, fillerOnly: true, label: '机动' })

    const wrapup = summarizeReviewDay([
      { chapter: '考前回顾', section: '查漏补缺', point: '错题回顾' },
    ])
    expect(wrapup).toMatchObject({ learn: 0, review: 0, filler: 1, fillerOnly: true, label: '考前回顾' })
  })

  it('混合填充项显示预热/机动，空列表返回空摘要', () => {
    expect(summarizeReviewDay([
      { chapter: '预热', point: '浏览课件' },
      { chapter: '缓冲', point: '机动时间' },
    ]).label).toBe('预热/机动')

    expect(summarizeReviewDay([])).toMatchObject({ learn: 0, review: 0, filler: 0, fillerOnly: false, label: '' })
  })
})
