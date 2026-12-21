<script setup>
import { computed, defineAsyncComponent, nextTick, onErrorCaptured, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  darkTheme,
  lightTheme,
  zhCN, dateZhCN,
  zhTW, dateZhTW,
  enUS, dateEnUS,
  jaJP, dateJaJP,
  koKR, dateKoKR,
  deDE, dateDeDE,
  esAR, dateEsAR,
  frFR, dateFrFR,
  ptBR, datePtBR,
  ruRU, dateRuRU,
} from 'naive-ui'
import { route, navigate } from '../router.js'
import { ASSISTANT_DOCKED_KEY, PAIRED_CHAT_WIDTH_KEY, formatShortcut, toast, showToast, state, setOutboundProxyStatus } from '../state.js'
import { i18n, t } from '../i18n.js'
import { isImeKeydown } from '../ime.js'
import LocaleSelect from './LocaleSelect.vue'
import { theme } from '../theme.js'
import { api } from '../api.js'
import Sidebar from './Sidebar.vue'
import TaskList from './TaskList.vue'
import AssistantPanel from './AssistantPanel.vue'
import MediaPreview from './MediaPreview.vue'
import SandboxExplainPopover from './SandboxExplainPopover.vue'
import { useSandboxExplain } from '../composables/useSandboxExplain.js'
import SandboxPanel from './SandboxPanel.vue'
import TargetMapModal from './TargetMapModal.vue'
import WorkbenchTooltipHost from './workbench/WorkbenchTooltipHost.vue'
import WorkbenchCommandPalette from './workbench/WorkbenchCommandPalette.vue'

const TaskDetail = defineAsyncComponent(() => import('./TaskDetail.vue'))
const ProxyPanel = defineAsyncComponent(() => import('./ProxyPanel.vue'))
const BrowserPanel = defineAsyncComponent(() => import('./BrowserPanel.vue'))
const TeamPanel = defineAsyncComponent(() => import('./TeamPanel.vue'))
const McpPanel = defineAsyncComponent(() => import('./McpPanel.vue'))
const AgentRuntimesPanel = defineAsyncComponent(() => import('./AgentRuntimesPanel.vue'))
const ChannelsPanel = defineAsyncComponent(() => import('./ChannelsPanel.vue'))
const SettingsPanel = defineAsyncComponent(() => import('./SettingsPanel.vue'))
const AboutPanel = defineAsyncComponent(() => import('./AboutPanel.vue'))
const AssistantSessionsPanel = defineAsyncComponent(() => import('./AssistantSessionsPanel.vue'))
const KnowledgePanel = defineAsyncComponent(() => import('./KnowledgePanel.vue'))
const SkillsPanel = defineAsyncComponent(() => import('./SkillsPanel.vue'))
const UserTodosPanel = defineAsyncComponent(() => import('./UserTodosPanel.vue'))
const CronPanel = defineAsyncComponent(() => import('./CronPanel.vue'))
const ReversePanel = defineAsyncComponent(() => import('./ReversePanel.vue'))
import { useAssistantTabs } from '../composables/useAssistantTabs.js'
import { useSandboxBrowser } from '../composables/useSandboxBrowser.js'
import { useUiContextPublisher } from '../composables/useUiContextPublisher.js'
import { useSidebarCollapse } from '../composables/useSidebarCollapse.js'
import { useUpdates, startUpdateMonitor, stopUpdateMonitor } from '../composables/useUpdates.js'
import argusIcon from '../../../../assets/brand/argusai-icon-Transparency.png'

const ONBOARDING_SEEN_KEY = 'argusai.onboarding.seen.v2'

const currentView = computed(() => {
  switch (route.name) {
    case 'task': return TaskDetail
    case 'proxy': return ProxyPanel
    case 'browser': return BrowserPanel
    case 'team': return TeamPanel
    case 'mcp': return McpPanel
    case 'local_agents': return AgentRuntimesPanel
    case 'channels': return ChannelsPanel
    case 'user_todos': return UserTodosPanel
    case 'cron': return CronPanel
    case 'knowledge':
    case 'knowledge_entry': return KnowledgePanel
    case 'skills': return SkillsPanel
    case 'reverse':
    case 'reverse_job': return ReversePanel
    case 'assistant_sessions': return AssistantSessionsPanel
    case 'settings': return SettingsPanel
    case 'about': return AboutPanel
    default: return TaskList
  }
})

const showAssistant = ref(false)
const showCommandPalette = ref(false)
const assistantMaximized = ref(false)
const showOnboarding = ref(false)
const onboardingStepIndex = ref(0)
const onboardingDialogEl = ref(null)
const onboardingStepHeadingEl = ref(null)
const {
  tabs,
  anyTabRunning,
  anyTabUnread,
  totalUnread,
  setActiveTab,
  activeTab,
  openTab,
  recomputeBadge,
  persistTabs,
  MAX_TABS,
} = useAssistantTabs()
const sandboxBrowser = useSandboxBrowser()
const pairedWorkspace = computed(() => showAssistant.value && sandboxBrowser.state.open)
const sandboxSessionId = computed(() =>
  sandboxBrowser.state.sessionId || activeTab.value?.sessionId || '',
)
const { state: explainState, closeExplain } = useSandboxExplain()
const { sidebarCollapsed } = useSidebarCollapse()
const {
  updateState: appUpdate,
  progress: updateProgress,
  noticeVisible: updateNoticeVisible,
  downloadUpdate,
  cancelUpdateDownload,
  installUpdate,
  acknowledgeUpdatedNotice,
  dismissUpdateNotice,
} = useUpdates()

const updateCardVisible = computed(() =>
  updateNoticeVisible.value && !(route.name === 'settings' && route.params?.section === 'updates'),
)
const updateSpeedText = computed(() => {
  const speed = Number(appUpdate.download_speed) || 0
  if (speed <= 0) return ''
  return speed >= 1024 * 1024 ? `${(speed / 1024 / 1024).toFixed(1)} MB/s` : `${Math.ceil(speed / 1024)} KB/s`
})
const updateEtaText = computed(() => {
  const eta = Number(appUpdate.eta_seconds) || 0
  if (eta <= 0 || eta > 3600) return ''
  return t('updates.etaSeconds', { seconds: eta })
})
const updateBytesText = computed(() => {
  const fmt = (val) => {
    const size = Math.max(0, Number(val) || 0)
    return size >= 1024 * 1024 ? `${(size / 1024 / 1024).toFixed(1)} MB` : `${Math.ceil(size / 1024)} KB`
  }
  return `${fmt(appUpdate.downloaded_bytes)} / ${fmt(appUpdate.total_bytes)}`
})
const updateStageText = computed(() => {
  const stage = appUpdate.install_stage || 'restarting'
  return t(`updates.installStages.${stage}`)
})
const updateOnlyProxyBusy = computed(() =>
  Array.isArray(appUpdate.busy_reasons) && appUpdate.busy_reasons.length === 1 && appUpdate.busy_reasons[0] === 'proxy',
)
async function handleQuickRestartUpdate() {
  const result = await installUpdate()
  if (result && result.ok === false) {
    if (['app_busy', 'busy', 'active_tasks'].includes(result.error_code)) {
      const reasons = Array.isArray(result.busy_reasons) ? result.busy_reasons : []
      if (reasons.length) {
        const items = reasons.map(r => t(`updates.busyNames.${r}`)).join('、')
        showToast(t('updates.busyDetail', { items }), 'error')
      } else {
        showToast(t('updates.busyError'), 'error')
      }
      navigate('settings/updates')
    } else if (result.error) {
      showToast(result.error, 'error')
    }
  }
}
watch(() => appUpdate.just_updated, (updated) => {
  if (!updated?.to) return
  showToast(t('updates.updatedTo', { version: updated.to }), 'ok')
  acknowledgeUpdatedNotice()
}, { immediate: true })

