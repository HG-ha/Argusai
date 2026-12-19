<script setup>
import { onMounted, onUnmounted, computed, ref, watch } from 'vue'
import { api } from '../api.js'
import { state, showToast } from '../state.js'
import { route, navigate } from '../router.js'
import { t } from '../i18n.js'
import { useConfirm } from '../composables/useConfirm.js'
import { useClientList } from '../composables/useClientList.js'
import { useLiveChannel } from '../composables/useLiveChannel.js'
import { useTargetMap } from '../composables/useTargetMap.js'
import StatusBadge from './StatusBadge.vue'
import ProgressBar from './ProgressBar.vue'
import NewScan from './NewScan.vue'
import ListToolbar from './list/ListToolbar.vue'
import ListBatchBar from './list/ListBatchBar.vue'
import ListPager from './list/ListPager.vue'
import ListSelect from './list/ListSelect.vue'
import ListRow from './list/ListRow.vue'
import PageEmpty from './list/PageEmpty.vue'

const confirmDialog = useConfirm()
const { openTargetMap } = useTargetMap()

function onOpenTargetMap(ev, task) {
  ev?.stopPropagation?.()
  if (!task) return
  openTargetMap({
    taskId: task.id || '',
    target: task.target_url || '',
    title: task.name || task.target_url || task.id || '',
  })
}
const showCreate = ref(route.name === 'new')
const tasksError = ref('')

let timer = null
let inflight = false

const statusOptions = computed(() => [
  { label: t('tasks.filterAll'), value: '' },
  { label: t('status.pending'), value: 'pending' },
  { label: t('status.running'), value: 'running' },
  { label: t('status.done'), value: 'done' },
  { label: t('status.error'), value: 'error' },
  { label: t('status.cancelled'), value: 'cancelled' },
])

const {
  query: taskQuery,
  filters: taskFilters,
  page: taskPage,
  pageSize: taskPageSize,
  total: taskFilteredTotal,
  pageCount: taskPageCount,
  pageItems: taskPageItems,
  selectedCount: taskSelectedCount,
  selectedIds: taskSelectedIds,
  isSelected: taskIsSelected,
  toggle: taskToggle,
  clearSelection: taskClearSelection,
  selectPage: taskSelectPage,
  selectAllFiltered: taskSelectAllFiltered,
} = useClientList(
  computed(() => state.tasks),
  (task, q, f) => {
    if (f.status && task.status !== f.status) return false
    if (!q) return true
    const hay = `${task.name || ''} ${task.target_url || ''} ${task.id || ''}`.toLowerCase()
    return hay.includes(q)
  },
)
taskFilters.value = { status: '' }
taskPageSize.value = 20

useLiveChannel('tasks', () => { refresh() }, { debounceMs: 250 })

async function refresh() {
  if (inflight || showCreate.value) return
  inflight = true
  state.loadingTasks = true
  try { state.tasks = await api.listTasks(); tasksError.value = '' }
  catch (e) {
    tasksError.value = e.message || String(e)
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  }
  finally { state.loadingTasks = false; inflight = false }
}

function onTasksChanged() { refresh() }

async function onDelete(ev, id) {
  ev?.stopPropagation?.()
  const ok = await confirmDialog({
    title: t('tasks.confirmDeleteTitle'),
    content: t('tasks.confirmDelete'),
    positiveText: t('common.delete'),
    negativeText: t('common.cancel'),
    type: 'warning',
  })
  if (!ok) return
  try { await api.deleteTask(id); showToast(t('toast.taskDeleted')); taskToggle(id, false); await refresh() }
  catch (e) { showToast(t('toast.error', { msg: e.message || e }), 'error') }
}

async function onRescan(ev, id) {
  ev?.stopPropagation?.()
  try {
    const r = await api.rescanTask(id)
    if (!r.ok) { showToast(t('toast.error', { msg: r.error || 'failed' }), 'error'); return }
    showToast(t('toast.taskRescanned')); navigate(`/task/${r.id}`)
  } catch (e) { showToast(t('toast.error', { msg: e.message || e }), 'error') }
}

