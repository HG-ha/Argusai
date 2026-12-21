<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../../api.js'
import { t } from '../../i18n.js'
import { showToast } from '../../state.js'

const props = defineProps({
  compact: { type: Boolean, default: false },
})
const emit = defineEmits(['status-change', 'open-settings', 'close'])

const CORE_DESKTOP_IDS = ['accessibility', 'screen_capture', 'listen_event']
const COMPACT_IDS = ['accessibility', 'screen_capture', 'listen_event', 'microphone']

const rows = ref([])
const currentApp = ref(null)
const appPathInput = ref(null)
const loading = ref(false)
const error = ref('')
const pending = ref('')
const pollingId = ref('')
const screenRestartSuggested = ref(false)
const restarting = ref(false)
let pollTimer = null
let disposed = false
let requestGeneration = 0

const visibleRows = computed(() => {
  if (!props.compact) return rows.value
  const map = new Map(rows.value.map(row => [row.id, row]))
  return COMPACT_IDS.map(id => map.get(id)).filter(Boolean)
})
const coreRows = computed(() => rows.value.filter(row => CORE_DESKTOP_IDS.includes(row.id)))
const coreGrantedCount = computed(() => coreRows.value.filter(row => row.status === 'granted').length)
const missingCoreRows = computed(() => coreRows.value.filter(row => row.status !== 'granted'))

function emitSummary() {
  emit('status-change', {
    coreTotal: coreRows.value.length,
    coreGranted: coreGrantedCount.value,
    missingCore: missingCoreRows.value.length,
    rows: rows.value,
  })
}

async function refresh({ silent = false } = {}) {
  if (loading.value || disposed) return
  if (!silent) loading.value = true
  error.value = ''
  try {
    const result = await api.getMacosPermissions()
    if (disposed) return
    if (!result?.ok) throw new Error()
    rows.value = result.permissions || []
    currentApp.value = result.app?.available ? result.app : null
    emitSummary()
    if (pollingId.value && rows.value.find(row => row.id === pollingId.value)?.status === 'granted') {
      if (pollingId.value === 'screen_capture') screenRestartSuggested.value = false
      stopPolling()
    }
  } catch (_) {
    if (!disposed) error.value = t('macosPermissions.loadFailed')
  } finally {
    if (!silent) loading.value = false
  }
}

function stopPolling() {
  clearTimeout(pollTimer)
  pollTimer = null
  pending.value = ''
  pollingId.value = ''
}

function startPolling(id) {
  stopPolling()
  const generation = ++requestGeneration
  pollingId.value = id
  let attempts = 0
  const poll = async () => {
    if (disposed || !pollingId.value || generation !== requestGeneration) return
    await refresh({ silent: true })
    if (pollingId.value && ++attempts < 120) {
      pollTimer = setTimeout(poll, 1000)
    } else {
      stopPolling()
    }
  }
  pollTimer = setTimeout(poll, 1000)
}

async function request(row) {
  if (pending.value) return
  const generation = ++requestGeneration
  pending.value = row.id
  try {
    const result = await api.requestMacosPermission(row.id)
    if (disposed || generation !== requestGeneration) return
    if (!result?.ok) {
      const key = result?.error_code === 'macos_usage_description_missing' ? 'needsBuild' : 'requestFailed'
      showToast(t(`macosPermissions.${key}`), 'error')
      stopPolling()
      await refresh()
      return
    }
    if (row.id === 'screen_capture' && result.needs_restart) {
      screenRestartSuggested.value = true
    }
    await refresh()
    if (result.status === 'granted' || result.granted === true) {
      stopPolling()
      return
    }
    pending.value = ''
    startPolling(row.id)
    // Registering via system prompt may succeed silently without popping a modal
    // when previously denied — nudge System Settings open for immediate toggle.
    if (['accessibility', 'screen_capture', 'listen_event'].includes(row.id) && result.status === 'denied') {
      void api.openMacosPrivacySettings(row.id).catch(() => {})
    }
  } catch (_) {
    stopPolling()
    if (!disposed) showToast(t('macosPermissions.requestFailed'), 'error')
  }
}