function onExplainSendToAssistant() {
  const pending = explainState.pending
  const ref = pending?.selectionReference
  if (!ref?.file_path) return
  onSandboxReferenceFile({ ...ref, session_id: pending.sessionId || sandboxSessionId.value })
  closeExplain()
}
const assistantContext = computed(() => ({
  route: route.name,
  task_id: route.params?.id || '',
  reverse_job_id: route.name === 'reverse_job' ? (route.params?.id || '') : '',
  raw: route.raw || '',
  route_params: { ...(route.params || {}) },
  ui_theme: {
    preferred: theme.preferred,
    effective: theme.effective,
    label: theme.effective === 'dark' ? t('theme.dark') : t('theme.light'),
  },
  assistant_panel_open: showAssistant.value,
  sandbox_panel_open: sandboxBrowser.state.open,
}))

useUiContextPublisher(() => ({
  assistant_panel_open: showAssistant.value,
  sandbox_panel_open: sandboxBrowser.state.open,
}))

const showCustomTitlebar = computed(() => state.customTitlebar)
// macOS unified titlebar: native traffic lights own min/max/close + dragging,
// and the header leaves room for them on the left.
const nativeWindowControls = computed(() => state.nativeWindowControls)
const titlebarStyle = computed(() =>
  state.titlebarInsetLeft ? { paddingLeft: `${state.titlebarInsetLeft}px` } : {})

// Sync the custom-titlebar state to a body class so global overlays (image
// preview, modal dialogs, confirmations …) can reserve the top 36px via the
// `--titlebar-h` CSS variable instead of accidentally covering the window
// controls. Centralizing it here means no overlay component needs to know
// the titlebar exists.
watch(showCustomTitlebar, (on) => {
  try {
    const cls = 'app-has-titlebar'
    if (on) document.body.classList.add(cls)
    else document.body.classList.remove(cls)
  } catch (_) {}
}, { immediate: true })
const themeOverrides = computed(() => {
  const dark = theme.effective === 'dark'
  const primary = dark ? '#0071e3' : '#2563eb'
  return {
    common: {
      fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", "PingFang SC", "Hiragino Sans GB", Helvetica, Arial, sans-serif',
      primaryColor: primary,
      primaryColorHover: dark ? '#1a82ea' : '#1d4ed8',
      primaryColorPressed: dark ? '#0062c4' : '#1e40af',
      primaryColorSuppl: primary,
      borderRadius: '8px',
      borderColor: dark ? 'rgba(255, 255, 255, 0.08)' : 'rgba(15, 23, 42, 0.10)',
      bodyColor: dark ? '#101012' : '#f5f7fb',
      cardColor: dark ? '#141416' : 'rgba(255, 255, 255, 0.92)',
      modalColor: dark ? '#18181b' : '#ffffff',
      popoverColor: dark ? '#1d1d21' : '#ffffff',
      textColorBase: dark ? '#e4e4e7' : '#334155',
      textColor1: dark ? '#f6f6f8' : '#0f172a',
      textColor2: dark ? '#e4e4e7' : '#334155',
      textColor3: dark ? '#9a9aa2' : '#526277',
    },
    Card: {
      borderRadius: '14px',
      paddingMedium: '16px 18px',
      titleFontWeight: '600',
    },
    Button: {
      borderRadiusMedium: '8px',
      borderRadiusLarge: '10px',
    },
    Dialog: {
      borderRadius: '14px',
      padding: '20px 22px',
    },
    Input: {
      borderRadius: '8px',
      color: dark ? '#1a1a1e' : '#ffffff',
      colorFocus: dark ? '#1f1f24' : '#ffffff',
    },
    Select: {
      peers: {
        InternalSelection: {
          borderRadius: '8px',
          color: dark ? '#1a1a1e' : '#ffffff',
          colorActive: dark ? '#1f1f24' : '#ffffff',
          placeholderColor: dark ? '#84848e' : '#596b82',
        },
        InternalSelectMenu: {
          borderRadius: '10px',
          color: dark ? '#1d1d21' : '#ffffff',
          boxShadow: dark
            ? '0 20px 52px rgba(0, 0, 0, 0.56), inset 0 1px 0 rgba(255, 255, 255, 0.07)'
            : '0 16px 40px rgba(15, 23, 42, 0.12)',
          optionHeightMedium: '34px',
          optionTextColor: dark ? '#e4e4e7' : '#334155',
          optionTextColorActive: dark ? '#f6f6f8' : '#0f172a',
          optionColorPending: dark ? 'rgba(255, 255, 255, 0.065)' : 'rgba(15, 23, 42, 0.04)',
          optionColorActive: dark ? 'rgba(10, 132, 255, 0.16)' : 'rgba(37, 99, 235, 0.10)',
          optionTextColorPressed: dark ? '#f6f6f8' : '#0f172a',
        },
      },
    },
  }
})

const windowMaximized = ref(false)
let windowGeomSaveTimer = null

function captureWindowGeometry() {
  return {
    x: window.screenX,
    y: window.screenY,
    width: window.outerWidth || window.innerWidth,
    height: window.outerHeight || window.innerHeight,
    maximized: windowMaximized.value,
  }
}

function persistWindowGeometryNow() {
  if (!showCustomTitlebar.value) return
  if (typeof api.saveWindowGeometry !== 'function') return
  const g = captureWindowGeometry()
  api.saveWindowGeometry(g.x, g.y, g.width, g.height, g.maximized).catch(() => {})
}

function schedulePersistWindowGeometry() {
  if (!showCustomTitlebar.value) return
  if (windowGeomSaveTimer) clearTimeout(windowGeomSaveTimer)
  windowGeomSaveTimer = setTimeout(() => {
    windowGeomSaveTimer = null
    persistWindowGeometryNow()
  }, 400)
}

function minimize() { api.minimizeWindow().catch(e => console.warn(e)) }
async function maximize() {
  try {
    const r = await api.maximizeWindow()
    if (r?.maximized !== undefined) windowMaximized.value = !!r.maximized
    schedulePersistWindowGeometry()
  } catch (e) {
    console.warn(e)
  }
}
function closeWin() { api.closeWindow().catch(e => console.warn(e)) }
function handleOpenAssistantEvent() { showAssistant.value = true }
function onToggleAssistantEvent() { toggleAssistant() }
function toggleAssistant() { showAssistant.value = !showAssistant.value }
function closeAssistant() { showAssistant.value = false }

function isAssistantComponentInstance(instance) {
  let cur = instance?.$
  while (cur) {
    const cname = String(cur.type?.name || cur.type?.__name || '')
    const cfile = String(cur.type?.__file || '')
    if (cname === 'AssistantPanel' || /AssistantPanel\.vue$/i.test(cfile)) return true
    cur = cur.parent
  }
  return Boolean(instance?.$el?.closest?.('.assistant-panel'))
}

// Last-resort safety net: if the assistant panel throws during render/update
// (e.g. a malformed voice/attachment payload, a Vue v-memo edge case, …), the
// panel tree gets torn down. Catching the error here closes the panel and
// toasts the reason so the user can reopen it from the titlebar/sidebar toggle
// without losing the session. Main-view errors toast with the failing component
// name instead of hiding an unrelated assistant panel.
onErrorCaptured((err, instance, info) => {
  try {
    const name = instance?.$options?.name || instance?.type?.name || instance?.type?.__name || 'unknown'
    const msg = err?.message || String(err)
    const fromAssistant = isAssistantComponentInstance(instance)
    console.error(
      fromAssistant ? '[argusai] assistant panel render error' : '[argusai] view render error',
      { name, info, err },
    )
    try {
      const entry = { ts: Date.now(), where: fromAssistant ? 'assistant_panel' : 'view', name, info, msg }
      const existing = JSON.parse(localStorage.getItem('argusai.lastError') || 'null')
      localStorage.setItem('argusai.lastError', JSON.stringify(entry))
      if (!existing) localStorage.setItem('argusai.lastError.prev', JSON.stringify(entry))
    } catch (_) { /* ignore */ }
    try {
      const toastKey = fromAssistant ? 'toast.assistantRenderError' : 'toast.viewRenderError'
      const params = fromAssistant ? { msg: msg.slice(0, 120) } : { name, msg: msg.slice(0, 120) }
      showToast(t(toastKey, params), 'error')
    } catch (_) {}
    if (fromAssistant && showAssistant.value) showAssistant.value = false
  } catch (_) {
    // Keep the captured-error handler itself bulletproof.
  }
  return false
})

