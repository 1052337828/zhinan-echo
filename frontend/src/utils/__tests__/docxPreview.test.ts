import { describe, expect, it } from 'vitest'
import { splitPptxSlides } from '../docxPreview'

describe('splitPptxSlides', () => {
  it('returns empty array for blank content', () => {
    expect(splitPptxSlides('')).toEqual([])
    expect(splitPptxSlides('   \n  ')).toEqual([])
  })

  it('falls back to single slide when outline has fewer than 2 items', () => {
    const res = splitPptxSlides('第一页正文内容', [{ title: '封面', page: 1 }])
    expect(res).toEqual([{ page: 1, title: '封面', body: '第一页正文内容' }])
  })

  it('splits multi-slide content by outline titles and preserves page numbers', () => {
    const content = [
      '动态规划专题',
      '1. 最优子结构与重叠子问题',
      '2. 状态转移方程',
      '经典例题：0-1 背包',
      'dp[i][w] = max(dp[i-1][w], dp[i-1][w-wi] + vi)',
      '总结与作业',
      '完成课后 3 道练习题',
    ].join('\n')
    const outline = [
      { title: '动态规划专题', page: 1 },
      { title: '经典例题：0-1 背包', page: 2 },
      { title: '总结与作业', page: 3 },
    ]
    const slides = splitPptxSlides(content, outline)
    expect(slides).toHaveLength(3)
    expect(slides[0]).toEqual({
      page: 1,
      title: '动态规划专题',
      body: '1. 最优子结构与重叠子问题\n2. 状态转移方程',
    })
    expect(slides[1]).toEqual({
      page: 2,
      title: '经典例题：0-1 背包',
      body: 'dp[i][w] = max(dp[i-1][w], dp[i-1][w-wi] + vi)',
    })
    expect(slides[2]).toEqual({
      page: 3,
      title: '总结与作业',
      body: '完成课后 3 道练习题',
    })
  })

  it('supports string[] outline returned by /api/files/{id}', () => {
    const content = [
      '动态规划核心思想',
      '最优子结构与重叠子问题',
      '0-1 背包与完全背包',
      '状态转移方程',
      '动态规划 vs 贪心 vs 分治',
      '区别与适用场景',
    ].join('\n')
    const slides = splitPptxSlides(content, [
      '动态规划核心思想',
      '0-1 背包与完全背包',
      '动态规划 vs 贪心 vs 分治',
    ])
    expect(slides).toHaveLength(3)
    expect(slides.map(s => [s.page, s.title])).toEqual([
      [1, '动态规划核心思想'],
      [2, '0-1 背包与完全背包'],
      [3, '动态规划 vs 贪心 vs 分治'],
    ])
    expect(slides[1].body).toBe('状态转移方程')
  })

  it('falls back gracefully when outline titles are not found in text', () => {
    const res = splitPptxSlides('无法匹配的全文', [
      { title: '不存在A', page: 1 },
      { title: '不存在B', page: 2 },
    ])
    expect(res).toEqual([{ page: 1, title: '不存在A', body: '无法匹配的全文' }])
  })
})