async function batchDelete() {
  const ids = taskSelectedIds.value
  if (!ids.length) return
  const ok = await confirmDialog({
    title: t('tasks.confirmDeleteTitle'),
    content: t('tasks.confirmDeleteBatch', { n: ids.length }),
    positiveText: t('common.delete'),
    negativeText: t('common.cancel'),
    type: 'error',
  })
  if (!ok) return
  let okN = 0
  let fail = 0
  for (const id of ids) {
    try { await api.deleteTask(id); okN++ } catch { fail++ }
  }
  taskClearSelection()
  await refresh()
  showToast(fail ? t('common.batchPartial', { ok: okN, fail }) : t('common.batchDone', { ok: okN, total: ids.length }), fail ? 'error' : 'ok')
}

async function batchRescan() {
  const ids = taskSelectedIds.value
  if (!ids.length) return
  let okN = 0
  let fail = 0
  let lastId = ''
  for (const id of ids) {
    try {
      const r = await api.rescanTask(id)
      if (r?.ok) { okN++; lastId = r.id || id }
      else fail++
    } catch { fail++ }
  }
  taskClearSelection()
  await refresh()
  showToast(fail ? t('common.batchPartial', { ok: okN, fail }) : t('common.batchDone', { ok: okN, total: ids.length }), fail ? 'error' : 'ok')
  if (okN === 1 && lastId) navigate(`/task/${lastId}`)
}

function openDetail(id) { navigate(`/task/${id}`) }

function openCreate() {
  showCreate.value = true
  if (route.name !== 'new') navigate('/new')
}

function closeCreate() {
  showCreate.value = false
  if (route.name === 'new') navigate('/')
}

function clearTaskFilters() {
  taskQuery.value = ''
  taskFilters.value.status = ''
  taskPage.value = 1
}

function closeOpenTaskMenus(exceptDetails = null) {
  document.querySelectorAll('.task-more[open]').forEach((el) => {
    if (exceptDetails && el === exceptDetails) return
    el.removeAttribute('open')
  })
}

function onTaskMenuDocPointerDown(e) {
  const details = e.target?.closest?.('.task-more') || null
  closeOpenTaskMenus(details)
}

function onTaskMenuKeydown(e) {
  if (e.key !== 'Escape') return
  const open = document.querySelectorAll('.task-more[open]')
  if (!open.length) return
  open.forEach((el) => {
    const summary = el.querySelector('summary')
    el.removeAttribute('open')
    if (el.contains(document.activeElement)) summary?.focus?.()
  })
}

function elapsed(task, now = nowSec.value) {
  if (!task.started_at) return ''
  const end = task.finished_at || now
  return t('tasks.elapsed', { s: Math.round(end - task.started_at) })
}

const totalTasks = computed(() => state.tasks.length)
const pageTitle = computed(() => (showCreate.value ? t('newScan.title') : t('tasks.title')))
const hasTaskFilters = computed(() => Boolean(taskQuery.value.trim() || taskFilters.value.status))
const taskListSummary = computed(() => {
  if (!totalTasks.value) return t('tasks.subtitle', { count: 0 })
  const pagePart = taskPageCount.value > 1
    ? ` · ${t('tasks.pageOf', { page: taskPage.value, pages: taskPageCount.value })}`
    : ''
  if (!hasTaskFilters.value) {
    return `${t('tasks.subtitle', { count: totalTasks.value })} · ${t('tasks.pageItems', { n: taskPageItems.value.length })}${pagePart}`
  }
  return `${t('tasks.filterHit', { hit: taskFilteredTotal.value, total: totalTasks.value })}${pagePart}`
})

function primarySeverity(task) {
  const severity = task?.severity || {}
  const levels = ['critical', 'high', 'medium', 'low', 'info']
  for (const key of levels) {
    const count = Number(severity[key] || 0)
    if (count > 0) return { key, text: t('tasks.severityCount', { label: t(`severity.${key}`), n: count }) }
  }
  return { key: 'info', text: t('tasks.findings', { n: task?.total || 0 }) }
}

watch(() => route.name, (name) => {
  showCreate.value = name === 'new'
}, { immediate: true })