const effectiveAssistantDocked = computed(() =>
  Boolean(showAssistant.value && state.assistantDocked && !assistantMaximized.value && !pairedWorkspace.value),
)

const shellDockStyle = computed(() =>
  effectiveAssistantDocked.value
    ? { '--assistant-dock-width': `${Math.max(360, Number(state.assistantDockWidth) || 440)}px` }
    : {},
)

const pairedSplitterResizing = ref(false)

function defaultPairedChatWidth() {
  if (typeof window === 'undefined') return 460
  return Math.round(Math.min(580, Math.max(360, window.innerWidth * 0.38)))
}

function clampPairedChatWidth(raw) {
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1280
  const minChat = 340
  const maxChat = Math.max(minChat, Math.min(Math.round(vw * 0.66), vw - 440))
  return Math.min(maxChat, Math.max(minChat, Math.round(Number(raw) || defaultPairedChatWidth())))
}

function syncPairedChatWidthCssVar() {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  if (pairedWorkspace.value && state.pairedChatWidth > 0) {
    root.style.setProperty('--app-paired-chat-width', `${clampPairedChatWidth(state.pairedChatWidth)}px`)
  } else {
    root.style.removeProperty('--app-paired-chat-width')
  }
}

watch([pairedWorkspace, () => state.pairedChatWidth], syncPairedChatWidthCssVar, { immediate: true })

function startPairedSplitResize(e) {
  e.preventDefault()
  const startX = e.clientX
  const startW = state.pairedChatWidth > 0
    ? clampPairedChatWidth(state.pairedChatWidth)
    : defaultPairedChatWidth()
  let rafId = 0
  let latestEv = null
  pairedSplitterResizing.value = true
  document.body.classList.add('panel-dragging')
  const apply = () => {
    rafId = 0
    if (!latestEv) return
    const dx = latestEv.clientX - startX
    state.pairedChatWidth = clampPairedChatWidth(startW - dx)
  }
  const onMove = (ev) => {
    latestEv = ev
    if (!rafId) rafId = requestAnimationFrame(apply)
  }
  const stop = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', stop)
    window.removeEventListener('pointercancel', stop)
    if (rafId) {
      cancelAnimationFrame(rafId)
      apply()
    }
    pairedSplitterResizing.value = false
    document.body.classList.remove('panel-dragging')
    try {
      localStorage.setItem(PAIRED_CHAT_WIDTH_KEY, String(state.pairedChatWidth))
    } catch (_) {}
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', stop)
  window.addEventListener('pointercancel', stop)
}

function resetPairedSplitWidth() {
  state.pairedChatWidth = 0
  try {
    localStorage.removeItem(PAIRED_CHAT_WIDTH_KEY)
  } catch (_) {}
}

function toggleAssistantDock() {
  state.assistantDocked = !state.assistantDocked
  try {
    localStorage.setItem(ASSISTANT_DOCKED_KEY, state.assistantDocked ? '1' : '0')
  } catch (_) {}
  if (!showAssistant.value) showAssistant.value = true
}
// If the sandbox workspace is open but empty for the old session, switch it to
// match the conversation the user just focused (tab switch / history session).
watch(
  () => activeTab.value?.sessionId,
  (sid) => {
    if (!sid) return
    sandboxBrowser.followSessionIfWorkspaceEmpty(sid)
  },
)

function onSandboxReferenceFile(payload) {
  const sessionId = payload.session_id || sandboxSessionId.value
  if (sessionId && activeTab.value?.sessionId !== sessionId && !openTab({ sessionId })) {
    showToast(t('assistant.tabMaxReached', { n: MAX_TABS }), 'info')
    return
  }
  showAssistant.value = true
  window.dispatchEvent(new CustomEvent('argusai:reference-file', { detail: payload }))
}

function onAssistantDragOver(e) {
  if (!Array.from(e.dataTransfer?.types || []).includes('application/x-argusai-sandbox-paths')) return
  e.preventDefault()
}

function onAssistantDrop(e) {
  const raw = e.dataTransfer?.getData?.('application/x-argusai-sandbox-paths') || ''
  if (!raw) return
  e.preventDefault()
  try {
    const paths = JSON.parse(raw)
    if (Array.isArray(paths) && paths.length) {
      onSandboxReferenceFile({
        files: paths.map(p => ({ file_path: String(p), file_name: String(p).split('/').pop() || String(p) })),
      })
    }
  } catch (_) {}
}
const onboardingSteps = computed(() => [
  {
    title: t('onboarding.steps.settings.title'),
    body: t('onboarding.steps.settings.body'),
    action: t('onboarding.steps.settings.action'),
    run: () => navigate('/settings'),
  },
  {
    title: t('onboarding.steps.assistant.title'),
    body: t('onboarding.steps.assistant.body'),
    action: t('onboarding.steps.assistant.action'),
    run: () => { showAssistant.value = true },
  },
  {
    title: t('onboarding.steps.localAgents.title'),
    body: t('onboarding.steps.localAgents.body'),
    action: t('onboarding.steps.localAgents.action'),
    run: () => navigate('/local-agents'),
  },
  {
    title: t('onboarding.steps.channels.title'),
    body: t('onboarding.steps.channels.body'),
    action: t('onboarding.steps.channels.action'),
    run: () => navigate('/channels'),
  },
  {
    title: t('onboarding.steps.scan.title'),
    body: t('onboarding.steps.scan.body'),
    action: t('onboarding.steps.scan.action'),
    run: () => navigate('/new'),
  },
  {
    title: t('onboarding.steps.proxy.title'),
    body: t('onboarding.steps.proxy.body'),
    action: t('onboarding.steps.proxy.action'),
    run: () => navigate('/proxy'),
  },
  {
    title: t('onboarding.steps.reverse.title'),
    body: t('onboarding.steps.reverse.body'),
    action: t('onboarding.steps.reverse.action'),
    run: () => navigate('/reverse'),
  },
])
const currentOnboardingStep = computed(() => onboardingSteps.value[onboardingStepIndex.value] || onboardingSteps.value[0])
const onboardingStepProgress = computed(() => t('onboarding.stepProgress', {
  current: onboardingStepIndex.value + 1,
  total: onboardingSteps.value.length,
}))

function markOnboardingSeen() {
  try {
    localStorage.setItem(ONBOARDING_SEEN_KEY, '1')
  } catch (_) { /* ignore */ }
}

async function hasExistingWorkspaceActivity() {
  const [tasksResult, sessionsResult] = await Promise.allSettled([
    api.listTasks(),
    api.listAssistantSessions(),
  ])
  const tasks = tasksResult.status === 'fulfilled' && Array.isArray(tasksResult.value) ? tasksResult.value : []
  const sessions = sessionsResult.status === 'fulfilled' && Array.isArray(sessionsResult.value) ? sessionsResult.value : []
  return tasks.length > 0 || sessions.length > 0
}

async function maybeShowOnboarding() {
  let seen = false
  try {
    seen = localStorage.getItem(ONBOARDING_SEEN_KEY) === '1'
  } catch (_) {
    seen = false
  }
  if (seen) return

  try {
    if (await hasExistingWorkspaceActivity()) {
      markOnboardingSeen()
      return
    }
  } catch (_) {
    // If the backend is still waking up, fall through to the local first-run behavior.
  }

  onboardingStepIndex.value = 0
  showOnboarding.value = true
}

function openOnboarding() {
  onboardingStepIndex.value = 0
  showOnboarding.value = true
}

let onboardingReturnFocus = null
let onboardingShouldRestoreFocus = true

function closeOnboarding({ remember = true, restoreFocus = true } = {}) {
  onboardingShouldRestoreFocus = restoreFocus
  showOnboarding.value = false
  if (remember) markOnboardingSeen()
}

function nextOnboardingStep() {
  if (onboardingStepIndex.value < onboardingSteps.value.length - 1) {
    onboardingStepIndex.value += 1
  } else {
    closeOnboarding()
  }
}

