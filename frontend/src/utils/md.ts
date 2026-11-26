/**
 * 把模型回复里的 Markdown 渲染成安全的 HTML。
 *
 * 安全做法（自上而下、两遍）：
 *   1. 块级结构按「原文」识别（引用的 >、列表的 - 这些标记不能先被转义掉）；
 *   2. 行内先切词（代码跨度 / 粗体 / 链接 / 裸链接 …），只有「纯文本叶子」在输出时才做 HTML 转义。
 * 所以输出里只可能出现这里自己生成的标签，模型输出中的 <script>、<img onerror=…> 等一律变成纯文本；
 * 链接只放行 http(s) 地址（javascript: / data: 一律按普通文字显示）；不渲染任何原始 HTML（<br> 例外）。
 *
 * 支持的范围按模型实际会输出的内容来：粗体、斜体、删除线、行内代码、代码块、标题、有序/无序列表
 * （可嵌套、条目之间可空行、任务清单）、表格、引用、分割线、链接、裸链接。
 * 流式输出时每次拿到新内容整体重渲染（文本很短，开销可以忽略）。
 */

// ───────── 转义 ─────────
/** 文本节点用 */
const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
/** 属性值用（多转义一个单引号） */
const escAttr = (s: string) => esc(s).replace(/'/g, '&#39;')

/** 只有 http(s) 地址能成为链接：不能有空白、尖括号、引号、反斜杠和控制字符 */
const SAFE_URL = /^https?:\/\/[^\s<>"'`\\\u0000-\u0020\u007f]+$/i
const safeUrl = (u: string) => SAFE_URL.test(u || '')

// ───────── 行内 ─────────
type InlineNode =
  | { t: 'text'; s: string }
  | { t: 'br' }
  | { t: 'code'; s: string }
  | { t: 'strong'; c: InlineNode[] }
  | { t: 'em'; c: InlineNode[] }
  | { t: 'del'; c: InlineNode[] }
  | { t: 'link'; href: string; c: InlineNode[] }
  | { t: 'url'; href: string }

/** 反斜杠可以转义的字符（转义之后按字面显示，不再当 Markdown 标记） */
const ESCAPABLE = new Set('\\`*_{}[]()#+-.!>|~<>')

const isSpace = (c: string) => c === ' ' || c === '\t' || c === '\n' || c === '\u00a0' || c === '\u3000'
const isWord = (c: string) => /[A-Za-z0-9\u00a0-\uffff]/.test(c)       // 字母数字和全部中日韩字符都算「单词」

/**
 * 从 from 开始找与定界符配对的「右侧定界符」。
 * size = 1 找斜体，size = 2 找粗体 / 删除线；中间的代码跨度整体跳过。
 * openEnded：流式输出时最后一个定界符可能还没写完，这时按「写到行尾为止」处理（避免先闪一下星号再变粗）。
 */
function findCloser(src: string, from: number, ch: string, size: number, openEnded: boolean):
  { at: number; end: number } | null {
  const n = src.length
  let k = from
  while (k < n) {
    if (src[k] === '\\') { k += 2; continue }
    if (src[k] === '`') {
      let e = k
      while (e < n && src[e] === '`') e++
      const run = e - k
      let close = -1
      for (let q = e; q <= n - run;) {
        if (src[q] === '`') {
          let f = q
          while (f < n && src[f] === '`') f++
          if (f - q === run) { close = q; break }
          q = f
        } else q++
      }
      k = close >= 0 ? close + run : e
      continue
    }
    if (src[k] !== ch) { k++; continue }
    if (k > 0 && src[k - 1] === ch) { k++; continue }       // 定界符串的中间：等走到串首再判断
    let e = k
    while (e < n && src[e] === ch) e++
    // 串比要找的长时取它的后半段（***x*** 的后半段 ** 当粗体的闭合，多出来的 * 留给里面的斜体）
    const at = Math.max(k, e - size)
    if (e - at === size) {
      const prev = src[at - 1]
      const next = src[e]
      // 右侧定界符：前面不能是空白；
      //  - 下划线后面不能紧跟字母数字（snake_case_name 不是斜体）；
      //  - 单个星号后面不能紧跟英文字母数字（2*3*4 是算式；中文没有空格，*重点*内容 照常算）
      const tightAfter = next !== undefined
        && (ch === '_' ? isWord(next) : ch === '*' && size === 1 && /[A-Za-z0-9]/.test(next))
      if (prev !== undefined && !isSpace(prev) && !tightAfter) {
        return { at, end: e }
      }
    }
    k = e
  }
  if (openEnded && n > from) return { at: n, end: n }
  return null
}

/** 找到行内代码的闭合反引号串（长度必须相同），返回 [起始位置, 结束位置)；找不到返回 null */
function findCodeClose(src: string, from: number, size: number): [number, number] | null {
  const n = src.length
  for (let k = from; k <= n - size;) {
    if (src[k] !== '`') { k++; continue }
    let e = k
    while (e < n && src[e] === '`') e++
    if (e - k === size) return [k, e]
    k = e
  }
  return null
}

/** [文字](https://…)：文字里允许嵌套方括号，地址里允许成对括号；不是 http(s) 地址就当普通文字 */
function matchLink(src: string, from: number): { text: string; href: string; end: number } | null {
  const n = src.length
  let depth = 1, k = from + 1
  while (k < n && depth > 0) {
    const c = src[k]
    if (c === '\\') { k += 2; continue }
    if (c === '[') depth++
    else if (c === ']') depth--
    k++
  }
  if (depth !== 0 || src[k] !== '(') return null
  let p = k + 1, d = 1
  while (p < n && d > 0) {
    if (src[p] === '\\') { p += 2; continue }
    if (src[p] === '(') d++
    else if (src[p] === ')') d--
    p++
  }
  if (d !== 0) return null
  let href = src.slice(k + 1, p - 1).trim()
  const titled = href.match(/^(https?:\/\/\S+)\s+"[^"]*"$/i)      // 可选标题：https://x.com "标题"
  if (titled) href = titled[1]
  if (!safeUrl(href)) return null
  return { text: src.slice(from + 1, k - 1), href, end: p }
}

const URL_STOP = /[\s<>"'`\\\u0000-\u001f\u007f（）【】《》〈〉「」『』，。；：！？、]/

/** 裸链接到哪里结束：空白、引号、尖括号和中文标点都算结束；结尾的标点和没配对的右括号不算地址的一部分 */
function urlEnd(src: string, from: number): number {
  let k = from
  while (k < src.length && !URL_STOP.test(src[k])) k++
  let end = k
  const count = (s: string, c: string) => s.split(c).length - 1
  while (end > from) {
    const c = src[end - 1]
    if (/[.,;:!?。，；：！？]/.test(c)) { end--; continue }
    if (/[)\]}]/.test(c)) {
      const open = c === ')' ? '(' : c === ']' ? '[' : '{'
      const body = src.slice(from, end)
      if (count(body, open) < count(body, c)) { end--; continue }
    }
    break
  }
  return end
}