let tickCounter = 0
const nowSec = ref(Math.floor(Date.now() / 1000))
let clockTimer = null
const hasRunningTask = computed(() => state.tasks.some(tsk => tsk.status === 'running' || tsk.status === 'pending'))
onMounted(() => {
  refresh()
  clockTimer = setInterval(() => {
    if (!showCreate.value && hasRunningTask.value) {
      nowSec.value = Math.floor(Date.now() / 1000)
    }
  }, 1000)
  timer = setInterval(() => {
    if (showCreate.value || document.visibilityState === 'hidden') return
    tickCounter++
    if (hasRunningTask.value || tickCounter % 5 === 0) refresh()
  }, 2000)
  window.addEventListener('argusai:tasks-changed', onTasksChanged)
  document.addEventListener('pointerdown', onTaskMenuDocPointerDown, true)
  document.addEventListener('keydown', onTaskMenuKeydown, true)
})
onUnmounted(() => {
  if (timer) clearInterval(timer)
  if (clockTimer) clearInterval(clockTimer)
  window.removeEventListener('argusai:tasks-changed', onTasksChanged)
  document.removeEventListener('pointerdown', onTaskMenuDocPointerDown, true)
  document.removeEventListener('keydown', onTaskMenuKeydown, true)
})
</script>

<template>
  <div class="page tasks-page" :class="{ 'list-page': !showCreate }">
    <div class="page-head">
      <div>
        <h1>{{ pageTitle }}</h1>
        <p v-if="!showCreate">{{ taskListSummary }}</p>
      </div>
      <div class="row-gap-sm">
        <template v-if="showCreate">
          <button class="ghost" type="button" @click="closeCreate">{{ t('tasks.backToList') }}</button>
        </template>
        <template v-else>
          <button class="ghost" type="button" @click="refresh">{{ t('common.refresh') }}</button>
          <button class="primary" type="button" @click="openCreate">{{ t('nav.new') }}</button>
        </template>
      </div>
    </div>

    <div v-if="showCreate" class="create-scroll">
      <NewScan embedded />
    </div>

    <template v-else>
      <ListToolbar v-model="taskQuery" :placeholder="t('common.search')">
        <template #filters>
          <ListSelect v-model="taskFilters.status" :options="statusOptions" min-width="120px" />
        </template>
        <button
          v-if="hasTaskFilters"
          type="button"
          class="ghost list-clear-filter"
          @click="clearTaskFilters"
        >{{ t('common.clearFilters') }}</button>
      </ListToolbar>

      <ListBatchBar
        :count="taskSelectedCount"
        :total="taskFilteredTotal"
        @select-page="taskSelectPage(true)"
        @select-all="taskSelectAllFiltered(true)"
        @clear="taskClearSelection()"
      >
        <button type="button" class="ghost list-batch-btn" @click="batchRescan">{{ t('common.batchRescan') }}</button>
        <button type="button" class="danger list-batch-btn" @click="batchDelete">{{ t('common.delete') }}</button>
      </ListBatchBar>

      <PageEmpty
        v-if="state.loadingTasks && totalTasks === 0"
        :title="t('common.loading')"
      />

      <PageEmpty
        v-else-if="taskFilteredTotal === 0 && tasksError"
        :title="t('tasks.loadFailed')"
        :description="tasksError"
        :action-label="t('common.retry')"
        @action="refresh"
      />

      <PageEmpty
        v-else-if="taskFilteredTotal === 0"
        :title="state.tasks.length ? t('common.noMatch') : t('tasks.empty')"
        :description="state.tasks.length ? t('common.noMatchHint') : ''"
        :action-label="state.tasks.length ? '' : t('tasks.createFirst')"
        @action="openCreate"
      />

      <template v-else>
        <div class="list-body" role="list" :aria-label="t('tasks.listAria')">
          <ListRow
            v-for="task in taskPageItems"
            :key="task.id"
            class="task-card"
            :selected="taskIsSelected(task.id)"
            :checked="taskIsSelected(task.id)"
            :aria-label="t('tasks.selectAria', { name: task.name || task.target_url || task.id })"
            @update:checked="taskToggle(task.id, $event)"
            @open="openDetail(task.id)"
          >
            <div class="task-summary">
              <div class="task-copy">
                <button
                  type="button"
                  class="task-open-btn"
                  :aria-label="t('tasks.openAria', { name: task.name || task.target_url || task.id })"
                  @click="openDetail(task.id)"
                >
                  <span class="name" :title="task.name || task.target_url || task.id">{{ task.name || task.target_url || task.id }}</span>
                  <StatusBadge :status="task.status" class="task-status-badge" />
                </button>
                <div class="meta">
                  <span class="target mono" :title="`${task.target_url || '—'} · ${task.id}`">{{ task.target_url || '—' }} · {{ task.id }}</span>
                  <span class="task-meta-sep" aria-hidden="true">·</span>
                  <span class="task-severity">
                    <i class="sev-dot" :class="primarySeverity(task).key" aria-hidden="true"></i>
                    {{ primarySeverity(task).text }}
                  </span>
                  <span class="task-meta-sep" aria-hidden="true">·</span>
                  <span class="task-meta-checks mono">{{ task.checks_done || 0 }}/{{ task.checks_total || (task.checks || []).length || 0 }}</span>
                  <template v-if="task.started_at">
                    <span class="task-meta-sep" aria-hidden="true">·</span>
                    <span class="task-meta-elapsed">{{ elapsed(task, nowSec) }}</span>
                  </template>
                </div>
                <span v-if="task.status === 'running'" class="task-progress">
                  <ProgressBar :value="task.progress || 0" compact :indeterminate="!task.progress" :aria-label="task.current_check || t('status.running')" />
                  <span class="task-progress-label">
                    {{ task.checks_done || 0 }}/{{ task.checks_total || 0 }}
                    <span v-if="task.current_check"> · {{ task.current_check }}</span>
                  </span>
                </span>
              </div>
            </div>
            <template #actions>
              <button
                type="button"
                class="task-inline-action"
                :title="t('targetMap.openFromTarget')"
                @click.stop="onOpenTargetMap($event, task)"
              >
                <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
                  <circle cx="8" cy="8" r="2.1" fill="currentColor" />
                  <circle cx="3.2" cy="3.7" r="1.4" fill="currentColor" />
                  <circle cx="12.8" cy="3.7" r="1.4" fill="currentColor" />
                  <circle cx="3.2" cy="12.3" r="1.4" fill="currentColor" />
                  <circle cx="12.8" cy="12.3" r="1.4" fill="currentColor" />
                  <path d="M4.3 4.7 6.5 6.6m5.2-1.9-2.2 1.9M4.3 11.3l2.2-1.9m5.2 1.9-2.2-1.9" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" />
                </svg>
                <span>{{ t('targetMap.button') }}</span>
              </button>
              <button
                v-if="task.status === 'done' || task.status === 'error' || task.status === 'cancelled'"
                type="button"
                class="task-inline-action"
                :disabled="task.status === 'running'"
                @click.stop="onRescan($event, task.id)"
              >{{ t('tasks.rescan') }}</button>
              <button
                v-else
                type="button"
                class="task-inline-action"
                @click.stop="openDetail(task.id)"
              >{{ t('common.open') }}</button>
              <details class="task-more" @click.stop>
                <summary :aria-label="t('common.moreActions')">
                  <svg viewBox="0 0 16 4" width="14" height="4" aria-hidden="true">
                    <circle cx="2" cy="2" r="1.5" /><circle cx="8" cy="2" r="1.5" /><circle cx="14" cy="2" r="1.5" />
                  </svg>
                </summary>
                <div class="task-more-menu" role="menu" @click="$event.currentTarget.closest('details')?.removeAttribute('open')">
                  <button type="button" role="menuitem" @click="onOpenTargetMap($event, task)">{{ t('targetMap.button') }}</button>
                  <button
                    type="button"
                    role="menuitem"
                    :disabled="task.status === 'running'"
                    @click="onRescan($event, task.id)"
                  >{{ t('tasks.rescan') }}</button>
                  <button class="danger" type="button" role="menuitem" @click="onDelete($event, task.id)">{{ t('common.delete') }}</button>
                </div>
              </details>
            </template>
          </ListRow>
        </div>
        <ListPager
          v-model:page="taskPage"
          v-model:page-size="taskPageSize"
          :page-count="taskPageCount"
          :total="taskFilteredTotal"
        />
      </template>
    </template>
  </div>
