<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, type ExamChangeNotice } from '../api'
import { broadcast, navigate } from './echoBus'
import { statusOf } from './viewUtils'

const props = defineProps<{ change: ExamChangeNotice }>()
const confirming = ref(false)
const result = ref('')
const stale = ref(false)
const manualDaysAfterExam = computed(() => {
  const change = props.change
  if (change.status !== 'preview') return 0
  return change.customized_days.filter(day => day > change.confirmation.new_date).length
})

function showDate(value: string) {
  return value.replace('T', ' ').slice(0, 16)
}

async function confirm() {
  if (props.change.status !== 'preview' || confirming.value || result.value) return
  confirming.value = true
  try {
    const response = await api.confirmExamChange(props.change.confirmation)
    result.value = response.message
    broadcast('all', 'ExamChangeCard')
  } catch (error) {
    if (statusOf(error) === 409) stale.value = true
  } finally {
    confirming.value = false
  }
}
</script>

<template>
  <div v-if="change.status !== 'preview'" role="status" class="change-note">{{ change.message }}</div>
  <section v-else class="exam-change" :aria-label="`${change.course_name}考试改期预览`">
    <h3>{{ change.course_name }} · 考试改期</h3>
    <div class="change-dates">
      <div class="date">
        <span>原考试时间</span>
        <b>{{ showDate(change.old_due_at) }}</b>
      </div>
      <span class="date-arrow" aria-hidden="true">→</span>
      <div class="date new-date">
        <span>新考试时间</span>
        <b>{{ showDate(change.new_due_at) }}</b>
      </div>
    </div>
    <p class="change-note">
      {{ change.ddl_action === 'update' ? '同步更新看板上的考试时间和提醒。' : '为这场考试补建一条看板提醒。' }}
      <template v-if="change.completed_days.length">
        保留 {{ change.completed_days.length }} 天的打卡记录。
      </template>
      <template v-if="change.customized_days.length">
        保留 {{ change.customized_days.length }} 天的自定义任务。
      </template>
      <template v-if="manualDaysAfterExam">
        其中 {{ manualDaysAfterExam }} 天在新考期之后，请按需调整。
      </template>
    </p>
    <details v-if="change.changes.length" class="change-days">
      <summary>{{ change.changes.length }} 项日程调整</summary>
      <div v-for="(day, index) in change.changes" :key="index" class="day-change">
        <b>{{ day.date }}</b>
        <div class="change-columns">
          <div>
            <span>调整前</span>
            <ul v-if="day.before.length"><li v-for="(topic, i) in day.before" :key="i">{{ topic }}</li></ul>
            <p v-else>无安排</p>
          </div>
          <div>
            <span>调整后</span>
            <ul v-if="day.after.length"><li v-for="(topic, i) in day.after" :key="i">{{ topic }}</li></ul>
            <p v-else>无安排</p>
          </div>
        </div>
      </div>
    </details>
    <div class="change-actions">
      <template v-if="result">
        <span role="status">{{ result }}</span>
        <el-button text @click="navigate({ view: 'review', examId: change.confirmation.exam_id })">查看复习计划</el-button>
      </template>
      <p v-else-if="stale" role="status" class="change-note">请重新识别通知，查看最新安排。</p>
      <el-button v-else type="primary" :loading="confirming" @click="confirm">确认改期</el-button>
    </div>
  </section>
</template>

<style scoped>
.exam-change {
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--line-2);
  border-radius: var(--r-md);
  background: var(--white);
  color: var(--ink-1);
}
.exam-change h3 { margin: 0 0 12px; font-size: 16px; }
.change-dates { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 8px; }
.date { display: grid; gap: 4px; min-width: 0; padding: 10px; border-radius: var(--r-xs); background: var(--brand-7); }
.date span, .change-columns span { color: var(--ink-2); font-size: 12px; }
.date b { overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.date-arrow, .new-date b { color: var(--brand-dark); }
.new-date { background: var(--brand-6); }
.change-note { margin: 10px 0 0; color: var(--ink-2); line-height: 1.55; }
.change-days { margin-top: 10px; }
.change-days > summary { color: var(--brand-dark); cursor: pointer; font-weight: 600; }
.day-change { padding: 8px 0; border-bottom: 1px solid var(--line-1); }
.change-columns { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 4px; }
.change-columns > div { min-width: 0; }
.change-columns ul, .change-columns p { margin: 4px 0; color: var(--ink-2); overflow-wrap: anywhere; }
.change-columns ul { padding-left: 18px; }
.change-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 12px; }
.change-actions .change-note { margin: 0; }
</style>