/**
 * 行内切词。noLink = true 时不再生成链接（链接文字里不能再套链接）。
 * openEnded = true 表示这是流式输出中还没写完的最后一行。
 */
function parseInline(src: string, noLink: boolean, openEnded: boolean): InlineNode[] {
  const out: InlineNode[] = []
  let buf = ''
  let i = 0
  const n = src.length
  const flush = () => { if (buf) { out.push({ t: 'text', s: buf }); buf = '' } }

  while (i < n) {
    const ch = src[i]

    // 反斜杠转义
    if (ch === '\\' && i + 1 < n && ESCAPABLE.has(src[i + 1])) { buf += src[i + 1]; i += 2; continue }

    // 行内代码：内容原样显示，不再解析任何 Markdown
    if (ch === '`') {
      let j = i
      while (j < n && src[j] === '`') j++
      const size = j - i
      const close = findCodeClose(src, j, size)
        // 流式输出时代码跨度可能还没写完：后面再没有反引号，就按「写到行尾」处理
        ?? (openEnded && !src.slice(j).includes('`') ? [n, n] as [number, number] : null)
      if (close) {
        let code = src.slice(j, close[0]).replace(/\n/g, ' ')
        if (code.length > 2 && code[0] === ' ' && code[code.length - 1] === ' ') code = code.slice(1, -1)
        flush(); out.push({ t: 'code', s: code }); i = close[1]; continue
      }
      buf += src.slice(i, j); i = j; continue
    }

    // 唯一放行的原始标签：<br>（模型常用它表示换行）
    if (ch === '<' && /^<br\s*\/?>/i.test(src.slice(i, i + 6))) {
      const len = /^<br\s*\/?>/i.exec(src.slice(i, i + 6))![0].length
      flush(); out.push({ t: 'br' }); i += len; continue
    }

    // 粗体 / 斜体 / 删除线
    if (ch === '*' || ch === '_' || ch === '~') {
      let r = 0
      while (src[i + r] === ch) r++
      const after = src[i + r]
      const before = i > 0 ? src[i - 1] : ''
      // 左侧定界符：后面不能是空白；下划线前面不能是字母数字；
      // 单个 * 前面不能是英文字母数字（2*3*4、n*log n 是算式不是斜体；中文没有空格，*重点*内容 照常算）
      const gluedWord = r === 1 && ch === '*' && /[A-Za-z0-9]/.test(before)
      const canOpen = after !== undefined && !isSpace(after) && !gluedWord && (ch !== '_' || !isWord(before))
      // 连续两个以上：取前两个当粗体 / 删除线的定界符（多出来的交给里面一层，***x*** → 粗体套斜体）
      if (canOpen && r >= 2) {
        const found = findCloser(src, i + 2, ch, 2, openEnded)
        if (found) {
          flush()
          out.push({ t: ch === '~' ? 'del' : 'strong', c: parseInline(src.slice(i + 2, found.at), noLink, false) })
          i = found.end
          continue
        }
      }
      if (canOpen && r === 1 && ch !== '~') {
        const found = findCloser(src, i + 1, ch, 1, openEnded)
        if (found && src.slice(i + 1, found.at).trim()) {
          flush()
          out.push({ t: 'em', c: parseInline(src.slice(i + 1, found.at), noLink, false) })
          i = found.end
          continue
        }
      }
      buf += ch
      i++
      continue
    }

    // 链接 [文字](地址)；![替代文字](地址) 不加载图片，按链接显示
    if (ch === '!' && src[i + 1] === '[' && !noLink) {
      const ln = matchLink(src, i + 1)
      if (ln) { flush(); out.push({ t: 'link', href: ln.href, c: parseInline(ln.text, true, false) }); i = ln.end; continue }
    }
    if (ch === '[' && !noLink) {
      const ln = matchLink(src, i)
      if (ln) { flush(); out.push({ t: 'link', href: ln.href, c: parseInline(ln.text, true, false) }); i = ln.end; continue }
    }

    // 裸链接
    if ((ch === 'h' || ch === 'H') && !noLink && !/[A-Za-z0-9/._~#]/.test(src[i - 1] || '')
        && /^https?:\/\//i.test(src.slice(i, i + 8))) {
      const end = urlEnd(src, i)
      const href = src.slice(i, end)
      if (safeUrl(href)) { flush(); out.push({ t: 'url', href }); i = end; continue }
    }

    buf += ch
    i++
  }
  flush()
  return out
}

function serialize(nodes: InlineNode[]): string {
  let html = ''
  for (const nd of nodes) {
    switch (nd.t) {
      case 'text': html += esc(nd.s); break
      case 'br': html += '<br>'; break
      case 'code': html += `<code>${esc(nd.s)}</code>`; break
      case 'strong': html += `<strong>${serialize(nd.c)}</strong>`; break
      case 'em': html += `<em>${serialize(nd.c)}</em>`; break
      case 'del': html += `<del>${serialize(nd.c)}</del>`; break
      case 'link':
        html += safeUrl(nd.href)
          ? `<a href="${escAttr(nd.href)}" target="_blank" rel="noopener noreferrer">${serialize(nd.c)}</a>`
          : esc(nd.c.filter(x => x.t === 'text').map(x => (x as any).s).join(''))
        break
      case 'url':
        html += safeUrl(nd.href)
          ? `<a href="${escAttr(nd.href)}" target="_blank" rel="noopener noreferrer">${esc(nd.href)}</a>`
          : esc(nd.href)
        break
    }
  }
  return html
}

const inlineLine = (line: string, openEnded: boolean) => serialize(parseInline(line, false, openEnded))

// ───────── 块级 ─────────
interface ListBlock { kind: 'list'; ordered: boolean; items: ListItem[] }
interface ListItem { lines: string[]; num: number; task: boolean; checked: boolean; children: Block[] }
type Block =
  | { kind: 'p'; lines: string[] }
  | { kind: 'h'; level: number; text: string }
  | { kind: 'code'; lang: string; lines: string[] }
  | { kind: 'quote'; children: Block[] }
  | { kind: 'hr' }
  | { kind: 'table'; head: string[]; align: string[]; rows: string[][] }
  | ListBlock

const FENCE_RE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/
const HEADING_RE = /^ {0,3}(#{1,6})(?:[ \t]+|(?=[\u4e00-\u9fff]))(.*?)(?:[ \t]+#+)?[ \t]*$/
const RULE_RE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/
const QUOTE_RE = /^ {0,3}>/
const BULLET_RE = /^[ \t]*([-*+•])[ \t]+(.*)$/
const ORDERED_RE = /^[ \t]*(?:(\d{1,9})(?:[.)][ \t]+|[.)]$|、[ \t]*)|[（(](\d{1,9})[）)])[ \t]*(.*)$/
const TASK_RE = /^\[([ xX])\](?:[ \t]+(.*))?$/

