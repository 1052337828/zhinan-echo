<script setup lang="ts">
/**
 * 统一 Markdown 排版预览器：
 *  - 使用经过 93 条 XSS 回归测试的 renderMarkdown() 渲染安全 HTML；
 *  - 支持「排版预览 / 源码」一键切换、自动提取标题大纲跳转、一键复制全文；
 *  - 5 套主题（含暗色）自动适配。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { renderMarkdown } from '../utils/md'
import { copyText } from './viewUtils'

const props = withDefaults(defineProps<{
  content: string
  height?: string
  truncated?: boolean
}>(), {
  height: '70vh',
  truncated: false,
})

const mode = ref<'rendered' | 'source'>('rendered')
const showToc = ref(false)
const bodyRef = ref<HTMLElement | null>(null)
const toc = ref<Array<{ level: number; text: string; idx: number }>>([])

const renderedHtml = computed(() => renderMarkdown(props.content || '', false))

function rebuildToc() {
  nextTick(() => {
    const el = bodyRef.value
    if (!el || mode.value !== 'rendered') { toc.value = []; return }
    const nodes = Array.from(el.querySelectorAll('.md-h1, .md-h2, .md-h3')) as HTMLElement[]
    toc.value = nodes
      .map((node, idx) => {
        const level = node.classList.contains('md-h1') ? 1 : node.classList.contains('md-h2') ? 2 : 3
        return { level, text: (node.textContent || '').trim(), idx }
      })
      .filter(it => it.text)
  })
}

watch([renderedHtml, mode], rebuildToc, { immediate: true })

function jumpToHeading(idx: number) {
  const el = bodyRef.value
  if (!el) return
  const nodes = el.querySelectorAll('.md-h1, .md-h2, .md-h3')
  const target = nodes[idx] as HTMLElement | undefined
  if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

async function copyAll() {
  const ok = await copyText(props.content || '')
  if (ok) ElMessage.success('已复制全文')
  else ElMessage.warning('复制失败，请手动选中复制')
}
</script>

<template>
  <div class="md-viewer" :style="{ '--mv-height': height }">
    <div class="mv-bar">
      <div class="mv-tabs" role="tablist">
        <button type="button" class="mv-tab" :class="{ on: mode === 'rendered' }" @click="mode = 'rendered'">
          排版预览
        </button>
        <button type="button" class="mv-tab" :class="{ on: mode === 'source' }" @click="mode = 'source'">
          源码
        </button>
      </div>
      <div class="mv-grow"></div>
      <button
        v-if="mode === 'rendered' && toc.length >= 2"
        type="button"
        class="mv-btn"
        :class="{ on: showToc }"
        @click="showToc = !showToc"
      >
        <el-icon :size="13"><List /></el-icon>
        <span>目录 ({{ toc.length }})</span>
      </button>
      <button type="button" class="mv-btn" @click="copyAll">
        <el-icon :size="13"><CopyDocument /></el-icon>
        <span>复制</span>
      </button>
    </div>

    <div v-if="showToc && mode === 'rendered' && toc.length >= 2" class="mv-toc">
      <button
        v-for="item in toc"
        :key="item.idx"
        type="button"
        class="mv-toc-item"
        :class="`lv-${item.level}`"
        @click="jumpToHeading(item.idx)"
      >
        {{ item.text }}
      </button>
    </div>

    <div class="mv-scroll">
      <div v-if="mode === 'rendered'" ref="bodyRef" class="mv-prose" v-html="renderedHtml"></div>
      <pre v-else class="mv-source">{{ content }}</pre>
      <div v-if="truncated" class="mv-more">内容较长，仅展示前段；完整内容请下载原文件查看。</div>
    </div>
  </div>
</template>

<style scoped>
.md-viewer {
  width: 100%;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--line-1);
  border-radius: var(--r-md);
  background: var(--white);
  overflow: hidden;
}
.mv-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 12px;
  background: var(--fx-surface-2, var(--brand-7));
  border-bottom: 1px solid var(--line-1);
}
.mv-tabs {
  display: inline-flex;
  padding: 2px;
  border-radius: 7px;
  background: var(--white);
  border: 1px solid var(--line-1);
}
.mv-tab {
  padding: 3px 10px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s, color 0.15s;
}
.mv-tab.on {
  background: var(--brand);
  color: #FFFFFF;
}
.mv-grow { flex: 1; }
.mv-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 9px;
  border-radius: 6px;
  border: 1px solid var(--line-1);
  background: var(--white);
  color: var(--ink-2);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.15s, color 0.15s, background-color 0.15s;
}
.mv-btn:hover, .mv-btn.on {
  border-color: var(--brand-3);
  color: var(--brand);
  background: var(--brand-6);
}

.mv-toc {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  padding: 10px 14px;
  background: var(--fx-surface-2, var(--brand-7));
  border-bottom: 1px solid var(--line-1);
  max-height: 140px;
  overflow-y: auto;
}
.mv-toc-item {
  border: none;
  background: transparent;
  padding: 2px 6px;
  border-radius: 5px;
  font: inherit;
  font-size: 12px;
  color: var(--ink-2);
  cursor: pointer;
  text-align: left;
  transition: background-color 0.15s, color 0.15s;
}
.mv-toc-item:hover { background: var(--brand-6); color: var(--brand); }
.mv-toc-item.lv-1 { font-weight: 700; color: var(--ink-1); }
.mv-toc-item.lv-3 { color: var(--ink-3); }

.mv-scroll {
  max-height: var(--mv-height, 70vh);
  min-height: 240px;
  overflow-y: auto;
  padding: 22px 26px;
}

/* 学术笔记排版 */
.mv-prose {
  color: var(--ink-1);
  font-size: 14.5px;
  line-height: 1.85;
  word-break: break-word;
}
.mv-prose :deep(.md-h) {
  color: var(--ink-1);
  font-weight: 700;
  line-height: 1.4;
  margin: 22px 0 10px;
  scroll-margin-top: 12px;
}
.mv-prose :deep(.md-h:first-child) { margin-top: 0; }
.mv-prose :deep(.md-h1) {
  font-size: 21px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line-1);
}
.mv-prose :deep(.md-h2) {
  font-size: 17px;
  padding-bottom: 4px;
  border-bottom: 1px dashed var(--line-1);
}
.mv-prose :deep(.md-h3) { font-size: 15px; }
.mv-prose :deep(.md-h4), .mv-prose :deep(.md-h5), .mv-prose :deep(.md-h6) { font-size: 14px; color: var(--ink-2); }
.mv-prose :deep(p) { margin: 8px 0; }
.mv-prose :deep(strong) { font-weight: 700; color: var(--ink-1); }
.mv-prose :deep(em) { font-style: italic; }
.mv-prose :deep(del) { text-decoration: line-through; color: var(--ink-3); }
.mv-prose :deep(a) { color: var(--brand); text-decoration: underline; text-underline-offset: 2px; }
.mv-prose :deep(ul), .mv-prose :deep(ol) { margin: 8px 0; padding-left: 1.5em; }
.mv-prose :deep(li) { margin: 4px 0; }
.mv-prose :deep(li > p) { margin: 2px 0; }
.mv-prose :deep(li.md-task) { list-style: none; margin-left: -1.35em; }
.mv-prose :deep(li.md-task > input[type="checkbox"]) { margin-right: 7px; vertical-align: -1px; accent-color: var(--brand); }
.mv-prose :deep(li.md-task > p) { display: inline; }
.mv-prose :deep(code) {
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--brand-6);
  color: var(--brand);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.88em;
}
.mv-prose :deep(pre) {
  margin: 12px 0;
  padding: 14px 16px;
  border-radius: 8px;
  background: var(--fx-surface-2, var(--brand-7));
  border: 1px solid var(--line-1);
  overflow-x: auto;
  line-height: 1.65;
}
.mv-prose :deep(pre code) {
  padding: 0;
  background: transparent;
  color: var(--ink-1);
  font-size: 13px;
}
.mv-prose :deep(blockquote.md-q) {
  margin: 12px 0;
  padding: 8px 14px;
  border-left: 3px solid var(--brand);
  background: var(--fx-surface-2, var(--brand-7));
  border-radius: 0 8px 8px 0;
  color: var(--ink-2);
}
.mv-prose :deep(hr.md-hr) {
  border: none;
  border-top: 1px solid var(--line-1);
  margin: 18px 0;
}
.mv-prose :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 12px 0;
  font-size: 13.5px;
}
.mv-prose :deep(th), .mv-prose :deep(td) {
  border: 1px solid var(--line-1);
  padding: 7px 11px;
  text-align: left;
}
.mv-prose :deep(th) {
  background: var(--fx-surface-2, var(--brand-7));
  font-weight: 600;
  color: var(--ink-1);
}
.mv-prose :deep(.md-al-c) { text-align: center; }
.mv-prose :deep(.md-al-r) { text-align: right; }