function previousOnboardingStep() {
  onboardingStepIndex.value = Math.max(0, onboardingStepIndex.value - 1)
}

function selectOnboardingStep(index) {
  onboardingStepIndex.value = Math.max(0, Math.min(onboardingSteps.value.length - 1, Number(index) || 0))
}

function runOnboardingAction() {
  const step = currentOnboardingStep.value
  closeOnboarding({ restoreFocus: false })
  step?.run?.()
}

function trapOnboardingFocus(event) {
  if (event.key !== 'Tab' || !onboardingDialogEl.value) return
  const focusable = Array.from(onboardingDialogEl.value.querySelectorAll(
    'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
  )).filter(el => el.getClientRects().length > 0)
  if (!focusable.length) {
    event.preventDefault()
    onboardingDialogEl.value.focus()
    return
  }
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

function onOnboardingKeydown(event) {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeOnboarding()
    return
  }
  trapOnboardingFocus(event)
}

watch(showOnboarding, async (open) => {
  if (open) {
    onboardingReturnFocus = document.activeElement
    onboardingShouldRestoreFocus = true
    await nextTick()
    onboardingStepHeadingEl.value?.focus()
    return
  }
  const returnTarget = onboardingReturnFocus
  onboardingReturnFocus = null
  if (!onboardingShouldRestoreFocus) return
  await nextTick()
  if (returnTarget?.isConnected && typeof returnTarget.focus === 'function') returnTarget.focus()
})

watch(onboardingStepIndex, async () => {
  if (!showOnboarding.value) return
  await nextTick()
  onboardingStepHeadingEl.value?.focus()
})
function handleCloseAssistantEvent(e) {
  const sessionId = e?.detail?.session_id || e?.detail?.sessionId || ''
  if (sessionId) setActiveTab(sessionId)
  closeAssistant()
}
// ---------------------------------------------------------------------------
// Window-resize flicker mitigation.
//
// Frameless WebView2 windows on Win32 repaint poorly during resize: every
// pointermove triggers a JS→Python→SetWindowPos IPC round-trip, and any
// CSS ``backdrop-filter: blur(...)`` region has to re-rasterise its
// backdrop layer each frame. Combined with ``transition: all`` on
// chrome elements, that produces visible flicker / tearing.
//
// The mitigation is to tag ``<body>`` with ``window-resizing`` while a
// resize is in flight; theme.css turns transitions/animations/backdrop-
// filter off under that class. We clear the tag a short grace period
// after the last resize signal so the Chromium compositor has a stable
// frame before the heavy effects come back.
// ---------------------------------------------------------------------------
let resizeFlickerTimer = null
function markWindowResizing() {
  document.body.classList.add('window-resizing')
  if (resizeFlickerTimer) clearTimeout(resizeFlickerTimer)
  resizeFlickerTimer = setTimeout(() => {
    document.body.classList.remove('window-resizing')
    resizeFlickerTimer = null
  }, 200)
}
function onWindowResizeFlicker() {
  // Generic native resize (OS-triggered: snap, maximize, monitor change).
  markWindowResizing()
  schedulePersistWindowGeometry()
}

function onBeforeUnloadPersistGeometry() {
  persistWindowGeometryNow()
}

function handleOpenAssistantSessionEvent(ev) {
  const sessionId = String(ev?.detail?.sessionId || '').trim()
  if (!sessionId) return
  const tab = openTab({ sessionId, name: t('common.loading') })
  if (!tab) {
    showToast(t('assistant.tabMaxReached', { n: MAX_TABS }), 'info')
    return
  }
  tab._historyLoaded = false
  showAssistant.value = true
  // Explicit session navigation must hydrate directly. The cached session
  // list may be up to a refresh interval behind a newly-created cron chat.
  queueMicrotask(() => {
    window.dispatchEvent(new CustomEvent('argusai:assistant-session-updated', {
      detail: { sessionId, reason: 'explicit_open' },
    }))
  })
}

function handleAssistantSessionUpdatedEvent(ev) {
  const sessionId = String(ev?.detail?.sessionId || '').trim()
  if (!sessionId) return
  const tab = tabs.find(item => item.sessionId === sessionId)
  if (!tab) return
  tab._historyLoaded = false
  tab.updatedAt = Date.now()
  if (!showAssistant.value || activeTab.value?.sessionId !== sessionId) {
    tab.badge.unread = Number(tab.badge.unread || 0) + 1
  }
  recomputeBadge(tab)
  persistTabs()
}

let attentionPublishTimer = null

function publishAttentionState() {
  if (attentionPublishTimer) {
    clearTimeout(attentionPublishTimer)
    attentionPublishTimer = null
  }
  api.setAppAttentionState({
    focused: document.hasFocus(),
    visible: document.visibilityState !== 'hidden',
    assistant_visible: Boolean(showAssistant.value),
    active_session_id: String(activeTab.value?.sessionId || ''),
    open_session_ids: tabs.map(tab => String(tab?.sessionId || '')).filter(Boolean),
  }).catch(() => {})
}

function scheduleAttentionStatePublish() {
  if (attentionPublishTimer) clearTimeout(attentionPublishTimer)
  attentionPublishTimer = setTimeout(publishAttentionState, 0)
}

watch(showAssistant, scheduleAttentionStatePublish)
watch(() => activeTab.value?.sessionId, scheduleAttentionStatePublish)
watch(() => tabs.map(tab => tab.sessionId), scheduleAttentionStatePublish)

function onAppGlobalKeydown(e) {
  if (isImeKeydown(e)) return
  if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && (e.key === 'k' || e.key === 'K')) {
    if (showOnboarding.value) return
    if (!showCommandPalette.value && document.querySelector('.n-dialog, [aria-modal="true"]')) return
    e.preventDefault()
    showCommandPalette.value = !showCommandPalette.value
  }
}