const indentOf = (line: string) => {
  let n = 0
  for (const ch of line) {
    if (ch === ' ') n++
    else if (ch === '\t') n += 4 - (n % 4)
    else break
  }
  return n
}

function dedent(l: string, pad: number): string {
  let col = 0, k = 0
  while (k < l.length && col < pad) {
    if (l[k] === ' ') col++
    else if (l[k] === '\t') col += 4 - (col % 4)
    else break
    k++
  }
  return col > pad ? ' '.repeat(col - pad) + l.slice(k) : l.slice(k)
}

function matchItem(line: string): { indent: number; ordered: boolean; num: number; text: string } | null {
  const b = BULLET_RE.exec(line)
  if (b) return { indent: indentOf(line), ordered: false, num: 0, text: b[2] }
  const o = ORDERED_RE.exec(line)
  if (o) return { indent: indentOf(line), ordered: true, num: Number(o[1] || o[2]), text: o[3] || '' }
  return null
}

/**
 * 按竖线切单元格：只切「没被反斜杠转义、且不在行内代码里」的竖线。
 * 行首 / 行尾作为边框的竖线不算一格。
 */
function splitCells(line: string): string[] {
  const cells: string[] = []
  let cur = ''
  let tick = 0
  for (let k = 0; k < line.length; k++) {
    const c = line[k]
    if (c === '\\' && line[k + 1] === '|') { cur += '\\|'; k++; continue }
    if (c === '`') {
      let e = k
      while (line[e] === '`') e++
      const run = e - k
      if (tick === 0) tick = run
      else if (run === tick) tick = 0
      cur += line.slice(k, e)
      k = e - 1
      continue
    }
    if (c === '|' && tick === 0) { cells.push(cur); cur = ''; continue }
    cur += c
  }
  cells.push(cur)
  if (cells.length > 1 && !cells[0].trim()) cells.shift()
  if (cells.length > 1 && !cells[cells.length - 1].trim()) cells.pop()
  return cells.map(c => c.trim())
}

