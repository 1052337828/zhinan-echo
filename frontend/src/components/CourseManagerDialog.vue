<script setup lang="ts">
/**
 * 统一课程管理弹窗：新增、重命名、合并重复课程、删除（不删资料和 DDL，仅改为未分类）。
 * 所有操作自动同步资料标签、复习计划课程名，并广播 courses 刷新。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import { broadcast } from './echoBus'

export interface ManagedCourse {
  id: number
  name: string
  color?: string
  file_count?: number
  ddl_count?: number
  exam_count?: number
}

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'changed'): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const courses = ref<ManagedCourse[]>([])
const loading = ref(false)
const newName = ref('')
const adding = ref(false)

// 行内重命名
const editingId = ref<number | null>(null)
const editingName = ref('')
const savingId = ref<number | null>(null)

// 合并课程
const mergeSource = ref<ManagedCourse | null>(null)
const mergeTargetId = ref<number | null>(null)
const merging = ref(false)

const mergeTargets = computed(() =>
  courses.value.filter(c => mergeSource.value && c.id !== mergeSource.value.id),
)

async function load() {
  loading.value = true
  try {
    const res = await api.courses()
    courses.value = Array.isArray(res?.items) ? res.items : []
  } catch { /* api 层已提示 */ } finally {
    loading.value = false
  }
}

watch(visible, (open) => {
  if (open) {
    editingId.value = null
    mergeSource.value = null
    load()
  }
})

function notifyChanged() {
  emit('changed')
  broadcast('courses', 'CourseManagerDialog')
  broadcast('files', 'CourseManagerDialog')
  broadcast('ddl', 'CourseManagerDialog')
  broadcast('review', 'CourseManagerDialog')
}

async function addCourse() {
  const name = newName.value.trim()
  if (!name) return ElMessage.warning('请输入课程名称')
  if (name.length > 40) return ElMessage.warning('课程名最多 40 个字符')
  adding.value = true
  try {
    await api.createCourse(name)
    newName.value = ''
    ElMessage.success(`已添加课程「${name}」`)
    await load()
    notifyChanged()
  } catch { /* api 层已提示 */ } finally {
    adding.value = false
  }
}

function startRename(c: ManagedCourse) {
  mergeSource.value = null
  editingId.value = c.id
  editingName.value = c.name
}

async function submitRename(c: ManagedCourse) {
  const name = editingName.value.trim()
  if (!name) return ElMessage.warning('课程名不能为空')
  if (name === c.name) {
    editingId.value = null
    return
  }
  savingId.value = c.id
  try {
    await api.updateCourse(c.id, { name })
    ElMessage.success(`已重命名为「${name}」`)
    editingId.value = null
    await load()
    notifyChanged()
  } catch { /* api 层已提示 */ } finally {
    savingId.value = null
  }
}

function startMerge(c: ManagedCourse) {
  editingId.value = null
  mergeSource.value = c
  const first = courses.value.find(x => x.id !== c.id)
  mergeTargetId.value = first ? first.id : null
}

async function submitMerge() {
  if (!mergeSource.value || !mergeTargetId.value) return
  const src = mergeSource.value
  const tgt = courses.value.find(c => c.id === mergeTargetId.value)
  if (!tgt) return
  try {
    await ElMessageBox.confirm(
      `将「${src.name}」下的全部资料、DDL 和复习计划合并到「${tgt.name}」，并移除「${src.name}」？`,
      '合并课程',
      { type: 'warning', confirmButtonText: '确认合并', cancelButtonText: '取消' },
    )
  } catch { return }
  merging.value = true
  try {
    await api.mergeCourse(src.id, tgt.id)
    ElMessage.success(`已合并到「${tgt.name}」`)
    mergeSource.value = null
    mergeTargetId.value = null
    await load()
    notifyChanged()
  } catch { /* api 层已提示 */ } finally {
    merging.value = false
  }
}