onMounted(() => {
  startUpdateMonitor()
  // The native launcher starts this probe before WebView boot. Calling the
  // idempotent ensure endpoint here also covers dev/Vite and embedded hosts.
  api.ensureMcpStartupProbe().catch(() => {})
  api.getOutboundProxyStatus().then((r) => {
    if (r && r.ok) setOutboundProxyStatus(r)
  }).catch(() => {})
  window.addEventListener('keydown', onAppGlobalKeydown)
  window.addEventListener('argusai:open-assistant', handleOpenAssistantEvent)
  window.addEventListener('argusai:toggle-assistant', onToggleAssistantEvent)
  window.addEventListener('argusai:close-assistant', handleCloseAssistantEvent)
  window.addEventListener('argusai:open-assistant-session', handleOpenAssistantSessionEvent)
  window.addEventListener('argusai:assistant-session-updated', handleAssistantSessionUpdatedEvent)
  window.addEventListener('resize', syncPairedChatWidthCssVar)
  window.addEventListener('resize', onWindowResizeFlicker)
  window.addEventListener('beforeunload', onBeforeUnloadPersistGeometry)
  window.addEventListener('focus', scheduleAttentionStatePublish)
  window.addEventListener('blur', scheduleAttentionStatePublish)
  document.addEventListener('visibilitychange', scheduleAttentionStatePublish)
  setTimeout(maybeShowOnboarding, 260)
  scheduleAttentionStatePublish()
})
onUnmounted(() => {
  stopUpdateMonitor()
  window.removeEventListener('keydown', onAppGlobalKeydown)
  window.removeEventListener('argusai:open-assistant', handleOpenAssistantEvent)
  window.removeEventListener('argusai:toggle-assistant', onToggleAssistantEvent)
  window.removeEventListener('argusai:close-assistant', handleCloseAssistantEvent)
  window.removeEventListener('argusai:open-assistant-session', handleOpenAssistantSessionEvent)
  window.removeEventListener('argusai:assistant-session-updated', handleAssistantSessionUpdatedEvent)
  window.removeEventListener('resize', syncPairedChatWidthCssVar)
  window.removeEventListener('resize', onWindowResizeFlicker)
  window.removeEventListener('beforeunload', onBeforeUnloadPersistGeometry)
  window.removeEventListener('focus', scheduleAttentionStatePublish)
  window.removeEventListener('blur', scheduleAttentionStatePublish)
  document.removeEventListener('visibilitychange', scheduleAttentionStatePublish)
  if (attentionPublishTimer) { clearTimeout(attentionPublishTimer); attentionPublishTimer = null }
  if (resizeFlickerTimer) { clearTimeout(resizeFlickerTimer); resizeFlickerTimer = null }
  if (windowGeomSaveTimer) { clearTimeout(windowGeomSaveTimer); windowGeomSaveTimer = null }
  document.body.classList.remove('window-resizing')
})
function onTitlebarDblClick(e) {
  if (e.target?.closest?.('button')) return
  maximize()
}
function startWindowResize(edge, e) {
  if (!showCustomTitlebar.value) return
  e.preventDefault()
  const startX = e.screenX
  const startY = e.screenY
  const startW = window.outerWidth || window.innerWidth
  const startH = window.outerHeight || window.innerHeight
  const startLeft = window.screenX
  const startTop = window.screenY
  let pending = false
  let lastGeom = null
  // Detect whether the atomic geometry API is available in this build.
  // Older builds (or browsers running the dev server without rebuilding
  // the Python side) won't have it; we fall back to the two-step path.
  const hasAtomic = typeof api.setWindowGeometry === 'function'

  // Suspend transitions / backdrop-filter for the entire drag so the
  // window can repaint cleanly while the user drags the edge.
  document.body.classList.add('window-resizing')

  const applyResize = (ev) => {
    const dx = ev.screenX - startX
    const dy = ev.screenY - startY
    let width = startW
    let height = startH
    let left = startLeft
    let top = startTop

    if (edge.includes('e')) width = startW + dx
    if (edge.includes('s')) height = startH + dy
    if (edge.includes('w')) { width = startW - dx; left = startLeft + dx }
    if (edge.includes('n')) { height = startH - dy; top = startTop + dy }

    if (width < 1000) { if (edge.includes('w')) left -= 1000 - width; width = 1000 }
    if (height < 680) { if (edge.includes('n')) top -= 680 - height; height = 680 }

    lastGeom = { left, top, width, height }

    if (pending) return
    pending = true
    requestAnimationFrame(() => {
      pending = false
      const g = lastGeom
      if (!g) return
      lastGeom = null
      if (hasAtomic) {
        // One IPC, one SetWindowPos — no "move then resize" jitter.
        api.setWindowGeometry(g.left, g.top, g.width, g.height).catch(() => {})
      } else {
        if (edge.includes('w') || edge.includes('n')) api.moveWindow(g.left, g.top).catch(() => {})
        api.resizeWindow(g.width, g.height).catch(() => {})
      }
    })
  }
  const stop = () => {
    window.removeEventListener('pointermove', applyResize)
    window.removeEventListener('pointerup', stop)
    window.removeEventListener('pointercancel', stop)
    // Flush any pending frame that arrived after the last rAF tick.
    if (lastGeom) {
      const g = lastGeom
      lastGeom = null
      if (hasAtomic) {
        api.setWindowGeometry(g.left, g.top, g.width, g.height).catch(() => {})
      } else {
        if (edge.includes('w') || edge.includes('n')) api.moveWindow(g.left, g.top).catch(() => {})
        api.resizeWindow(g.width, g.height).catch(() => {})
      }
    }
    // Keep the suspension active for a short grace period so the final
    // SetWindowPos / WebView2 reflow can settle before the heavy effects
    // come back. Without this we get one last flicker on mouseup.
    markWindowResizing()
    schedulePersistWindowGeometry()
  }
  window.addEventListener('pointermove', applyResize)
  window.addEventListener('pointerup', stop)
  window.addEventListener('pointercancel', stop)
}

const naiveTheme = computed(() => theme.effective === 'dark' ? darkTheme : lightTheme)
const NAIVE_LOCALE_MAP = {
  zh: { locale: zhCN, dateLocale: dateZhCN },
  'zh-Hant': { locale: zhTW, dateLocale: dateZhTW },
  en: { locale: enUS, dateLocale: dateEnUS },
  ja: { locale: jaJP, dateLocale: dateJaJP },
  ko: { locale: koKR, dateLocale: dateKoKR },
  de: { locale: deDE, dateLocale: dateDeDE },
  es: { locale: esAR, dateLocale: dateEsAR },
  fr: { locale: frFR, dateLocale: dateFrFR },
  pt: { locale: ptBR, dateLocale: datePtBR },
  ru: { locale: ruRU, dateLocale: dateRuRU },
}
const naiveLocale = computed(() => NAIVE_LOCALE_MAP[i18n.locale] || NAIVE_LOCALE_MAP.en)
const assistantShortcutLabel = computed(() => {
  void state.platform
  return formatShortcut('Mod+Shift+A')
})
const commandPaletteShortcutLabel = computed(() => {
  void state.platform
  return formatShortcut('Mod+K')
})
</script>

<template>
<n-config-provider
  :theme="naiveTheme"
  :theme-overrides="themeOverrides"
  :locale="naiveLocale.locale"
  :date-locale="naiveLocale.dateLocale"
