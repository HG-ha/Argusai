import { computed, reactive } from 'vue'
import { api } from '../api.js'
import { t } from '../i18n.js'

const AUTO_CHECK_KEY = 'argusai.updates.autoCheck'
function readAutoCheck() {
  try { return localStorage.getItem(AUTO_CHECK_KEY) !== 'false' } catch (_) { return true }
}

// One shared state and one poller for Settings and the floating update card.
export const updateState = reactive({
  status: 'idle', current_version: '', version: '', notes: '', release_url: '',
  platform: '', downloaded_bytes: 0, total_bytes: 0, error: '', error_code: '',
  install_stage: '', busy_reasons: [], just_updated: null,
  download_speed: 0, eta_seconds: 0,
  install_mode: 'source', autoCheck: readAutoCheck(), dismissedVersion: '',
})
let monitorActive = false
let startupTimer = null
let pollTimer = null
let pendingAction = null
let lastSampleBytes = 0
let lastSampleAt = 0
const AUTO_CHECK_INTERVAL = 6 * 60 * 60 * 1000
let autoCheckTimer = null

function resetSpeedSample() {
  lastSampleBytes = 0
  lastSampleAt = 0
  updateState.download_speed = 0
  updateState.eta_seconds = 0
}

function updateSpeedSample(downloaded, total) {
  const now = Date.now()
  if (downloaded <= 0 || downloaded < lastSampleBytes) {
    lastSampleBytes = downloaded
    lastSampleAt = now
    return
  }
  if (lastSampleAt > 0 && now - lastSampleAt >= 200) {
    const dt = (now - lastSampleAt) / 1000
    const instant = Math.max(0, (downloaded - lastSampleBytes) / dt)
    updateState.download_speed = updateState.download_speed > 0
      ? updateState.download_speed * 0.65 + instant * 0.35
      : instant
    const remaining = Math.max(0, total - downloaded)
    updateState.eta_seconds = updateState.download_speed > 0
      ? Math.ceil(remaining / updateState.download_speed)
      : 0
    lastSampleBytes = downloaded
    lastSampleAt = now
  } else if (lastSampleAt === 0) {
    lastSampleBytes = downloaded
    lastSampleAt = now
  }
}

function scheduleAutoCheck() {
  if (autoCheckTimer) window.clearTimeout(autoCheckTimer)
  autoCheckTimer = null
  if (!monitorActive || !updateState.autoCheck) return
  autoCheckTimer = window.setTimeout(async () => {
    autoCheckTimer = null
    try {
      await refreshUpdateStatus()
      if (monitorActive && updateState.autoCheck && updateState.install_mode !== 'source'
          && !pendingAction && !['checking', 'downloading', 'downloaded', 'installing'].includes(updateState.status)) {
        await checkForUpdates(false)
      }
    } finally {
      scheduleAutoCheck()
    }
  }, AUTO_CHECK_INTERVAL)
}

function mergeStatus(result) {
  if (result && typeof result === 'object') {
    const nextStatus = result.status ?? updateState.status
    const nextDownloaded = Number(result.downloaded_bytes ?? updateState.downloaded_bytes) || 0
    const nextTotal = Number(result.total_bytes ?? updateState.total_bytes) || 0
    Object.assign(updateState, result)
    if (!Array.isArray(result.busy_reasons)) updateState.busy_reasons = []
    if (nextStatus === 'downloading') {
      updateSpeedSample(nextDownloaded, nextTotal)
    } else {
      resetSpeedSample()
    }
    if (nextStatus !== 'installing' && !result.install_stage) {
      updateState.install_stage = ''
    }
  }
  schedulePoll()
  return result
}

function schedulePoll() {
  if (pollTimer) window.clearTimeout(pollTimer)
  pollTimer = null
  if (!monitorActive || !['checking', 'downloading', 'installing'].includes(updateState.status)) return
  const delay = updateState.status === 'installing' ? 250 : updateState.status === 'downloading' ? 400 : 700
  pollTimer = window.setTimeout(() => {
    pollTimer = null
    refreshUpdateStatus().catch(() => {})
  }, delay)
}