</template>

<style scoped>
.tasks-page {
  width: 100%;
  max-width: none;
}
.tasks-page:not(.list-page) {
  height: 100%;
  max-height: 100%;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.create-scroll {
  flex: 1 1 auto;
  min-height: 0;
  width: 100%;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-bottom: 28px;
}
/* The scan workbench needs the full content width for its form + plan columns. */
.tasks-page :deep(.new-scan-embedded) {
  width: 100%;
  max-width: none;
}
.tasks-page :deep(.new-scan-embedded .form.panel) {
  max-width: none;
}
.tasks-page :deep(.list-body) {
  gap: 6px;
}
.task-card {
  align-items: center;
  padding: 9px 12px;
  border-radius: 9px;
}
.task-card.selected {
  background: color-mix(in srgb, var(--accent) 9%, var(--card-bg));
  border-color: color-mix(in srgb, var(--accent) 42%, var(--border));
}
.task-summary {
  min-width: 0;
}
.task-open-btn {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  min-width: 0;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  text-align: left;
  white-space: nowrap;
  box-shadow: none;
}
.task-open-btn:hover:not(:disabled) {
  background: transparent;
}
.task-open-btn:active:not(:disabled) {
  transform: none;
}
.task-open-btn:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 3px;
}
.task-open-btn > .name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1.35;
}
.task-status-badge {
  flex: 0 0 auto;
  padding: 2px 8px;
  font-size: 10.5px;
  line-height: 1.3;
}
.task-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.task-copy > .meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 7px;
  margin-top: 0;
  min-width: 0;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.35;
}
.task-copy > .meta .target {
  min-width: 0;
  max-width: min(46ch, 100%);
  margin-top: 0;
  overflow: hidden;
  color: var(--muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
  word-break: normal;
}
.task-meta-sep {
  color: var(--muted-2);
  user-select: none;
}
.task-meta-checks {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--fg);
}
.task-meta-elapsed {
  font-size: 11px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.task-progress {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  margin-top: 3px;
}
.task-progress :deep(.progress) {
  flex: 1 1 auto;
  min-width: 80px;
}
.task-progress-label {
  flex: 0 0 auto;
  max-width: 48%;
  overflow: hidden;
  color: var(--muted);
  font-family: var(--mono);
  font-size: 10.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.task-actions button,
.list-clear-filter {
  min-height: 28px;
  padding: 3px 10px;
  font-size: 12px;
}
.task-severity {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--fg);
  white-space: nowrap;
}
.task-severity .sev-dot {
  margin-right: 0;
}
.task-inline-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 26px;
  padding: 0 9px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1;
  transition: border-color 120ms ease, color 120ms ease, background 120ms ease;
}
.task-inline-action:hover:not(:disabled) {
  color: var(--fg-strong);
  border-color: color-mix(in srgb, var(--accent) 42%, var(--border-strong));
  background: color-mix(in srgb, var(--accent) 10%, transparent);
}
.task-card:hover .task-inline-action,
.task-card.selected .task-inline-action,
.task-card:focus-within .task-inline-action {
  color: var(--fg);
}
.task-more {
  position: relative;
  opacity: 0.68;
  transition: opacity 120ms ease;
}
.task-card:hover .task-more,
.task-card:focus-within .task-more,
.task-more[open] {
  opacity: 1;
}
.task-more > summary {
  display: inline-flex;
  width: 28px;
  height: 28px;
  align-items: center;
  justify-content: center;
  border-radius: 7px;
  color: var(--muted);
  cursor: pointer;
  list-style: none;
}
.task-more > summary::-webkit-details-marker { display: none; }
.task-more > summary svg { fill: currentColor; }
.task-more > summary:hover,
.task-more[open] > summary {
  background: var(--panel-hover);
  color: var(--fg-strong);
}
.task-more-menu {
  position: absolute;
  z-index: 30;
  top: calc(100% + 4px);
  right: 0;
  display: grid;
  min-width: 124px;
  padding: 5px;
  border: 1px solid var(--border-strong);
  border-radius: 9px;
  background: var(--popover-bg);
  box-shadow: var(--shadow-sm);
}
.task-card:nth-child(n+2):nth-last-child(-n+2) .task-more-menu {
  top: auto;
  bottom: calc(100% + 4px);
}
.task-more-menu button {
  min-height: 30px;
  padding: 0 9px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--fg);
  text-align: left;
}
.task-more-menu button:hover:not(:disabled) { background: var(--panel-hover); }
.task-more-menu button.danger { color: var(--err); }
@media (hover: none), (pointer: coarse) {
  .task-more {
    opacity: 1;
  }
}
</style>