async function openSettings(id) {
  try {
    const result = await api.openMacosPrivacySettings(id)
    if (!result?.ok) throw new Error()
    if (['accessibility', 'screen_capture', 'listen_event', 'microphone', 'notifications'].includes(id)) {
      if (id === 'screen_capture') screenRestartSuggested.value = true
      startPolling(id)
    }
  } catch (_) {
    showToast(t('macosPermissions.openFailed'), 'error')
  }
}

async function dragApp(id = 'accessibility') {
  try {
    const result = await api.showMacosPermissionCard(id, {
      title: t('assistant.macosPermissionDragTitle'),
      hint: t('assistant.macosPermissionDragHint'),
      reveal: t('assistant.macosPermissionReveal'),
      repair: t('macosPermissions.repairHint'),
    })
    if (!result?.ok) {
      showToast(t(result?.error_code === 'macos_app_bundle_unavailable'
        ? 'assistant.macosPermissionDragUnavailable' : 'macosPermissions.openFailed'), 'error')
    }
  } catch (_) { showToast(t('macosPermissions.openFailed'), 'error') }
}

async function restartApp() {
  if (restarting.value) return
  restarting.value = true
  try {
    const result = await api.restartApplication()
    if (!result?.ok) {
      restarting.value = false
      showToast(result?.error || t('macosPermissions.requestFailed'), 'error')
    }
  } catch (_) {
    restarting.value = false
    showToast(t('macosPermissions.requestFailed'), 'error')
  }
}

async function copyAppPath() {
  const path = currentApp.value?.path
  if (!path) return
  try {
    await navigator.clipboard.writeText(path)
    showToast(t('assistant.copied'))
  } catch (_) {
    const input = appPathInput.value
    input?.focus()
    input?.select()
    if (document.execCommand('copy')) showToast(t('assistant.copied'))
  }
}

function statusTone(status) {
  if (status === 'granted') return 'granted'
  if (['denied', 'restricted'].includes(status)) return 'missing'
  if (status === 'not_determined') return 'pending'
  return 'neutral'
}

function onFocus() {
  void refresh({ silent: true })
}

onMounted(() => {
  void refresh()
  window.addEventListener('focus', onFocus)
})
onUnmounted(() => {
  disposed = true
  requestGeneration++
  stopPolling()
  window.removeEventListener('focus', onFocus)
})
</script>