>
 <n-message-provider>
 <n-dialog-provider>
  <template v-if="showCustomTitlebar && !nativeWindowControls">
    <div v-for="edge in ['n','e','s','w','ne','nw','se','sw']" :key="edge" :class="['window-resize-zone', edge]" @pointerdown="startWindowResize(edge, $event)"></div>
  </template>
  <div v-if="showCustomTitlebar" class="titlebar" :class="{ 'titlebar-native-controls': nativeWindowControls }" :style="titlebarStyle">
    <div class="titlebar-drag titlebar-drag-surface" @dblclick="onTitlebarDblClick">
      <span class="titlebar-title">{{ t('app.title') }}</span>
      <div class="titlebar-spacer"></div>
    </div>
    <div class="titlebar-btns" @pointerdown.stop @dblclick.stop>
      <button
        type="button"
        class="titlebar-cmd-btn"
        :title="`${t('nav.commandPalette')} · ${commandPaletteShortcutLabel}`"
        @click="showCommandPalette = true"
      >
        <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
          <circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" stroke-width="1.4" />
          <path d="m10.5 10.5 3.2 3.2" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
        </svg>
        <span class="titlebar-cmd-label">{{ t('nav.commandPalette') }}</span>
        <kbd class="titlebar-cmd-kbd">{{ commandPaletteShortcutLabel }}</kbd>
      </button>
      <button
        type="button"
        class="titlebar-ai-btn"
        :class="{ active: showAssistant, running: anyTabRunning, unread: anyTabUnread }"
        :aria-pressed="showAssistant"
        :title="`${t('assistant.title')} · ${assistantShortcutLabel}`"
        :aria-label="`${t('assistant.title')} · ${assistantShortcutLabel}`"
        @click="toggleAssistant"
        @dragover="onAssistantDragOver"
        @drop="onAssistantDrop"
      >
        <img :src="argusIcon" class="titlebar-ai-icon" alt="" />
        <span class="titlebar-ai-label">AI</span>
        <span v-if="anyTabRunning" class="titlebar-ai-dot" aria-hidden="true"></span>
        <span
          v-else-if="anyTabUnread && !showAssistant"
          class="titlebar-ai-unread"
          :title="t('assistant.tabUnreadHint', { n: totalUnread })"
        >{{ totalUnread > 99 ? '99+' : totalUnread }}</span>
        <kbd class="titlebar-cmd-kbd titlebar-ai-kbd">{{ assistantShortcutLabel }}</kbd>
      </button>
      <button type="button" class="titlebar-btn" @click="openOnboarding" :title="t('onboarding.reopenTitle')" :aria-label="t('onboarding.reopenTitle')">
        <span class="titlebar-help" aria-hidden="true">?</span>
      </button>
      <LocaleSelect variant="titlebar" />
    </div>
    <div v-if="!nativeWindowControls" class="titlebar-win-controls" @pointerdown.stop @dblclick.stop>
      <button type="button" class="win-btn" @click="minimize" title="Minimize" aria-label="Minimize">
        <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M2 6h8" stroke="currentColor" stroke-width="1"/></svg>
      </button>
      <button type="button" class="win-btn" @click="maximize" title="Maximize" aria-label="Maximize">
        <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><rect x="2" y="2" width="8" height="8" rx="1" fill="none" stroke="currentColor" stroke-width="1"/></svg>
      </button>
      <button type="button" class="win-btn win-btn-close" @click="closeWin" title="Close" aria-label="Close">
        <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" stroke-width="1.2"/></svg>
      </button>
    </div>
  </div>
  <div
    class="shell"
    :class="{
      'has-titlebar': showCustomTitlebar,
      'sidebar-collapsed': sidebarCollapsed,
      'sidebar-expanded': !sidebarCollapsed,
      'assistant-docked': effectiveAssistantDocked,
    }"
    :style="shellDockStyle"
  >
    <Sidebar />
    <main class="main">
      <div class="workbench-card">
        <component :is="currentView" :key="route?.name === 'team' ? 'team' : (route?.raw || currentView)" />
      </div>
    </main>
    <SandboxPanel
      v-if="sandboxBrowser.state.open"
      :session-id="sandboxSessionId"
      :paired="pairedWorkspace"
      :page="assistantContext.route"
      :context="assistantContext"
      :avoid-titlebar="showCustomTitlebar"
      :right-inset="effectiveAssistantDocked ? state.assistantDockWidth : 0"
      @reference-file="onSandboxReferenceFile"
    />
  </div>
  <div
    v-if="pairedWorkspace"
    class="paired-workspace-splitter"
    :class="{ 'is-resizing': pairedSplitterResizing }"
    role="separator"
    aria-orientation="vertical"
    :title="t('assistant.resizeDockHint')"
    @pointerdown="startPairedSplitResize"
    @dblclick.stop="resetPairedSplitWidth"
  >
    <span class="paired-workspace-grip" aria-hidden="true">
      <i></i><i></i><i></i>
    </span>
  </div>
  <AssistantPanel
    :visible="showAssistant"
    :paired="pairedWorkspace"
    :page="route.name"
    :context="assistantContext"
    :avoid-titlebar="showCustomTitlebar"
    @close="closeAssistant"
    @open="handleOpenAssistantEvent"
    @toggle="toggleAssistant"
    @maximized-change="assistantMaximized = $event"
  />
  <MediaPreview />
  <TargetMapModal />
  <SandboxExplainPopover
    :session-id="sandboxSessionId"
    @send-to-assistant="onExplainSendToAssistant"
  />
  <WorkbenchCommandPalette
    :open="showCommandPalette"
    :assistant-open="showAssistant"
    @close="showCommandPalette = false"
    @toggle-assistant="toggleAssistant"
    @toggle-dock="toggleAssistantDock"
  />
  <WorkbenchTooltipHost />
  <div v-if="showOnboarding" class="onboarding-overlay" @click.self="closeOnboarding()">
    <section
      ref="onboardingDialogEl"
      class="onboarding-card"
      role="dialog"
      aria-modal="true"
      aria-labelledby="onboarding-dialog-title"
      aria-describedby="onboarding-dialog-description"
      tabindex="-1"
      @keydown="onOnboardingKeydown"
    >
      <aside class="onboarding-rail">
        <div class="onboarding-intro">
          <div class="onboarding-kicker">{{ t('onboarding.kicker') }}</div>
          <h2 id="onboarding-dialog-title">{{ t('onboarding.title') }}</h2>
          <p id="onboarding-dialog-description">{{ t('onboarding.subtitle') }}</p>
        </div>
        <ol class="onboarding-steps" :aria-label="`${t('onboarding.title')} · ${onboardingStepProgress}`">
          <li v-for="(step, idx) in onboardingSteps" :key="idx">
            <button
              type="button"
              class="onboarding-step"
              :class="{ active: idx === onboardingStepIndex, done: idx < onboardingStepIndex }"
              :aria-current="idx === onboardingStepIndex ? 'step' : undefined"
              :aria-label="`${idx + 1}. ${step.title}`"
              @click="selectOnboardingStep(idx)"
            >
              <span class="onboarding-step-index">{{ idx + 1 }}</span>
              <span class="onboarding-step-label">{{ step.title }}</span>
            </button>
          </li>
        </ol>
        <button type="button" class="ghost onboarding-exit" @click="closeOnboarding()">
          {{ t('onboarding.skip') }}
        </button>
      </aside>
      <div class="onboarding-content">
        <header class="onboarding-head">
          <div class="onboarding-progress">{{ onboardingStepProgress }}</div>
          <button
            type="button"
            class="ghost onboarding-close"
            :aria-label="`${t('common.cancel')} · ${t('onboarding.title')}`"
            :title="t('common.cancel')"
            @click="closeOnboarding()"
          >
            &times;
          </button>
        </header>
        <div class="onboarding-main">
          <h3
            id="onboarding-step-title"
            ref="onboardingStepHeadingEl"
            tabindex="-1"
          >
            {{ currentOnboardingStep.title }}
          </h3>
          <p>{{ currentOnboardingStep.body }}</p>
          <button type="button" class="primary onboarding-action" @click="runOnboardingAction">
            {{ currentOnboardingStep.action }}
          </button>
        </div>
        <footer class="onboarding-foot">
          <button type="button" class="ghost onboarding-skip" @click="closeOnboarding()">{{ t('onboarding.skip') }}</button>
          <nav class="onboarding-nav" :aria-label="`${t('onboarding.back')} / ${t('onboarding.next')}`">
            <button type="button" class="ghost" :disabled="onboardingStepIndex === 0" @click="previousOnboardingStep">
              {{ t('onboarding.back') }}
            </button>
            <button type="button" class="primary onboarding-next" @click="nextOnboardingStep">
              {{ onboardingStepIndex === onboardingSteps.length - 1 ? t('onboarding.done') : t('onboarding.next') }}
            </button>
          </nav>
        </footer>
      </div>
    </section>
  </div>
  <Teleport to="body">
    <Transition name="update-card-slide">
      <aside
        v-if="updateCardVisible"
        class="app-update-card"
        :class="['is-' + appUpdate.status, { 'is-sidebar-collapsed': sidebarCollapsed }]"
        role="status"
        aria-live="polite"
      >
        <div class="app-update-card-row">
          <div class="app-update-card-icon" aria-hidden="true">
            <img :src="argusIcon" alt="" />
            <span class="app-update-card-dot"></span>
          </div>
          <div class="app-update-card-copy">
            <div class="app-update-card-title">
              <span v-if="appUpdate.status === 'downloading'">{{ t('updates.downloadingNotice', { version: appUpdate.version }) }}</span>
              <span v-else-if="appUpdate.status === 'downloaded'">{{ t('updates.readyNotice', { version: appUpdate.version }) }}</span>
              <span v-else>{{ t('updates.availableNotice', { version: appUpdate.version }) }}</span>
            </div>
            <div v-if="appUpdate.status === 'downloading'" class="app-update-card-sub">
              <span>{{ Math.floor(updateProgress) }}% · {{ updateBytesText }}</span>
              <span v-if="updateSpeedText"> · {{ updateSpeedText }}</span>
              <span v-if="updateEtaText"> · {{ updateEtaText }}</span>
            </div>
            <div v-else class="app-update-card-sub">
              <span>v{{ appUpdate.current_version || state.version }} → v{{ appUpdate.version }}</span>
            </div>
          </div>
          <button
            v-if="appUpdate.status !== 'downloading'"
            class="app-update-dismiss"
            type="button"
            :aria-label="t('updates.dismiss')"
            @click="dismissUpdateNotice"
          >×</button>
        </div>
        <div v-if="appUpdate.status === 'downloading'" class="app-update-card-progress" role="progressbar" :aria-valuenow="Math.floor(updateProgress)" aria-valuemin="0" aria-valuemax="100">
          <div class="app-update-card-progress-fill" :style="{ width: `${updateProgress.toFixed(1)}%` }"></div>
        </div>
        <div class="app-update-card-actions">
          <template v-if="appUpdate.status === 'available'">
            <button class="primary tiny" type="button" @click="downloadUpdate">{{ t('updates.downloadNow') }}</button>
            <button class="ghost tiny" type="button" @click="navigate('settings/updates')">{{ t('updates.releaseNotes') }}</button>
          </template>
          <template v-else-if="appUpdate.status === 'downloading'">
            <button class="ghost tiny" type="button" @click="cancelUpdateDownload">{{ t('updates.cancelDownload') }}</button>
            <button class="ghost tiny" type="button" @click="navigate('settings/updates')">{{ t('updates.viewUpdate') }}</button>
          </template>
          <template v-else-if="appUpdate.status === 'downloaded'">
            <button v-if="appUpdate.install_mode === 'automatic' && !updateOnlyProxyBusy" class="primary tiny" type="button" @click="handleQuickRestartUpdate">{{ t('updates.restartNow') }}</button>
            <button class="ghost tiny" type="button" @click="navigate('settings/updates')">{{ t('updates.viewUpdate') }}</button>
          </template>
        </div>
      </aside>
    </Transition>
    <Transition name="restart-overlay-fade">
      <div v-if="appUpdate.status === 'installing'" class="app-restart-overlay" role="alertdialog" aria-modal="true" :aria-label="t('updates.restartOverlayTitle', { version: appUpdate.version })">
        <div class="app-restart-card">
          <div class="app-restart-logo">
            <img :src="argusIcon" alt="" />
            <span class="app-restart-ring" aria-hidden="true"></span>
          </div>
          <h3>{{ t('updates.restartOverlayTitle', { version: appUpdate.version }) }}</h3>
          <p class="app-restart-stage">{{ updateStageText }}</p>
          <div class="app-restart-bar" aria-hidden="true"><span></span></div>
          <p class="app-restart-hint">{{ t('updates.restartOverlayHint') }}</p>
        </div>
      </div>
    </Transition>
    <div v-if="toast.visible" class="toast" :class="toast.kind">
      {{ toast.message }}
    </div>
  </Teleport>
 </n-dialog-provider>
 </n-message-provider>