async function removeCourse(c: ManagedCourse) {
  try {
    await ElMessageBox.confirm(
      `删除课程「${c.name}」？不会删除它的资料和 DDL，它们只会变为「未分类」。`,
      '删除课程',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch { return }
  savingId.value = c.id
  try {
    await api.deleteCourse(c.id)
    ElMessage.success(`已删除课程「${c.name}」`)
    await load()
    notifyChanged()
  } catch { /* api 层已提示 */ } finally {
    savingId.value = null
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    title="课程管理"
    width="min(560px, 94vw)"
    align-center
    append-to-body
    class="fx-dialog fx-scope fx-touch"
  >
    <div class="cm-body">
      <div class="cm-add-row">
        <el-input
          v-model="newName"
          maxlength="40"
          placeholder="输入新课程名称（如：高等数学、数据结构）"
          @keyup.enter="addCourse"
        />
        <el-button type="primary" :loading="adding" @click="addCourse">新增课程</el-button>
      </div>
      <div class="cm-hint">
        资料分类、DDL 关联资料与复习计划均按课程自动串联；删除课程不会删除资料或 DDL，仅改为未分类。
      </div>

      <!-- 合并确认条 -->
      <div v-if="mergeSource" class="cm-merge-bar">
        <div class="cm-merge-title">
          将「<b>{{ mergeSource.name }}</b>」合并到：
        </div>
        <div class="cm-merge-controls">
          <el-select v-model="mergeTargetId" style="flex: 1" popper-class="fx-popper">
            <el-option v-for="t in mergeTargets" :key="t.id" :label="t.name" :value="t.id" />
          </el-select>
          <el-button type="primary" size="small" :loading="merging" @click="submitMerge">合并</el-button>
          <el-button size="small" text @click="mergeSource = null">取消</el-button>
        </div>
      </div>

      <div v-loading="loading" class="cm-list">
        <div v-if="!loading && !courses.length" class="cm-empty">
          还没有课程，先在上方添加本学期的课程吧。
        </div>
        <div v-for="c in courses" :key="c.id" class="cm-row">
          <template v-if="editingId === c.id">
            <el-input
              v-model="editingName"
              size="small"
              maxlength="40"
              style="flex: 1"
              @keyup.enter="submitRename(c)"
              @keyup.esc="editingId = null"
            />
            <el-button size="small" type="primary" :loading="savingId === c.id" @click="submitRename(c)">保存</el-button>
            <el-button size="small" text @click="editingId = null">取消</el-button>
          </template>
          <template v-else>
            <span class="cm-dot" :style="{ background: c.color || 'var(--brand)' }"></span>
            <div class="cm-main">
              <div class="cm-name">{{ c.name }}</div>
              <div class="cm-meta">
                <span>{{ c.file_count ?? 0 }} 份资料</span>
                <span>·</span>
                <span>{{ c.ddl_count ?? 0 }} 项待办 DDL</span>
                <template v-if="(c.exam_count ?? 0) > 0">
                  <span>·</span>
                  <span>{{ c.exam_count }} 份复习计划</span>
                </template>
              </div>
            </div>
            <div class="cm-ops">
              <el-button size="small" text @click="startRename(c)">重命名</el-button>
              <el-button v-if="courses.length >= 2" size="small" text @click="startMerge(c)">合并</el-button>
              <el-button size="small" text type="danger" :loading="savingId === c.id" @click="removeCourse(c)">删除</el-button>
            </div>
          </template>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="fx-dialog-footer">
        <span class="fx-hint">共 {{ courses.length }} 门课程</span>
        <div class="fx-grow" />
        <el-button @click="visible = false">完成</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.cm-body { display: flex; flex-direction: column; gap: 12px; }
.cm-add-row { display: flex; gap: 8px; }
.cm-hint { font-size: 12.5px; color: var(--ink-3); line-height: 1.6; }
.cm-merge-bar {
  padding: 10px 12px;
  border-radius: var(--r-sm);
  background: var(--brand-7);
  border: 1px solid var(--brand-5);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cm-merge-title { font-size: 13px; color: var(--ink-1); }
.cm-merge-controls { display: flex; align-items: center; gap: 8px; }
.cm-list {
  max-height: 360px;
  overflow-y: auto;
  border: 1px solid var(--line-1);
  border-radius: var(--r-sm);
}
.cm-empty {
  padding: 36px 16px;
  text-align: center;
  font-size: 13px;
  color: var(--ink-3);
}
.cm-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
}
.cm-row + .cm-row { border-top: 1px solid var(--line-1); }
.cm-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}
.cm-main { flex: 1; min-width: 0; }
.cm-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cm-meta {
  display: flex;
  gap: 5px;
  font-size: 12px;
  color: var(--ink-3);
  margin-top: 2px;
  font-variant-numeric: tabular-nums;
}
.cm-ops {
  display: flex;
  align-items: center;
  gap: 0;
  flex-shrink: 0;
}
.cm-ops :deep(.el-button + .el-button) { margin-left: 0; }
</style>