<template>
  <div class="macos-permissions" :class="{ 'is-compact': compact }">
    <div v-if="!compact" class="permissions-toolbar">
      <div class="permissions-summary-wrap">
        <span class="permissions-summary-pill" :class="{ ready: coreRows.length && !missingCoreRows.length }">
          <span class="perm-dot" aria-hidden="true"></span>
          {{ t('macosPermissions.coreReady', { granted: coreGrantedCount, total: coreRows.length }) }}
        </span>
        <p class="muted">{{ t('macosPermissions.hint') }}</p>
      </div>
      <div class="permissions-toolbar-actions">
        <button v-if="screenRestartSuggested" type="button" class="primary tiny" :disabled="restarting" @click="restartApp">
          {{ t(restarting ? 'macosPermissions.restartingApp' : 'macosPermissions.restartApp') }}
        </button>
        <button type="button" class="ghost tiny" :disabled="loading" @click="refresh()">{{ t('common.refresh') }}</button>
      </div>
    </div>

    <div v-else class="compact-head">
      <div class="compact-head-title">
        <strong>{{ t('macosPermissions.desktopSection') }}</strong>
        <span v-if="coreRows.length" class="permissions-summary-pill tiny" :class="{ ready: !missingCoreRows.length }">
          <span class="perm-dot" aria-hidden="true"></span>
          {{ coreGrantedCount }}/{{ coreRows.length }}
        </span>
      </div>
      <button type="button" class="ghost tiny" :disabled="loading" @click="refresh()">{{ t('common.refresh') }}</button>
    </div>

    <p v-if="error" role="alert" class="permission-error">{{ error }}</p>
    <p v-if="loading && !rows.length" role="status" class="muted">{{ t('common.loading') }}</p>

    <div v-if="compact && screenRestartSuggested" class="compact-restart-bar">
      <span>{{ t('macosPermissions.restartNeededHint') }}</span>
      <button type="button" class="primary tiny" :disabled="restarting" @click="restartApp">
        {{ t(restarting ? 'macosPermissions.restartingApp' : 'macosPermissions.restartApp') }}
      </button>
    </div>

    <ul class="permissions-list">
      <li v-for="row in visibleRows" :key="row.id" :data-permission="row.id" class="permission-row">
        <div class="permission-row-main">
          <div class="permission-heading">
            <span class="perm-dot" :class="statusTone(row.status)" aria-hidden="true"></span>
            <strong>{{ t(`macosPermissions.labels.${row.id}`) }}</strong>
            <span class="permission-status" :class="statusTone(row.status)">
              {{ t(`macosPermissions.status.${row.status}`) }}
            </span>
          </div>
          <p v-if="!compact" class="permission-desc">{{ t(`macosPermissions.hints.${row.id}`) }}</p>
          <p v-if="!compact && row.status === 'unavailable'" class="permission-desc muted">{{ t('macosPermissions.unavailableHint') }}</p>
        </div>
        <div class="permission-actions">
          <button
            v-if="row.requestable && row.status !== 'granted'"
            type="button"
            class="primary tiny"
            :disabled="pending === row.id"
            @click="request(row)"
          >
            {{ pending === row.id ? t('macosPermissions.waiting') : t(compact ? 'macosPermissions.authorizeShort' : 'macosPermissions.request') }}
          </button>
          <button
            v-if="row.status !== 'granted'"
            type="button"
            class="ghost tiny"
            @click="openSettings(row.id)"
          >
            {{ t(compact ? 'macosPermissions.openSettingsShort' : 'assistant.openSettings') }}
          </button>
        </div>
      </li>
    </ul>

    <div v-if="compact" class="compact-footer">
      <button type="button" class="ghost tiny" @click="emit('open-settings')">{{ t('macosPermissions.allPermissions') }} →</button>
    </div>

    <details v-if="!compact" class="permission-troubleshoot">
      <summary>{{ t('macosPermissions.troubleshootTitle') }}</summary>
      <p class="muted">{{ t('macosPermissions.troubleshootHint') }}</p>
      <div v-if="currentApp" class="permission-app" :aria-label="t('macosPermissions.currentApp')">
        <div class="permission-heading">
          <strong>{{ currentApp.name }}</strong>
          <span class="muted">{{ currentApp.bundle_id }} · {{ currentApp.version }}</span>
        </div>
        <div class="permission-path-row">
          <input ref="appPathInput" type="text" class="permission-app-path" :value="currentApp.path" :aria-label="t('macosPermissions.appPath')" readonly @click="$event.target.select()" />
          <button type="button" class="ghost tiny" @click="copyAppPath">{{ t('macosPermissions.copyPath') }}</button>
        </div>
        <div class="permission-troubleshoot-actions">
          <button type="button" class="ghost tiny" @click="dragApp('accessibility')">{{ t('assistant.macosPermissionDrag') }}（{{ t('macosPermissions.labels.accessibility') }}）</button>
          <button type="button" class="ghost tiny" @click="dragApp('screen_capture')">{{ t('assistant.macosPermissionDrag') }}（{{ t('macosPermissions.labels.screen_capture') }}）</button>
        </div>
      </div>
      <ol><li v-for="step in 4" :key="step">{{ t(`macosPermissions.repairStep${step}`) }}</li></ol>
    </details>
  </div>
</template>