</n-config-provider>
</template>

<style scoped>
.app-update-card {
  position: fixed;
  left: calc(var(--sidebar-width, 220px) + 20px);
  bottom: 20px;
  z-index: calc(var(--z-popover, 11000) + 50);
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: min(376px, calc(100vw - var(--sidebar-width, 220px) - 40px));
  padding: 12px 14px;
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 12px;
  background: color-mix(in srgb, var(--panel) 96%, transparent);
  backdrop-filter: blur(14px);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.34), 0 0 0 1px rgba(255, 255, 255, 0.03) inset;
  color: var(--fg);
  transition: left 180ms ease;
}
.app-update-card.is-sidebar-collapsed {
  left: 84px;
  width: min(376px, calc(100vw - 104px));
}
.app-update-card-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}
.app-update-card-icon {
  position: relative;
  width: 30px;
  height: 30px;
  flex-shrink: 0;
  border-radius: 8px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.app-update-card-icon img {
  width: 18px;
  height: 18px;
  object-fit: contain;
}
.app-update-card-dot {
  position: absolute;
  top: -2px;
  right: -2px;
  width: 8px;
  height: 8px;
  border-radius: 999px;
  border: 1.5px solid var(--panel);
  background: var(--accent);
}
.app-update-card.is-downloaded .app-update-card-dot {
  background: var(--ok);
}
.app-update-card.is-downloading .app-update-card-dot {
  animation: updatePulse 1.3s ease-in-out infinite;
}
.app-update-card-copy {
  flex: 1;
  min-width: 0;
}
.app-update-card-title {
  color: var(--fg-strong);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.35;
}
.app-update-card-sub {
  margin-top: 2px;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.4;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.app-update-card-progress {
  width: 100%;
  height: 4px;
  border-radius: 999px;
  background: var(--panel-2);
  overflow: hidden;
}
.app-update-card-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
  transition: width 220ms linear;
}
.app-update-card-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.app-update-dismiss {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  flex-shrink: 0;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  font-size: 17px;
  line-height: 1;
}
.app-update-dismiss:hover {
  background: var(--panel-hover);
  color: var(--fg-strong);
}
.update-card-slide-enter-active,
.update-card-slide-leave-active {
  transition: opacity 200ms ease, transform 220ms cubic-bezier(0.22, 1, 0.36, 1);
}
.update-card-slide-enter-from,
.update-card-slide-leave-to {
  opacity: 0;
  transform: translateY(10px) scale(0.98);
}
.app-restart-overlay {
  position: fixed;
  inset: 0;
  z-index: 99990;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(10, 12, 16, 0.72);
  backdrop-filter: blur(10px);
}
.app-restart-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  width: min(360px, calc(100vw - 40px));
  padding: 28px 26px 24px;
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 16px;
  background: var(--panel);
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.5);
}
.app-restart-logo {
  position: relative;
  width: 58px;
  height: 58px;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 16px;
}
.app-restart-logo img {
  width: 34px;
  height: 34px;
  object-fit: contain;
}
.app-restart-ring {
  position: absolute;
  inset: 0;
  border-radius: 999px;
  border: 2px solid color-mix(in srgb, var(--border) 70%, transparent);
  border-top-color: var(--accent);
  animation: appRestartSpin 0.9s linear infinite;
}
.app-restart-card h3 {
  margin: 0 0 6px;
  font-size: 16px;
  font-weight: 600;
  color: var(--fg-strong);
}
.app-restart-stage {
  margin: 0 0 14px;
  font-size: 13px;
  color: var(--fg);
}
.app-restart-bar {
  position: relative;
  width: 100%;
  height: 4px;
  border-radius: 999px;
  background: var(--panel-2);
  overflow: hidden;
  margin-bottom: 12px;
}
.app-restart-bar span {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 38%;
  border-radius: 999px;
  background: var(--accent);
  animation: appRestartSlide 1.3s ease-in-out infinite;
}
.app-restart-hint {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.5;
}
.restart-overlay-fade-enter-active,
.restart-overlay-fade-leave-active {
  transition: opacity 180ms ease;
}
.restart-overlay-fade-enter-from,
.restart-overlay-fade-leave-to {
  opacity: 0;
}
@keyframes appRestartSpin {
  to { transform: rotate(360deg); }
}
@keyframes appRestartSlide {
  0% { left: -40%; }
  100% { left: 102%; }
}
@keyframes updatePulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.35; }
}
.window-resize-zone {
  position: fixed;
  /* Must sit ABOVE the titlebar (z=10500). The top edge / NW / NE corners
     overlap the first 8-12px of the titlebar; if the titlebar wins the
     stacking war, those pointerdowns get eaten as drags instead of resizes
     and the user can't grow/shrink the window from the top — which matches
     the bug report. Putting the zones above keeps Windows-standard behaviour:
     the very top edge is a resize handle, the rest of the titlebar is drag. */
  z-index: calc(var(--z-titlebar) + 100);
  -webkit-app-region: no-drag;
}
.window-resize-zone.n,
.window-resize-zone.s {
  left: 8px;
  right: 8px;
  height: 8px;
  cursor: ns-resize;
}
.window-resize-zone.n { top: 0; }
.window-resize-zone.s { bottom: 0; }
.window-resize-zone.e,
.window-resize-zone.w {
  top: 8px;
  bottom: 8px;
  width: 8px;
  cursor: ew-resize;
}
.window-resize-zone.e { right: 0; }
.window-resize-zone.w { left: 0; }
.window-resize-zone.ne,
.window-resize-zone.nw,
.window-resize-zone.se,
.window-resize-zone.sw {
  width: 12px;
  height: 12px;
}
.window-resize-zone.ne { top: 0; right: 0; cursor: nesw-resize; }
.window-resize-zone.nw { top: 0; left: 0; cursor: nwse-resize; }
.window-resize-zone.se { bottom: 0; right: 0; cursor: nwse-resize; }
.window-resize-zone.sw { bottom: 0; left: 0; cursor: nesw-resize; }