async function runAction(action, fallbackKey) {
  if (pendingAction) return pendingAction
  updateState.error = ''
  updateState.error_code = ''
  updateState.busy_reasons = []
  pendingAction = (async () => {
    try { return mergeStatus(await action()) } catch (error) {
      updateState.error = error?.message || t(fallbackKey)
      if (updateState.status !== 'downloaded') updateState.status = 'error'
      return { error: updateState.error }
    } finally {
      pendingAction = null
      schedulePoll()
    }
  })()
  return pendingAction
}

export async function refreshUpdateStatus() {
  try { return mergeStatus(await api.updateStatus()) } catch (error) {
    // A background bridge failure should not replace an available update or
    // interrupt the user's task. Settings still permits a manual retry.
    if (['checking', 'downloading'].includes(updateState.status)) {
      updateState.error = error?.message || t('updates.statusUnavailable')
      updateState.status = 'error'
      if (pollTimer) window.clearTimeout(pollTimer)
      pollTimer = null
    }
    // The host may disappear during a successful restart. Keep this quiet;
    // if it stays open, the poller can still receive an installation rollback.
    if (updateState.status === 'installing') schedulePoll()
    return null
  }
}

export function checkForUpdates(force = true) {
  return runAction(() => api.checkForUpdates(force), 'updates.checkFailed')
}
export function downloadUpdate() {
  resetSpeedSample()
  updateState.dismissedVersion = ''
  return runAction(() => api.downloadUpdate(), 'updates.downloadFailed')
}
export function cancelUpdateDownload() {
  resetSpeedSample()
  return runAction(() => api.cancelUpdateDownload(), 'updates.cancelFailed')
}
export function installUpdate() {
  // Show immediate feedback while the backend verifies, mounts, and stages the bundle.
  if (pendingAction) return pendingAction
  const previousStatus = updateState.status
  updateState.error = ''
  updateState.error_code = ''
  updateState.busy_reasons = []
  updateState.status = 'installing'
  updateState.install_stage = 'verifying'
  schedulePoll()
  pendingAction = (async () => {
    try {
      const result = await api.installUpdate()
      if (result && result.ok === false && result.status !== 'installing') {
        updateState.install_stage = ''
      }
      return mergeStatus(result)
    } catch (error) {
      updateState.status = previousStatus === 'downloaded' ? 'downloaded' : 'error'
      updateState.install_stage = ''
      updateState.error = error?.message || t('updates.installFailed')
      return { error: updateState.error }
    } finally {
      pendingAction = null
      schedulePoll()
    }
  })()
  return pendingAction
}
export function acknowledgeUpdatedNotice() {
  updateState.just_updated = null
}
export function setAutoCheck(enabled) {
  updateState.autoCheck = !!enabled
  try { localStorage.setItem(AUTO_CHECK_KEY, String(!!enabled)) } catch (_) {}
  scheduleAutoCheck()
}
export function dismissUpdateNotice() {
  updateState.dismissedVersion = updateState.version
}

export function startUpdateMonitor() {
  if (monitorActive) return
  monitorActive = true
  startupTimer = window.setTimeout(async () => {
    startupTimer = null
    await refreshUpdateStatus()
    if (!monitorActive) return
    if (updateState.autoCheck && updateState.install_mode !== 'source'
        && !['downloading', 'downloaded', 'installing'].includes(updateState.status)) {
      await checkForUpdates(false)
    }
    schedulePoll()
    scheduleAutoCheck()
  }, 3500)
}
export function stopUpdateMonitor() {
  monitorActive = false
  if (startupTimer) window.clearTimeout(startupTimer)
  if (pollTimer) window.clearTimeout(pollTimer)
  if (autoCheckTimer) window.clearTimeout(autoCheckTimer)
  startupTimer = null
  pollTimer = null
  autoCheckTimer = null
}

export function useUpdates() {
  const progress = computed(() => {
    const total = Number(updateState.total_bytes) || 0
    return total > 0 ? Math.min(100, Math.max(0, (Number(updateState.downloaded_bytes) || 0) / total * 100)) : 0
  })
  const noticeVisible = computed(() =>
    ['available', 'downloading', 'downloaded'].includes(updateState.status)
      && updateState.install_mode !== 'source'
      && updateState.version
      && (updateState.status === 'downloading' || updateState.dismissedVersion !== updateState.version),
  )
  return { updateState, progress, noticeVisible, checkForUpdates, downloadUpdate, cancelUpdateDownload,
    installUpdate, refreshUpdateStatus, acknowledgeUpdatedNotice, setAutoCheck, dismissUpdateNotice }
}
