/**
 * Markdown 渲染器的单元测试：功能修复 + 安全回归（XSS）。
 * 安全底线：先转义再输出、只放行 http(s) 链接、不渲染任何原始 HTML。
 */
import { describe, expect, it } from 'vitest'
import { renderMarkdown } from '../md'

/** 渲染器允许输出的标签：除此之外出现任何标签都算漏洞 */
const ALLOWED_TAGS = new Set([
  'p', 'br', 'div', 'span', 'strong', 'em', 'del', 'code', 'pre', 'a', 'ul', 'ol', 'li',
  'table', 'thead', 'tbody', 'tr', 'th', 'td', 'blockquote', 'hr', 'input',
])
/** 允许出现的属性：没有 on* 事件属性、没有 style / src / srcdoc */
const ALLOWED_ATTR = new Set(['class', 'href', 'target', 'rel', 'start', 'value', 'type', 'checked', 'disabled'])

/** 断言一段 HTML 里只有渲染器自己生成的标签和属性 */
function expectSafe(html: string) {
  const tags = html.match(/<[^>]*>/g) || []
  for (const tag of tags) {
    const m = /^<(\/?)([a-z0-9]+)((?:\s+[a-z-]+(?:="[^"]*")?)*)\s*\/?>$/.exec(tag)
    expect(m, `标签写法不合法: ${tag}\n${html}`).not.toBeNull()
    expect(ALLOWED_TAGS.has(m![2].toLowerCase()), `出现了意外的标签: ${tag}`).toBe(true)
    for (const attr of m![3].match(/[a-z-]+(?:="[^"]*")?/g) || []) {
      const name = attr.split('=')[0]
      expect(ALLOWED_ATTR.has(name), `出现了意外的属性: ${attr}`).toBe(true)
      if (name === 'href') expect(/^="https?:\/\//i.test(attr.slice(4)), `链接不是 http(s): ${attr}`).toBe(true)
    }
  }
  for (const value of html.match(/="[^"]*"/g) || []) {
    expect(value, `属性值里出现了伪协议: ${value}`).not.toMatch(/javascript:|data:|vbscript:/i)
  }
  // 这些标签只可能以转义后的纯文本出现（事件属性同理：上面的属性白名单已经保证它们进不了标签）
  expect(html).not.toMatch(/<(script|img|iframe|svg|body|style|form|video|audio|math|details|textarea|object|embed|link|meta|xss|brute|animate|source)\b/i)
  return html
}

/** XSS 攻击样本：输出必须只有上表里的标签和属性 */
const PAYLOADS = [
  '<script>alert(1)</script>',
  '<img src=x onerror=alert(1)>',
  '<img src="x" onerror="alert(document.cookie)">',
  '[点我](javascript:alert(1))',
  '[点我](JavaScript:alert(1))',
  '[点我]( javascript:alert(1))',
  '[点我](java\tscript:alert(1))',
  '[点我](vbscript:msgbox(1))',
  '[点我](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)',
  '"onmouseover=alert(1)',
  '" onmouseover="alert(1)',
  '<iframe srcdoc="<script>alert(1)</script>"></iframe>',
  '<iframe src="javascript:alert(1)"></iframe>',
  '<svg onload=alert(1)>',
  '<svg><animate onbegin=alert(1) attributeName=x dur=1s>',
  '<body onload=alert(1)>',
  '<details open ontoggle=alert(1)>',
  '<video><source onerror=alert(1)>',
  '<a href="javascript:alert(1)">点我</a>',
  '<a href="data:text/html,<script>alert(1)</script>">点我</a>',
  '<a href="https://ok.com" onclick="alert(1)">点我</a>',
  '<style>@import url("javascript:alert(1)")</style>',
  '<math><brute href=javascript:alert(1)>click</brute></math>',
  '<form action="javascript:alert(1)"><input type=submit>',
  '[a[b](https://x.com)](https://y.com)',
  '[![img](https://x.com/a.png)](https://y.com)',
  '![x](javascript:alert(1))',
  '![x](data:image/svg+xml;base64,PHN2Zz4=)',
  '<javascript:alert(1)>',
  '`<img src=x onerror=alert(1)>`',
  '`[x](javascript:alert(1))`',
  '```\n<script>alert(1)</script>\n```',
  '| a | b |\n|---|---|\n| <img onerror=alert(1) src=x> | [x](javascript:alert(1)) |',
  '- <svg onload=alert(1)>\n  - [x](data:text/html,x)',
  '> <iframe srcdoc="<script>alert(1)</script>">',
  '# <img src=x onerror=alert(1)>',
  '**<img src=x onerror=alert(1)>**',
  '[x](https://ok.com"onmouseover="alert(1))',
  '[x](https://ok.com/" onmouseover="alert(1))',
  '[x](//evil.com/x)',
  '[x](https://a.com/\u0001" onmouseover="alert(1))',
  'https://a.com/"onmouseover="alert(1)',
  '<textarea onfocus=alert(1) autofocus>',
  '<xss id=x tabindex=1 onactivate=alert(1)></xss>',
  '&lt;script&gt;alert(1)&lt;/script&gt;',
  '&#60;script&#62;alert(1)&#60;/script&#62;',
  '<scr<script>ipt>alert(1)</scr</script>ipt>',
  '[x][1]\n\n[1]: javascript:alert(1)',
  '<a href="jAvAsCrIpT&#58;alert(1)">x</a>',
  '[x](https://ok.com"><script>alert(1)</script>)',
]

describe('安全回归（XSS）', () => {
  it.each(PAYLOADS.map((p, i) => [i + 1, p] as [number, string]))('样本 #%i 只输出安全的标签', (_n, payload) => {
    expectSafe(renderMarkdown(payload))
    expectSafe(renderMarkdown(payload, true))
    expectSafe(renderMarkdown(`**${payload}**`))
    expectSafe(renderMarkdown(`> ${payload}`))
    expectSafe(renderMarkdown(`- ${payload}`))
    expectSafe(renderMarkdown(`| ${payload} | x |\n| --- | --- |\n| y | z |`))
    expectSafe(renderMarkdown('```\n' + payload + '\n```'))
    expectSafe(renderMarkdown('`' + payload + '`'))
  })

  it('全部样本堆在一起也安全', () => {
    expectSafe(renderMarkdown(PAYLOADS.join('\n\n')))
    expectSafe(renderMarkdown(PAYLOADS.join(' ')))
    expectSafe(renderMarkdown(PAYLOADS.map(p => `- ${p}`).join('\n')))
  })

  it('先转义：& < > " 以纯文本显示，实体编码不会被二次解码成标签', () => {
    expect(renderMarkdown('a & b < c > d " e')).toBe('<p>a &amp; b &lt; c &gt; d &quot; e</p>')
    expect(renderMarkdown('&lt;script&gt;')).toBe('<p>&amp;lt;script&amp;gt;</p>')
    expect(renderMarkdown('&#60;script&#62;')).toBe('<p>&amp;#60;script&amp;#62;</p>')
  })

  it('链接只放行 http(s)', () => {
    expect(renderMarkdown('[x](javascript:alert(1))')).toBe('<p>[x](javascript:alert(1))</p>')
    expect(renderMarkdown('[x](ftp://a.com/b)')).toBe('<p>[x](ftp://a.com/b)</p>')
    expect(renderMarkdown('[x](HTTP://OK.COM/PATH)')).toContain('<a href="HTTP://OK.COM/PATH" target="_blank" rel="noopener noreferrer">x</a>')
    expect(renderMarkdown('<javascript:alert(1)>')).toBe('<p>&lt;javascript:alert(1)&gt;</p>')
  })

  it('链接文字里的链接不会再套一层 <a>', () => {
    const html = renderMarkdown('[https://a.com](https://b.com)')
    expect(html.match(/<a /g)).toHaveLength(1)
    expect(html).toContain('>https://a.com</a>')
  })

  it('图片语法不加载图片（按链接显示）', () => {
    const html = renderMarkdown('![封面](https://x.com/a.png)')
    expect(html).not.toContain('<img')
    expect(html).toContain('<a href="https://x.com/a.png" target="_blank" rel="noopener noreferrer">封面</a>')
  })

  it('代码块里的内容原样转义，不解析', () => {
    expect(renderMarkdown('```html\n<script>alert("</code>")</script>\n```'))
      .toBe('<pre><code class="language-html">&lt;script&gt;alert(&quot;&lt;/code&gt;&quot;)&lt;/script&gt;</code></pre>')
  })
})

describe('列表', () => {
  it('条目之间有空行的有序列表不会重新从 1 开始（start 属性）', () => {
    const html = renderMarkdown('1. 第一\n\n2. 第二\n\n3. 第三')
    expect(html.match(/<ol/g)).toHaveLength(1)
    expect(html.match(/<li/g)).toHaveLength(3)
    expect(html.startsWith('<ol start="1">')).toBe(true)
    expectSafe(html)
  })

  it('被段落打断后，后面的列表从它写的编号接着排', () => {
    const html = renderMarkdown('1. 第一\n\n中间一段话\n\n2. 第二')
    expect(html).toContain('<ol start="1">')
    expect(html).toContain('<p>中间一段话</p>')
    expect(html).toContain('<ol start="2"><li><p>第二</p></li></ol>')
  })

  it('每条都写「1.」时交给浏览器顺延编号', () => {
    const html = renderMarkdown('1. a\n1. b\n1. c')
    expect(html.startsWith('<ol start="1">')).toBe(true)
    expect(html).not.toContain('value=')
  })

  it('缩进两个空格的条目嵌套成子列表，而不是被拍平', () => {
    expect(renderMarkdown('- 一级\n  - 二级 A\n  - 二级 B\n- 另一个一级\n  1. 有序二级\n     - 三级\n- 回到一级'))
      .toBe('<ul><li><p>一级</p><ul><li><p>二级 A</p></li><li><p>二级 B</p></li></ul></li>'
        + '<li><p>另一个一级</p><ol start="1"><li><p>有序二级</p><ul><li><p>三级</p></li></ul></li></ol></li>'
        + '<li><p>回到一级</p></li></ul>')
  })

  it('用 Tab 缩进的子列表', () => {
    const html = renderMarkdown('- 一级\n\t- 二级\n\t\t- 三级\n- 一级 2')
    expect(html).toContain('<li><p>一级</p><ul><li><p>二级</p><ul><li><p>三级</p></li></ul></li></ul></li><li><p>一级 2</p></li>')
  })

  it('任务清单渲染成不可点的复选框，不再显示 [ ]', () => {
    const html = renderMarkdown('- [ ] 没做\n- [x] 做了\n* [X] 也做了\n- 普通条目')
    expect(html).toContain('<li class="md-task"><input type="checkbox" disabled><p>没做</p></li>')
    expect(html).toContain('<li class="md-task"><input type="checkbox" disabled checked><p>做了</p></li>')
    expect(html).toContain('<input type="checkbox" disabled checked><p>也做了</p>')
    expect(html).toContain('<li><p>普通条目</p></li>')
    expect(html).not.toContain('[ ]')
    expectSafe(html)
  })

  it('空行之后的缩进段落属于上一条（松散列表）', () => {
    expect(renderMarkdown('1. 第一步\n\n   补充说明。\n\n2. 第二步'))
      .toBe('<ol start="1"><li value="1"><p>第一步</p><p>补充说明。</p></li><li value="2"><p>第二步</p></li></ol>')
  })

  it('空行之后的顶格段落结束列表', () => {
    expect(renderMarkdown('- a\n- b\n\n段落文字')).toBe('<ul><li><p>a</p></li><li><p>b</p></li></ul><p>段落文字</p>')
  })

  it('条目的续行并进同一条', () => {
    expect(renderMarkdown('- 很长的一行\n  在这里换行\n- 下一条')).toBe('<ul><li><p>很长的一行<br>在这里换行</p></li><li><p>下一条</p></li></ul>')
  })

  it('列表里的缩进代码块属于那一条', () => {
    const html = renderMarkdown('1. 示例：\n   ```\n   let a = 1\n   ```\n2. 下一步')
    expect(html).toContain('<li value="1"><p>示例：</p><pre><code>let a = 1</code></pre></li><li value="2"><p>下一步</p></li>')
  })

  it('中文序号 1、 和 （1） 也认', () => {
    expect(renderMarkdown('1、甲\n2、乙')).toContain('<ol start="1"><li value="1"><p>甲</p></li><li value="2"><p>乙</p></li></ol>')
    expect(renderMarkdown('（1）甲\n（2）乙')).toContain('<ol start="1"><li value="1"><p>甲</p></li>')
  })

  it('紧挨着的两组编号各自从自己写的编号开始', () => {
    expect(renderMarkdown('1. 准备\n2. 执行\n\n1. 验证\n2. 完成'))
      .toBe('<ol start="1"><li value="1"><p>准备</p></li><li value="2"><p>执行</p></li></ol>'
        + '<ol start="1"><li value="1"><p>验证</p></li><li value="2"><p>完成</p></li></ol>')
    expect(renderMarkdown('1、准备\n2、执行\n\n（1）细项甲\n（2）细项乙'))
      .toContain('</ol><ol start="1"><li value="1"><p>细项甲</p></li>')
  })

  it('小数点不会被当成有序列表', () => {
    expect(renderMarkdown('3.5 米左右')).toBe('<p>3.5 米左右</p>')
  })
})

describe('行内标记', () => {
  it('行内代码里不解析 Markdown，尖括号照样转义', () => {
    expect(renderMarkdown('`**a** *b* ~~c~~ [d](https://x) <i>|x</i>`'))
      .toBe('<p><code>**a** *b* ~~c~~ [d](https://x) &lt;i&gt;|x&lt;/i&gt;</code></p>')
  })

  it('代码跨度两侧的星号不会伸进代码里', () => {
    expect(renderMarkdown('**a `*b*` c**')).toBe('<p><strong>a <code>*b*</code> c</strong></p>')
    expect(renderMarkdown('看 `a*b*c*` 这段')).toBe('<p>看 <code>a*b*c*</code> 这段</p>')
  })

  it('删除线', () => {
    expect(renderMarkdown('~~作废~~ 有效')).toBe('<p><del>作废</del> 有效</p>')
    expect(renderMarkdown('5~10 分钟')).toBe('<p>5~10 分钟</p>')
  })

  it('粗体、斜体、粗斜体', () => {
    expect(renderMarkdown('**粗体** 和 *斜体* 和 ***both***'))
      .toBe('<p><strong>粗体</strong> 和 <em>斜体</em> 和 <strong><em>both</em></strong></p>')
  })

  it('不是强调的星号和下划线保持原样', () => {
    expect(renderMarkdown('snake_case_name 和 2 * 3 * 4 = 18 与 a * b')).toBe('<p>snake_case_name 和 2 * 3 * 4 = 18 与 a * b</p>')
    expect(renderMarkdown('a_b_c')).toBe('<p>a_b_c</p>')
    expect(renderMarkdown('~波浪号~')).toBe('<p>~波浪号~</p>')
  })

  it('夹在英文 / 数字之间的星号是算式，中文紧贴的星号是斜体', () => {
    expect(renderMarkdown('时间复杂度 O(n*log n)，范围 5~10，2*3*4')).toBe('<p>时间复杂度 O(n*log n)，范围 5~10，2*3*4</p>')
    expect(renderMarkdown('这是*重点*内容，请*注意*')).toBe('<p>这是<em>重点</em>内容，请<em>注意</em></p>')
    expect(renderMarkdown('a *b* c')).toBe('<p>a <em>b</em> c</p>')
  })

  it('裸链接自动变成链接；结尾标点、没配对的右括号、中文标点不算地址', () => {
    const A = 'target="_blank" rel="noopener noreferrer"'
    expect(renderMarkdown('看这里 https://a.com/x?y=1&z=2 ，以及（https://b.com/p_(q)）还有 https://c.com/page.'))
      .toBe('<p>看这里 <a href="https://a.com/x?y=1&amp;z=2" ' + A + '>https://a.com/x?y=1&amp;z=2</a>'
        + ' ，以及（<a href="https://b.com/p_(q)" ' + A + '>https://b.com/p_(q)</a>'
        + '）还有 <a href="https://c.com/page" ' + A + '>https://c.com/page</a>.</p>')
    // https://x.com/a) 里多出来的右括号不属于地址
    expect(renderMarkdown('(见 https://x.com/a)')).toBe('<p>(见 <a href="https://x.com/a" ' + A + '>https://x.com/a</a>)</p>')
  })

  it('裸链接后面直接跟中文', () => {
    expect(renderMarkdown('文档：https://a.com/doc，请阅读'))
      .toContain('<a href="https://a.com/doc" target="_blank" rel="noopener noreferrer">https://a.com/doc</a>，请阅读')
  })

  it('Markdown 链接', () => {
    expect(renderMarkdown('[知南](https://example.com/a?b=1&c=2)'))
      .toBe('<p><a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">知南</a></p>')
    expect(renderMarkdown('[**粗体文字**](https://a.com)')).toContain('<a href="https://a.com" target="_blank" rel="noopener noreferrer"><strong>粗体文字</strong></a>')
  })

  it('反斜杠转义的标记按字面显示', () => {
    expect(renderMarkdown('\\*不是斜体\\*')).toBe('<p>*不是斜体*</p>')
  })

  it('<br> 是唯一放行的原始标签', () => {
    expect(renderMarkdown('第一行<br>第二行<br/>第三行<br />第四行')).toBe('<p>第一行<br>第二行<br>第三行<br>第四行</p>')
    expect(renderMarkdown('<b>粗</b>')).toBe('<p>&lt;b&gt;粗&lt;/b&gt;</p>')
  })
})

describe('块级结构', () => {
  it('标题分级：不同级别带不同的 class', () => {
    const html = renderMarkdown('# 一\n## 二\n### 三\n#### 四')
    expect(html).toBe('<div class="md-h md-h1">一</div><div class="md-h md-h2">二</div><div class="md-h md-h3">三</div><div class="md-h md-h4">四</div>')
    expect(renderMarkdown('#标题（没有空格）')).toBe('<div class="md-h md-h1">标题（没有空格）</div>')
    expect(renderMarkdown('## 问题 ##')).toBe('<div class="md-h md-h2">问题</div>')
    expect(renderMarkdown('# C# 笔记')).toBe('<div class="md-h md-h1">C# 笔记</div>')
  })

  it('段落里的换行保留', () => {
    expect(renderMarkdown('已记录 ✅「作业」\n截止：周五 22:00')).toBe('<p>已记录 ✅「作业」<br>截止：周五 22:00</p>')
  })

  it('表格：竖线在行内代码里不切列，\\| 转义，支持对齐', () => {
    const html = renderMarkdown('| 命令 | 含义 |\n| :--- | :-: |\n| `a \\| b` | 用 \\| 转义 |\n| `x | y` | 代码里的竖线 |')
    expect(html.startsWith('<table><thead><tr><th class="md-al-l">命令</th><th class="md-al-c">含义</th></tr></thead><tbody>')).toBe(true)
    expect(html).toContain('<tr><td class="md-al-l"><code>a \\| b</code></td><td class="md-al-c">用 | 转义</td></tr>')
    expect(html).toContain('<td class="md-al-l"><code>x | y</code></td><td class="md-al-c">代码里的竖线</td>')
    expect(html.match(/<tr>/g)).toHaveLength(3)
  })

  it('表格列数不够时补齐', () => {
    const html = renderMarkdown('| a | b | c |\n|---|---|---|\n| 1 |')
    expect(html).toContain('<tr><td>1</td><td></td><td></td></tr>')
  })

  it('引用', () => {
    expect(renderMarkdown('> 引用第一行\n> 第二行\n\n后面')).toBe('<blockquote class="md-q"><p>引用第一行<br>第二行</p></blockquote><p>后面</p>')
  })

  it('分割线', () => {
    expect(renderMarkdown('a\n\n---\n\nb')).toBe('<p>a</p><hr class="md-hr"><p>b</p>')
    expect(renderMarkdown('- a\n\n***')).toBe('<ul><li><p>a</p></li></ul><hr class="md-hr">')
  })

  it('代码块带语言', () => {
    expect(renderMarkdown('```js\nif (a < b) { alert("x") }\n```'))
      .toBe('<pre><code class="language-js">if (a &lt; b) { alert(&quot;x&quot;) }</code></pre>')
    expect(renderMarkdown('```<script>\ncode\n```')).not.toContain('language-')
  })

  it('空输入', () => {
    expect(renderMarkdown('')).toBe('')
    expect(renderMarkdown('\n\n')).toBe('')
  })
})

describe('流式输出', () => {
  it('光标插在最后一段的末尾', () => {
    expect(renderMarkdown('你好', true)).toBe('<p>你好<span class="md-caret"></span></p>')
    expect(renderMarkdown('## 标题', true)).toBe('<div class="md-h md-h2">标题<span class="md-caret"></span></div>')
    expect(renderMarkdown('| a |\n|---|\n| x', true)).toContain('<td>x<span class="md-caret"></span></td>')
  })

  it('嵌套列表里光标插到最里面那一层', () => {
    expect(renderMarkdown('- a\n  - b', true)).toContain('<li><p>b<span class="md-caret"></span></p></li></ul></li></ul>')
  })

  it('没写完的粗体先按粗体显示（不再先闪一下星号）', () => {
    expect(renderMarkdown('**还没写完', true)).toBe('<p><strong>还没写完<span class="md-caret"></span></strong></p>')
    expect(renderMarkdown('**还没写完', false)).toBe('<p>**还没写完</p>')
  })

  it('没闭合的代码块照常显示已有内容', () => {
    expect(renderMarkdown('```\nabc', true)).toBe('<pre><code>abc<span class="md-caret"></span></code></pre>')
    expect(renderMarkdown('```\nabc', false)).toBe('<pre><code>abc</code></pre>')
  })

  it('只在最后一行放宽未闭合的定界符', () => {
    expect(renderMarkdown('**没闭合\n\n正常 **粗体**', true)).toBe('<p>**没闭合</p><p>正常 <strong>粗体<span class="md-caret"></span></strong></p>')
    expect(renderMarkdown('`代码` 没闭合 **粗', true)).toBe('<p><code>代码</code> 没闭合 <strong>粗<span class="md-caret"></span></strong></p>')
  })
})