.mv-source {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--ink-1);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 13px;
  line-height: 1.75;
}
.mv-more {
  margin-top: 14px;
  padding-top: 10px;
  border-top: 1px dashed var(--line-1);
  font-size: 12px;
  color: var(--ink-3);
}

/* 窄屏：目录改为纵向列表，正文留白收紧，表格与代码内部滚动 */
@media (max-width: 600px) {
  .mv-bar { flex-wrap: wrap; gap: 6px; padding: 8px 10px; }
  .mv-tabs { flex-shrink: 0; }
  .mv-tab { min-height: 30px; padding: 5px 10px; }
  .mv-btn { min-height: 34px; }
  .mv-toc {
    flex-direction: column;
    flex-wrap: nowrap;
    gap: 2px;
    max-height: 32vh;
    padding: 8px 12px;
  }
  .mv-toc-item {
    width: 100%;
    padding: 7px 8px;
    line-height: 1.5;
    white-space: normal;
    overflow-wrap: anywhere;
  }
  .mv-toc-item.lv-2 { padding-left: 18px; }
  .mv-toc-item.lv-3 { padding-left: 28px; }

  .mv-scroll { padding: 14px 14px 18px; }
  .mv-prose { font-size: 14px; line-height: 1.8; }
  .mv-prose :deep(.md-h1) { font-size: 19px; }
  .mv-prose :deep(.md-h2) { font-size: 16px; }
  .mv-prose :deep(pre) { max-width: 100%; padding: 12px; }
  .mv-prose :deep(pre code) { font-size: 12.5px; }
  .mv-prose :deep(table) {
    display: block;
    width: 100%;
    max-width: 100%;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
    font-size: 13px;
  }
  .mv-prose :deep(th), .mv-prose :deep(td) { padding: 6px 9px; white-space: nowrap; }
  .mv-source { font-size: 12.5px; line-height: 1.7; tab-size: 2; }
}
</style>