.titlebar-help {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  border: 1px solid currentColor;
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
}
.titlebar-cmd-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 8px;
  margin-right: 4px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: color-mix(in srgb, var(--panel-2) 72%, transparent);
  color: var(--muted);
  font-size: 11px;
  line-height: 1;
  cursor: pointer;
  -webkit-app-region: no-drag;
}
.titlebar-cmd-btn:hover {
  border-color: var(--border-strong);
  background: var(--panel-hover);
  color: var(--fg);
  transform: none;
}
.titlebar-cmd-kbd {
  padding: 1px 4px;
  border-radius: 4px;
  border: 1px solid var(--border);
  background: var(--card-bg);
  font: 600 10.5px/1.2 var(--mono);
  color: var(--muted-2);
}
.titlebar-ai-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 7px;
  margin-right: 4px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: color-mix(in srgb, var(--panel-2) 72%, transparent);
  color: var(--fg);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  -webkit-app-region: no-drag;
  transition: border-color 120ms ease, background 120ms ease, color 120ms ease;
}
.titlebar-ai-btn:hover {
  border-color: var(--border-strong);
  background: var(--panel-hover);
  color: var(--fg-strong);
  transform: none;
}
.titlebar-ai-btn.active {
  border-color: color-mix(in srgb, var(--accent) 48%, var(--border-strong));
  background: var(--accent-soft);
  color: var(--accent);
}
.titlebar-ai-btn.running:not(.active) {
  border-color: color-mix(in srgb, var(--accent) 34%, var(--border));
}
.titlebar-ai-icon {
  display: block;
  width: 14px;
  height: 14px;
  flex: 0 0 auto;
  border-radius: 3px;
  object-fit: contain;
}
.titlebar-ai-dot {
  width: 6px;
  height: 6px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--accent);
  animation: titlebarAiPulse 1.1s ease-in-out infinite;
}
.titlebar-ai-unread {
  display: inline-flex;
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: #047857;
  color: #ffffff;
  font: 700 9.5px/1 var(--mono);
  font-variant-numeric: tabular-nums;
}
@keyframes titlebarAiPulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.35; }
}
@media (max-width: 960px) {
  .titlebar-ai-kbd { display: none; }
}
@media (max-width: 820px) {
  .titlebar-cmd-label { display: none; }
}
@media (max-width: 720px) {
  .titlebar-ai-label { display: none; }
}

.onboarding-overlay {
  position: fixed;
  /* Leave space for the custom titlebar (see theme.css `--titlebar-h`). */
  top: var(--titlebar-h, 0);
  right: 0;
  bottom: 0;
  left: 0;
  z-index: var(--z-onboarding);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(8, 10, 14, 0.58);
  backdrop-filter: blur(8px);
}

.onboarding-card {
  width: min(760px, calc(100vw - 40px));
  max-height: min(620px, calc(100vh - var(--titlebar-h, 0px) - 48px));
  display: grid;
  grid-template-columns: minmax(200px, 224px) minmax(0, 1fr);
  overflow: hidden;
  color: var(--fg);
  background: var(--popover-bg);
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 16px;
  box-shadow: var(--shadow-md);
}

.onboarding-rail {
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: 18px 14px 14px;
  border-right: 1px solid var(--border);
  background: var(--panel-2);
}

.onboarding-intro {
  padding: 0 4px 16px;
}

.onboarding-kicker {
  color: var(--accent);
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
}

.onboarding-intro h2 {
  margin: 6px 0 0;
  color: var(--fg-strong);
  font-size: 17px;
  font-weight: 600;
  line-height: 1.25;
}

.onboarding-intro p {
  margin: 7px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
}

.onboarding-steps {
  min-height: 0;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.onboarding-step {
  width: 100%;
  min-width: 0;
  min-height: 38px;
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  align-items: center;
  gap: 8px;
  margin-bottom: 3px;
  padding: 6px 8px;
  border-color: transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  text-align: left;
  white-space: normal;
}

.onboarding-step:hover:not(:disabled) {
  border-color: transparent;
  background: var(--panel-hover);
  color: var(--fg);
}

.onboarding-step.active {
  border-color: var(--border);
  background: var(--popover-bg);
  color: var(--fg-strong);
}

.onboarding-step.done {
  color: var(--ok);
}

.onboarding-step-index {
  width: 22px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--border);
  border-radius: 50%;
  background: var(--panel);
  color: inherit;
  font-family: var(--mono);
  font-size: 11px;
}

.onboarding-step.active .onboarding-step-index {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}

.onboarding-step-label {
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  font-size: 11px;
  font-weight: 500;
  line-height: 1.35;
  text-overflow: ellipsis;
}

.onboarding-exit {
  align-self: flex-start;
  margin-top: auto;
  padding-inline: 8px;
  font-size: 11px;
}

.onboarding-content {
  min-width: 0;
  min-height: 360px;
  display: flex;
  flex-direction: column;
  background: var(--popover-bg);
}

.onboarding-head {
  flex: 0 0 auto;
  min-height: 54px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px 10px 20px;
  border-bottom: 1px solid var(--border);
}

.onboarding-progress {
  color: var(--muted);
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 600;
}

.onboarding-close {
  width: 32px;
  height: 32px;
  padding: 0;
  border-radius: 8px;
  color: var(--muted);
  font-size: 20px;
  line-height: 1;
}

.onboarding-main {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 34px 38px;
  overflow-y: auto;
}

.onboarding-main h3 {
  max-width: 28ch;
  margin: 0;
  color: var(--fg-strong);
  font-size: 22px;
  font-weight: 600;
  line-height: 1.25;
  text-wrap: balance;
}

.onboarding-main h3:focus {
  outline: none;
}

.onboarding-main h3:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 4px;
}

.onboarding-main p {
  max-width: 58ch;
  margin: 10px 0 0;
  color: var(--muted);
  font-size: 14px;
  line-height: 1.65;
  text-wrap: pretty;
}

.onboarding-action {
  align-self: flex-start;
  margin-top: 24px;
}

.onboarding-foot {
  flex: 0 0 auto;
  min-height: 58px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px 10px 20px;
  border-top: 1px solid var(--border);
  background: var(--panel-2);
}

.onboarding-nav {
  display: flex;
  align-items: center;
  gap: 6px;
}

.onboarding-skip {
  color: var(--muted);
}

@media (max-width: 720px) {
  .onboarding-overlay {
    padding: 12px;
  }
  .onboarding-card {
    width: 100%;
    max-height: calc(100vh - var(--titlebar-h, 0px) - 24px);
    grid-template-columns: 1fr;
    grid-template-rows: auto minmax(0, 1fr);
    border-radius: 12px;
  }
  .onboarding-rail {
    padding: 12px;
    border-right: 0;
    border-bottom: 1px solid var(--border);
  }
  .onboarding-intro {
    padding: 0 2px 10px;
  }
  .onboarding-intro p,
  .onboarding-exit {
    display: none;
  }
  .onboarding-steps {
    display: flex;
    gap: 4px;
    overflow-x: auto;
    overflow-y: hidden;
  }
  .onboarding-steps li {
    flex: 0 0 auto;
  }
  .onboarding-step {
    width: auto;
    min-height: 34px;
    grid-template-columns: 22px;
    margin: 0;
    padding: 5px 7px;
  }
  .onboarding-step-label {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
  }
  .onboarding-content {
    min-height: 0;
  }
  .onboarding-main {
    justify-content: flex-start;
    padding: 26px 22px;
  }
  .onboarding-main h3 {
    font-size: 20px;
  }
  .onboarding-foot {
    padding: 10px 12px;
  }
}

@media (max-width: 460px) {
  .onboarding-skip {
    display: none;
  }
  .onboarding-foot {
    justify-content: flex-end;
  }
  .onboarding-nav {
    width: 100%;
    justify-content: space-between;
  }
}

@media (prefers-reduced-transparency: reduce) {
  .onboarding-overlay {
    background: rgba(8, 10, 14, 0.82);
    backdrop-filter: none;
  }
}
</style>