<style scoped>
.permissions-toolbar { display: flex; align-items: flex-start; gap: 14px; justify-content: space-between; margin-bottom: 14px; flex-wrap: wrap; }
.permissions-summary-wrap { display: flex; flex-direction: column; gap: 6px; min-width: 0; flex: 1; }
.permissions-summary-wrap p { margin: 0; font-size: 12.5px; line-height: 1.55; }
.permissions-toolbar-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
.permissions-summary-pill {
  display: inline-flex; align-items: center; gap: 6px; align-self: flex-start;
  padding: 2px 9px; border-radius: 999px; font-size: 12px; font-weight: 500;
  border: 1px solid color-mix(in srgb, #f59e0b 40%, transparent);
  background: color-mix(in srgb, #f59e0b 12%, transparent);
  color: #fbbf24;
}
.permissions-summary-pill .perm-dot { background: #f59e0b; }
.permissions-summary-pill.ready {
  border-color: color-mix(in srgb, var(--ok) 40%, transparent);
  background: color-mix(in srgb, var(--ok) 12%, transparent);
  color: var(--ok);
}
.permissions-summary-pill.ready .perm-dot { background: var(--ok); }
.permissions-summary-pill.tiny { font-size: 11px; padding: 1px 7px; }
.perm-dot { width: 7px; height: 7px; border-radius: 999px; background: var(--muted); flex-shrink: 0; }
.perm-dot.granted { background: var(--ok); }
.perm-dot.missing { background: #f59e0b; }
.perm-dot.pending { background: var(--accent); }
.perm-dot.neutral { background: var(--muted); opacity: 0.65; }
.permissions-list { list-style: none; padding: 0; margin: 0; }
.permission-row {
  display: flex; align-items: center; justify-content: space-between; gap: 14px;
  padding: 13px 0; border-top: 1px solid var(--border);
}
.permission-row-main { min-width: 0; flex: 1; }
.permission-heading { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; }
.permission-heading strong { color: var(--fg-strong); font-size: 13.5px; }
.permission-status {
  font-size: 11.5px; padding: 1px 7px; border-radius: 999px;
  color: var(--muted); background: var(--panel-2);
}
.permission-status.granted { color: var(--ok); background: color-mix(in srgb, var(--ok) 12%, transparent); }
.permission-status.missing { color: #fbbf24; background: color-mix(in srgb, #f59e0b 12%, transparent); }
.permission-status.pending { color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, transparent); }
.permission-desc { margin: 5px 0 0 14px; font-size: 12.5px; line-height: 1.55; color: var(--muted); }
.permission-actions { display: flex; gap: 6px; flex-shrink: 0; align-items: center; }
.permission-error { color: var(--err); font-size: 12.5px; margin: 6px 0; }
.permission-troubleshoot {
  margin-top: 16px; border: 1px solid var(--border); border-radius: 10px;
  padding: 10px 14px; background: var(--panel-2); font-size: 12.5px; line-height: 1.6;
}
.permission-troubleshoot summary { cursor: pointer; color: var(--fg); font-weight: 500; }
.permission-troubleshoot p { margin: 8px 0 10px; }
.permission-troubleshoot ol { color: var(--muted); margin: 10px 0 2px; padding-left: 20px; }
.permission-troubleshoot li { margin: 4px 0; }
.permission-app { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; background: var(--panel); min-width: 0; }
.permission-app .permission-heading { justify-content: space-between; font-size: 12px; margin-bottom: 8px; }
.permission-path-row { display: flex; align-items: center; gap: 8px; }
.permission-app-path { flex: 1; min-width: 0; width: 100%; padding: 6px 9px; border: 1px solid var(--border); border-radius: 6px; background: var(--input-bg); color: var(--fg); font-family: var(--mono); font-size: 11.5px; }
.permission-troubleshoot-actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
/* Compact popover mode inside Agent chat header */
.macos-permissions.is-compact { padding: 2px 0 0; }
.compact-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 0 2px 10px; }
.compact-head-title { display: flex; align-items: center; gap: 7px; font-size: 13px; color: var(--fg-strong); }
.compact-restart-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 8px 10px; margin-bottom: 8px; border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--accent) 40%, transparent);
  background: color-mix(in srgb, var(--accent) 10%, transparent);
  font-size: 12px; color: var(--fg);
}
.is-compact .permission-row { padding: 9px 2px; gap: 8px; }
.is-compact .permission-heading strong { font-size: 12.5px; }
.is-compact .permission-status { font-size: 11px; padding: 0 6px; }
.compact-footer {
  display: flex; justify-content: flex-end; padding-top: 8px;
  border-top: 1px solid var(--border); margin-top: 4px;
}
</style>