const isTableHead = (line: string, next?: string) => {
  if (next === undefined || !line.includes('|') || !next.includes('|')) return false
  const delims = splitCells(next)
  return delims.length > 0 && delims.every(d => /^:?-+:?$/.test(d))
}

const isFence = (line: string) => FENCE_RE.test(line)
const isBlockStart = (line: string, next?: string) =>
  isFence(line) || HEADING_RE.test(line) || RULE_RE.test(line) || QUOTE_RE.test(line)
  || isTableHead(line, next) || (!!matchItem(line) && indentOf(line) <= 3)

/** 从第 i 行（非空行）开始解析一个块，返回 [块, 下一个下标] */
function parseOne(lines: string[], i: number): [Block, number] {
  const line = lines[i]
  const n = lines.length

  const fence = FENCE_RE.exec(line)
  if (fence) {
    const mark = fence[1][0]
    const closeRe = mark === '`' ? /^ {0,3}`{3,}[ \t]*$/ : /^ {0,3}~{3,}[ \t]*$/
    const buf: string[] = []
    const pad = indentOf(line)            // 围栏缩进了多少，代码内容就相应去掉多少
    i++
    while (i < n && !closeRe.test(lines[i])) { buf.push(dedent(lines[i], pad)); i++ }
    i++                                   // 跳过结束围栏（流式输出时可能还没出现：到末尾为止）
    const lang = /^[\w+#.-]+$/.test(fence[2]) ? fence[2] : ''
    return [{ kind: 'code', lang, lines: buf }, i]
  }

  if (isTableHead(line, lines[i + 1])) {
    const head = splitCells(line)
    const align = splitCells(lines[i + 1]).map(d => (d.startsWith(':') && d.endsWith(':')) ? 'c' : d.endsWith(':') ? 'r' : d.startsWith(':') ? 'l' : '')
    i += 2
    const rows: string[][] = []
    while (i < n && lines[i].trim() && lines[i].includes('|')) {
      const cells = splitCells(lines[i]).slice(0, head.length)
      while (cells.length < head.length) cells.push('')
      rows.push(cells)
      i++
    }
    return [{ kind: 'table', head, align, rows }, i]
  }

  const heading = HEADING_RE.exec(line)
  if (heading) return [{ kind: 'h', level: heading[1].length, text: heading[2].trim() }, i + 1]

  if (RULE_RE.test(line)) return [{ kind: 'hr' }, i + 1]

  if (matchItem(line)) return parseList(lines, i)

  if (QUOTE_RE.test(line)) {
    const inner: string[] = []
    while (i < n && QUOTE_RE.test(lines[i])) { inner.push(lines[i].replace(/^ {0,3}>[ \t]?/, '')); i++ }
    return [{ kind: 'quote', children: parseBlocks(inner) }, i]
  }

  // 普通段落：连续的文本行合并，遇到下一个块级结构就停
  const buf: string[] = [line]
  i++
  while (i < n && lines[i].trim() && !isBlockStart(lines[i], lines[i + 1])) { buf.push(lines[i]); i++ }
  return [{ kind: 'p', lines: buf }, i]
}

function parseBlocks(lines: string[]): Block[] {
  const out: Block[] = []
  let i = 0
  while (i < lines.length) {
    if (!lines[i].trim()) { i++; continue }
    const [block, next] = parseOne(lines, i)
    out.push(block)
    i = next
  }
  return out
}

/**
 * 解析一个列表。用「缩进栈」处理嵌套：条目比上一层深就挂到上一条下面，同深就是同级，更浅就退回上层。
 * 条目之间可以有空行（松散列表）；空行后面如果是不缩进的段落，列表到此为止。
 */
function parseList(lines: string[], i: number): [ListBlock, number] {
  const n = lines.length
  const rootItem = matchItem(lines[i])!
  const root: ListBlock = { kind: 'list', ordered: rootItem.ordered, items: [] }
  const stack: { indent: number; list: ListBlock }[] = [{ indent: rootItem.indent, list: root }]
  let lastItem: ListItem | null = null
  let afterBlank = false

  while (i < n) {
    const line = lines[i]
    const top = stack[stack.length - 1]

    if (!line.trim()) {
      // 空行：看下一个非空行还属不属于这个列表
      let j = i
      while (j < n && !lines[j].trim()) j++
      if (j >= n) break
      const it = matchItem(lines[j])
      if (it && it.indent >= rootItem.indent) {
        // 空行之后编号没有顺延（比如紧挨着的两组 1. 2.）：那是另一个列表
        const nums = root.items.map(x => x.num)
        const last = nums[nums.length - 1]
        const explicit = nums.length >= 2 && nums[1] !== nums[0]
        const restarts = stack.length === 1 && root.ordered && it.ordered && it.indent === rootItem.indent
          && nums.length >= 2 && it.num !== (explicit ? last + 1 : last)
        if (restarts) break
        afterBlank = true; i = j; continue
      }
      if (!it && lastItem && indentOf(lines[j]) > top.indent && !HEADING_RE.test(lines[j]) && !RULE_RE.test(lines[j])) {
        afterBlank = true; i = j; continue        // 缩进的补充段落 / 代码块，属于最后一条
      }
      break
    }

    const it = matchItem(line)
    if (it) {
      if (it.indent < rootItem.indent) break
      let t = stack[stack.length - 1]
      while (it.indent < t.indent) { stack.pop(); t = stack[stack.length - 1] }
      if (it.indent === t.indent) {
        if (it.ordered === t.list.ordered) {
          // 同级
        } else if (stack.length === 1) {
          break                                     // 最外层换了列表类型：另起一个列表
        } else {
          const parent = stack[stack.length - 2].list.items[stack[stack.length - 2].list.items.length - 1]
          const sibling: ListBlock = { kind: 'list', ordered: it.ordered, items: [] }
          parent.children.push(sibling)
          stack[stack.length - 1] = { indent: it.indent, list: sibling }
        }
      } else {
        const parentList = stack[stack.length - 1].list
        const parent = parentList.items[parentList.items.length - 1]
        const child: ListBlock = { kind: 'list', ordered: it.ordered, items: [] }
        parent.children.push(child)
        stack.push({ indent: it.indent, list: child })
      }
      const task = TASK_RE.exec(it.text)
      const item: ListItem = {
        lines: [task ? (task[2] || '') : it.text], num: it.num,
        task: !!task, checked: !!task && task[1] !== ' ', children: [],
      }
      stack[stack.length - 1].list.items.push(item)
      lastItem = item
      afterBlank = false
      i++
      continue
    }

    // 非列表行
    if (!lastItem) break
    const ind = indentOf(line)
    if (afterBlank && ind <= top.indent) break          // 空行后面顶格的段落：列表结束
    if (isFence(line) || QUOTE_RE.test(line)) {
      if (ind <= top.indent) break                     // 顶格的代码块 / 引用：列表结束
      const [block, next] = parseOne(lines, i)         // 缩进的代码块 / 引用：属于最后一条
      lastItem.children.push(block)
      i = next
      continue
    }
    if (HEADING_RE.test(line) || RULE_RE.test(line) || isTableHead(line, lines[i + 1])) break
    if (!afterBlank) {
      lastItem.lines.push(line.trim())                  // 紧跟的文本行：这一条的续行
      i++
      continue
    }
    const buf: string[] = [line.trim()]                 // 空行之后的缩进段落：这一条的补充说明
    i++
    while (i < n && lines[i].trim() && !matchItem(lines[i]) && !isBlockStart(lines[i], lines[i + 1])) { buf.push(lines[i].trim()); i++ }
    lastItem.children.push({ kind: 'p', lines: buf })
  }
  return [root, i]
}

// ───────── 输出 ─────────
interface Ctx { tail: string | null }       // tail：流式输出中最后一行的内容（没写完的定界符按行尾补齐）

function renderBlock(b: Block, ctx: Ctx): string {
  switch (b.kind) {
    case 'p':
      return `<p>${b.lines.map(l => inlineLine(l, l === ctx.tail)).join('<br>')}</p>`
    case 'h':
      return `<div class="md-h md-h${b.level}">${inlineLine(b.text, b.text === ctx.tail)}</div>`
    case 'code':
      return `<pre><code${b.lang ? ` class="language-${escAttr(b.lang)}"` : ''}>${esc(b.lines.join('\n'))}</code></pre>`
    case 'quote':
      return `<blockquote class="md-q">${b.children.map(c => renderBlock(c, ctx)).join('')}</blockquote>`
    case 'hr':
      return '<hr class="md-hr">'
    case 'table': {
      const th = b.head.map((c, k) => `<th${b.align[k] ? ` class="md-al-${b.align[k]}"` : ''}>${inlineLine(c, false)}</th>`).join('')
      const trs = b.rows.map(r => '<tr>' + r.map((c, k) =>
        `<td${b.align[k] ? ` class="md-al-${b.align[k]}"` : ''}>${inlineLine(c, k === r.length - 1 && c === ctx.tail)}</td>`).join('') + '</tr>').join('')
      return `<table><thead><tr>${th}</tr></thead><tbody>${trs}</tbody></table>`
    }
    case 'list': {
      const tag = b.ordered ? 'ol' : 'ul'
      // 编号：模型习惯每条都写「1.」→ 交给浏览器顺延；写的是 1. 2. 3. → 按它写的数字显示（value）
      const explicit = b.items.length >= 2 && b.items[1].num !== b.items[0].num
      const items = b.items.map(it => {
        const open = it.lines.length > 0 && it.lines[it.lines.length - 1] === ctx.tail
        const text = `<p>${it.lines.map((l, k) => inlineLine(l, open && k === it.lines.length - 1)).join('<br>')}</p>`
        const task = it.task ? `<input type="checkbox" disabled${it.checked ? ' checked' : ''}>` : ''
        const value = b.ordered && explicit ? ` value="${it.num}"` : ''
        return `<li${value}${it.task ? ' class="md-task"' : ''}>${task}${text}${it.children.map(c => renderBlock(c, ctx)).join('')}</li>`
      }).join('')
      return `<${tag}${b.ordered ? ` start="${b.items[0]?.num || 1}"` : ''}>${items}</${tag}>`
    }
  }
}

/** 把光标插到最后一个「行内容器」的末尾（列表要插到最里面那一层） */
function insertCaret(html: string): string {
  const caret = '<span class="md-caret"></span>'
  const last = html.length ? html : '<p></p>'
  const m = /(?:<\/[a-z0-9]+>)+$/.exec(last)
  if (!m) return last + caret
  return last.slice(0, m.index) + caret + last.slice(m.index)
}

/**
 * @param withCaret 流式输出进行中时，在末尾加一个闪烁光标（最后一行没写完的标记按行尾补齐）
 */
export function renderMarkdown(src: string, withCaret = false): string {
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n')
  const blocks = parseBlocks(lines)
  if (!withCaret) return blocks.map(b => renderBlock(b, { tail: null })).join('')
  // 流式：只对「最后一行」放宽未闭合的定界符
  let tail: string | null = null
  for (let k = lines.length - 1; k >= 0; k--) {
    if (lines[k].trim()) { tail = lines[k]; break }
  }
  return insertCaret(blocks.map(b => renderBlock(b, { tail })).join(''))
}
