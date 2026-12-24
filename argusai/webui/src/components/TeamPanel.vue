<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { api } from '../api.js'
import { route, navigate } from '../router.js'
import { t } from '../i18n.js'
import { isImeKeydown } from '../ime.js'
import { showToast } from '../state.js'
import { useConfirm } from '../composables/useConfirm.js'
import { useLiveChannel } from '../composables/useLiveChannel.js'
import ListToolbar from './list/ListToolbar.vue'
import ListSelect from './list/ListSelect.vue'
import PageEmpty from './list/PageEmpty.vue'
import WorkbenchModal from './workbench/WorkbenchModal.vue'
import MarkdownText from './assistant/MarkdownText.vue'
import AssistantCard from './assistant/cards/AssistantCard.vue'
import { useSandboxBrowser } from '../composables/useSandboxBrowser.js'
import TeamModelPicker from './TeamModelPicker.vue'

const confirmDialog = useConfirm()
const sandboxBrowser = useSandboxBrowser()

const teams = ref([])
const loading = ref(false)
const searchQuery = ref('')
const statusFilter = ref('all')

const activeTeamId = ref('')
const teamDetail = ref(null)
const teamChat = ref([])
const pendingOutgoing = ref([])
let pendingOutgoingSeq = 0
const teamChatLoading = ref(false)
const activeMemberId = ref('')
const memberDetail = ref(null)
const memberSearch = ref('')
const memberAttentionOnly = ref(false)
const expandedConfirmMembers = ref(new Set())
const stagedBannerDecisions = reactive({})
const resumingRouting = ref(false)
const chatSearchOpen = ref(false)
const chatSearchQuery = ref('')
const decisionBusy = ref(false)
const decisionBusyByMember = reactive({})
const stagedToolDecisions = reactive({})
const sendingSteer = ref(false)
const chatBodyEl = ref(null)
const chatStreamEl = ref(null)
const bottomChromeEl = ref(null)
const jumpBottomOffset = ref(112)
const composerEl = ref(null)
const mentionMenuEl = ref(null)
const mentionOpen = ref(false)
const mentionQuery = ref('')
const mentionIndex = ref(0)
const fileInputEl = ref(null)
// Per-conversation state keyed by `${teamId}:${memberId || 'group'}`.
const draftByConv = reactive({})
const attachmentsByConv = reactive({})
const followScrollByConv = reactive({})
const chatTargetByTeam = reactive({})
// Group chat web toggle is an explicit per-send override (null = follow member default)
// so sending a group message never silently mutates every member record.
const groupWebOverride = ref(null) // null | true | false
const privateWebOverride = ref(null) // null | true | false
const teamGreenlight = ref(false)
const greenlightBusy = ref(false)
const stoppingTeam = ref(false)
const haltingMembers = reactive({})
const closingMembers = reactive({})
const avatarMenu = ref(null)
const avatarMenuEl = ref(null)
let avatarMenuTriggerEl = null
const showTokenStats = ref(false)
const tokenStats = ref(null)
const tokenStatsLoading = ref(false)

// Edit-team modal
const showEditTeam = ref(false)
const showObjectivePopover = ref(false)
const editTeamName = ref('')
const editTeamObjective = ref('')
const savingTeam = ref(false)

// Create-team modal
const showCreateTeam = ref(false)
const newTeamName = ref('')
const newTeamObjective = ref('')
const newTeamPreset = ref('')
const autoFilledTeamName = ref('')
const creatingTeam = ref(false)

// Member Inspector & Worktree Diff drawer
const showInspector = ref(false)
const diffLoading = ref(false)
const diffBusy = ref(false)
const memberDiff = ref(null)
const memberDiffError = ref('')

// Add/Edit-member modal
const showAddMember = ref(false)
const addMemberTargetTeamId = ref('')
const editingMemberId = ref('')
const memberBackend = ref('native')
const memberRuntimeId = ref('')
const memberUseWorktree = ref(false)
const memberRole = ref('')
const memberObjective = ref('')
const memberPermission = ref('readonly')
const memberModel = ref('')
const memberApprovalMode = ref('leader_auto')
const memberWebSearch = ref(true)
const addingMember = ref(false)
const modelCatalog = ref([])
const modelsLoading = ref(false)
const runtimeCatalog = ref([])
const runtimesLoading = ref(false)
const warmRuntimeIds = ref(new Set())
const showMemberModelPicker = ref(false)
const showTeamSandboxes = ref(false)
const teamSandboxes = ref([])
const teamSandboxesLoading = ref(false)
const showTasksLedger = ref(false)
const tasksLedgerTab = ref('tasks')
const teamTasks = ref([])
const teamTasksLoading = ref(false)
const teamTasksBusy = ref(false)
const newTaskTitle = ref('')
const newTaskOwnerRole = ref('')
const teamLedger = ref({ findings: [], artifacts: [], evidence_refs: [] })
const teamLedgerLoading = ref(false)
const teamSandboxSummary = computed(() => {
  const rows = Array.isArray(teamSandboxes.value) ? teamSandboxes.value : []
  let files = 0
  let size = 0
  for (const row of rows) {
    files += Number(row?.file_count || 0)
    size += Number(row?.total_size || row?.size || 0)
  }
  return { count: rows.length, files, size }
})
const exportMenuOpen = ref(false)

// Request sequence tokens for race-safe async updates
let teamsSeq = 0
let teamDetailSeq = 0
let teamChatSeq = 0
let memberSeq = 0
let tokenStatsSeq = 0
let sandboxesSeq = 0
let tasksSeq = 0
let teamTasksBusySeq = 0
let ledgerSeq = 0
let greenlightSeq = 0
let diffSeq = 0
let dirtyWhileHidden = false

const conversationKey = computed(() =>
  activeTeamId.value ? `${activeTeamId.value}:${activeMemberId.value || 'group'}` : '',
)

const steerDraft = computed({
  get: () => (conversationKey.value ? String(draftByConv[conversationKey.value] || '') : ''),
  set: (value) => {
    const key = conversationKey.value
    if (!key) return
    draftByConv[key] = String(value ?? '')
  },
})

const pendingAttachments = computed({
  get: () => (conversationKey.value ? (attachmentsByConv[conversationKey.value] || []) : []),
  set: (value) => {
    const key = conversationKey.value
    if (!key) return
    attachmentsByConv[key] = Array.isArray(value) ? value : []
  },
})

const chatFollowScroll = computed({
  get: () => (conversationKey.value ? followScrollByConv[conversationKey.value] !== false : true),
  set: (value) => {
    const key = conversationKey.value
    if (!key) return
    followScrollByConv[key] = Boolean(value)
  },
})

const chatTargetId = computed({
  get: () => (activeTeamId.value ? (chatTargetByTeam[activeTeamId.value] || 'all') : 'all'),
  set: (value) => {
    if (!activeTeamId.value) return
    chatTargetByTeam[activeTeamId.value] = String(value || 'all')
  },
})

// Tool picker (scoped members): load the real catalog, no manual typing.
const toolCatalog = ref([])
const toolsLoading = ref(false)
const toolSearch = ref('')
const toolRiskFilter = ref('all')
const selectedTools = ref(new Set())
// Delegation-control / team tools can never be granted to a leaf member —
// the backend strips them; hide them from the picker too.
const HIDDEN_TOOL_PREFIXES = ['team_', 'spawn_', 'run_subagent', 'spawn_agent']
const HIDDEN_TOOL_NAMES = new Set([
  'send_agent_input', 'pause_agent', 'resume_agent', 'close_agent', 'wait_for_agents',
  'list_agents', 'get_agent',
])

// Suggested tool presets per common role so the user rarely types anything.
const ROLE_TOOL_SUGGESTIONS = {
  recon: ['http_probe', 'fetch_page_source', 'network_discover_hosts', 'dns_lookup'],
  'vuln-analyst': ['http_probe', 'sqli_probe_param', 'ssrf_probe_url_param', 'idor_compare_request'],
  reporter: ['export_task_report', 'show_structured_card'],
  'surface-mapper': ['network_discover_hosts', 'network_scan_ports', 'network_fingerprint_services'],
  'tech-fingerprint': ['http_probe', 'fetch_page_source', 'network_fingerprint_services', 'extract_page_text'],
  'static-analyst': ['binary_list_functions', 'binary_disassemble', 'binary_decompile'],
  'crypto-spotter': ['sandbox_eval_js', 'js_eval_unpack'],
}

function roleSuggestionsFor(role) {
  return ROLE_TOOL_SUGGESTIONS[String(role || '').trim().toLowerCase()] || []
}

const statusFilterOptions = computed(() => [
  { label: t('team.filterAll'), value: 'all' },
  { label: t('team.statusRunning'), value: 'running' },
  { label: t('team.statusAttention'), value: 'attention' },
  { label: t('team.statusIdle'), value: 'idle' },
  { label: t('team.statusFailed'), value: 'failed' },
  { label: t('team.statusEmpty'), value: 'empty' },
])

const presetOptions = computed(() => [
  { value: '', label: t('team.presetCustom'), desc: t('team.presetCustomDesc') },
  { value: 'web_audit', label: t('team.presetWebAudit'), desc: 'recon · vuln-analyst · reporter' },
  { value: 'recon_sweep', label: t('team.presetReconSweep'), desc: 'surface-mapper · tech-fingerprint' },
  { value: 'reverse_triage', label: t('team.presetReverseTriage'), desc: 'static-analyst · crypto-spotter' },
])

const roleQuickChips = [
  'recon',
  'vuln-analyst',
  'reporter',
  'surface-mapper',
  'tech-fingerprint',
  'static-analyst',
  'crypto-spotter',
]

function riskRank(risk) {
  return { high: 0, 'medium-high': 1, medium: 2, 'medium-low': 3, low: 4 }[risk] ?? 5
}
function riskLabel(risk) {
  return {
    high: t('team.riskHigh'),
    'medium-high': t('team.riskHigh'),
    medium: t('team.riskMedium'),
    'medium-low': t('team.riskMedium'),
    low: t('team.riskLow'),
  }[risk] || t('team.riskLow')
}
function riskClass(risk) {
  if (risk === 'high' || risk === 'medium-high') return 'high'
  if (risk === 'medium' || risk === 'medium-low') return 'medium'
  return 'low'
}

const toolRiskByName = computed(() => {
  const map = new Map()
  for (const tl of toolCatalog.value) {
    if (tl?.name) map.set(String(tl.name), tl.risk || 'low')
  }
  return map
})

function toolRiskFor(tool) {
  if (tool?.risk) return String(tool.risk)
  return toolRiskByName.value.get(String(tool?.name || '')) || 'medium'
}

function highestRiskForTools(tools) {
  if (!Array.isArray(tools) || !tools.length) return 'low'
  let best = 'low'
  for (const tl of tools) {
    const r = toolRiskFor(tl)
    if (riskRank(r) < riskRank(best)) best = r
  }
  return best
}

async function loadToolCatalog() {
  if (toolCatalog.value.length || toolsLoading.value) return
  toolsLoading.value = true
  try {
    const res = await api.call('list_assistant_tools', '')
    const tools = (res && res.tools) || []
    toolCatalog.value = tools
      .filter(tl => {
        const n = String(tl.name || '')
        if (HIDDEN_TOOL_NAMES.has(n)) return false
        return !HIDDEN_TOOL_PREFIXES.some(p => n.startsWith(p))
      })
      .sort((a, b) => riskRank(a.risk) - riskRank(b.risk) || String(a.name).localeCompare(String(b.name)))
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    toolsLoading.value = false
  }
}

const selectedMemberModelLabel = computed(() => {
  if (!memberModel.value) return t('team.modelDefault')
  const found = modelCatalog.value.find(item => String(item.value || '') === memberModel.value)
  return found?.label || found?.model || memberModel.value
})

const acpRuntimes = computed(() =>
  runtimeCatalog.value.filter(item => String(item?.backend || '') === 'acp'),
)

const selectedAcpRuntime = computed(() =>
  acpRuntimes.value.find(item => String(item?.id || '') === memberRuntimeId.value) || null,
)

async function loadModelCatalog(refresh = false) {
  if (!refresh && (modelCatalog.value.length || modelsLoading.value)) return
  modelsLoading.value = true
  try {
    const res = await api.call('list_team_member_models', !!refresh)
    modelCatalog.value = res?.ok && Array.isArray(res.models) ? res.models : []
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    modelsLoading.value = false
  }
}

async function loadAcpRuntimes() {
  if (runtimesLoading.value) return
  runtimesLoading.value = true
  try {
    // list_agent_runtimes is the bridge wrapper around discover_agent_runtimes().
    const [res, warmRes] = await Promise.all([
      api.call('list_agent_runtimes'),
      api.call('list_acp_warm_runtimes').catch(() => null),
    ])
    runtimeCatalog.value = res?.ok && Array.isArray(res.runtimes) ? res.runtimes : []
    const warmIds = new Set()
    const rawWarm = warmRes?.runtimes || warmRes?.warm_runtimes || warmRes?.ids || []
    if (Array.isArray(rawWarm)) {
      for (const item of rawWarm) {
        const id = typeof item === 'string' ? item : String(item?.runtime_id || item?.id || '')
        if (id) warmIds.add(id)
      }
    }
    warmRuntimeIds.value = warmIds
    if (!memberRuntimeId.value && acpRuntimes.value.length) {
      const firstAvail = acpRuntimes.value.find(rt => rt.enabled !== false && rt.probe?.available)
      memberRuntimeId.value = String((firstAvail || acpRuntimes.value[0])?.id || '')
    }
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    runtimesLoading.value = false
  }
}

const toolRiskFilterOptions = computed(() => [
  { value: 'all', label: t('team.riskAll') },
  { value: 'low', label: t('team.riskLow') },
  { value: 'medium', label: t('team.riskMedium') },
  { value: 'high', label: t('team.riskHigh') },
])

const filteredToolCatalog = computed(() => {
  const q = toolSearch.value.trim().toLowerCase()
  const rf = toolRiskFilter.value
  return toolCatalog.value.filter(tl => {
    if (rf !== 'all' && riskClass(tl.risk) !== rf) return false
    if (!q) return true
    return `${tl.name || ''} ${tl.description || ''}`.toLowerCase().includes(q)
  })
})

const allFilteredSelected = computed(() =>
  filteredToolCatalog.value.length > 0
  && filteredToolCatalog.value.every(tl => selectedTools.value.has(tl.name)),
)

function isToolSelected(name) {
  return selectedTools.value.has(name)
}
function toggleTool(name) {
  const next = new Set(selectedTools.value)
  if (next.has(name)) next.delete(name)
  else next.add(name)
  selectedTools.value = next
}
function toggleSelectAllFiltered() {
  const next = new Set(selectedTools.value)
  if (allFilteredSelected.value) {
    for (const tl of filteredToolCatalog.value) next.delete(tl.name)
  } else {
    for (const tl of filteredToolCatalog.value) next.add(tl.name)
  }
  selectedTools.value = next
}
function applyRoleSuggestion() {
  const picks = roleSuggestionsFor(memberRole.value)
  if (!picks.length) return
  const avail = new Set(toolCatalog.value.map(tl => tl.name))
  const next = new Set(selectedTools.value)
  for (const p of picks) if (avail.has(p)) next.add(p)
  selectedTools.value = next
}
function clearSelectedTools() {
  selectedTools.value = new Set()
}

const canSubmitMember = computed(() => {
  if (addingMember.value) return false
  if (!memberRole.value.trim() || !memberObjective.value.trim()) return false
  if (memberBackend.value === 'acp' && !editingMemberId.value && !memberRuntimeId.value) return false
  if (memberPermission.value === 'scoped' && selectedTools.value.size === 0) return false
  return true
})

const inDetail = computed(() => !!activeTeamId.value && !!teamDetail.value)
const members = computed(() => (teamDetail.value?.members) || [])

const filteredMembers = computed(() => {
  const q = memberSearch.value.trim().toLowerCase()
  let list = members.value
  if (memberAttentionOnly.value) {
    list = list.filter(m => {
      const tools = m?.pending_confirmation?.pending_tools
      return Array.isArray(tools) && tools.length > 0
    })
  }
  if (!q) return list
  return list.filter(m =>
    [m.role, m.objective, m.summary, m.status_message]
      .filter(Boolean)
      .some(v => String(v).toLowerCase().includes(q)),
  )
})

const activeFilterMember = computed(() =>
  members.value.find(m => m.agent_id === activeMemberId.value) || null,
)

const inspectedMember = computed(() => {
  const summary = activeFilterMember.value
  const detail = memberDetail.value
  if (summary && detail) return { ...summary, ...detail }
  return detail || summary || null
})

const membersNeedingConfirmation = computed(() =>
  members.value.filter(m => {
    const tools = m?.pending_confirmation?.pending_tools
    return Array.isArray(tools) && tools.length > 0
  }),
)

watch(() => membersNeedingConfirmation.value.length, (count) => {
  if (count === 0 && memberAttentionOnly.value) memberAttentionOnly.value = false
})

const chatTargetOptions = computed(() => [
  {
    value: 'all',
    label: t('team.targetAll', { n: members.value.length }),
  },
  ...members.value.map(m => ({
    value: String(m.agent_id || ''),
    label: `@${m.role || 'member'}`,
  })),
])

const chatTargetMember = computed(() =>
  members.value.find(m => m.agent_id === chatTargetId.value) || null,
)

const webToggleLabel = computed(() => {
  const val = activeMemberId.value ? privateWebOverride.value : groupWebOverride.value
  if (val === null) {
    if (activeMemberId.value) {
      const enabled = activeFilterMember.value?.allow_web_search !== false
      return `${t('team.webSearch')} · ${enabled ? t('team.stateOn', null, 'On') : t('team.stateOff', null, 'Off')}`
    }
    return `${t('team.webSearch')} · ${t('team.webFollowMember', null, 'Auto')}`
  }
  return val
    ? `${t('team.webSearch')} · ${t('team.stateOn', null, 'On')}`
    : `${t('team.webSearch')} · ${t('team.stateOff', null, 'Off')}`
})

const webToggleActive = computed(() => {
  const val = activeMemberId.value ? privateWebOverride.value : groupWebOverride.value
  if (val !== null) return val
  return activeMemberId.value ? activeFilterMember.value?.allow_web_search !== false : false
})

const webToggleTitle = computed(() =>
  activeMemberId.value
    ? t('team.webTogglePrivateHint', null, 'Toggle web search override for this message only (does not mutate member defaults).')
    : t('team.webToggleGroupHint', null, 'Cycles Auto (keep each member setting) → On → Off for this send only; never mutates member records.'),
)

function cycleWebOverride() {
  if (activeMemberId.value) {
    const memberDefault = activeFilterMember.value?.allow_web_search !== false
    if (privateWebOverride.value === null) privateWebOverride.value = !memberDefault
    else privateWebOverride.value = null
    return
  }
  if (groupWebOverride.value === null) groupWebOverride.value = true
  else if (groupWebOverride.value === true) groupWebOverride.value = false
  else groupWebOverride.value = null
}

function fuzzyMentionScore(label, query) {
  const source = String(label || '').toLowerCase()
  const q = String(query || '').toLowerCase()
  if (!q) return 0
  if (source.startsWith(q)) return 0
  const includes = source.indexOf(q)
  if (includes >= 0) return 10 + includes
  let cursor = 0
  let score = 50
  for (const ch of q) {
    const found = source.indexOf(ch, cursor)
    if (found < 0) return -1
    score += found - cursor
    cursor = found + 1
  }
  return score
}

const mentionCandidates = computed(() => {
  const candidates = [
    { agent_id: 'all', role: 'all', label: t('team.targetEveryone') },
    ...members.value.map(m => ({
      agent_id: String(m.agent_id || ''),
      role: String(m.role || 'member'),
      label: String(m.role || 'member'),
      status: m.status,
    })),
  ]
  return candidates
    .map(item => ({ ...item, score: fuzzyMentionScore(item.label, mentionQuery.value) }))
    .filter(item => item.score >= 0)
    .sort((a, b) => a.score - b.score || a.label.localeCompare(b.label))
    .slice(0, 8)
})

function resizeComposer() {
  const el = composerEl.value
  if (!el) return
  el.style.height = 'auto'
  const nextHeight = Math.min(Math.max(el.scrollHeight || 38, 38), 160)
  el.style.height = `${nextHeight}px`
}

function updateMentionState(event) {
  resizeComposer()
  if (activeMemberId.value) {
    mentionOpen.value = false
    return
  }
  const el = event?.target || composerEl.value
  const cursor = Number(el?.selectionStart ?? steerDraft.value.length)
  const before = steerDraft.value.slice(0, cursor)
  // Match @ anywhere before the caret (Chinese text commonly has no space).
  const match = before.match(/@([^\s@]*)$/)
  if (!match) {
    mentionOpen.value = false
    mentionQuery.value = ''
    return
  }
  mentionQuery.value = match[1] || ''
  mentionIndex.value = 0
  mentionOpen.value = true
}

async function pickMention(candidate) {
  const el = composerEl.value
  const cursor = Number(el?.selectionStart ?? steerDraft.value.length)
  const before = steerDraft.value.slice(0, cursor)
  const match = before.match(/@([^\s@]*)$/)
  if (!match) return
  const atIndex = cursor - (match[1]?.length || 0) - 1
  const token = candidate.agent_id === 'all' ? '@all ' : `@${candidate.role} `
  steerDraft.value = steerDraft.value.slice(0, atIndex) + token + steerDraft.value.slice(cursor)
  mentionOpen.value = false
  mentionQuery.value = ''
  await nextTick()
  resizeComposer()
  el?.focus()
  const caret = atIndex + token.length
  el?.setSelectionRange?.(caret, caret)
}

function scrollMentionIntoView() {
  nextTick(() => {
    const el = mentionMenuEl.value?.querySelector?.(`[data-mention-index="${mentionIndex.value}"]`)
    el?.scrollIntoView?.({ block: 'nearest' })
  })
}

function onComposerKeyup(event) {
  if (isImeKeydown(event)) return
  if (['ArrowDown', 'ArrowUp', 'Enter', 'Escape'].includes(event.key)) return
  updateMentionState(event)
}

function onComposerKeydown(event) {
  if (isImeKeydown(event)) return
  if (mentionOpen.value && mentionCandidates.value.length) {
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      mentionIndex.value = (mentionIndex.value + 1) % mentionCandidates.value.length
      scrollMentionIntoView()
      return
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault()
      mentionIndex.value = (mentionIndex.value - 1 + mentionCandidates.value.length) % mentionCandidates.value.length
      scrollMentionIntoView()
      return
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      pickMention(mentionCandidates.value[mentionIndex.value])
      return
    }
    if (event.key === 'Escape') {
      event.preventDefault()
      mentionOpen.value = false
      return
    }
  }
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    sendSteer()
  }
}

function onEditTeamNameKeydown(event) {
  if (isImeKeydown(event)) return
  if (event.key === 'Enter') {
    event.preventDefault()
    saveTeamEdit()
  }
}

function onNewTeamNameKeydown(event) {
  if (isImeKeydown(event)) return
  if (event.key === 'Enter') {
    event.preventDefault()
    createTeam()
  }
}

// Match backend argusai/gui/teams.py:402-420 word-boundary + longest-match @mention parsing.
function escapeRegExp(value) {
  return String(value || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}
const MENTION_LEFT = '(?<![A-Za-z0-9_@])@'
const MENTION_RIGHT = '(?![\\p{L}\\p{N}_·-]|\\.[A-Za-z0-9])'
const MENTION_ALL_RE = new RegExp(`${MENTION_LEFT}(?:all|everyone|全体成员|全体|全员)${MENTION_RIGHT}`, 'iu')

function stripCodeSpans(text) {
  const src = String(text || '')
  if (!src.includes('`') && !src.includes('~')) return src
  let out = ''
  let i = 0
  const n = src.length
  while (i < n) {
    const ch = src[i]
    const atLineStart = i === 0 || src[i - 1] === '\n'
    if (atLineStart) {
      let j = i
      while (j < n && (src[j] === ' ' || src[j] === '\t')) j += 1
      if (j < n && (src[j] === '`' || src[j] === '~')) {
        const fenceChar = src[j]
        let k = j
        while (k < n && src[k] === fenceChar) k += 1
        const fenceLen = k - j
        if (fenceLen >= 3) {
          const nl = src.indexOf('\n', k)
          const info = nl === -1 ? src.slice(k) : src.slice(k, nl)
          if (fenceChar !== '`' || !info.includes('`')) {
            if (nl === -1) {
              out += ' '
              break
            }
            let pos = nl + 1
            let closed = false
            while (pos < n) {
              let lineEnd = src.indexOf('\n', pos)
              if (lineEnd === -1) lineEnd = n
              const line = src.slice(pos, lineEnd).replace(/^[ \t]+/, '').replace(/[ \t\r]+$/, '')
              if (line.length >= fenceLen && [...line].every(c => c === fenceChar)) {
                pos = lineEnd < n ? lineEnd + 1 : n
                closed = true
                break
              }
              pos = lineEnd < n ? lineEnd + 1 : n
            }
            out += ' '
            i = closed ? pos : n
            continue
          }
        }
      }
    }
    if (ch === '`') {
      let k = i
      while (k < n && src[k] === '`') k += 1
      const tickLen = k - i
      let closePos = -1
      let search = k
      while (search < n) {
        const nxt = src.indexOf('`', search)
        if (nxt === -1) break
        let end = nxt
        while (end < n && src[end] === '`') end += 1
        if (end - nxt === tickLen) {
          closePos = end
          break
        }
        search = end
      }
      if (closePos !== -1) {
        out += ' '
        i = closePos
        continue
      }
      out += src.slice(i, k)
      i = k
      continue
    }
    out += ch
    i += 1
  }
  return out
}

function hasExplicitAllMention(text) {
  return MENTION_ALL_RE.test(stripCodeSpans(text))
}

function mentionRecipientIds(text) {
  const source = stripCodeSpans(text).toLowerCase()
  if (MENTION_ALL_RE.test(source)) return []
  const matches = []
  for (const m of members.value) {
    if (String(m?.status || '') === 'closed') continue
    const role = String(m.role || '').trim().toLowerCase()
    if (!role) continue
    const re = new RegExp(`${MENTION_LEFT}${escapeRegExp(role)}${MENTION_RIGHT}`, 'giu')
    let match
    while ((match = re.exec(source)) !== null) {
      matches.push({ start: match.index, length: role.length, agentId: String(m.agent_id || '') })
      if (match[0].length === 0) break
    }
  }
  const longest = new Map()
  for (const hit of matches) {
    longest.set(hit.start, Math.max(longest.get(hit.start) || 0, hit.length))
  }
  const ids = []
  for (const hit of matches) {
    if (hit.length === longest.get(hit.start) && hit.agentId && !ids.includes(hit.agentId)) {
      ids.push(hit.agentId)
    }
  }
  return ids
}

const runningTeamMembers = computed(() =>
  members.value.filter(m => ['running', 'queued', 'closing'].includes(String(m.status || ''))),
)

const visibleTypingMembers = computed(() =>
  activeMemberId.value
    ? runningTeamMembers.value.filter(m => m.agent_id === activeMemberId.value)
    : runningTeamMembers.value,
)

function memberSessionId(agentId) {
  const id = String(agentId || '')
  if (id) {
    const m = members.value.find(x => String(x.agent_id || '') === id)
    const detail = memberDetail.value && String(memberDetail.value.agent_id || '') === id
      ? memberDetail.value
      : null
    const sid = String(detail?.child_session_id || m?.child_session_id || '').trim()
    if (sid) return sid
  }
  return activeTeamId.value ? `team-${activeTeamId.value}` : ''
}

function messageSessionId(item) {
  const direct = String(item?.child_session_id || '').trim()
  if (direct) return direct
  if (item?.agent_id) {
    const id = String(item.agent_id)
    const m = members.value.find(x => String(x.agent_id || '') === id)
    const detail = memberDetail.value && String(memberDetail.value.agent_id || '') === id
      ? memberDetail.value
      : null
    const sid = String(detail?.child_session_id || m?.child_session_id || '').trim()
    if (sid) return sid
  }
  if (activeMemberId.value) {
    const activeSid = String(memberDetail.value?.child_session_id || activeFilterMember.value?.child_session_id || '').trim()
    if (activeSid) return activeSid
  }
  return activeTeamId.value ? `team-${activeTeamId.value}` : ''
}

const visibleStreamingMembers = computed(() => {
  if (chatSearchQuery.value.trim()) return []
  const rows = visibleTeamChat.value
  const out = []
  for (const member of visibleTypingMembers.value) {
    const detail = memberDetail.value && memberDetail.value.agent_id === member.agent_id
      ? memberDetail.value
      : null
    const summaryTs = Number(member?.streaming_updated_at || 0)
    const detailTs = Number(detail?.streaming_updated_at || 0)
    const merged = detail ? { ...member, ...detail } : member
    const source = detail && summaryTs > detailTs ? member : merged
    const streamVis = String(source?.streaming_visibility ?? source?.visibility ?? '').trim().toLowerCase()
    if (!activeMemberId.value && streamVis === 'private') continue
    if (activeMemberId.value && streamVis === 'group') continue
    const fullText = String(source?.streaming_text ?? '').trim()
    const preview = String(source?.streaming_preview ?? '').trim()
    const status = String(source?.streaming_status ?? '').trim()
    const body = fullText || preview
    if (!body) continue
    const normalized = body.replace(/\s+/g, ' ').trim()
    let finalized = false
    for (let i = rows.length - 1; i >= Math.max(0, rows.length - 12); i -= 1) {
      const row = rows[i]
      if (!row || row.type === 'activity' || row.type === 'event' || row.type === 'pass' || row.role === 'user') continue
      if (row.agent_id !== member.agent_id) continue
      const content = String(row.content || '').replace(/\s+/g, ' ').trim()
      if (content && (content === normalized || (normalized.length >= 3800 && content.endsWith(normalized)))) {
        finalized = true
      }
      break
    }
    if (finalized) continue
    out.push({
      agent_id: member.agent_id,
      role: member.role || 'member',
      status,
      body,
    })
  }
  return out
})

// Same set the main assistant folds behind "工具调用 · N 项". Model-authored
// cards stay visible; only the tool-result rows collapse.
const TEAM_TOOL_BLOCK_TYPES = new Set([
  'probe_result',
  'command_result',
  'channel_delivery',
  'tool_trace',
  'tool_skipped',
  'reverse_result',
  'runtime_trace',
  'sandbox_file',
  'sandbox_run',
  'sandbox_env',
  'vulnerability_evidence',
  'attack_chain',
  'request_replay',
  'oob_event',
  'desktop_observe',
  'proxy_result',
  'api_inventory',
  'security_card',
  'case_evidence',
  'file_resource_view',
])

function isTeamToolBlock(block) {
  if (!block || typeof block !== 'object') return false
  if (block.render_policy === 'model_authored' || block.source === 'model') return false
  if (block.type === 'file_resource_view' && block.source_tool === 'show_file_resource_view') return false
  return TEAM_TOOL_BLOCK_TYPES.has(block.type)
}

function partitionTeamBlocks(item) {
  const blocks = Array.isArray(item?.blocks) ? item.blocks : []
  const primary = []
  const toolResults = []
  for (const block of blocks) {
    if (isTeamToolBlock(block)) toolResults.push(block)
    else primary.push(block)
  }
  const hasText = Boolean(String(item?.content || '').trim())
  const toolOnly = !hasText && primary.length === 0 && toolResults.length > 0
  return {
    primary,
    toolResults,
    // One stray trace can sit inline. Two or more (or a tool-only turn)
    // collapse to the same chip the assistant uses.
    foldTools: toolOnly ? toolResults.length >= 1 : toolResults.length >= 2,
  }
}

const visibleTeamChat = computed(() => {
  const selected = activeMemberId.value
  const q = chatSearchQuery.value.trim().toLowerCase()
  const tid = activeTeamId.value
  const serverIds = new Set(teamChat.value.map(item => String(item?.id || '')).filter(Boolean))
  const extraPending = pendingOutgoing.value
    .filter(p => p.teamId === tid && !serverIds.has(String(p.serverId || p.message?.id || '')))
    .map(p => p.message)
  const combined = extraPending.length
    ? [...teamChat.value, ...extraPending].sort((a, b) => {
        const tsDiff = Number(a?.timestamp || 0) - Number(b?.timestamp || 0)
        if (tsDiff !== 0) return tsDiff
        const seqA = Number(a?.sequence || 0)
        const seqB = Number(b?.sequence || 0)
        const hasSeqA = seqA > 0
        const hasSeqB = seqB > 0
        if (hasSeqA !== hasSeqB) return hasSeqA ? -1 : 1
        if (hasSeqA && seqA !== seqB) return seqA - seqB
        return String(a?.id || '').localeCompare(String(b?.id || ''))
      })
    : teamChat.value
  const rows = !selected
    ? combined.filter(item => String(item.visibility || 'group') !== 'private')
    : combined.filter(item => {
        if (String(item.visibility || 'group') !== 'private') return false
        const participants = Array.isArray(item.participant_agent_ids)
          ? item.participant_agent_ids
          : []
        return participants.includes(selected)
      })

  const filteredRows = q
    ? rows.filter(item => {
        const hay = [
          item.content,
          item.role_name,
          item.sender_role,
          Array.isArray(item.tool_names) ? item.tool_names.join(' ') : '',
          Array.isArray(item.target_roles) ? item.target_roles.join(' ') : '',
          Array.isArray(item.attachments) ? item.attachments.map(a => a?.name || '').join(' ') : '',
        ].filter(Boolean).join(' ').toLowerCase()
        return hay.includes(q)
      })
    : rows

  // Consecutive tool-only turns from the same member within 5 minutes collapse
  // into one compact activity row instead of a wall of separate pills.
  const merged = []
  for (const raw of filteredRows) {
    const item = { ...raw }
    const previous = merged[merged.length - 1]
    const prevTs = Number(previous?.timestamp || 0)
    const itemTs = Number(item?.timestamp || 0)
    const prevMs = prevTs ? (prevTs < 1e12 ? prevTs * 1000 : prevTs) : 0
    const itemMs = itemTs ? (itemTs < 1e12 ? itemTs * 1000 : itemTs) : 0
    const withinGap = !prevMs || !itemMs || Math.abs(itemMs - prevMs) <= 5 * 60_000
    if (
      item.type === 'activity'
      && previous?.type === 'activity'
      && previous.agent_id === item.agent_id
      && withinGap
    ) {
      previous.tool_names = [
        ...new Set([...(previous.tool_names || []), ...(item.tool_names || [])]),
      ]
      previous.activity_count = Number(previous.activity_count || 1) + Number(item.activity_count || 1)
      previous.timestamp = Math.max(Number(previous.timestamp || 0), Number(item.timestamp || 0))
      continue
    }
    if (item.type === 'activity') item.activity_count = Number(item.activity_count || 1)
    else if (item.type !== 'event' && item.type !== 'pass') item.blockGroups = partitionTeamBlocks(item)
    merged.push(item)
  }
  return merged
})

function shouldShowChatTime(item, index) {
  if (!item || item.type === 'activity' || item.type === 'event' || item.type === 'pass') return false
  const ts = Number(item.timestamp)
  if (!ts || formatTime(ts) === '—') return false
  const rows = visibleTeamChat.value
  for (let i = index - 1; i >= 0; i -= 1) {
    const prev = rows[i]
    if (!prev || prev.type === 'activity' || prev.type === 'event' || prev.type === 'pass') continue
    const prevTs = Number(prev.timestamp)
    if (!prevTs) break
    const ms = ts < 1e12 ? ts * 1000 : ts
    const prevMs = prevTs < 1e12 ? prevTs * 1000 : prevTs
    if (Math.floor(ms / 60_000) === Math.floor(prevMs / 60_000)) return false
    break
  }
  return true
}

function toggleChatSearch() {
  if (chatSearchOpen.value) {
    chatSearchOpen.value = false
    chatSearchQuery.value = ''
  } else {
    chatSearchOpen.value = true
  }
}

function formatEventDetail(ev) {
  const raw = ev?.detail
  if (raw == null || raw === '') return ''
  if (typeof raw === 'string') return raw
  try {
    return JSON.stringify(raw)
  } catch (_) {
    return String(raw)
  }
}

function messageTargetsText(item) {
  const roles = Array.isArray(item?.target_roles) ? item.target_roles.filter(Boolean) : []
  if (!roles.length) return ''
  const isBroadcast = item?.broadcast === true
    || item?.target_scope === 'all'
    || (members.value.length > 0 && roles.length >= members.value.length)
  if (isBroadcast) {
    return item?.role === 'user' ? t('team.targetEveryone') : ''
  }
  return roles.map(role => `@${role}`).join(', ')
}

const filteredTeams = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const sf = statusFilter.value
  return teams.value.filter(tm => {
    const overall = tm.status?.overall || 'empty'
    if (sf && sf !== 'all' && overall !== sf) return false
    if (!q) return true
    const roles = (tm.members_preview || []).map(m => m.role || '').join(' ')
    return `${tm.name || ''} ${tm.objective || ''} ${roles}`.toLowerCase().includes(q)
  })
})

const overviewStats = computed(() => {
  let activeTeams = 0
  let runningMembers = 0
  let attentionCount = 0
  for (const tm of teams.value) {
    const st = tm.status || {}
    if (st.overall === 'running' || st.overall === 'attention') activeTeams += 1
    runningMembers += Number(st.active || 0)
    attentionCount += Number(st.attention || 0)
  }
  return {
    totalTeams: teams.value.length,
    activeTeams,
    runningMembers,
    attentionCount,
  }
})

function stripMarkdownPreview(text) {
  return String(text || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/```[\s\S]*$/g, ' ')
    .replace(/~~~[\s\S]*?~~~/g, ' ')
    .replace(/~~~[\s\S]*$/g, ' ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*$/g, '$1')
    .replace(/^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/gm, ' ')
    .replace(/^\s*\|\s*/gm, '')
    .replace(/\s*\|\s*$/gm, '')
    .replace(/\s*\|\s*/g, ' ')
    .replace(/^\s{0,3}(?:#{1,6}\s+|(?:>+\s*)+|(?:[-*+]|\d+\.)\s+)/gm, '')
    .replace(/<\/?[A-Za-z][A-Za-z0-9-]*(?:\s+[^<>]*)?\/?>/g, '')
    .replace(/\*\*([^*\n]+)\*\*/g, '$1')
    .replace(/__([^_\n]+)__/g, '$1')
    .replace(/~~([^~\n]+)~~/g, '$1')
    .replace(/(^|[\s([{"'])_([^_\n]+)_(?=$|[\s.,!?;:)\]}"'])/g, '$1$2')
    .replace(/(^|[\s([{"'])\*([^*\n]+)\*(?=$|[\s.,!?;:)\]}"'])/g, '$1$2')
    .replace(/`+/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

function monogram(text) {
  const s = String(text || '').trim()
  if (!s) return 'TM'
  const prefix = s.split(/[·・:：/]+/)[0].trim()
  if (!prefix) return 'TM'
  // Chinese specialist names like "漏洞猎人B·注入与输入面" -> "猎B", "验证员A" -> "验A"
  const cjkIndexed = prefix.match(/[\u4e00-\u9fff]*?([\u4e00-\u9fff])(?:员|者|师|手|人)?([A-Za-z0-9])$/)
  if (cjkIndexed) {
    return `${cjkIndexed[1]}${cjkIndexed[2].toUpperCase()}`
  }
  const cjkAny = prefix.match(/([\u4e00-\u9fff]).*?([A-Za-z0-9])\b/)
  if (cjkAny && /[\u4e00-\u9fff]/.test(prefix)) {
    return `${cjkAny[1]}${cjkAny[2].toUpperCase()}`
  }
  const prefixChars = Array.from(prefix)
  if (/[\u4e00-\u9fff]/.test(prefix)) {
    return prefixChars.find(ch => /[\u4e00-\u9fff]/.test(ch)) || prefixChars[0]
  }
  const parts = prefix.split(/[\s\-_/]+/).filter(Boolean)
  if (parts.length >= 2) {
    const a = Array.from(parts[0])[0] || ''
    const b = Array.from(parts[1])[0] || ''
    return (a + b).toUpperCase()
  }
  return prefixChars.slice(0, 2).join('').toUpperCase()
}

const AVATAR_TONES = ['tone-blue', 'tone-violet', 'tone-teal', 'tone-amber', 'tone-rose', 'tone-emerald']
function avatarToneClass(text) {
  const s = String(text || '').trim()
  if (!s) return 'tone-blue'
  let hash = 0
  for (let i = 0; i < s.length; i++) hash = ((hash * 31) + s.charCodeAt(i)) >>> 0
  return AVATAR_TONES[hash % AVATAR_TONES.length]
}

async function copyTeamObjective() {
  const text = String(teamDetail.value?.objective || '').trim()
  if (!text) return
  const ok = await copyTextToClipboard(text)
  showToast(
    ok ? t('team.copied', null, 'Copied') : t('team.copyFailed', null, 'Failed to copy'),
    ok ? 'ok' : 'error',
  )
}

function statusKind(overall) {
  if (overall === 'running') return 'running'
  if (overall === 'attention') return 'attention'
  if (overall === 'failed') return 'failed'
  if (overall === 'empty') return 'empty'
  return 'idle'
}

function statusPillClass(overall) {
  return {
    running: 'info',
    attention: 'warn',
    failed: 'err',
    idle: '',
    empty: '',
  }[overall] || ''
}

function statusLabel(summary) {
  const o = summary?.overall || 'empty'
  const key = {
    running: 'team.statusRunning',
    attention: 'team.statusAttention',
    failed: 'team.statusFailed',
    idle: 'team.statusIdle',
    empty: 'team.statusEmpty',
  }[o] || 'team.statusIdle'
  return t(key)
}

function memberStatusKind(m) {
  if (m?.deferred_start) return 'standby'
  const pending = m?.pending_confirmation?.pending_tools
  if (Array.isArray(pending) && pending.length) return 'attention'
  const status = String(m?.status || '')
  if (status === 'needs_confirmation') return 'attention'
  if (status === 'closing') return 'closing'
  if (status === 'running' || status === 'queued') return 'running'
  if (status === 'failed') return 'failed'
  if (status === 'paused') return 'paused'
  if (status === 'completed') return 'done'
  if (status === 'closed') return 'closed'
  return 'idle'
}

function memberPillClass(m) {
  return {
    running: 'info',
    closing: 'warn',
    attention: 'warn',
    paused: 'warn',
    failed: 'err',
    done: 'ok',
    standby: '',
    closed: '',
    idle: '',
  }[memberStatusKind(m)] || ''
}

function memberStatusLabel(m) {
  if (m?.deferred_start) return t('team.mStatusStandby')
  const kind = memberStatusKind(m)
  if (kind === 'attention') return t('team.mStatusNeedsConfirm', null, 'Needs confirmation')
  const status = String(m?.status || '')
  const key = {
    running: ['team.mStatusRunning'],
    queued: ['team.mStatusQueued'],
    closing: ['team.mStatusClosing', null, 'Closing…'],
    paused: ['team.mStatusPaused'],
    completed: ['team.mStatusCompleted'],
    failed: ['team.mStatusFailed'],
    closed: ['team.mStatusClosed'],
  }[status]
  if (key) return key.length === 1 ? t(key[0]) : t(key[0], key[1], key[2])
  return t('team.mStatusIdle')
}

function latestPrivatePreview(agentId) {
  const id = String(agentId || '')
  if (!id) return ''
  const rows = teamChat.value
  for (let i = rows.length - 1; i >= 0; i -= 1) {
    const item = rows[i]
    if (String(item?.visibility || '') !== 'private') continue
    if (item?.type === 'activity') continue
    const participants = Array.isArray(item?.participant_agent_ids) ? item.participant_agent_ids : []
    const involved = participants.includes(id)
      || String(item?.agent_id || '') === id
      || String(item?.sender_agent_id || '') === id
    if (!involved) continue
    const text = String(item?.content || '').trim()
    if (text) return text
  }
  return ''
}

function memberActivityLine(m) {
  if (!m) return ''
  const pending = m.pending_confirmation?.pending_tools
  if (Array.isArray(pending) && pending.length) {
    return t('team.pendingConfirm', { name: pending[0]?.name || 'tool' })
  }
  if (m.deferred_start) {
    return stripMarkdownPreview(m.objective) || t('team.mStatusStandby')
  }
  if (m.status === 'closing') {
    return stripMarkdownPreview(m.status_message) || t('team.mStatusClosing', null, 'Closing…')
  }
  if (m.status === 'paused') {
    return stripMarkdownPreview(m.status_message) || t('team.mStatusPaused')
  }
  if (m.status === 'running' || m.status === 'queued') {
    return stripMarkdownPreview(m.status_message || m.objective) || t('team.mStatusRunning')
  }
  // The member row opens a private thread. The agent summary is the last
  // thing they said in any room, so using it here pasted group replies
  // onto the private entry.
  return stripMarkdownPreview(latestPrivatePreview(m.agent_id) || m.objective || '')
}

function formatTime(value) {
  const numeric = Number(value)
  if (!numeric) return '—'
  const date = new Date(numeric < 1e12 ? numeric * 1000 : numeric)
  if (Number.isNaN(date.getTime())) return '—'
  const now = new Date()
  const delta = now.getTime() - date.getTime()
  if (delta >= 0 && delta < 60_000) return t('team.timeJustNow')
  if (delta >= 0 && delta < 3_600_000) {
    return t('team.timeMinutesAgo', { n: Math.max(1, Math.floor(delta / 60_000)) })
  }
  const clock = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  if (date.toDateString() === now.toDateString()) return clock
  const yesterday = new Date(now)
  yesterday.setDate(now.getDate() - 1)
  if (date.toDateString() === yesterday.toDateString()) {
    return `${t('team.timeYesterday')} ${clock}`
  }
  const sameYear = date.getFullYear() === now.getFullYear()
  const day = date.toLocaleDateString([], sameYear
    ? { month: '2-digit', day: '2-digit' }
    : { year: 'numeric', month: '2-digit', day: '2-digit' })
  return `${day} ${clock}`
}

function formatFullTime(value) {
  const numeric = Number(value)
  if (!numeric) return ''
  const date = new Date(numeric < 1e12 ? numeric * 1000 : numeric)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString()
}

function formatBytes(value) {
  const n = Number(value || 0)
  if (!n) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  const index = Math.min(units.length - 1, Math.floor(Math.log(n) / Math.log(1024)))
  return `${(n / (1024 ** index)).toFixed(index ? 1 : 0)} ${units[index]}`
}

function formatTokens(value) {
  const n = Number(value || 0)
  if (n < 1000) return String(n)
  if (n < 1_000_000) return `${(n / 1000).toFixed(n >= 10_000 ? 0 : 1)}K`
  return `${(n / 1_000_000).toFixed(1)}M`
}

function bytesToBase64(bytes) {
  let binary = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return btoa(binary)
}

async function addAttachmentFiles(files) {
  const next = [...pendingAttachments.value]
  for (const file of [...(files || [])]) {
    if (next.length >= 8) break
    if (file.size > 32 * 1024 * 1024) {
      showToast(t('team.attachmentTooLarge', { name: file.name }), 'error')
      continue
    }
    const raw = new Uint8Array(await file.arrayBuffer())
    next.push({
      id: `team-att-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      type: 'file',
      name: file.name || 'attachment',
      mime: file.type || 'application/octet-stream',
      size: file.size,
      data_base64: bytesToBase64(raw),
    })
  }
  pendingAttachments.value = next
}

async function onAttachmentFiles(event) {
  const files = [...(event?.target?.files || [])]
  if (event?.target) event.target.value = ''
  await addAttachmentFiles(files)
}

async function onComposerPaste(event) {
  const clipboard = event?.clipboardData
  if (!clipboard) return
  const imageFiles = []
  for (const item of [...(clipboard.items || [])]) {
    if (item.kind !== 'file' || !String(item.type || '').startsWith('image/')) continue
    const file = item.getAsFile?.()
    if (file) imageFiles.push(file)
  }
  // Some WebView2 builds expose clipboard files but omit DataTransfer.items.
  if (!imageFiles.length) {
    for (const file of [...(clipboard.files || [])]) {
      if (String(file.type || '').startsWith('image/')) imageFiles.push(file)
    }
  }
  if (!imageFiles.length) return // preserve normal Ctrl+V text behavior
  event.preventDefault()
  await addAttachmentFiles(imageFiles)
}

function removeAttachment(id) {
  pendingAttachments.value = pendingAttachments.value.filter(item => item.id !== id)
}

function formatPartialErrors(errors) {
  if (!Array.isArray(errors) || !errors.length) return ''
  return errors.map(item => {
    if (typeof item === 'string') return item
    return [item?.role || item?.agent_id, item?.error || item?.message].filter(Boolean).join(': ')
  }).filter(Boolean).join('; ')
}

function formatPrettyJson(value) {
  let target = value
  if (typeof target === 'string') {
    const trimmed = target.trim()
    if ((trimmed.startsWith('{') && trimmed.endsWith('}')) || (trimmed.startsWith('[') && trimmed.endsWith(']'))) {
      try {
        target = JSON.parse(trimmed)
      } catch (_) { /* keep original string */ }
    }
  }
  try {
    return JSON.stringify(target ?? {}, null, 2)
  } catch (_) {
    return String(value ?? '')
  }
}

function formatCompactArgs(value) {
  try {
    const raw = JSON.stringify(value ?? {})
    return raw.length > 140 ? `${raw.slice(0, 140)}…` : raw
  } catch (_) {
    return String(value ?? '')
  }
}

function isBackendRestartError(message) {
  return /positional arguments|takes from 2 to 4|takes 2 positional arguments|Unknown API method/i.test(String(message || ''))
}

async function copyTextToClipboard(text) {
  const str = String(text ?? '')
  try {
    if (navigator?.clipboard?.writeText) {
      await navigator.clipboard.writeText(str)
      return true
    }
  } catch (_) { /* fallback below */ }
  try {
    const ta = document.createElement('textarea')
    ta.value = str
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(ta)
    return ok
  } catch (_) {
    return false
  }
}

async function copyMessage(item) {
  const ok = await copyTextToClipboard(String(item?.content || ''))
  showToast(
    ok ? t('team.copied', null, 'Copied') : t('team.copyFailed', null, 'Failed to copy'),
    ok ? 'ok' : 'error',
  )
}

function exportChat(format) {
  exportMenuOpen.value = false
  const rows = visibleTeamChat.value
  const teamName = String(teamDetail.value?.name || activeTeamId.value || 'team').replace(/[^\w\-\u4e00-\u9fa5]+/g, '_')
  const room = activeFilterMember.value ? `dm-${String(activeFilterMember.value.role || 'member').replace(/[^\w\-\u4e00-\u9fa5]+/g, '_')}` : 'group'
  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
  let body = ''
  let mime = 'text/plain;charset=utf-8'
  let ext = 'txt'
  if (format === 'json') {
    body = JSON.stringify({
      team_id: activeTeamId.value,
      team_name: teamDetail.value?.name || '',
      room: activeMemberId.value ? 'private' : 'group',
      member_id: activeMemberId.value || null,
      exported_at: new Date().toISOString(),
      messages: rows.map(item => ({
        id: item.id,
        type: item.type,
        role: item.role,
        role_name: item.role_name,
        timestamp: item.timestamp,
        visibility: item.visibility || 'group',
        target_roles: item.target_roles || [],
        tool_names: item.tool_names || [],
        activity_count: item.activity_count || undefined,
        content: item.content || '',
      })),
    }, null, 2)
    mime = 'application/json;charset=utf-8'
    ext = 'json'
  } else {
    const lines = [
      `# ${teamDetail.value?.name || 'Team'} — ${activeFilterMember.value ? `@${activeFilterMember.value.role}` : t('team.groupChat')}`,
      '',
    ]
    for (const item of rows) {
      const ts = formatFullTime(item.timestamp)
      if (item.type === 'activity') {
        const count = Number(item.activity_count || 1) > 1 ? ` ×${item.activity_count}` : ''
        lines.push(`> [${ts}] **${item.role_name || 'member'}** ${t('team.usedTools')} \`${(item.tool_names || []).join(', ')}\`${count}`)
        lines.push('')
      } else if (item.type === 'event') {
        const text = String(item.content || '').trim()
        if (text) lines.push(`> [${ts}] ${text}`)
        else lines.push(`> [${ts}]`)
        lines.push('')
      } else if (item.type === 'pass') {
        const reason = String(item.reason || item.content || '').trim()
        lines.push(`> [${ts}] @${item.role_name || item.sender_role || 'member'} ${t('team.passedLabel')}${reason ? ` · ${reason}` : ''}`)
        lines.push('')
      } else {
        const who = item.role === 'user' ? t('team.roleLead') : `@${item.role_name || 'member'}`
        const targetsText = messageTargetsText(item)
        const targets = targetsText ? ` → ${targetsText}` : ''
        lines.push(`### ${who}${targets} (${ts})`)
        if (String(item.content || '').trim()) lines.push('', String(item.content || ''))
        if ((item.tool_names || []).length) lines.push('', `${t('team.usedTools')}: \`${item.tool_names.join(', ')}\``)
        lines.push('')
      }
    }
    body = lines.join('\n')
    mime = 'text/markdown;charset=utf-8'
    ext = 'md'
  }
  const blob = new Blob([body], { type: mime })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `argusai-team-${teamName}-${room}-${stamp}.${ext}`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  showToast(t('team.exported', { format: ext.toUpperCase() }, `Exported ${ext.toUpperCase()}`), 'ok')
}

async function openTokenStats() {
  const teamId = activeTeamId.value
  if (!teamId) return
  const seq = ++tokenStatsSeq
  tokenStats.value = null
  showTokenStats.value = true
  tokenStatsLoading.value = true
  try {
    const res = await api.call('get_team_token_usage', teamId)
    if (seq !== tokenStatsSeq || activeTeamId.value !== teamId) return
    if (!res?.ok) throw new Error(res?.error || t('team.tokenLoadFailed'))
    tokenStats.value = res
  } catch (e) {
    if (seq !== tokenStatsSeq || activeTeamId.value !== teamId) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === tokenStatsSeq) tokenStatsLoading.value = false
  }
}

async function loadTeams() {
  const seq = ++teamsSeq
  loading.value = true
  try {
    const res = await api.call('list_teams')
    if (seq !== teamsSeq) return
    teams.value = (res && res.teams) || []
  } catch (e) {
    if (seq !== teamsSeq) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === teamsSeq) loading.value = false
  }
}

async function loadTeamDetail(teamId, { quiet = false } = {}) {
  if (!teamId) return
  const seq = ++teamDetailSeq
  try {
    const res = await api.call('get_team', teamId)
    if (seq !== teamDetailSeq || activeTeamId.value !== teamId) return
    if (res && res.ok) {
      teamDetail.value = res.team
      teamGreenlight.value = Boolean(res.team?.greenlight)
      const ms = res.team?.members || []
      if (activeMemberId.value && !ms.some(m => m.agent_id === activeMemberId.value)) {
        activeMemberId.value = ''
        memberDetail.value = null
        showInspector.value = false
        chatTargetId.value = 'all'
      } else if (
        chatTargetId.value !== 'all'
        && !ms.some(m => m.agent_id === chatTargetId.value && m.status !== 'closed')
      ) {
        chatTargetId.value = 'all'
      }
      if (ms.some(m => Array.isArray(m?.pending_confirmation?.pending_tools) && m.pending_confirmation.pending_tools.length)) {
        loadToolCatalog()
      }
    } else if (!quiet) {
      showToast(res?.error || t('team.loadFailed'), 'error')
    }
  } catch (e) {
    if (seq !== teamDetailSeq || activeTeamId.value !== teamId) return
    if (!quiet) showToast(t('toast.error', { msg: e.message || e }), 'error')
  }
}

function isTeamChatNearBottom(threshold = 80) {
  const el = chatBodyEl.value
  if (!el) return true
  return el.scrollHeight - el.scrollTop - el.clientHeight <= threshold
}

function scrollTeamChatToBottom() {
  const el = chatBodyEl.value
  if (!el) return
  el.scrollTop = el.scrollHeight
}

let scrollRafId = 0
let scrollTimerId = 0
function cancelPendingScroll() {
  if (scrollRafId) {
    cancelAnimationFrame(scrollRafId)
    scrollRafId = 0
  }
  if (scrollTimerId) {
    clearTimeout(scrollTimerId)
    scrollTimerId = 0
  }
}

function pinTeamChatToBottom() {
  cancelPendingScroll()
  const expectedKey = conversationKey.value
  nextTick(() => {
    if (conversationKey.value !== expectedKey || !chatFollowScroll.value) return
    scrollTeamChatToBottom()
    scrollRafId = requestAnimationFrame(() => {
      scrollRafId = 0
      if (conversationKey.value !== expectedKey || !chatFollowScroll.value) return
      scrollTeamChatToBottom()
      scrollTimerId = setTimeout(() => {
        scrollTimerId = 0
        if (conversationKey.value !== expectedKey || !chatFollowScroll.value) return
        scrollTeamChatToBottom()
      }, 80)
    })
  })
}

function onTeamChatScroll() {
  const near = isTeamChatNearBottom(80)
  chatFollowScroll.value = near
  if (!near) cancelPendingScroll()
}

function jumpTeamChatToBottom() {
  chatFollowScroll.value = true
  pinTeamChatToBottom()
}

let chatResizeObserver = null
let bottomChromeObserver = null
let prevChromeHeight = 0
function bindTeamChatFollow() {
  chatResizeObserver?.disconnect()
  chatResizeObserver = null
  const stream = chatStreamEl.value
  if (stream && typeof ResizeObserver !== 'undefined') {
    chatResizeObserver = new ResizeObserver(() => {
      if (chatFollowScroll.value) scrollTeamChatToBottom()
    })
    chatResizeObserver.observe(stream)
  }
  bottomChromeObserver?.disconnect()
  bottomChromeObserver = null
  const chrome = bottomChromeEl.value
  if (chrome && typeof ResizeObserver !== 'undefined') {
    const updateOffset = () => {
      const nextOffset = Math.ceil(chrome.getBoundingClientRect().height || 112)
      const delta = prevChromeHeight ? nextOffset - prevChromeHeight : 0
      prevChromeHeight = nextOffset
      jumpBottomOffset.value = nextOffset
      if (delta > 0 && (chatFollowScroll.value || isTeamChatNearBottom(80 + delta))) {
        chatFollowScroll.value = true
        scrollTeamChatToBottom()
      } else if (delta !== 0 && chatFollowScroll.value) {
        scrollTeamChatToBottom()
      }
    }
    prevChromeHeight = 0
    updateOffset()
    bottomChromeObserver = new ResizeObserver(updateOffset)
    bottomChromeObserver.observe(chrome)
  }
}

watch([chatStreamEl, bottomChromeEl], () => {
  bindTeamChatFollow()
}, { flush: 'post' })

async function loadTeamChat(teamId, { quiet = false, scrollBottom = false } = {}) {
  if (!teamId) return
  const seq = ++teamChatSeq
  if (!quiet) teamChatLoading.value = true
  try {
    const res = await api.call('get_team_chat', teamId)
    if (seq !== teamChatSeq || activeTeamId.value !== teamId) return
    if (res?.ok) {
      const nextMessages = Array.isArray(res.messages) ? res.messages : []
      teamChat.value = nextMessages
      if (pendingOutgoing.value.length) {
        const now = Date.now()
        const presentIds = new Set(nextMessages.map(item => String(item?.id || '')).filter(Boolean))
        pendingOutgoing.value = pendingOutgoing.value.filter((p) => {
          if (p.teamId !== teamId) return true
          if (!p.serverId) return true
          if (presentIds.has(String(p.serverId))) return false
          if (p.serverAcceptedAt && now - p.serverAcceptedAt > 5000) return false
          return true
        })
      }
      if (scrollBottom) chatFollowScroll.value = true
      if (scrollBottom || chatFollowScroll.value) {
        await nextTick()
        bindTeamChatFollow()
        pinTeamChatToBottom()
      }
    } else if (!quiet) {
      showToast(res?.error || t('team.loadFailed'), 'error')
    }
  } catch (e) {
    if (seq !== teamChatSeq || activeTeamId.value !== teamId) return
    if (!quiet) showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === teamChatSeq && activeTeamId.value === teamId) teamChatLoading.value = false
  }
}

async function openTeamSandboxes() {
  const teamId = activeTeamId.value
  if (!teamId) return
  const seq = ++sandboxesSeq
  teamSandboxes.value = []
  showTeamSandboxes.value = true
  teamSandboxesLoading.value = true
  try {
    const res = await api.call('get_team_sandboxes', teamId)
    if (seq !== sandboxesSeq || activeTeamId.value !== teamId) return
    if (!res?.ok) throw new Error(res?.error || t('team.sandboxLoadFailed'))
    teamSandboxes.value = Array.isArray(res.sandboxes) ? res.sandboxes : []
  } catch (e) {
    if (seq !== sandboxesSeq || activeTeamId.value !== teamId) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === sandboxesSeq) teamSandboxesLoading.value = false
  }
}

function browseMemberSandbox(row) {
  const sessionId = String(row?.session_id || '')
  if (!sessionId) return
  showTeamSandboxes.value = false
  sandboxBrowser.openPanel(sessionId)
}

function dedupeLedgerItems(items, keyFn) {
  const list = Array.isArray(items) ? items : []
  const seen = new Set()
  const out = []
  for (const item of list) {
    if (item == null) continue
    const key = keyFn(item)
    if (!key || seen.has(key)) continue
    seen.add(key)
    out.push(item)
  }
  return out
}

const ledgerFallbackIds = new WeakMap()
let nextLedgerFallbackId = 1

function ledgerFallbackKey(item) {
  let objId = ledgerFallbackIds.get(item)
  if (!objId) {
    objId = nextLedgerFallbackId++
    ledgerFallbackIds.set(item, objId)
  }
  return `obj:${objId}`
}

function ledgerItemKey(item) {
  if (typeof item === 'string') {
    const val = item.trim()
    return val ? `str:${val}` : ''
  }
  if (item && typeof item === 'object') {
    for (const idKey of ['id', 'finding_id', 'fingerprint']) {
      const val = String(item[idKey] ?? '').trim()
      if (val) return `${idKey}:${val.toLowerCase()}`
    }
    for (const refKey of ['artifact_id', 'evidence_id', 'ref', 'path']) {
      const val = String(item[refKey] ?? '').trim()
      if (val) return `${refKey}:${val}`
    }
    const firstNonEmpty = (...values) => {
      for (const value of values) {
        const trimmed = String(value ?? '').trim()
        if (trimmed) return trimmed
      }
      return ''
    }
    const title = firstNonEmpty(item.title, item.name, item.summary).toLowerCase()
    const severity = String(item.severity ?? '').trim().toLowerCase()
    const target = firstNonEmpty(item.location, item.url, item.target, item.endpoint)
    if (title || target) return `sig:${JSON.stringify([title, severity, target])}`
    try {
      const sorted = Object.fromEntries(Object.keys(item).sort().map(k => [k, item[k]]))
      return `json:${JSON.stringify(sorted)}`
    } catch (_) {
      return ledgerFallbackKey(item)
    }
  }
  const val = String(item ?? '').trim()
  return val ? `str:${val}` : ''
}

function ledgerItemTitle(item) {
  if (typeof item === 'string') return item
  if (item && typeof item === 'object') {
    return String(item.title || item.name || item.path || item.ref || item.summary || item.id || JSON.stringify(item))
  }
  return String(item ?? '')
}

function ledgerItemDetail(item) {
  if (!item || typeof item !== 'object') return ''
  const title = ledgerItemTitle(item)
  const desc = String(item.summary || item.description || item.note || item.evidence || '').trim()
  return desc && desc !== title ? desc : ''
}

const dedupedLedger = computed(() => ({
  findings: dedupeLedgerItems(teamLedger.value?.findings, ledgerItemKey),
  artifacts: dedupeLedgerItems(teamLedger.value?.artifacts, ledgerItemKey),
  evidence_refs: dedupeLedgerItems(teamLedger.value?.evidence_refs, ledgerItemKey),
}))

const hasAnyLedgerEntries = computed(() =>
  dedupedLedger.value.findings.length > 0
  || dedupedLedger.value.artifacts.length > 0
  || dedupedLedger.value.evidence_refs.length > 0,
)

function taskStatusLabel(status) {
  return {
    pending: t('team.taskStatusPending'),
    in_progress: t('team.taskStatusInProgress'),
    blocked: t('team.taskStatusBlocked'),
    completed: t('team.taskStatusCompleted'),
  }[String(status || 'pending')] || t('team.taskStatusPending')
}

function taskStatusClass(task) {
  const s = String(task?.status || 'pending')
  if (s === 'completed') return 'ok'
  if (s === 'in_progress') return 'info'
  if (s === 'blocked' || (Array.isArray(task?.blocked_by) && task.blocked_by.length)) return 'warn'
  return ''
}

async function loadTeamTasks(teamId) {
  if (!teamId) return
  const seq = ++tasksSeq
  teamTasksLoading.value = true
  try {
    const res = await api.listTeamTasks(teamId)
    if (seq !== tasksSeq || activeTeamId.value !== teamId) return
    if (res && res.ok === false) throw new Error(res?.error || t('team.taskLoadFailed'))
    const rows = Array.isArray(res) ? res : (Array.isArray(res?.tasks) ? res.tasks : [])
    teamTasks.value = rows
  } catch (e) {
    if (seq !== tasksSeq || activeTeamId.value !== teamId) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === tasksSeq) teamTasksLoading.value = false
  }
}

async function loadTeamLedger(teamId) {
  if (!teamId) return
  const seq = ++ledgerSeq
  teamLedgerLoading.value = true
  try {
    const res = await api.getTeamLedger(teamId)
    if (seq !== ledgerSeq || activeTeamId.value !== teamId) return
    if (res && res.ok === false) throw new Error(res?.error || t('team.ledgerLoadFailed'))
    const raw = (res && typeof res.ledger === 'object' && res.ledger) ? res.ledger : (res || {})
    teamLedger.value = {
      findings: Array.isArray(raw.findings) ? raw.findings : [],
      artifacts: Array.isArray(raw.artifacts) ? raw.artifacts : [],
      evidence_refs: Array.isArray(raw.evidence_refs) ? raw.evidence_refs : [],
    }
  } catch (e) {
    if (seq !== ledgerSeq || activeTeamId.value !== teamId) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === ledgerSeq) teamLedgerLoading.value = false
  }
}

function openTasksLedger(tab = 'tasks') {
  const teamId = activeTeamId.value
  if (!teamId) return
  tasksLedgerTab.value = tab === 'ledger' ? 'ledger' : 'tasks'
  showTasksLedger.value = true
  loadTeamTasks(teamId)
  loadTeamLedger(teamId)
}

function onTasksLedgerTabKeydown(event) {
  let nextTab = ''
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    nextTab = tasksLedgerTab.value === 'tasks' ? 'ledger' : 'tasks'
  } else if (event.key === 'Home') {
    nextTab = 'tasks'
  } else if (event.key === 'End') {
    nextTab = 'ledger'
  } else {
    return
  }
  event.preventDefault()
  const tablist = event.currentTarget
  tasksLedgerTab.value = nextTab
  nextTick(() => {
    const nextEl = tablist?.querySelector?.(`#team-tasks-ledger-tab-${nextTab}`)
    nextEl?.focus?.()
  })
}

async function createTeamTask() {
  const teamId = activeTeamId.value
  const title = newTaskTitle.value.trim()
  if (!teamId || !title || teamTasksBusy.value) return
  const seq = ++teamTasksBusySeq
  teamTasksBusy.value = true
  try {
    const ownerId = newTaskOwnerRole.value.trim()
    const ownerMember = ownerId ? members.value.find(m => String(m.agent_id || '') === ownerId) : null
    const payload = { title }
    if (ownerMember?.role) payload.owner_role = String(ownerMember.role)
    if (ownerMember?.agent_id) payload.owner_agent_id = String(ownerMember.agent_id)
    const res = await api.upsertTeamTask(teamId, payload)
    if (seq !== teamTasksBusySeq || activeTeamId.value !== teamId) return
    if (!res || res.ok === false) throw new Error(res?.error || t('team.taskSaveFailed'))
    newTaskTitle.value = ''
    newTaskOwnerRole.value = ''
    await loadTeamTasks(teamId)
  } catch (e) {
    if (seq !== teamTasksBusySeq || activeTeamId.value !== teamId) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === teamTasksBusySeq) teamTasksBusy.value = false
  }
}

async function transitionTeamTask(task, nextStatus) {
  const teamId = activeTeamId.value
  const taskId = String(task?.id || '')
  if (!teamId || !taskId || teamTasksBusy.value) return
  const seq = ++teamTasksBusySeq
  teamTasksBusy.value = true
  try {
    const res = await api.upsertTeamTask(teamId, { id: taskId, status: nextStatus })
    if (seq !== teamTasksBusySeq || activeTeamId.value !== teamId) return
    if (!res || res.ok === false) throw new Error(res?.error || t('team.taskSaveFailed'))
    await loadTeamTasks(teamId)
  } catch (e) {
    if (seq !== teamTasksBusySeq || activeTeamId.value !== teamId) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === teamTasksBusySeq) teamTasksBusy.value = false
  }
}

async function removeTeamTask(task) {
  const teamId = activeTeamId.value
  const taskId = String(task?.id || '')
  if (!teamId || !taskId || teamTasksBusy.value) return
  const seq = ++teamTasksBusySeq
  teamTasksBusy.value = true
  try {
    const res = await api.deleteTeamTask(teamId, taskId)
    if (seq !== teamTasksBusySeq || activeTeamId.value !== teamId) return
    if (!res || res.ok === false) throw new Error(res?.error || t('team.taskDeleteFailed'))
    await loadTeamTasks(teamId)
  } catch (e) {
    if (seq !== teamTasksBusySeq || activeTeamId.value !== teamId) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    if (seq === teamTasksBusySeq) teamTasksBusy.value = false
  }
}

async function resumeTeamRouting() {
  const teamId = activeTeamId.value
  if (!teamId || resumingRouting.value) return
  resumingRouting.value = true
  try {
    const res = await api.resumeTeamRouting(teamId)
    if (activeTeamId.value !== teamId) return
    if (!res?.ok) throw new Error(res?.error || t('team.resumeRoutingFailed'))
    showToast(t('team.resumeRoutingDone'), 'ok')
    await Promise.all([
      loadTeamDetail(teamId, { quiet: true }),
      loadTeamChat(teamId, { quiet: true }),
    ])
  } catch (e) {
    if (activeTeamId.value !== teamId) return
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    resumingRouting.value = false
  }
}

async function loadMember(agentId, { quiet = false, scrollBottom = false } = {}) {
  const teamId = activeTeamId.value
  if (!teamId || !agentId) return
  const seq = ++memberSeq
  try {
    const res = await api.call('get_team_member', teamId, agentId)
    if (seq !== memberSeq || activeTeamId.value !== teamId || activeMemberId.value !== agentId) return
    if (res && res.ok) {
      const payload = (res.agent && typeof res.agent === 'object') ? res.agent : res
      memberDetail.value = payload
      if (Array.isArray(payload?.pending_confirmation?.pending_tools) && payload.pending_confirmation.pending_tools.length) {
        loadToolCatalog()
      }
      if (scrollBottom) {
        chatFollowScroll.value = true
        pinTeamChatToBottom()
      }
    } else if (!quiet) {
      showToast(res?.error || t('team.loadFailed'), 'error')
    }
  } catch (e) {
    if (seq !== memberSeq || activeTeamId.value !== teamId || activeMemberId.value !== agentId) return
    if (!quiet) showToast(t('toast.error', { msg: e.message || e }), 'error')
  }
}

function routerSupportsTeamParams() {
  return Boolean(route?.params && Object.prototype.hasOwnProperty.call(route.params, 'teamId'))
}

function syncRouteForTeam(teamId, memberId = '') {
  if (!routerSupportsTeamParams()) return
  const nextPath = teamId
    ? (memberId ? `/team/${encodeURIComponent(teamId)}/${encodeURIComponent(memberId)}` : `/team/${encodeURIComponent(teamId)}`)
    : '/team'
  if (route.raw !== `#${nextPath}`) navigate(nextPath)
}

function resetDiffState() {
  diffSeq += 1
  memberDiff.value = null
  memberDiffError.value = ''
  diffLoading.value = false
  diffBusy.value = false
}

function openTeam(teamId, initialMemberId = '', { syncRoute = true } = {}) {
  cancelPendingScroll()
  resetDiffState()
  activeTeamId.value = teamId
  activeMemberId.value = initialMemberId || ''
  memberDetail.value = null
  teamDetail.value = null
  teamChat.value = []
  showInspector.value = false
  groupWebOverride.value = null
  privateWebOverride.value = null
  mentionOpen.value = false
  mentionQuery.value = ''
  chatSearchOpen.value = false
  chatSearchQuery.value = ''
  exportMenuOpen.value = false
  memberAttentionOnly.value = false
  expandedConfirmMembers.value = new Set()
  for (const k of Object.keys(stagedBannerDecisions)) delete stagedBannerDecisions[k]
  showTasksLedger.value = false
  teamTasksBusySeq += 1
  teamTasksBusy.value = false
  teamTasks.value = []
  newTaskTitle.value = ''
  newTaskOwnerRole.value = ''
  teamLedger.value = { findings: [], artifacts: [], evidence_refs: [] }
  if (!chatTargetByTeam[teamId]) chatTargetByTeam[teamId] = 'all'
  const shouldScroll = followScrollByConv[conversationKey.value] !== false
  if (syncRoute) syncRouteForTeam(teamId, initialMemberId || '')
  const tasks = [
    loadTeamDetail(teamId),
    loadTeamChat(teamId, { scrollBottom: shouldScroll }),
  ]
  if (initialMemberId) tasks.push(loadMember(initialMemberId, { quiet: true }))
  Promise.all(tasks)
  nextTick(() => {
    bindTeamChatFollow()
    resizeComposer()
  })
}

function backToTeams({ syncRoute = true } = {}) {
  cancelPendingScroll()
  resetDiffState()
  activeTeamId.value = ''
  teamDetail.value = null
  teamChat.value = []
  activeMemberId.value = ''
  memberDetail.value = null
  showInspector.value = false
  mentionOpen.value = false
  chatSearchOpen.value = false
  chatSearchQuery.value = ''
  exportMenuOpen.value = false
  memberAttentionOnly.value = false
  expandedConfirmMembers.value = new Set()
  for (const k of Object.keys(stagedBannerDecisions)) delete stagedBannerDecisions[k]
  showTasksLedger.value = false
  teamTasksBusySeq += 1
  teamTasksBusy.value = false
  teamTasks.value = []
  newTaskTitle.value = ''
  newTaskOwnerRole.value = ''
  teamLedger.value = { findings: [], artifacts: [], evidence_refs: [] }
  if (syncRoute) syncRouteForTeam('', '')
  loadTeams()
}

function openGroupChat({ syncRoute = true } = {}) {
  cancelPendingScroll()
  resetDiffState()
  activeMemberId.value = ''
  memberDetail.value = null
  showInspector.value = false
  privateWebOverride.value = null
  mentionOpen.value = false
  mentionQuery.value = ''
  exportMenuOpen.value = false
  if (syncRoute) syncRouteForTeam(activeTeamId.value, '')
  nextTick(() => {
    bindTeamChatFollow()
    resizeComposer()
    if (chatFollowScroll.value) pinTeamChatToBottom()
  })
}

function openMember(agentId, { syncRoute = true } = {}) {
  cancelPendingScroll()
  resetDiffState()
  activeMemberId.value = agentId
  memberDetail.value = null
  privateWebOverride.value = null
  mentionOpen.value = false
  mentionQuery.value = ''
  exportMenuOpen.value = false
  if (syncRoute) syncRouteForTeam(activeTeamId.value, agentId)
  loadMember(agentId)
  nextTick(() => {
    bindTeamChatFollow()
    resizeComposer()
    if (chatFollowScroll.value) pinTeamChatToBottom()
  })
}

function toggleInspector() {
  showInspector.value = !showInspector.value
  if (showInspector.value && activeMemberId.value) {
    loadMember(activeMemberId.value, { quiet: true })
  }
}

async function loadMemberDiff() {
  const teamId = activeTeamId.value
  const agentId = activeMemberId.value
  if (!teamId || !agentId) return
  const seq = ++diffSeq
  diffLoading.value = true
  memberDiff.value = null
  memberDiffError.value = ''
  try {
    const res = await api.call('get_team_member_diff', teamId, agentId)
    if (seq !== diffSeq || activeTeamId.value !== teamId || activeMemberId.value !== agentId) return
    if (!res?.ok) throw new Error(res?.error || t('team.diffLoadFailed', null, 'Failed to load worktree diff'))
    memberDiff.value = res
  } catch (e) {
    if (seq !== diffSeq || activeTeamId.value !== teamId || activeMemberId.value !== agentId) return
    memberDiffError.value = String(e?.message || e)
  } finally {
    if (seq === diffSeq) diffLoading.value = false
  }
}

async function mergeMemberWorktree() {
  const teamId = activeTeamId.value
  const member = inspectedMember.value
  if (!teamId || !member?.agent_id || diffBusy.value) return
  const ok = await confirmDialog({
    title: t('team.mergeWorktreeTitle', null, 'Merge worktree branch?'),
    content: t('team.mergeWorktreeConfirm', { branch: member.worktree_branch || '' }, `Merge changes from "${member.worktree_branch || ''}" into the base branch?`),
    positiveText: t('team.mergeWorktree', null, 'Merge'),
    negativeText: t('common.cancel'),
    type: 'warning',
  })
  if (!ok) return
  diffBusy.value = true
  try {
    const res = await api.call('merge_team_member_worktree', teamId, member.agent_id)
    if (!res?.ok) throw new Error(res?.error || t('team.mergeWorktreeFailed', null, 'Failed to merge worktree'))
    showToast(t('team.mergeWorktreeDone', null, 'Worktree merged'), 'ok')
    await Promise.all([
      loadTeamDetail(teamId, { quiet: true }),
      loadMember(member.agent_id, { quiet: true }),
    ])
    memberDiff.value = null
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    diffBusy.value = false
  }
}

async function cleanupMemberWorktree() {
  const teamId = activeTeamId.value
  const member = inspectedMember.value
  if (!teamId || !member?.agent_id || diffBusy.value) return
  const ok = await confirmDialog({
    title: t('team.cleanupWorktreeTitle', null, 'Clean up worktree?'),
    content: t('team.cleanupWorktreeConfirm', { branch: member.worktree_branch || '' }, `Remove isolated worktree "${member.worktree_branch || ''}"? Unmerged changes will be discarded.`),
    positiveText: t('team.cleanupWorktree', null, 'Cleanup'),
    negativeText: t('common.cancel'),
    type: 'error',
  })
  if (!ok) return
  diffBusy.value = true
  try {
    const res = await api.call('cleanup_team_member_worktree', teamId, member.agent_id)
    if (!res?.ok) throw new Error(res?.error || t('team.cleanupWorktreeFailed', null, 'Failed to clean up worktree'))
    showToast(t('team.cleanupWorktreeDone', null, 'Worktree cleaned up'), 'ok')
    memberDiff.value = null
    await Promise.all([
      loadTeamDetail(teamId, { quiet: true }),
      loadMember(member.agent_id, { quiet: true }),
    ])
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    diffBusy.value = false
  }
}

function diffLineClass(line) {
  if (line.startsWith('+++') || line.startsWith('---')) return 'diff-meta'
  if (line.startsWith('@@')) return 'diff-hunk'
  if (line.startsWith('+')) return 'diff-add'
  if (line.startsWith('-')) return 'diff-del'
  return ''
}

function openCreateModal() {
  newTeamName.value = ''
  newTeamObjective.value = ''
  newTeamPreset.value = ''
  autoFilledTeamName.value = ''
  showCreateTeam.value = true
}

function selectPreset(preset) {
  newTeamPreset.value = preset.value
  const current = newTeamName.value.trim()
  if (!current || current === autoFilledTeamName.value) {
    const nextName = preset.value ? preset.label : ''
    newTeamName.value = nextName
    autoFilledTeamName.value = nextName
  }
}

async function createTeam() {
  const name = newTeamName.value.trim()
  if (!name) { showToast(t('team.nameRequired'), 'error'); return }
  creatingTeam.value = true
  try {
    const res = await api.call('create_team', {
      name,
      objective: newTeamObjective.value.trim(),
      preset: newTeamPreset.value || '',
    })
    if (!res || !res.ok) throw new Error(res?.error || t('team.createFailed'))
    showCreateTeam.value = false
    if (Array.isArray(res.preset_errors) && res.preset_errors.length) {
      showToast(
        t('team.presetErrors', { msg: formatPartialErrors(res.preset_errors) }, `Some preset members failed: ${formatPartialErrors(res.preset_errors)}`),
        'error',
      )
    }
    await loadTeams()
    if (res.team?.team_id) openTeam(res.team.team_id)
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    creatingTeam.value = false
  }
}

function openEditTeamModal() {
  if (!teamDetail.value) return
  editTeamName.value = String(teamDetail.value.name || '')
  editTeamObjective.value = String(teamDetail.value.objective || '')
  showEditTeam.value = true
}

async function saveTeamEdit() {
  const teamId = activeTeamId.value
  const name = editTeamName.value.trim()
  if (!teamId || !name) { showToast(t('team.nameRequired'), 'error'); return }
  savingTeam.value = true
  try {
    const res = await api.call('update_team', teamId, {
      name,
      objective: editTeamObjective.value.trim(),
    })
    if (!res?.ok) throw new Error(res?.error || t('team.updateTeamFailed', null, 'Failed to update team'))
    if (activeTeamId.value === teamId && res.team) {
      teamDetail.value = res.team
    }
    showEditTeam.value = false
    showToast(t('team.updateTeamDone', null, 'Team updated'), 'ok')
    loadTeams()
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    savingTeam.value = false
  }
}

function openAddMemberModal(teamId = '') {
  addMemberTargetTeamId.value = teamId || activeTeamId.value
  editingMemberId.value = ''
  memberBackend.value = 'native'
  memberRuntimeId.value = ''
  memberUseWorktree.value = false
  memberRole.value = ''
  memberObjective.value = ''
  memberPermission.value = 'readonly'
  memberModel.value = ''
  memberApprovalMode.value = 'leader_auto'
  memberWebSearch.value = true
  toolSearch.value = ''
  toolRiskFilter.value = 'all'
  selectedTools.value = new Set()
  showAddMember.value = true
  loadToolCatalog()
  loadModelCatalog()
  loadAcpRuntimes()
}

function openEditMemberModal(member) {
  if (!member?.agent_id) return
  addMemberTargetTeamId.value = activeTeamId.value
  editingMemberId.value = String(member.agent_id)
  memberBackend.value = String(member.backend || 'native') === 'acp' ? 'acp' : 'native'
  memberRuntimeId.value = String(member.runtime_id || '')
  memberUseWorktree.value = Boolean(member.use_worktree || member.worktree_branch)
  memberRole.value = String(member.role || '')
  memberObjective.value = String(member.objective || '')
  memberPermission.value = String(member.permission || 'readonly')
  memberModel.value = String(member.model || '')
  memberApprovalMode.value = String(member.approval_mode || 'leader_auto')
  memberWebSearch.value = member.allow_web_search !== false
  toolSearch.value = ''
  toolRiskFilter.value = 'all'
  selectedTools.value = new Set(
    Array.isArray(member.requested_tools) ? member.requested_tools : [],
  )
  showAddMember.value = true
  loadToolCatalog()
  loadModelCatalog()
  if (memberBackend.value === 'acp') loadAcpRuntimes()
}

function openMemberModelPicker() {
  showMemberModelPicker.value = true
  loadModelCatalog()
}

function selectMemberModel(value) {
  memberModel.value = String(value || '')
}

async function addMember() {
  const targetId = addMemberTargetTeamId.value || activeTeamId.value
  const role = memberRole.value.trim()
  const objective = memberObjective.value.trim()
  if (!targetId || !role || !objective) {
    showToast(t('team.memberFieldsRequired'), 'error')
    return
  }
  if (memberBackend.value === 'acp' && !editingMemberId.value && !memberRuntimeId.value) {
    showToast(t('team.acpRuntimeRequired', null, 'Please select a local ACP runtime'), 'error')
    return
  }
  if (memberPermission.value === 'scoped' && selectedTools.value.size === 0) {
    showToast(t('team.scopedNeedsTools'), 'error')
    return
  }
  addingMember.value = true
  try {
    const payload = {
      role,
      objective,
      permission: memberPermission.value,
      requested_tools: memberPermission.value === 'scoped' ? [...selectedTools.value] : [],
      approval_mode: memberApprovalMode.value,
      allow_web_search: memberWebSearch.value,
    }
    if (memberBackend.value === 'acp') {
      if (!editingMemberId.value) {
        payload.backend = 'acp'
        payload.runtime_id = memberRuntimeId.value
        payload.use_worktree = Boolean(memberUseWorktree.value)
      }
    } else {
      payload.model = memberModel.value
      if (!editingMemberId.value) payload.backend = 'native'
    }
    const wasEditingId = editingMemberId.value
    if (wasEditingId) {
      const prevMember = members.value.find(m => m.agent_id === wasEditingId)
      const prevApproval = String(prevMember?.approval_mode || 'leader_auto').toLowerCase()
      const selectedList = memberPermission.value === 'scoped' ? [...selectedTools.value] : []
      const highRiskSelected = selectedList.filter(name => riskClass(toolRiskFor({ name })) === 'high')
      if (prevApproval === 'manual' && memberApprovalMode.value !== 'manual' && highRiskSelected.length) {
        const ok = await confirmDialog({
          title: t('team.confirmHighRiskTitle'),
          content: t('team.confirmHighRiskBody', { tools: highRiskSelected.join(', ') }),
          positiveText: t('team.allow'),
          negativeText: t('common.cancel'),
          type: 'warning',
        })
        if (!ok) return
        payload.confirm_high_risk = true
      }
    }
    let res = wasEditingId
      ? await api.call('update_team_member', targetId, wasEditingId, payload)
      : await api.call('add_team_member', targetId, payload)
    if (
      !res?.ok
      && !payload.confirm_high_risk
      && (
        res?.error_code === 'high_risk_tool_confirmation_required'
        || res?.requires_parent_confirmation === true
      )
    ) {
      const toolsList = Array.isArray(res?.high_risk_tools) && res.high_risk_tools.length
        ? res.high_risk_tools.join(', ')
        : ''
      const isManualMode = String(memberApprovalMode.value || '').toLowerCase() === 'manual'
      const ok = await confirmDialog({
        title: isManualMode
          ? t('team.confirmHighRiskTitleManual', null, 'Confirm high-risk tool access?')
          : t('team.confirmHighRiskTitle'),
        content: isManualMode
          ? (toolsList
            ? t('team.confirmHighRiskBodyManual', { tools: toolsList }, `Grant these high-risk tools to this member (manual approval remains required before execution): ${toolsList}. Continue?`)
            : t('team.confirmHighRiskBodyManualGeneric', null, 'Grant high-risk tools to this member (manual approval remains required before execution). Continue?'))
          : (toolsList
            ? t('team.confirmHighRiskBody', { tools: toolsList })
            : t('team.confirmHighRiskBodyGeneric')),
        positiveText: t('team.allow'),
        negativeText: t('common.cancel'),
        type: 'warning',
      })
      if (!ok) return
      const retryPayload = {
        ...payload,
        confirm_high_risk: true,
      }
      res = wasEditingId
        ? await api.call('update_team_member', targetId, wasEditingId, retryPayload)
        : await api.call('add_team_member', targetId, retryPayload)
    }
    if (!res || !res.ok) {
      throw new Error(res?.error || (wasEditingId ? t('team.updateMemberFailed') : t('team.addMemberFailed')))
    }
    showAddMember.value = false
    if (activeTeamId.value === targetId) {
      await loadTeamDetail(targetId, { quiet: true })
      // Stay in Group Chat after adding a member from Group Chat; only refresh the
      // open private member if we were editing or already viewing them.
      if (wasEditingId && activeMemberId.value === wasEditingId) {
        await loadMember(wasEditingId, { quiet: true })
      }
    } else {
      openTeam(targetId)
    }
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    addingMember.value = false
  }
}

async function deleteTeam(teamId) {
  const ok = await confirmDialog({
    title: t('team.deleteTitle'),
    content: t('team.deleteConfirm'),
    positiveText: t('common.delete'),
    negativeText: t('common.cancel'),
    type: 'error',
  })
  if (!ok) return
  try {
    const res = await api.call('delete_team', teamId)
    if (!res || !res.ok) throw new Error(res?.error || t('team.deleteFailed'))
    if (pendingOutgoing.value.length) {
      pendingOutgoing.value = pendingOutgoing.value.filter(p => p.teamId !== teamId)
    }
    if (activeTeamId.value === teamId) backToTeams()
    else await loadTeams()
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  }
}

async function pauseMember(m) {
  if (!activeTeamId.value || !m?.agent_id) return
  try {
    const res = await api.call('pause_team_member', activeTeamId.value, m.agent_id)
    if (!res?.ok) throw new Error(res?.error || t('common.failed'))
    await loadTeamDetail(activeTeamId.value, { quiet: true })
    if (activeMemberId.value === m.agent_id) await loadMember(m.agent_id, { quiet: true })
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  }
}

async function resumeMember(m, message = '') {
  if (!activeTeamId.value || !m?.agent_id) return
  try {
    const res = await api.call('resume_team_member', activeTeamId.value, m.agent_id, message || t('team.resumeDefaultPrompt'))
    if (!res?.ok) throw new Error(res?.error || t('common.failed'))
    await loadTeamDetail(activeTeamId.value, { quiet: true })
    if (activeMemberId.value === m.agent_id) await loadMember(m.agent_id, { quiet: true })
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  }
}

// Non-destructive halt for a single member (keeps the member active in the team).
async function haltMember(m) {
  const teamId = activeTeamId.value
  const agentId = m?.agent_id
  if (!teamId || !agentId || haltingMembers[agentId]) return
  haltingMembers[agentId] = true
  try {
    const res = await api.call('stop_team_members', teamId, [agentId])
    if (!res?.ok) {
      const detail = formatPartialErrors(res?.errors)
      throw new Error(res?.error || detail || t('team.stopAllFailed'))
    }
    if (Array.isArray(res.errors) && res.errors.length) {
      showToast(
        t('team.partialStopErrors', { msg: formatPartialErrors(res.errors) }, `Stop reported errors: ${formatPartialErrors(res.errors)}`),
        'error',
      )
    } else {
      showToast(t('team.stopMemberDone', { role: m.role || agentId }, `Stopped @${m.role || agentId}`), 'ok')
    }
    await loadTeamDetail(teamId, { quiet: true })
    if (activeMemberId.value === agentId) await loadMember(agentId, { quiet: true })
  } catch (e) {
    const message = String(e?.message || e)
    showToast(
      isBackendRestartError(message) ? t('team.backendRestartRequired') : t('toast.error', { msg: message }),
      'error',
    )
  } finally {
    delete haltingMembers[agentId]
  }
}

// Destructive archive/close behind confirmation dialog.
async function closeMember(m) {
  const teamId = activeTeamId.value
  const agentId = m?.agent_id
  if (!teamId || !agentId || closingMembers[agentId]) return
  const ok = await confirmDialog({
    title: t('team.closeMemberTitle', null, 'Archive member?'),
    content: t('team.closeMemberConfirm', { role: m.role || agentId }, `Archive and shut down "${m.role || agentId}"? Conversation history is kept, and the member leaves active execution.`),
    positiveText: t('team.closeMember', null, 'Archive'),
    negativeText: t('common.cancel'),
    type: 'warning',
  })
  if (!ok) return
  closingMembers[agentId] = true
  try {
    const res = await api.call('close_team_member', teamId, agentId)
    if (!res?.ok) throw new Error(res?.error || t('common.failed'))
    showToast(t('team.closeMemberDone', { role: m.role || agentId }, `Archived @${m.role || agentId}`), 'ok')
    await loadTeamDetail(teamId, { quiet: true })
    if (activeMemberId.value === agentId) await loadMember(agentId, { quiet: true })
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    delete closingMembers[agentId]
  }
}

async function removeMember(m) {
  if (!activeTeamId.value || !m?.agent_id) return
  const ok = await confirmDialog({
    title: t('common.delete'),
    content: t('team.deleteMemberConfirm', { role: m.role || m.agent_id }, `${t('common.delete')} "${m.role || m.agent_id}"?`),
    positiveText: t('common.delete'),
    negativeText: t('common.cancel'),
    type: 'error',
  })
  if (!ok) return
  try {
    const res = await api.call('delete_team_member', activeTeamId.value, m.agent_id)
    if (!res?.ok) throw new Error(res?.error || t('team.deleteFailed'))
    if (activeMemberId.value === m.agent_id) openGroupChat()
    await loadTeamDetail(activeTeamId.value, { quiet: true })
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  }
}

async function sendSteer() {
  const convKey = conversationKey.value
  const draft = steerDraft.value
  const msg = draft.trim()
  const teamId = activeTeamId.value
  const memberId = activeMemberId.value
  const targetId = chatTargetId.value
  const attachments = [...pendingAttachments.value]
  if ((!msg && !attachments.length) || !teamId || sendingSteer.value) return
  const sameChat = () => activeTeamId.value === teamId && activeMemberId.value === memberId
  const explicitAll = hasExplicitAllMention(msg)
  const mentioned = mentionRecipientIds(msg)
  const privateMode = Boolean(memberId)
  const webOverride = privateMode ? privateWebOverride.value : groupWebOverride.value
  const recipients = privateMode
    ? [memberId]
    : explicitAll
      ? []
      : mentioned.length
        ? mentioned
        : targetId === 'all'
          ? []
          : [targetId]
  const optimisticContent = msg || '请处理本条消息附带的文件。'
  const optimisticTargets = recipients.length
    ? recipients
    : members.value.map(m => String(m?.agent_id || '')).filter(Boolean)
  const optimisticTargetRoles = optimisticTargets.map(
    id => members.value.find(m => m.agent_id === id)?.role || 'member',
  )
  const tempId = `local-pending-${Date.now()}-${++pendingOutgoingSeq}`
  const pendingEntry = reactive({
    id: tempId,
    serverId: '',
    serverAcceptedAt: 0,
    teamId,
    message: {
      id: tempId,
      type: 'message',
      role: 'user',
      sender: 'leader',
      visibility: privateMode ? 'private' : 'group',
      participant_agent_ids: privateMode ? [memberId] : [],
      target_agent_ids: optimisticTargets,
      target_roles: optimisticTargetRoles,
      broadcast: !privateMode && recipients.length === 0,
      content: optimisticContent,
      attachments: attachments.map(item => ({
        name: String(item?.name || ''),
        type: String(item?.type || 'file'),
        mime: String(item?.mime || ''),
        size: Number(item?.size || 0),
      })),
      timestamp: Date.now() / 1000,
      _pending: true,
    },
  })
  let accepted = false
  let acceptedWithoutMessageId = false
  sendingSteer.value = true
  // Consume this submission now and show the user bubble immediately so it never
  // disappears while send_team_message or get_team_chat are still in flight.
  draftByConv[convKey] = ''
  attachmentsByConv[convKey] = []
  mentionOpen.value = false
  mentionQuery.value = ''
  pendingOutgoing.value = [...pendingOutgoing.value, pendingEntry]
  chatFollowScroll.value = true
  pinTeamChatToBottom()
  nextTick(() => {
    if (sameChat()) resizeComposer()
  })
  try {
    const options = {}
    if (webOverride !== null) options.allow_web_search = webOverride
    const res = await api.call(
      'send_team_message',
      teamId,
      msg,
      recipients,
      privateMode ? 'private' : 'group',
      attachments,
      options,
    )
    // A persisted room receipt is accepted even if no member could receive it.
    accepted = Boolean(res?.ok || res?.message?.id)
    acceptedWithoutMessageId = Boolean(res?.ok && !res?.message?.id)
    if (res?.message?.id) {
      const serverId = String(res.message.id)
      if (teamChat.value.some(item => String(item?.id || '') === serverId)) {
        pendingOutgoing.value = pendingOutgoing.value.filter(p => p.id !== tempId)
      } else {
        pendingEntry.serverId = serverId
        pendingEntry.serverAcceptedAt = Date.now()
        pendingEntry.message = { ...res.message, _pending: false }
      }
    }
    if (!res?.ok) {
      const detail = formatPartialErrors(res?.errors)
      throw new Error(res?.error || detail || t('team.steerFailed'))
    }
    if (Array.isArray(res?.errors) && res.errors.length) {
      const detail = formatPartialErrors(res.errors)
      showToast(
        t('team.partialDeliveryErrors', { msg: detail }, `Delivered with errors: ${detail}`),
        'error',
      )
    }
    if (sameChat()) {
      if (privateMode) privateWebOverride.value = null
      else groupWebOverride.value = null
    }
  } catch (e) {
    if (!accepted) {
      pendingOutgoing.value = pendingOutgoing.value.filter(p => p.id !== tempId)
    }
    if (
      !accepted
      && sameChat()
      && chatTargetId.value === targetId
      && !draftByConv[convKey]
      && !(attachmentsByConv[convKey] || []).length
    ) {
      draftByConv[convKey] = draft
      attachmentsByConv[convKey] = attachments
      nextTick(() => {
        if (sameChat()) resizeComposer()
      })
    }
    const message = String(e?.message || e)
    showToast(
      isBackendRestartError(message)
        ? t('team.backendRestartRequired')
        : t('toast.error', { msg: message }),
      'error',
    )
  } finally {
    sendingSteer.value = false
    if (accepted) {
      if (sameChat()) {
        await Promise.all([
          loadTeamDetail(teamId, { quiet: true }),
          loadTeamChat(teamId, { quiet: true, scrollBottom: true }),
        ])
        if (acceptedWithoutMessageId) {
          pendingOutgoing.value = pendingOutgoing.value.filter(p => p.id !== tempId)
        }
        if (memberId && sameChat()) await loadMember(memberId, { quiet: true })
      } else if (acceptedWithoutMessageId) {
        pendingOutgoing.value = pendingOutgoing.value.filter(p => p.id !== tempId)
      }
    }
  }
}

const pendingTools = computed(() => {
  const p = memberDetail.value?.pending_confirmation
  return (p && Array.isArray(p.pending_tools)) ? p.pending_tools : []
})

const pendingBatchKey = computed(() => {
  const first = pendingTools.value[0]
  if (!first) return ''
  return `${activeMemberId.value}:${first.pending_id || ''}:${first.version || 0}`
})

watch(pendingBatchKey, () => {
  for (const k of Object.keys(stagedToolDecisions)) delete stagedToolDecisions[k]
})

function stagedVerdict(tool) {
  return stagedToolDecisions[String(tool?.id || '')] || ''
}

const allToolsDecided = computed(() =>
  pendingTools.value.length > 0
  && pendingTools.value.every(tl => Boolean(stagedToolDecisions[String(tl?.id || '')])),
)

const decidedToolsCount = computed(() =>
  pendingTools.value.filter(tl => Boolean(stagedToolDecisions[String(tl?.id || '')])).length,
)

function canAllowSession(tool) {
  return tool?.no_auto_approve !== true && tool?.can_allow_session !== false
}

async function submitConfirmation(teamId, agentId, confirmation) {
  if (!teamId || !agentId) return false
  decisionBusyByMember[agentId] = true
  if (agentId === activeMemberId.value) decisionBusy.value = true
  try {
    const res = await api.call('confirm_team_member_action', teamId, agentId, confirmation)
    if (!res || !res.ok) throw new Error(res?.error || t('assistant.agentConfirmationFailed'))
    await loadTeamDetail(teamId, { quiet: true })
    if (activeMemberId.value === agentId) await loadMember(agentId, { quiet: true })
    return true
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
    return false
  } finally {
    delete decisionBusyByMember[agentId]
    if (agentId === activeMemberId.value) decisionBusy.value = false
  }
}

function getPendingBinding(tools) {
  const binding = {
    pending_id: String(tools?.[0]?.pending_id || ''),
    version: Number(tools?.[0]?.version || 0),
  }
  if (!binding.pending_id || !Number.isInteger(binding.version) || binding.version < 1) {
    showToast(t('assistant.agentConfirmationExpired'), 'error')
    return null
  }
  return binding
}

async function onToolVerdict(tool, verdict) {
  const tools = pendingTools.value
  if (!tools.length || decisionBusy.value) return
  const callId = String(tool?.id || '')
  if (tools.length === 1) {
    const binding = getPendingBinding(tools)
    if (!binding) return
    await submitConfirmation(activeTeamId.value, activeMemberId.value, {
      type: 'confirmation_decision',
      call_id: callId,
      verdict,
      ...binding,
    })
    return
  }
  stagedToolDecisions[callId] = verdict
}

async function submitStagedDecisions() {
  const tools = pendingTools.value
  if (!tools.length || !allToolsDecided.value || decisionBusy.value) return
  const binding = getPendingBinding(tools)
  if (!binding) return
  const decisions = Object.fromEntries(
    tools.map(tl => [String(tl?.id || ''), stagedToolDecisions[String(tl?.id || '')] || 'deny']),
  )
  await submitConfirmation(activeTeamId.value, activeMemberId.value, {
    type: 'batch_confirmation_decision',
    decisions,
    ...binding,
  })
}

async function decideMember(verdict) {
  const tools = pendingTools.value
  if (!tools.length || decisionBusy.value) return
  const binding = getPendingBinding(tools)
  if (!binding) return
  let confirmation
  if (verdict === 'deny') {
    confirmation = { type: 'confirmation_decision', verdict: 'deny', ...binding }
  } else if (tools.length === 1) {
    confirmation = {
      type: 'confirmation_decision',
      call_id: String(tools[0]?.id || ''),
      verdict,
      ...binding,
    }
  } else {
    confirmation = {
      type: 'batch_confirmation_decision',
      decisions: Object.fromEntries(tools.map(tl => [String(tl?.id || ''), verdict])),
      ...binding,
    }
  }
  await submitConfirmation(activeTeamId.value, activeMemberId.value, confirmation)
}

async function decideMemberQuick(member, verdict) {
  const agentId = String(member?.agent_id || '')
  const tools = member?.pending_confirmation?.pending_tools || []
  if (!agentId || !tools.length || decisionBusyByMember[agentId]) return
  const binding = getPendingBinding(tools)
  if (!binding) return
  let confirmation
  if (verdict === 'deny') {
    confirmation = { type: 'confirmation_decision', verdict: 'deny', ...binding }
  } else if (tools.length === 1) {
    confirmation = {
      type: 'confirmation_decision',
      call_id: String(tools[0]?.id || ''),
      verdict: 'allow',
      ...binding,
    }
  } else {
    confirmation = {
      type: 'batch_confirmation_decision',
      decisions: Object.fromEntries(tools.map(tl => [String(tl?.id || ''), 'allow'])),
      ...binding,
    }
  }
  await submitConfirmation(activeTeamId.value, agentId, confirmation)
}

function toggleConfirmMemberExpand(agentId) {
  const id = String(agentId || '')
  if (!id) return
  const next = new Set(expandedConfirmMembers.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedConfirmMembers.value = next
}

function bannerBatchKey(member) {
  const tools = member?.pending_confirmation?.pending_tools || []
  const first = tools[0]
  if (!first) return ''
  return `${member.agent_id}:${first.pending_id || ''}:${first.version || 0}`
}

function bannerStagedVerdict(member, tool) {
  const key = bannerBatchKey(member)
  if (!key) return ''
  return stagedBannerDecisions[key]?.[String(tool?.id || '')] || ''
}

function bannerDecidedCount(member) {
  const tools = member?.pending_confirmation?.pending_tools || []
  const map = stagedBannerDecisions[bannerBatchKey(member)] || {}
  return tools.filter(tl => Boolean(map[String(tl?.id || '')])).length
}

function bannerAllDecided(member) {
  const tools = member?.pending_confirmation?.pending_tools || []
  return tools.length > 0 && bannerDecidedCount(member) === tools.length
}

async function onBannerToolVerdict(member, tool, verdict) {
  const agentId = String(member?.agent_id || '')
  const tools = member?.pending_confirmation?.pending_tools || []
  if (!agentId || !tools.length || decisionBusyByMember[agentId]) return
  const callId = String(tool?.id || '')
  if (tools.length === 1) {
    const binding = getPendingBinding(tools)
    if (!binding) return
    await submitConfirmation(activeTeamId.value, agentId, {
      type: 'confirmation_decision',
      call_id: callId,
      verdict,
      ...binding,
    })
    return
  }
  const key = bannerBatchKey(member)
  if (!key) return
  if (!stagedBannerDecisions[key]) stagedBannerDecisions[key] = {}
  stagedBannerDecisions[key][callId] = verdict
}

async function submitBannerStagedDecisions(member) {
  const agentId = String(member?.agent_id || '')
  const tools = member?.pending_confirmation?.pending_tools || []
  if (!agentId || !tools.length || !bannerAllDecided(member) || decisionBusyByMember[agentId]) return
  const binding = getPendingBinding(tools)
  if (!binding) return
  const key = bannerBatchKey(member)
  const map = stagedBannerDecisions[key] || {}
  const decisions = Object.fromEntries(
    tools.map(tl => [String(tl?.id || ''), map[String(tl?.id || '')] || 'deny']),
  )
  const ok = await submitConfirmation(activeTeamId.value, agentId, {
    type: 'batch_confirmation_decision',
    decisions,
    ...binding,
  })
  if (ok) delete stagedBannerDecisions[key]
}

function teamLiveFlags(payload) {
  const eventKind = String(payload?.event_kind || '').trim().toLowerCase()
  const reason = String(payload?.reason || '').trim().toLowerCase()
  const kind = eventKind || reason
  return {
    refreshChat: payload?._refresh_chat != null
      ? Boolean(payload._refresh_chat)
      : (kind !== 'streaming_delta' && kind !== 'member_status'),
    refreshTasksLedger: payload?._refresh_tasks_ledger != null
      ? Boolean(payload._refresh_tasks_ledger)
      : (
        payload?.dirty_tasks_ledger === true
        || eventKind === 'updated'
        || reason === 'tasks_updated'
        || reason === 'handoff'
        || reason === 'member_handoff'
      ),
  }
}

function mergeTeamLivePayloads(prev, next) {
  const activeId = activeTeamId.value
  const prevTeam = String(prev?.team_id || '')
  const nextTeam = String(next?.team_id || '')
  if (activeId && prevTeam === activeId && nextTeam && nextTeam !== activeId) return prev
  if (activeId && nextTeam === activeId && prevTeam && prevTeam !== activeId) return next
  if (activeId && !prevTeam && nextTeam && nextTeam !== activeId) return prev
  if (activeId && prevTeam && prevTeam !== activeId && !nextTeam) return next
  const prevFlags = teamLiveFlags(prev)
  const nextFlags = teamLiveFlags(next)
  return {
    ...prev,
    ...next,
    ...(nextTeam || prevTeam ? { team_id: nextTeam || prevTeam } : {}),
    _refresh_chat: prevFlags.refreshChat || nextFlags.refreshChat,
    _refresh_tasks_ledger: prevFlags.refreshTasksLedger || nextFlags.refreshTasksLedger,
  }
}

useLiveChannel('teams', (payload) => {
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
    dirtyWhileHidden = true
    return
  }
  if (!activeTeamId.value) {
    loadTeams()
    return
  }
  if (payload?.team_id && payload.team_id !== activeTeamId.value) {
    return
  }
  const { refreshChat, refreshTasksLedger } = teamLiveFlags(payload)
  loadTeamDetail(activeTeamId.value, { quiet: true })
  if (activeMemberId.value) loadMember(activeMemberId.value, { quiet: true })
  if (refreshChat) {
    loadTeamChat(activeTeamId.value, { quiet: true })
  }
  if (showTasksLedger.value && refreshTasksLedger) {
    loadTeamTasks(activeTeamId.value)
    loadTeamLedger(activeTeamId.value)
  }
}, { debounceMs: 250, maxWaitMs: 300, mergePayloads: mergeTeamLivePayloads })

function memberByRole(role) {
  const name = String(role || '').trim().toLowerCase()
  if (!name) return null
  return members.value.find(m => String(m.role || '').trim().toLowerCase() === name) || null
}

function openAvatarMenu(event, source, { fromKeyboard = false } = {}) {
  const role = String(source?.role_name || source?.role || '').trim()
  const agentId = String(source?.agent_id || '')
  const member = (agentId && members.value.find(m => m.agent_id === agentId)) || memberByRole(role)
  if (!member) return
  avatarMenuTriggerEl = event?.currentTarget || event?.target || null
  const menuWidth = 240
  const menuHeight = 132
  const minTop = (typeof document !== 'undefined' && document.body?.classList?.contains('app-has-titlebar') ? 36 : 0) + 8
  let x = event?.clientX
  let y = event?.clientY
  if (fromKeyboard || (!Number.isFinite(x) && !Number.isFinite(y))) {
    const rect = avatarMenuTriggerEl?.getBoundingClientRect?.()
    x = rect ? rect.left : 24
    y = rect ? rect.bottom + 4 : minTop
  }
  x = Math.min(x, window.innerWidth - menuWidth - 8)
  y = Math.min(y, window.innerHeight - menuHeight - 8)
  avatarMenu.value = {
    x: Math.max(8, x),
    y: Math.max(minTop, y),
    agentId: member.agent_id,
    role: member.role,
  }
  nextTick(() => {
    const firstBtn = avatarMenuEl.value?.querySelector?.('[role="menuitem"]')
    firstBtn?.focus?.()
  })
}

function closeAvatarMenu({ restoreFocus = false } = {}) {
  avatarMenu.value = null
  const trigger = avatarMenuTriggerEl
  avatarMenuTriggerEl = null
  if (restoreFocus && trigger?.focus) nextTick(() => trigger.focus())
}

function onAvatarTriggerKeydown(event, source) {
  if (isImeKeydown(event)) return
  if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10') || event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    event.stopPropagation()
    openAvatarMenu(event, source, { fromKeyboard: true })
  }
}

function mentionFromMenu() {
  const role = String(avatarMenu.value?.role || '').trim()
  closeAvatarMenu()
  if (!role) return
  if (activeMemberId.value) openGroupChat()
  const token = `@${role} `
  const current = String(steerDraft.value || '')
  steerDraft.value = current && !/\s$/.test(current) ? `${current} ${token}` : `${current}${token}`
  chatTargetId.value = 'all'
  nextTick(() => {
    resizeComposer()
    composerEl.value?.focus()
  })
}

function privateChatFromMenu() {
  const agentId = String(avatarMenu.value?.agentId || '')
  closeAvatarMenu()
  if (agentId) openMember(agentId)
}

function directTargetFromMenu() {
  const agentId = String(avatarMenu.value?.agentId || '')
  closeAvatarMenu()
  if (!agentId) return
  if (activeMemberId.value) openGroupChat()
  chatTargetId.value = agentId
  nextTick(() => composerEl.value?.focus())
}

async function toggleTeamGreenlight() {
  const teamId = activeTeamId.value
  if (!teamId || greenlightBusy.value) return
  const seq = ++greenlightSeq
  const previous = teamGreenlight.value
  const enabled = !previous
  greenlightBusy.value = true
  teamGreenlight.value = enabled
  try {
    const res = await api.call('set_team_greenlight', teamId, enabled)
    if (seq !== greenlightSeq || activeTeamId.value !== teamId) return
    if (!res?.ok) throw new Error(res?.error || t('team.greenlightFailed'))
    teamGreenlight.value = Boolean(res.greenlight)
    if (res.team) teamDetail.value = res.team
    if (Array.isArray(res.errors) && res.errors.length) {
      showToast(
        t('team.partialGreenlightErrors', { msg: formatPartialErrors(res.errors) }, `Authorization toggled with errors: ${formatPartialErrors(res.errors)}`),
        'error',
      )
    } else {
      showToast(teamGreenlight.value ? t('team.greenlightOn') : t('team.greenlightOff'))
    }
  } catch (e) {
    if (seq === greenlightSeq && activeTeamId.value === teamId) {
      teamGreenlight.value = previous
      showToast(t('toast.error', { msg: e.message || e }), 'error')
    }
  } finally {
    if (seq === greenlightSeq) greenlightBusy.value = false
  }
}

async function stopAllMembers() {
  const teamId = activeTeamId.value
  if (!teamId || stoppingTeam.value || !runningTeamMembers.value.length) return
  const ok = await confirmDialog({
    title: t('team.stopAllTitle'),
    content: t('team.stopAllConfirm'),
    positiveText: t('team.stopAll'),
    negativeText: t('common.cancel'),
    type: 'error',
  })
  if (!ok) return
  stoppingTeam.value = true
  try {
    const res = await api.call('stop_team_members', teamId)
    if (!res?.ok) throw new Error(res?.error || t('team.stopAllFailed'))
    if (Array.isArray(res.errors) && res.errors.length) {
      showToast(
        t('team.partialStopErrors', { msg: formatPartialErrors(res.errors) }, `Stopped ${res.stopped_count || 0} with errors: ${formatPartialErrors(res.errors)}`),
        'error',
      )
    } else {
      showToast(t('team.stopAllDone', { n: res.stopped_count || 0 }))
    }
    if (activeTeamId.value === teamId) {
      await Promise.all([
        loadTeamDetail(teamId, { quiet: true }),
        loadTeamChat(teamId, { quiet: true }),
      ])
    }
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  } finally {
    stoppingTeam.value = false
  }
}

function onAvatarMenuDismiss(event) {
  if (avatarMenu.value) closeAvatarMenu()
  if (exportMenuOpen.value) exportMenuOpen.value = false
  if (showObjectivePopover.value && !event?.target?.closest?.('.objective-info-wrap')) {
    showObjectivePopover.value = false
  }
}

function onAvatarMenuKeydown(event) {
  if (isImeKeydown(event)) return
  if (event.key === 'Escape') {
    if (showObjectivePopover.value) {
      event.preventDefault()
      showObjectivePopover.value = false
      return
    }
    if (avatarMenu.value) {
      event.preventDefault()
      event.stopPropagation()
      closeAvatarMenu({ restoreFocus: true })
      return
    }
    if (exportMenuOpen.value) {
      exportMenuOpen.value = false
      return
    }
    if (showInspector.value) {
      showInspector.value = false
      return
    }
  }
  if (!avatarMenu.value) return
  const items = [...(avatarMenuEl.value?.querySelectorAll?.('[role="menuitem"]') || [])]
  if (!items.length) return
  const currentIdx = items.indexOf(document.activeElement)
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    items[(currentIdx + 1 + items.length) % items.length]?.focus?.()
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    items[(currentIdx - 1 + items.length) % items.length]?.focus?.()
  } else if (event.key === 'Home') {
    event.preventDefault()
    items[0]?.focus?.()
  } else if (event.key === 'End') {
    event.preventDefault()
    items[items.length - 1]?.focus?.()
  }
}

function onVisibilityChange() {
  if (typeof document === 'undefined' || document.visibilityState !== 'visible') return
  if (!dirtyWhileHidden) return
  dirtyWhileHidden = false
  if (!activeTeamId.value) {
    loadTeams()
  } else {
    loadTeamDetail(activeTeamId.value, { quiet: true })
    loadTeamChat(activeTeamId.value, { quiet: true })
    if (activeMemberId.value) loadMember(activeMemberId.value, { quiet: true })
    if (showTasksLedger.value) {
      loadTeamTasks(activeTeamId.value)
      loadTeamLedger(activeTeamId.value)
    }
  }
}

// React to route param changes when router supports /team/:teamId(/:memberId)
watch(
  () => [route?.name, route?.params?.teamId, route?.params?.memberId],
  ([name, paramTeamId, paramMemberId]) => {
    if (name !== 'team') return
    const nextTeam = String(paramTeamId || '')
    const nextMember = String(paramMemberId || '')
    if (!nextTeam && routerSupportsTeamParams() && activeTeamId.value) {
      backToTeams({ syncRoute: false })
      return
    }
    if (nextTeam && nextTeam !== activeTeamId.value) {
      openTeam(nextTeam, nextMember, { syncRoute: false })
    } else if (nextTeam && nextTeam === activeTeamId.value && nextMember !== activeMemberId.value) {
      if (nextMember) openMember(nextMember, { syncRoute: false })
      else openGroupChat({ syncRoute: false })
    }
  },
)

let pollTimer = null
onMounted(() => {
  document.addEventListener('pointerdown', onAvatarMenuDismiss)
  document.addEventListener('keydown', onAvatarMenuKeydown)
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('blur', onAvatarMenuDismiss)
  window.addEventListener('scroll', onAvatarMenuDismiss, true)
  loadTeams()
  if (route?.name === 'team' && route?.params?.teamId) {
    openTeam(String(route.params.teamId), String(route.params.memberId || ''), { syncRoute: false })
  }
  pollTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
    if (!activeTeamId.value) {
      if (teams.value.some(tm => tm.status?.overall === 'running')) loadTeams()
      return
    }
    const hasRunning = members.value.some(x => ['running', 'queued', 'closing'].includes(x.status))
    if (hasRunning) {
      loadTeamDetail(activeTeamId.value, { quiet: true })
      loadTeamChat(activeTeamId.value, { quiet: true })
    }
    if (activeMemberId.value) {
      const m = members.value.find(x => x.agent_id === activeMemberId.value)
      const st = String(m?.status || memberDetail.value?.status || '')
      if (['running', 'queued', 'closing'].includes(st)) {
        loadMember(activeMemberId.value, { quiet: true })
      }
    }
  }, 5000)
})
onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
  cancelPendingScroll()
  chatResizeObserver?.disconnect()
  bottomChromeObserver?.disconnect()
  document.removeEventListener('pointerdown', onAvatarMenuDismiss)
  document.removeEventListener('keydown', onAvatarMenuKeydown)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.removeEventListener('blur', onAvatarMenuDismiss)
  window.removeEventListener('scroll', onAvatarMenuDismiss, true)
})
</script>

<template>
  <div class="page list-page team-page">
    <!-- ===================== Team Grid View ===================== -->
    <template v-if="!inDetail">
      <header class="page-head team-page-head">
        <div>
          <h2>{{ t('team.title') }}</h2>
        </div>
        <div class="row-actions">
          <button type="button" class="ghost" :disabled="loading" @click="loadTeams">
            {{ t('common.refresh') }}
          </button>
          <button type="button" class="primary" @click="openCreateModal">
            + {{ t('team.create') }}
          </button>
        </div>
      </header>

      <!-- Workbench live status strip -->
      <div class="status-strip">
        <div class="status-cell">
          <span class="status-cell-label">{{ t('team.statTotalTeams') }}</span>
          <strong class="status-cell-value">{{ overviewStats.totalTeams }}</strong>
        </div>
        <div class="status-cell">
          <span class="status-cell-label">{{ t('team.statActiveTeams') }}</span>
          <strong class="status-cell-value" :class="{ 'tone-accent': overviewStats.activeTeams > 0 }">
            {{ overviewStats.activeTeams }}
          </strong>
        </div>
        <div class="status-cell">
          <span class="status-cell-label">{{ t('team.statRunningMembers') }}</span>
          <strong class="status-cell-value" :class="{ 'tone-accent': overviewStats.runningMembers > 0 }">
            <span v-if="overviewStats.runningMembers > 0" class="inline-live-dot" aria-hidden="true"></span>
            {{ overviewStats.runningMembers }}
          </strong>
        </div>
        <div class="status-cell">
          <span class="status-cell-label">{{ t('team.statPendingConfirm') }}</span>
          <strong class="status-cell-value" :class="{ 'tone-warn': overviewStats.attentionCount > 0 }">
            {{ overviewStats.attentionCount }}
          </strong>
        </div>
      </div>

      <ListToolbar v-model="searchQuery" :placeholder="t('team.searchPlaceholder')">
        <template #filters>
          <ListSelect
            :model-value="statusFilter"
            :options="statusFilterOptions"
            min-width="120px"
            @update:model-value="statusFilter = $event"
          />
        </template>
      </ListToolbar>

      <div v-if="loading && !teams.length" class="team-state-box">{{ t('common.loading') }}</div>

      <PageEmpty
        v-else-if="!filteredTeams.length"
        :title="teams.length ? t('common.noMatch') : t('team.emptyTitle')"
        :description="teams.length ? t('common.noMatchHint') : t('team.emptyHint')"
        :action-label="teams.length ? '' : t('team.create')"
        @action="openCreateModal"
      />

      <div v-else class="team-grid-scroll">
        <div class="team-grid">
          <article
            v-for="team in filteredTeams"
            :key="team.team_id"
            class="team-card"
            :class="`is-${statusKind(team.status?.overall)}`"
            role="button"
            tabindex="0"
            @click="openTeam(team.team_id)"
            @keydown.enter.self.prevent="openTeam(team.team_id)"
            @keydown.space.self.prevent="openTeam(team.team_id)"
          >
            <!-- Top header -->
            <div class="team-card-head">
              <div class="team-badge-icon" :class="`is-${statusKind(team.status?.overall)}`">
                <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2">
                  <circle cx="9" cy="8" r="3"/>
                  <circle cx="17" cy="9.5" r="2.3"/>
                  <path d="M3.5 19a5.5 5.5 0 0 1 11 0"/>
                  <path d="M15 19a4 4 0 0 1 6 0"/>
                </svg>
                <span
                  v-if="team.status?.overall === 'running' || team.status?.overall === 'attention'"
                  class="team-badge-ring"
                  aria-hidden="true"
                ></span>
              </div>
              <div class="team-card-title-wrap">
                <div class="team-card-title-row">
                  <strong class="team-card-title" :title="team.name">{{ team.name }}</strong>
                </div>
                <div class="team-card-meta">
                  <span>{{ t('team.memberCount', { n: team.status?.member_count || 0 }) }}</span>
                  <span v-if="team.status?.active">· {{ t('team.activeCount', { n: team.status.active }) }}</span>
                  <span>· {{ formatTime(team.updated_at) }}</span>
                </div>
              </div>
              <div class="team-card-head-right" @click.stop>
                <span class="pill team-state-pill" :class="statusPillClass(team.status?.overall)">
                  <span
                    v-if="team.status?.overall === 'running' || team.status?.overall === 'attention'"
                    class="pill-live-dot"
                    aria-hidden="true"
                  ></span>
                  {{ statusLabel(team.status) }}
                </span>
                <button
                  type="button"
                  class="ghost icon-btn team-card-del"
                  :title="t('common.delete')"
                  :aria-label="t('common.delete')"
                  @click.stop="deleteTeam(team.team_id)"
                >
                  <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6">
                    <path d="M3 4h10M6 4V2.8c0-.4.3-.8.8-.8h2.4c.5 0 .8.4.8.8V4m1.5 0-.6 9.2c0 .5-.4.8-.9.8H6c-.5 0-.9-.3-.9-.8L4.5 4"/>
                  </svg>
                </button>
              </div>
            </div>

            <!-- Objective -->
            <p class="team-card-objective" :class="{ muted: !team.objective }" :title="team.objective || ''">
              {{ team.objective || t('team.noObjective') }}
            </p>

            <!-- Live member roster box -->
            <div class="team-roster-box">
              <template v-if="(team.members_preview || []).length">
                <div
                  v-for="mp in team.members_preview.slice(0, 4)"
                  :key="mp.agent_id"
                  class="team-roster-row"
                  :class="`is-${memberStatusKind(mp)}`"
                >
                  <span class="roster-dot" :class="memberStatusKind(mp)" aria-hidden="true"></span>
                  <strong class="roster-role" :title="mp.role">{{ mp.role }}</strong>
                  <span
                    class="roster-activity"
                    :title="stripMarkdownPreview(mp.status_message || mp.summary || mp.objective || memberStatusLabel(mp))"
                  >{{ stripMarkdownPreview(mp.status_message || mp.summary || mp.objective || memberStatusLabel(mp)) }}</span>
                  <span v-if="mp.tool_calls" class="roster-tools mono">{{ t('team.toolCallCount', { n: mp.tool_calls }, `${mp.tool_calls} tools`) }}</span>
                  <span
                    v-if="['running', 'closing', 'attention', 'failed', 'paused', 'standby'].includes(memberStatusKind(mp))"
                    class="roster-state"
                    :class="memberStatusKind(mp)"
                  >{{ memberStatusLabel(mp) }}</span>
                  <div v-if="['running', 'closing'].includes(memberStatusKind(mp))" class="roster-progress-bar" aria-hidden="true">
                    <i></i>
                  </div>
                </div>
                <div v-if="(team.status?.member_count || 0) > 4" class="team-roster-more">
                  +{{ (team.status?.member_count || 0) - 4 }} {{ t('team.moreMembers') }}
                </div>
              </template>
              <div v-else class="team-roster-empty" @click.stop>
                <span>{{ t('team.noMembers') }}</span>
                <button type="button" class="ghost sm" @click.stop="openAddMemberModal(team.team_id)">
                  + {{ t('team.addMember') }}
                </button>
              </div>
            </div>

            <!-- Footer -->
            <div class="team-card-foot">
              <span class="mono team-id-tag">#{{ team.team_id?.slice?.(0, 8) || '—' }}</span>
              <span class="team-enter-link">{{ t('team.enterWorkspace') }} →</span>
            </div>
          </article>
        </div>
      </div>
    </template>

    <!-- ===================== Team Detail View (Members + Chat) ===================== -->
    <template v-else>
      <header class="page-head team-detail-head">
        <div class="team-detail-head-left">
          <button type="button" class="ghost sm team-back-btn" @click="backToTeams">
            ← {{ t('team.backToTeams') }}
          </button>
          <div class="team-detail-title-row">
            <h2 :title="teamDetail.name">{{ teamDetail.name }}</h2>
            <span class="pill" :class="statusPillClass(teamDetail.status?.overall)">
              <span
                v-if="teamDetail.status?.overall === 'running' || teamDetail.status?.overall === 'attention'"
                class="pill-live-dot"
                aria-hidden="true"
              ></span>
              {{ statusLabel(teamDetail.status) }}
            </span>
            <span class="pill team-count-pill">{{ t('team.memberCount', { n: teamDetail.status?.member_count || 0 }) }}</span>
            <div v-if="teamDetail.objective" class="objective-info-wrap" @pointerdown.stop>
              <button
                type="button"
                class="ghost sm objective-info-btn"
                :class="{ active: showObjectivePopover }"
                :title="teamDetail.objective"
                :aria-expanded="showObjectivePopover"
                :aria-label="t('team.objective')"
                @click="showObjectivePopover = !showObjectivePopover"
              >
                <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <circle cx="12" cy="12" r="9.5"/>
                  <path d="M12 10.5v5.5"/>
                  <circle cx="12" cy="7.5" r="0.9" fill="currentColor" stroke="none"/>
                </svg>
              </button>
              <div v-if="showObjectivePopover" class="objective-popover" role="dialog" :aria-label="t('team.objective')">
                <div class="objective-popover-head">
                  <strong>{{ t('team.objective') }}</strong>
                  <div class="objective-popover-actions">
                    <button type="button" class="ghost sm" @click="copyTeamObjective">{{ t('team.copy', null, 'Copy') }}</button>
                    <button type="button" class="ghost sm" @click="showObjectivePopover = false; openEditTeamModal()">{{ t('team.editTeam', null, 'Edit') }}</button>
                  </div>
                </div>
                <p class="objective-popover-body">{{ teamDetail.objective }}</p>
              </div>
            </div>
          </div>
        </div>
        <div class="team-detail-actions">
          <button type="button" class="ghost sm" @click="openEditTeamModal">
            {{ t('team.editTeam', null, 'Edit team') }}
          </button>
          <button type="button" class="ghost sm" @click="openTasksLedger('tasks')">
            {{ t('team.tasksAndLedger') }}
          </button>
          <button type="button" class="ghost sm" @click="openTeamSandboxes">
            {{ t('team.teamSandbox') }}
          </button>
          <button type="button" class="ghost sm" @click="loadTeamDetail(activeTeamId); loadTeamChat(activeTeamId)">
            {{ t('common.refresh') }}
          </button>
          <button type="button" class="primary sm" @click="openAddMemberModal(activeTeamId)">
            + {{ t('team.addMember') }}
          </button>
        </div>
      </header>

      <div class="team-workbench-shell">
        <!-- Left: group + member roster -->
        <aside class="team-member-rail">
          <div class="team-rail-search">
            <input
              v-model="memberSearch"
              type="search"
              :placeholder="t('team.searchMembersPlaceholder')"
            />
            <button
              v-if="membersNeedingConfirmation.length"
              type="button"
              class="rail-attention-pill"
              :class="{ active: memberAttentionOnly }"
              :aria-pressed="memberAttentionOnly"
              :title="t('team.filterNeedsAttention')"
              @click="memberAttentionOnly = !memberAttentionOnly"
            >
              <span class="rail-attention-dot" aria-hidden="true"></span>
              <span>{{ t('team.filterNeedsAttention') }}</span>
              <span class="mono">{{ membersNeedingConfirmation.length }}</span>
            </button>
          </div>

          <button
            type="button"
            class="team-group-entry"
            :class="{ active: !activeMemberId }"
            :aria-current="!activeMemberId ? 'true' : undefined"
            @click="openGroupChat()"
          >
            <span class="team-group-mark">
              <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2">
                <circle cx="9" cy="8" r="3"/>
                <circle cx="17" cy="9.5" r="2.3"/>
                <path d="M3.5 19a5.5 5.5 0 0 1 11 0"/>
                <path d="M15 19a4 4 0 0 1 6 0"/>
              </svg>
            </span>
            <span class="team-group-entry-copy">
              <strong>{{ t('team.groupChat') }}</strong>
              <small>{{ t('team.groupChatMeta', { n: members.length }) }}</small>
            </span>
            <span v-if="runningTeamMembers.length" class="group-live-count" aria-live="polite">
              {{ runningTeamMembers.length }}
            </span>
          </button>

          <div v-if="!filteredMembers.length" class="team-rail-empty">
            <p>{{ members.length ? t('common.noMatch') : t('team.noMembers') }}</p>
            <button v-if="!members.length" type="button" class="primary sm" @click="openAddMemberModal(activeTeamId)">
              + {{ t('team.addMember') }}
            </button>
          </div>

          <div
            v-else
            class="team-member-list"
            role="listbox"
            :aria-label="t('team.memberListLabel', null, 'Team members')"
          >
            <div
              v-for="m in filteredMembers"
              :key="m.agent_id"
              class="team-member-item"
              :class="{
                active: m.agent_id === activeMemberId,
                [`is-${memberStatusKind(m)}`]: true,
              }"
              role="option"
              :aria-selected="m.agent_id === activeMemberId"
              :aria-current="m.agent_id === activeMemberId ? 'true' : undefined"
              tabindex="0"
              @click="openMember(m.agent_id)"
              @keydown.enter.self.prevent="openMember(m.agent_id)"
              @keydown.space.self.prevent="openMember(m.agent_id)"
            >
              <button
                type="button"
                class="member-avatar member-avatar-btn"
                :class="[`is-${memberStatusKind(m)}`, avatarToneClass(m.role)]"
                :title="`${m.role} · ${memberStatusLabel(m)}`"
                :aria-label="`${m.role} — ${t('team.avatarMenuHint')}`"
                aria-haspopup="menu"
                @click.stop
                @contextmenu.prevent.stop="openAvatarMenu($event, m)"
                @keydown="onAvatarTriggerKeydown($event, m)"
              >
                <span>{{ monogram(m.role) }}</span>
                <i class="member-avatar-dot" :class="memberStatusKind(m)" aria-hidden="true"></i>
              </button>
              <div class="member-copy">
                <div class="member-top-line">
                  <strong :title="m.role">{{ m.role }}</strong>
                  <span
                    v-if="m.peer_resume_blocked"
                    class="peer-blocked-dot"
                    :title="t('team.peerResumeBlocked')"
                    :aria-label="t('team.peerResumeBlocked')"
                  ></span>
                  <span v-if="m.backend === 'acp'" class="member-backend-tag mono" :title="m.runtime_id || 'ACP'">ACP</span>
                  <span
                    v-if="['running', 'closing', 'attention', 'failed', 'paused', 'standby'].includes(memberStatusKind(m))"
                    class="pill member-mini-pill"
                    :class="memberPillClass(m)"
                  >{{ memberStatusLabel(m) }}</span>
                </div>
                <div class="member-sub-line" :title="memberActivityLine(m)">
                  {{ memberActivityLine(m) || t('team.noMessages') }}
                </div>
                <div v-if="['running', 'closing'].includes(memberStatusKind(m))" class="roster-progress-bar" aria-hidden="true">
                  <i></i>
                </div>
              </div>
            </div>
          </div>
        </aside>

        <!-- Right: true merged group chat (member click only filters it) -->
        <section class="team-chat-pane">
          <template v-if="members.length">
            <div class="team-chat-main">
            <header class="team-chat-head">
              <div v-if="!activeMemberId" class="team-chat-identity">
                <div class="team-group-mark large">
                  <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="2">
                    <circle cx="9" cy="8" r="3"/>
                    <circle cx="17" cy="9.5" r="2.3"/>
                    <path d="M3.5 19a5.5 5.5 0 0 1 11 0"/>
                    <path d="M15 19a4 4 0 0 1 6 0"/>
                  </svg>
                </div>
                <div class="team-chat-title-copy">
                  <div class="team-chat-title-row">
                    <strong>{{ t('team.groupChat') }}</strong>
                    <span class="pill">{{ t('team.memberCount', { n: members.length }) }}</span>
                    <button
                      type="button"
                      class="ghost danger sm stop-all-btn"
                      :disabled="stoppingTeam || !runningTeamMembers.length"
                      :title="t('team.stopAllHint')"
                      @click="stopAllMembers"
                    >{{ t('team.stopAll') }}</button>
                    <span v-if="runningTeamMembers.length" class="pill run" aria-live="polite">
                      <span class="pill-live-dot" aria-hidden="true"></span>
                      {{ t('team.activeCount', { n: runningTeamMembers.length }) }}
                    </span>
                  </div>
                </div>
              </div>

              <div v-else-if="activeFilterMember" class="team-chat-identity">
                <div class="member-avatar" :class="[`is-${memberStatusKind(activeFilterMember)}`, avatarToneClass(activeFilterMember.role)]">
                  <span>{{ monogram(activeFilterMember.role) }}</span>
                  <i class="member-avatar-dot" :class="memberStatusKind(activeFilterMember)" aria-hidden="true"></i>
                </div>
                <div class="team-chat-title-copy">
                  <div class="team-chat-title-row">
                    <strong :title="activeFilterMember.role">{{ activeFilterMember.role }}</strong>
                    <span class="pill" :class="memberPillClass(activeFilterMember)">
                      {{ memberStatusLabel(activeFilterMember) }}
                    </span>
                    <span
                      v-if="activeFilterMember.peer_resume_blocked"
                      class="peer-blocked-badge"
                      :title="t('team.peerResumeBlocked')"
                      :aria-label="t('team.peerResumeBlocked')"
                    >
                      <span class="peer-blocked-dot" aria-hidden="true"></span>
                      {{ t('team.peerResumeBlocked') }}
                    </span>
                    <span v-if="activeFilterMember.backend === 'acp'" class="pill mono team-runtime-pill" :title="activeFilterMember.runtime_id || 'ACP'">
                      ACP{{ activeFilterMember.runtime_id ? ` · ${activeFilterMember.runtime_id}` : '' }}
                    </span>
                    <span class="pill mono">{{ activeFilterMember.permission || 'readonly' }}</span>
                  </div>
                </div>
              </div>

              <div class="team-chat-actions">
                <button
                  type="button"
                  class="ghost sm"
                  :class="{ active: chatSearchOpen || chatSearchQuery }"
                  :aria-pressed="chatSearchOpen"
                  :title="t('team.searchChat', null, 'Search messages')"
                  @click="toggleChatSearch"
                >{{ t('team.searchChatShort', null, 'Find') }}</button>
                <div class="export-menu-wrap" @pointerdown.stop>
                  <button
                    type="button"
                    class="ghost sm"
                    :aria-expanded="exportMenuOpen"
                    aria-haspopup="menu"
                    :disabled="!visibleTeamChat.length"
                    @click="exportMenuOpen = !exportMenuOpen"
                  >{{ t('team.exportChat', null, 'Export') }}</button>
                  <div v-if="exportMenuOpen" class="export-menu" role="menu">
                    <button type="button" role="menuitem" @click="exportChat('md')">Markdown (.md)</button>
                    <button type="button" role="menuitem" @click="exportChat('json')">JSON (.json)</button>
                  </div>
                </div>
                <template v-if="(memberDetail || activeFilterMember) && activeMemberId">
                  <button
                    type="button"
                    class="ghost sm"
                    :class="{ 'is-inspector-open': showInspector }"
                    :aria-pressed="showInspector"
                    @click="toggleInspector"
                  >{{ t('team.inspector', null, 'Inspector') }}</button>
                  <button
                    type="button"
                    class="ghost sm"
                    @click="openEditMemberModal(memberDetail || activeFilterMember)"
                  >{{ t('common.edit') }}</button>
                  <button
                    v-if="['running', 'queued'].includes((memberDetail || activeFilterMember).status)"
                    type="button"
                    class="ghost sm"
                    @click="pauseMember(memberDetail || activeFilterMember)"
                  >{{ t('team.pauseMember') }}</button>
                  <button
                    v-if="['paused', 'completed', 'failed'].includes((memberDetail || activeFilterMember).status)"
                    type="button"
                    class="ghost sm"
                    @click="resumeMember(memberDetail || activeFilterMember)"
                  >{{ t('team.resumeMember') }}</button>
                  <button
                    v-if="['running', 'queued'].includes((memberDetail || activeFilterMember).status)"
                    type="button"
                    class="ghost danger sm"
                    :disabled="Boolean(haltingMembers[(memberDetail || activeFilterMember).agent_id])"
                    :title="t('team.stopMemberHint', null, 'Halt this member current turn without archiving or removing it.')"
                    @click="haltMember(memberDetail || activeFilterMember)"
                  >{{ t('team.stopMember') }}</button>
                  <button
                    v-if="(memberDetail || activeFilterMember).status !== 'closed'"
                    type="button"
                    class="ghost danger sm"
                    :disabled="Boolean(closingMembers[(memberDetail || activeFilterMember).agent_id])"
                    :title="t('team.closeMemberHint', null, 'Archive and shut down this member (keeps conversation history).')"
                    @click="closeMember(memberDetail || activeFilterMember)"
                  >{{ t('team.closeMember', null, 'Archive') }}</button>
                  <button
                    v-if="!['running', 'queued', 'closing'].includes((memberDetail || activeFilterMember).status)"
                    type="button"
                    class="ghost danger sm"
                    @click="removeMember(memberDetail || activeFilterMember)"
                  >{{ t('common.delete') }}</button>
                </template>
              </div>
            </header>

            <div v-if="chatSearchOpen" class="team-chat-search-bar">
              <input
                v-model="chatSearchQuery"
                type="search"
                :placeholder="t('team.searchChatPlaceholder', null, 'Filter messages, roles, or tools…')"
              />
              <span v-if="chatSearchQuery.trim()" class="team-chat-search-count" aria-live="polite">
                {{ t('team.searchMatches', { n: visibleTeamChat.length }, `${visibleTeamChat.length} matches`) }}
              </span>
              <button v-if="chatSearchQuery" type="button" class="ghost sm" @click="chatSearchQuery = ''">
                {{ t('team.clearSelected') }}
              </button>
              <button type="button" class="ghost sm" :aria-label="t('common.close')" @click="chatSearchOpen = false; chatSearchQuery = ''">×</button>
            </div>

            <!-- Merged chronological stream across every member -->
            <div ref="chatBodyEl" class="team-chat-body" @scroll="onTeamChatScroll">
              <div ref="chatStreamEl" class="team-chat-stream">
              <div v-if="teamChatLoading && !visibleTeamChat.length" class="team-chat-empty">
                <p>{{ t('common.loading') }}</p>
              </div>

              <div v-else-if="!visibleTeamChat.length" class="team-chat-empty">
                <span class="team-empty-chat-icon">
                  <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.7">
                    <path d="M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-5 4v-4.5A2.5 2.5 0 0 1 4 13.5z"/>
                  </svg>
                </span>
                <template v-if="chatSearchQuery.trim()">
                  <strong>{{ t('common.noMatch') }}</strong>
                  <p>{{ t('common.noMatchHint') }}</p>
                </template>
                <template v-else>
                  <strong>{{ activeMemberId ? t('team.noPrivateMessages') : t('team.noGroupMessages') }}</strong>
                  <p>{{ activeMemberId
                    ? t('team.noPrivateMessagesHint', { role: activeFilterMember?.role || 'member' })
                    : t('team.noGroupMessagesHint') }}</p>
                </template>
              </div>

              <template v-for="(item, idx) in visibleTeamChat" :key="item.id">
                <div v-if="shouldShowChatTime(item, idx)" class="team-chat-time">
                  <time :title="formatFullTime(item.timestamp)">{{ formatTime(item.timestamp) }}</time>
                </div>
                <div v-if="item.type === 'activity'" class="group-activity-row">
                  <span class="group-activity-avatar">{{ monogram(item.role_name) }}</span>
                  <span class="group-activity-copy" :title="(item.tool_names || []).join(', ')">
                    <strong>{{ item.role_name }}</strong>
                    {{ t('team.usedTools') }}
                    <code>{{ (item.tool_names || []).join(', ') }}</code>
                  </span>
                  <span v-if="Number(item.activity_count || 1) > 1" class="group-activity-count mono">
                    ×{{ item.activity_count }}
                  </span>
                  <time :title="formatFullTime(item.timestamp)">{{ formatTime(item.timestamp) }}</time>
                </div>

                <div v-else-if="item.type === 'event'" class="team-event-row" :class="{ 'is-loop-capped': item.event === 'team_loop_capped' }">
                  <span class="team-event-text">{{ item.content }}</span>
                  <button
                    v-if="item.event === 'team_loop_capped'"
                    type="button"
                    class="ghost sm team-resume-routing-btn"
                    :disabled="resumingRouting"
                    @click="resumeTeamRouting"
                  >{{ t('team.resumeRouting') }}</button>
                  <time v-if="Number(item.timestamp) && formatTime(item.timestamp) !== '—'" :title="formatFullTime(item.timestamp)">
                    {{ formatTime(item.timestamp) }}
                  </time>
                </div>

                <div v-else-if="item.type === 'pass'" class="team-pass-row">
                  <span class="team-pass-role">@{{ item.role_name || item.sender_role || 'member' }}</span>
                  <span class="team-pass-label">{{ t('team.passedLabel') }}</span>
                  <span v-if="String(item.reason || item.content || '').trim()" class="team-pass-reason">· {{ item.reason || item.content }}</span>
                  <time v-if="Number(item.timestamp) && formatTime(item.timestamp) !== '—'" :title="formatFullTime(item.timestamp)">
                    {{ formatTime(item.timestamp) }}
                  </time>
                </div>

                <div v-else class="msg" :class="[item.role, { 'is-summary': item.type === 'summary', 'is-pending': item._pending }]">
                  <button
                    v-if="item.role !== 'user'"
                    type="button"
                    class="msg-avatar actionable"
                    :class="avatarToneClass(item.role_name)"
                    :title="t('team.avatarMenuHint')"
                    :aria-label="`${item.role_name || 'member'} — ${t('team.avatarMenuHint')}`"
                    aria-haspopup="menu"
                    @contextmenu.prevent.stop="openAvatarMenu($event, item)"
                    @click.stop="openAvatarMenu($event, item)"
                    @keydown="onAvatarTriggerKeydown($event, item)"
                  >
                    {{ monogram(item.role_name) }}
                  </button>
                  <div v-else class="msg-avatar">
                    LD
                  </div>
                  <div class="msg-content">
                    <div class="msg-label">
                      <span>{{ item.role === 'user' ? t('team.roleLead') : item.role_name }}</span>
                      <span v-if="messageTargetsText(item)" class="msg-target">
                        → {{ messageTargetsText(item) }}
                      </span>
                      <span
                        v-if="item.truncated || item.content_truncated"
                        class="msg-truncated-tag"
                        :title="t('team.messageTruncatedHint', null, 'Full content exceeded the inline preview limit.')"
                      >{{ t('team.messageTruncated', null, 'Truncated') }}</span>
                      <button
                        v-if="String(item.content || '').trim()"
                        type="button"
                        class="msg-copy-btn"
                        :title="t('team.copyMessage', null, 'Copy message')"
                        :aria-label="t('team.copyMessage', null, 'Copy message')"
                        @click="copyMessage(item)"
                      >{{ t('team.copy', null, 'Copy') }}</button>
                    </div>
                    <div v-if="item.blockGroups && item.blockGroups.toolResults.length" class="msg-blocks">
                      <details
                        v-if="item.blockGroups.foldTools"
                        class="tool-calls tool-calls-panel"
                      >
                        <summary>
                          {{ t('assistant.toolCallsCount', { count: item.blockGroups.toolResults.length }) }}
                        </summary>
                        <div class="tool-call-list tool-call-list-stack">
                          <AssistantCard
                            v-for="(block, bi) in item.blockGroups.toolResults"
                            :key="block.id || `t-${bi}`"
                            :block="block"
                            :session-id="messageSessionId(item)"
                            :actions-disabled="true"
                          />
                        </div>
                      </details>
                      <template v-else>
                        <AssistantCard
                          v-for="(block, bi) in item.blockGroups.toolResults"
                          :key="block.id || `t-${bi}`"
                          :block="block"
                          :session-id="messageSessionId(item)"
                          :actions-disabled="true"
                        />
                      </template>
                    </div>
                    <div v-if="String(item.content || '').trim()" class="msg-text">
                      <MarkdownText :text="String(item.content || '')" :session-id="messageSessionId(item)" />
                    </div>
                    <div v-if="(item.attachments || []).length" class="msg-attachment-list">
                      <span v-for="(att, ai) in item.attachments" :key="`${item.id}-att-${ai}`" class="msg-attachment-row">
                        <span>📎</span>
                        <strong>{{ att.name || 'attachment' }}</strong>
                        <small>{{ formatBytes(att.size || 0) }}</small>
                      </span>
                    </div>
                    <div v-if="item.blockGroups && item.blockGroups.primary.length" class="msg-blocks">
                      <AssistantCard
                        v-for="(block, bi) in item.blockGroups.primary"
                        :key="block.id || `p-${bi}`"
                        :block="block"
                        :session-id="messageSessionId(item)"
                        :actions-disabled="true"
                      />
                    </div>
                    <div v-if="(item.tool_names || []).length && !(item.blockGroups && item.blockGroups.toolResults.length)" class="msg-tool-line">
                      <span>{{ t('team.usedTools') }}</span>
                      <code :title="item.tool_names.join(', ')">{{ item.tool_names.join(', ') }}</code>
                    </div>
                  </div>
                </div>
              </template>

              <div
                v-for="stream in visibleStreamingMembers"
                :key="`stream-${stream.agent_id}`"
                class="msg assistant is-streaming-preview"
                aria-live="polite"
              >
                <div class="msg-avatar" :class="avatarToneClass(stream.role)">{{ monogram(stream.role) }}</div>
                <div class="msg-content">
                  <div class="msg-label">
                    <span>{{ stream.role }}</span>
                    <span class="team-stream-live-badge">
                      <span class="team-stream-live-dot" aria-hidden="true"></span>
                      <span>{{ stream.status || t('team.streamingLive', null, 'Streaming') }}</span>
                    </span>
                  </div>
                  <div class="msg-text team-stream-text">
                    <MarkdownText :text="stream.body" :session-id="memberSessionId(stream.agent_id)" />
                  </div>
                </div>
              </div>

              <div v-if="visibleTypingMembers.length" class="group-typing-row" aria-live="polite">
                <span class="group-typing-avatars">
                  <span
                    v-for="m in visibleTypingMembers.slice(0, 3)"
                    :key="m.agent_id"
                    class="group-typing-avatar"
                  >{{ monogram(m.role) }}</span>
                </span>
                <span class="group-typing-dots" aria-hidden="true"><i></i><i></i><i></i></span>
                <span>{{ visibleTypingMembers.length === 1
                  ? t('team.memberWorking', { role: visibleTypingMembers[0].role }, `${visibleTypingMembers[0].role} is working`)
                  : t('team.membersWorking', { n: visibleTypingMembers.length }) }}</span>
              </div>
              </div>
            </div>
            <button
              v-if="!chatFollowScroll && visibleTeamChat.length"
              type="button"
              class="team-jump-bottom"
              :style="{ bottom: `${jumpBottomOffset + 12}px` }"
              @click="jumpTeamChatToBottom"
            >{{ t('team.jumpToBottom') }}</button>

            <div ref="bottomChromeEl" class="team-chat-bottom-zone">
              <!-- Actionable Group Chat pending-confirmation banner -->
              <div
                v-if="!activeMemberId && membersNeedingConfirmation.length"
                class="team-pending-bar team-pending-banner"
                role="region"
                aria-live="polite"
                :aria-label="t('team.pendingBannerTitle', { n: membersNeedingConfirmation.length }, `${membersNeedingConfirmation.length} member(s) waiting for confirmation`)"
              >
                <div class="team-pending-banner-head">
                  <span class="pill warn">{{ t('team.statusAttention') }}</span>
                  <strong>{{ t('team.pendingBannerTitle', { n: membersNeedingConfirmation.length }, `${membersNeedingConfirmation.length} member(s) waiting for confirmation`) }}</strong>
                </div>
                <div class="team-pending-banner-list">
                  <div
                    v-for="wm in membersNeedingConfirmation"
                    :key="wm.agent_id"
                    class="team-pending-banner-card"
                  >
                    <div class="team-pending-banner-row">
                      <span class="group-activity-avatar">{{ monogram(wm.role) }}</span>
                      <div class="team-pending-banner-copy">
                        <strong class="team-pending-banner-role" :title="wm.role">{{ wm.role }}</strong>
                        <span
                          class="tool-pick-risk"
                          :class="riskClass(highestRiskForTools(wm.pending_confirmation?.pending_tools))"
                        >{{ riskLabel(highestRiskForTools(wm.pending_confirmation?.pending_tools)) }}</span>
                        <span class="team-pending-banner-count mono">×{{ (wm.pending_confirmation?.pending_tools || []).length }}</span>
                        <code :title="(wm.pending_confirmation?.pending_tools || []).map(x => x.name).join(', ')">
                          {{ (wm.pending_confirmation?.pending_tools || []).map(x => x.name).join(', ') }}
                        </code>
                      </div>
                      <div class="row-actions">
                        <button
                          type="button"
                          class="ghost sm"
                          :aria-expanded="expandedConfirmMembers.has(wm.agent_id)"
                          @click="toggleConfirmMemberExpand(wm.agent_id)"
                        >{{ expandedConfirmMembers.has(wm.agent_id) ? t('team.collapseTools') : t('team.expandTools') }}</button>
                        <button type="button" class="ghost sm" @click="openMember(wm.agent_id)">
                          {{ t('team.jumpToMember', null, 'Jump') }}
                        </button>
                        <button
                          type="button"
                          class="ghost danger sm"
                          :disabled="Boolean(decisionBusyByMember[wm.agent_id])"
                          @click="decideMemberQuick(wm, 'deny')"
                        >{{ t('team.deny') }}</button>
                        <button
                          type="button"
                          class="primary sm"
                          :disabled="Boolean(decisionBusyByMember[wm.agent_id])"
                          @click="decideMemberQuick(wm, 'allow')"
                        >{{ t('team.allow') }}</button>
                      </div>
                    </div>
                    <div v-if="expandedConfirmMembers.has(wm.agent_id)" class="team-pending-banner-tools">
                      <div
                        v-for="(tl, ti) in wm.pending_confirmation?.pending_tools || []"
                        :key="tl.id || `${wm.agent_id}-${tl.name}-${ti}`"
                        class="team-pending-tool-item"
                      >
                        <div class="team-pending-tool-top">
                          <code class="team-pending-tool-name">{{ tl.name }}</code>
                          <span class="tool-pick-risk" :class="riskClass(toolRiskFor(tl))">{{ riskLabel(toolRiskFor(tl)) }}</span>
                          <span class="tool-picker-spacer"></span>
                          <div class="team-pending-tool-btns">
                            <button
                              type="button"
                              class="ghost danger sm"
                              :class="{ 'is-selected': (wm.pending_confirmation?.pending_tools || []).length > 1 && bannerStagedVerdict(wm, tl) === 'deny' }"
                              :aria-pressed="(wm.pending_confirmation?.pending_tools || []).length > 1 ? bannerStagedVerdict(wm, tl) === 'deny' : undefined"
                              :disabled="Boolean(decisionBusyByMember[wm.agent_id])"
                              @click="onBannerToolVerdict(wm, tl, 'deny')"
                            >{{ t('team.deny') }}</button>
                            <button
                              v-if="canAllowSession(tl)"
                              type="button"
                              class="ghost sm"
                              :class="{ 'is-selected': (wm.pending_confirmation?.pending_tools || []).length > 1 && bannerStagedVerdict(wm, tl) === 'allow_session' }"
                              :aria-pressed="(wm.pending_confirmation?.pending_tools || []).length > 1 ? bannerStagedVerdict(wm, tl) === 'allow_session' : undefined"
                              :disabled="Boolean(decisionBusyByMember[wm.agent_id])"
                              :title="t('team.allowSessionHint', null, 'Auto-allow this tool for this member only')"
                              @click="onBannerToolVerdict(wm, tl, 'allow_session')"
                            >{{ t('team.allowSession', null, 'Allow session') }}</button>
                            <button
                              type="button"
                              class="primary sm"
                              :class="{ 'is-selected': (wm.pending_confirmation?.pending_tools || []).length > 1 && bannerStagedVerdict(wm, tl) === 'allow' }"
                              :aria-pressed="(wm.pending_confirmation?.pending_tools || []).length > 1 ? bannerStagedVerdict(wm, tl) === 'allow' : undefined"
                              :disabled="Boolean(decisionBusyByMember[wm.agent_id])"
                              @click="onBannerToolVerdict(wm, tl, 'allow')"
                            >{{ t('team.allowOnce') }}</button>
                          </div>
                        </div>
                        <details class="team-pending-args-details">
                          <summary class="mono team-pending-args-summary">{{ formatCompactArgs(tl.arguments) }}</summary>
                          <pre class="mono team-pending-args-json">{{ formatPrettyJson(tl.arguments) }}</pre>
                        </details>
                      </div>
                      <div v-if="(wm.pending_confirmation?.pending_tools || []).length > 1" class="team-pending-banner-submit">
                        <button
                          type="button"
                          class="primary sm"
                          :disabled="Boolean(decisionBusyByMember[wm.agent_id]) || !bannerAllDecided(wm)"
                          @click="submitBannerStagedDecisions(wm)"
                        >{{ t('team.submitDecisions', { done: bannerDecidedCount(wm), total: (wm.pending_confirmation?.pending_tools || []).length }) }}</button>
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              <!-- Upgraded Private Chat approval bar: ALL pending tools + expandable JSON + risk + per-tool Allow/Allow-Session/Deny -->
              <div
                v-if="activeMemberId && pendingTools.length"
                class="team-pending-bar team-pending-multi"
                role="region"
                aria-live="polite"
                :aria-label="t('team.pendingToolsCount', { n: pendingTools.length }, `${pendingTools.length} tool request(s)`)"
              >
                <div class="team-pending-banner-head">
                  <span class="pill warn">{{ t('team.statusAttention') }}</span>
                  <strong>{{ t('team.pendingToolsCount', { n: pendingTools.length }, `${pendingTools.length} tool request(s)`) }}</strong>
                  <span class="tool-picker-spacer"></span>
                  <div class="row-actions">
                    <button type="button" class="ghost danger sm" :disabled="decisionBusy" @click="decideMember('deny')">
                      {{ pendingTools.length > 1 ? t('team.denyAll', null, 'Deny all') : t('team.deny') }}
                    </button>
                    <button
                      v-if="pendingTools.length > 1"
                      type="button"
                      class="ghost sm"
                      :disabled="decisionBusy"
                      @click="decideMember('allow')"
                    >{{ t('team.allowAll', null, 'Allow all') }}</button>
                    <button
                      v-if="pendingTools.length > 1"
                      type="button"
                      class="primary sm"
                      :disabled="decisionBusy || !allToolsDecided"
                      @click="submitStagedDecisions"
                    >{{ t('team.submitDecisions', { done: decidedToolsCount, total: pendingTools.length }, `Submit (${decidedToolsCount}/${pendingTools.length})`) }}</button>
                  </div>
                </div>
                <div class="team-pending-tool-list">
                  <div v-for="(tl, ti) in pendingTools" :key="tl.id || `${tl.name}-${ti}`" class="team-pending-tool-item">
                    <div class="team-pending-tool-top">
                      <code class="team-pending-tool-name">{{ tl.name }}</code>
                      <span class="tool-pick-risk" :class="riskClass(toolRiskFor(tl))">{{ riskLabel(toolRiskFor(tl)) }}</span>
                      <span class="tool-picker-spacer"></span>
                      <div class="team-pending-tool-btns">
                        <button
                          type="button"
                          class="ghost danger sm"
                          :class="{ 'is-selected': pendingTools.length > 1 && stagedVerdict(tl) === 'deny' }"
                          :aria-pressed="pendingTools.length > 1 ? stagedVerdict(tl) === 'deny' : undefined"
                          :disabled="decisionBusy"
                          @click="onToolVerdict(tl, 'deny')"
                        >{{ t('team.deny') }}</button>
                        <button
                          v-if="canAllowSession(tl)"
                          type="button"
                          class="ghost sm"
                          :class="{ 'is-selected': pendingTools.length > 1 && stagedVerdict(tl) === 'allow_session' }"
                          :aria-pressed="pendingTools.length > 1 ? stagedVerdict(tl) === 'allow_session' : undefined"
                          :disabled="decisionBusy"
                          :title="t('team.allowSessionHint', null, 'Auto-allow this tool for this member only')"
                          @click="onToolVerdict(tl, 'allow_session')"
                        >{{ t('team.allowSession', null, 'Allow session') }}</button>
                        <button
                          type="button"
                          class="primary sm"
                          :class="{ 'is-selected': pendingTools.length > 1 && stagedVerdict(tl) === 'allow' }"
                          :aria-pressed="pendingTools.length > 1 ? stagedVerdict(tl) === 'allow' : undefined"
                          :disabled="decisionBusy"
                          @click="onToolVerdict(tl, 'allow')"
                        >{{ t('team.allow') }}</button>
                      </div>
                    </div>
                    <details class="team-pending-args-details">
                      <summary class="mono team-pending-args-summary">{{ formatCompactArgs(tl.arguments) }}</summary>
                      <pre class="mono team-pending-args-json">{{ formatPrettyJson(tl.arguments) }}</pre>
                    </details>
                  </div>
                </div>
              </div>

              <!-- Group composer with explicit recipients -->
              <footer class="team-composer">
              <div class="team-input-wrap">
                <div v-if="mentionOpen" ref="mentionMenuEl" class="mention-menu" role="listbox" :aria-label="t('team.mentionMembers')">
                  <div class="mention-menu-head">
                    <strong>{{ t('team.mentionMembers') }}</strong>
                    <span>{{ t('team.fuzzyMatchHint') }}</span>
                  </div>
                  <button
                    v-for="(candidate, index) in mentionCandidates"
                    :key="candidate.agent_id"
                    :data-mention-index="index"
                    type="button"
                    role="option"
                    :aria-selected="index === mentionIndex"
                    class="mention-option"
                    :class="{ active: index === mentionIndex }"
                    @mousedown.prevent="pickMention(candidate)"
                  >
                    <span class="mention-avatar" :class="candidate.agent_id === 'all' ? 'all' : memberStatusKind(candidate)">
                      {{ candidate.agent_id === 'all' ? '@' : monogram(candidate.role) }}
                    </span>
                    <span class="mention-copy">
                      <strong>{{ candidate.agent_id === 'all' ? t('team.targetEveryone') : `@${candidate.role}` }}</strong>
                      <small v-if="candidate.agent_id === 'all'">{{ t('team.mentionEveryoneHint') }}</small>
                      <small v-else>{{ memberStatusLabel(candidate) }}</small>
                    </span>
                  </button>
                  <div v-if="!mentionCandidates.length" class="mention-empty">{{ t('common.noMatch') }}</div>
                </div>
                <input
                  ref="fileInputEl"
                  class="team-file-input"
                  type="file"
                  multiple
                  @change="onAttachmentFiles"
                />
                <div v-if="pendingAttachments.length" class="team-attachment-strip">
                  <span v-for="att in pendingAttachments" :key="att.id" class="team-attachment-chip">
                    <span class="team-attachment-icon">📎</span>
                    <span class="team-attachment-name" :title="att.name">{{ att.name }}</span>
                    <small>{{ formatBytes(att.size) }}</small>
                    <button type="button" :title="t('common.delete')" :aria-label="t('common.delete')" @click="removeAttachment(att.id)">×</button>
                  </span>
                </div>
                <textarea
                  ref="composerEl"
                  v-model="steerDraft"
                  rows="2"
                  :placeholder="activeMemberId
                    ? t('team.privateComposerPlaceholder', { role: activeFilterMember?.role || 'member' })
                    : t('team.groupComposerPlaceholder')"
                  @input="updateMentionState"
                  @click="updateMentionState"
                  @keyup="onComposerKeyup"
                  @keydown="onComposerKeydown"
                  @paste="onComposerPaste"
                ></textarea>
                <div class="team-input-bar">
                  <div class="team-composer-target">
                    <span>{{ t('team.sendTo') }}</span>
                    <ListSelect
                      v-if="!activeMemberId"
                      :model-value="chatTargetId"
                      :options="chatTargetOptions"
                      min-width="154px"
                      prefer-up
                      @update:model-value="chatTargetId = $event"
                    />
                    <span v-else class="private-target-pill">
                      @{{ activeFilterMember?.role || 'member' }} · {{ t('team.private') }}
                    </span>
                  </div>
                  <div class="team-composer-controls">
                    <button
                      type="button"
                      class="composer-mini"
                      :class="{ active: pendingAttachments.length }"
                      :title="t('team.attachFiles')"
                      @click="fileInputEl?.click()"
                    >
                      <span>＋</span>
                      {{ pendingAttachments.length ? pendingAttachments.length : t('team.attach') }}
                    </button>
                    <button
                      type="button"
                      class="composer-mini"
                      :class="{ active: teamGreenlight }"
                      :aria-pressed="teamGreenlight"
                      :disabled="greenlightBusy"
                      :title="teamGreenlight ? t('team.greenlightDisableTitle') : t('team.greenlightEnableTitle')"
                      @click="toggleTeamGreenlight"
                    >
                      {{ t('assistant.authorization') }}
                    </button>
                    <button
                      type="button"
                      class="composer-mini"
                      :class="{ active: webToggleActive }"
                      :aria-pressed="webToggleActive"
                      :title="webToggleTitle"
                      @click="cycleWebOverride"
                    >
                      {{ webToggleLabel }}
                    </button>
                    <button type="button" class="composer-mini" @click="openTokenStats">
                      {{ t('team.tokens') }}
                    </button>
                  </div>
                  <button
                    type="button"
                    class="primary sm"
                    :disabled="(!steerDraft.trim() && !pendingAttachments.length) || sendingSteer"
                    @click="sendSteer"
                  >{{ t('team.send') }}</button>
                </div>
              </div>
              </footer>
            </div>
            </div>

            <!-- Member Inspector & Worktree Diff Drawer -->
            <div
              v-if="showInspector && activeMemberId && inspectedMember"
              class="team-inspector-scrim"
              aria-hidden="true"
              @click="showInspector = false"
            />
            <aside
              v-if="showInspector && activeMemberId && inspectedMember"
              class="team-inspector-drawer"
              :aria-label="t('team.inspector', null, 'Member inspector')"
            >
              <header class="inspector-head">
                <div>
                  <strong :title="inspectedMember.role">{{ inspectedMember.role }}</strong>
                  <small>{{ t('team.inspector', null, 'Inspector') }}</small>
                </div>
                <button type="button" class="ghost sm" :aria-label="t('common.close')" @click="showInspector = false">×</button>
              </header>
              <div class="inspector-body">
                <section class="inspector-section">
                  <h4>{{ t('team.inspectorRuntime', null, 'Runtime') }}</h4>
                  <dl class="inspector-kv">
                    <dt>{{ t('team.inspectorStatus', null, 'Status') }}</dt>
                    <dd><span class="pill" :class="memberPillClass(inspectedMember)">{{ memberStatusLabel(inspectedMember) }}</span></dd>
                    <dt>{{ t('team.inspectorBackend', null, 'Backend') }}</dt>
                    <dd class="mono">{{ inspectedMember.backend || 'native' }}</dd>
                    <template v-if="inspectedMember.runtime_id">
                      <dt>{{ t('team.inspectorRuntimeId', null, 'Runtime ID') }}</dt>
                      <dd class="mono" :title="inspectedMember.runtime_id">{{ inspectedMember.runtime_id }}</dd>
                    </template>
                    <dt>{{ t('team.memberModel') }}</dt>
                    <dd class="mono" :title="inspectedMember.model || ''">{{ inspectedMember.model || t('team.modelDefault') }}</dd>
                    <dt>{{ t('team.permission') }}</dt>
                    <dd class="mono">{{ inspectedMember.permission || 'readonly' }}</dd>
                    <template v-if="inspectedMember.stopped_reason">
                      <dt>{{ t('team.inspectorStoppedReason', null, 'Stopped reason') }}</dt>
                      <dd :title="inspectedMember.stopped_reason">{{ inspectedMember.stopped_reason }}</dd>
                    </template>
                    <template v-if="inspectedMember.waiting_for_slot">
                      <dt>{{ t('team.inspectorWaitingSlot', null, 'Queue state') }}</dt>
                      <dd><span class="pill warn">{{ t('team.waitingForSlot', null, 'Waiting for slot') }}</span></dd>
                    </template>
                    <dt>{{ t('team.inspectorPendingInputs', null, 'Pending inputs') }}</dt>
                    <dd class="mono">{{ Number(inspectedMember.pending_input_count || 0) }}</dd>
                    <template v-if="inspectedMember.worktree_branch">
                      <dt>{{ t('team.inspectorWorktreeBranch', null, 'Worktree') }}</dt>
                      <dd class="mono" :title="inspectedMember.worktree_branch">{{ inspectedMember.worktree_branch }}</dd>
                    </template>
                  </dl>
                </section>

                <section class="inspector-section">
                  <h4>{{ t('team.inspectorUsage', null, 'Token usage') }}</h4>
                  <div class="inspector-usage-grid">
                    <div><span>{{ t('team.inputTokens') }}</span><strong class="mono">{{ formatTokens(inspectedMember.token_usage?.input_tokens || 0) }}</strong></div>
                    <div><span>{{ t('team.outputTokens') }}</span><strong class="mono">{{ formatTokens(inspectedMember.token_usage?.output_tokens || 0) }}</strong></div>
                    <div><span>{{ t('team.cacheHit') }}</span><strong class="mono">{{ inspectedMember.cache_hit_rate == null ? '—' : `${inspectedMember.cache_hit_rate}%` }}</strong></div>
                  </div>
                </section>

                <section v-if="inspectedMember.context || inspectedMember.expected_output" class="inspector-section">
                  <h4>{{ t('team.inspectorAssignment', null, 'Assignment') }}</h4>
                  <template v-if="inspectedMember.context">
                    <span class="inspector-sublabel">{{ t('team.inspectorContext', null, 'Context') }}</span>
                    <p class="inspector-text">{{ inspectedMember.context }}</p>
                  </template>
                  <template v-if="inspectedMember.expected_output">
                    <span class="inspector-sublabel">{{ t('team.inspectorExpectedOutput', null, 'Expected output') }}</span>
                    <p class="inspector-text">{{ inspectedMember.expected_output }}</p>
                  </template>
                </section>

                <section v-if="(inspectedMember.requested_tools || []).length" class="inspector-section">
                  <h4>{{ t('team.requestedTools') }}</h4>
                  <div class="inspector-chips">
                    <code v-for="tl in inspectedMember.requested_tools" :key="tl" class="inspector-chip">{{ tl }}</code>
                  </div>
                </section>

                <section v-if="inspectedMember.worktree_branch" class="inspector-section">
                  <div class="inspector-section-head">
                    <h4>{{ t('team.worktreeDiffTitle', null, 'Worktree diff') }}</h4>
                    <div class="row-actions">
                      <button type="button" class="ghost sm" :disabled="diffLoading" @click="loadMemberDiff">
                        {{ diffLoading ? t('common.loading') : t('team.loadDiff', null, 'Load diff') }}
                      </button>
                      <button type="button" class="primary sm" :disabled="diffBusy" @click="mergeMemberWorktree">
                        {{ t('team.mergeWorktree', null, 'Merge') }}
                      </button>
                      <button type="button" class="ghost danger sm" :disabled="diffBusy" @click="cleanupMemberWorktree">
                        {{ t('team.cleanupWorktree', null, 'Cleanup') }}
                      </button>
                    </div>
                  </div>
                  <p v-if="memberDiffError" class="inspector-error">{{ memberDiffError }}</p>
                  <div v-else-if="memberDiff" class="inspector-diff-wrap">
                    <div v-if="memberDiff.files && memberDiff.files.length" class="inspector-diff-files mono">
                      <span v-for="f in memberDiff.files" :key="typeof f === 'string' ? f : f.path">
                        {{ typeof f === 'string' ? f : f.path }}
                      </span>
                    </div>
                    <pre v-if="String(memberDiff.diff || '').trim()" class="inspector-diff mono"><span
                      v-for="(line, li) in String(memberDiff.diff || '').split('\n')"
                      :key="li"
                      :class="diffLineClass(line)"
                    >{{ line || ' ' }}</span></pre>
                    <p v-else class="inspector-muted">{{ t('team.noWorktreeChanges', null, 'No changes in worktree.') }}</p>
                  </div>
                </section>

                <section class="inspector-section">
                  <h4>{{ t('team.inspectorEvents', null, 'Events') }}</h4>
                  <p v-if="!(inspectedMember.events || []).length" class="inspector-muted">
                    {{ t('team.noEvents', null, 'No lifecycle events recorded yet.') }}
                  </p>
                  <ul v-else class="inspector-events">
                    <li v-for="(ev, ei) in [...(inspectedMember.events || [])].slice(-40).reverse()" :key="`${ev.timestamp || ei}-${ei}`">
                      <div class="inspector-event-top">
                        <code class="inspector-event-type">{{ ev.type || ev.event_type || 'event' }}</code>
                        <time :title="formatFullTime(ev.timestamp)">{{ formatTime(ev.timestamp) }}</time>
                      </div>
                      <p v-if="ev.message || ev.status_message || ev.reason || ev.detail" class="inspector-event-msg">
                        {{ ev.message || ev.status_message || ev.reason || formatEventDetail(ev) }}
                      </p>
                    </li>
                  </ul>
                </section>
              </div>
            </aside>
          </template>

          <PageEmpty
            v-else
            :title="t('team.noMembers')"
            :description="t('team.emptyHint')"
            :action-label="t('team.addMember')"
            @action="openAddMemberModal(activeTeamId)"
          />
        </section>
      </div>
    </template>

    <!-- ===================== Team / member token statistics ===================== -->
    <WorkbenchModal
      :open="showTokenStats"
      :title="t('team.tokenStats')"
      size="md"
      @close="showTokenStats = false"
    >
      <div v-if="tokenStatsLoading" class="team-sandbox-state">{{ t('common.loading') }}</div>
      <template v-else-if="tokenStats">
        <div class="team-token-total">
          <div><span>{{ t('team.totalTokens') }}</span><strong>{{ formatTokens((tokenStats.total?.input_tokens || 0) + (tokenStats.total?.output_tokens || 0)) }}</strong></div>
          <div><span>{{ t('team.inputTokens') }}</span><strong>{{ formatTokens(tokenStats.total?.input_tokens || 0) }}</strong></div>
          <div><span>{{ t('team.outputTokens') }}</span><strong>{{ formatTokens(tokenStats.total?.output_tokens || 0) }}</strong></div>
          <div><span>{{ t('team.cacheHit') }}</span><strong>{{ tokenStats.cache_hit_rate == null ? '—' : `${tokenStats.cache_hit_rate}%` }}</strong></div>
        </div>
        <div class="team-token-list">
          <div v-for="row in tokenStats.members || []" :key="row.agent_id" class="team-token-row">
            <span class="member-avatar" :class="avatarToneClass(row.role)"><span>{{ monogram(row.role) }}</span></span>
            <span class="team-token-copy">
              <strong :title="row.role">{{ row.role }}</strong>
              <small :title="row.model || ''">{{ row.model || t('team.modelDefault') }}</small>
            </span>
            <span><small>{{ t('team.inputTokens') }}</small><b>{{ formatTokens(row.usage?.input_tokens || 0) }}</b></span>
            <span><small>{{ t('team.outputTokens') }}</small><b>{{ formatTokens(row.usage?.output_tokens || 0) }}</b></span>
            <span><small>{{ t('team.cacheHit') }}</small><b>{{ row.cache_hit_rate == null ? '—' : `${row.cache_hit_rate}%` }}</b></span>
          </div>
        </div>
      </template>
    </WorkbenchModal>

    <!-- ===================== Team Tasks & Ledger ===================== -->
    <WorkbenchModal
      :open="showTasksLedger"
      :title="t('team.tasksAndLedger')"
      size="lg"
      @close="showTasksLedger = false"
    >
      <div class="tasks-ledger-tabs">
        <div class="tasks-ledger-tablist" role="tablist" aria-label="Tasks and ledger" @keydown="onTasksLedgerTabKeydown">
          <button
            id="team-tasks-ledger-tab-tasks"
            type="button"
            role="tab"
            class="tasks-ledger-tab"
            :class="{ active: tasksLedgerTab === 'tasks' }"
            :aria-selected="tasksLedgerTab === 'tasks'"
            :tabindex="tasksLedgerTab === 'tasks' ? 0 : -1"
            aria-controls="team-tasks-ledger-panel-tasks"
            @click="tasksLedgerTab = 'tasks'"
          >
            {{ t('team.tasksTab') }}
            <span v-if="teamTasks.length" class="tasks-ledger-count mono">{{ teamTasks.length }}</span>
          </button>
          <button
            id="team-tasks-ledger-tab-ledger"
            type="button"
            role="tab"
            class="tasks-ledger-tab"
            :class="{ active: tasksLedgerTab === 'ledger' }"
            :aria-selected="tasksLedgerTab === 'ledger'"
            :tabindex="tasksLedgerTab === 'ledger' ? 0 : -1"
            aria-controls="team-tasks-ledger-panel-ledger"
            @click="tasksLedgerTab = 'ledger'"
          >
            {{ t('team.ledgerTab') }}
            <span
              v-if="hasAnyLedgerEntries"
              class="tasks-ledger-count mono"
            >{{ dedupedLedger.findings.length + dedupedLedger.artifacts.length + dedupedLedger.evidence_refs.length }}</span>
          </button>
        </div>
        <span class="tool-picker-spacer"></span>
        <button
          type="button"
          class="ghost sm"
          :disabled="teamTasksLoading || teamLedgerLoading"
          @click="loadTeamTasks(activeTeamId); loadTeamLedger(activeTeamId)"
        >{{ t('common.refresh') }}</button>
      </div>

      <!-- Tasks tab -->
      <div
        v-if="tasksLedgerTab === 'tasks'"
        id="team-tasks-ledger-panel-tasks"
        class="tasks-pane"
        role="tabpanel"
        aria-labelledby="team-tasks-ledger-tab-tasks"
      >
        <form class="task-create-row" @submit.prevent="createTeamTask">
          <input
            v-model="newTaskTitle"
            type="text"
            class="task-create-input"
            :placeholder="t('team.taskNewPlaceholder')"
            :disabled="teamTasksBusy"
          />
          <select v-model="newTaskOwnerRole" class="task-owner-select" :disabled="teamTasksBusy">
            <option value="">{{ t('team.taskOwnerUnassigned') }}</option>
            <option v-for="m in members" :key="m.agent_id" :value="m.agent_id">@{{ m.role }}</option>
          </select>
          <button
            type="submit"
            class="primary sm"
            :disabled="teamTasksBusy || !newTaskTitle.trim()"
          >{{ t('team.taskCreate') }}</button>
        </form>

        <div v-if="teamTasksLoading && !teamTasks.length" class="team-sandbox-state">{{ t('common.loading') }}</div>
        <div v-else-if="!teamTasks.length" class="team-sandbox-state">{{ t('team.taskEmpty') }}</div>
        <div v-else class="task-board-list">
          <div
            v-for="task in teamTasks"
            :key="task.id"
            class="task-board-row"
            :class="`is-${task.status || 'pending'}`"
          >
            <div class="task-board-main">
              <div class="task-board-title-row">
                <span class="pill" :class="taskStatusClass(task)">{{ taskStatusLabel(task.status) }}</span>
                <strong class="task-board-title" :title="task.title">{{ task.title }}</strong>
                <span v-if="task.owner_role" class="task-owner-chip mono">@{{ task.owner_role }}</span>
              </div>
              <div v-if="(task.blocked_by || []).length && task.status !== 'completed'" class="task-blocked-row">
                <span class="task-blocked-pill mono">{{ t('team.taskBlockedBy', { ids: task.blocked_by.join(', ') }) }}</span>
              </div>
            </div>
            <div class="row-actions">
              <button
                v-if="task.status === 'pending' || task.status === 'blocked'"
                type="button"
                class="ghost sm"
                :disabled="teamTasksBusy"
                @click="transitionTeamTask(task, 'in_progress')"
              >{{ t('team.taskStart') }}</button>
              <button
                v-if="task.status !== 'completed'"
                type="button"
                class="ghost sm"
                :disabled="teamTasksBusy"
                @click="transitionTeamTask(task, 'completed')"
              >{{ t('team.taskComplete') }}</button>
              <button
                type="button"
                class="ghost danger sm"
                :disabled="teamTasksBusy"
                @click="removeTeamTask(task)"
              >{{ t('common.delete') }}</button>
            </div>
          </div>
        </div>
      </div>

      <!-- Ledger tab -->
      <div
        v-else
        id="team-tasks-ledger-panel-ledger"
        class="ledger-pane"
        role="tabpanel"
        aria-labelledby="team-tasks-ledger-tab-ledger"
      >
        <div v-if="teamLedgerLoading && !hasAnyLedgerEntries" class="team-sandbox-state">{{ t('common.loading') }}</div>
        <div v-else-if="!hasAnyLedgerEntries" class="team-sandbox-state">{{ t('team.ledgerEmpty') }}</div>
        <div v-else class="ledger-sections">
          <section v-if="dedupedLedger.findings.length" class="ledger-section">
            <h4 class="ledger-section-head">
              {{ t('team.ledgerFindings') }}
              <span class="tasks-ledger-count mono">{{ dedupedLedger.findings.length }}</span>
            </h4>
            <ul class="ledger-list">
              <li v-for="item in dedupedLedger.findings" :key="ledgerItemKey(item)" class="ledger-row">
                <div class="ledger-row-top">
                  <strong class="ledger-row-title">{{ ledgerItemTitle(item) }}</strong>
                  <span v-if="item && typeof item === 'object' && item.severity" class="pill">{{ item.severity }}</span>
                  <span v-if="item && typeof item === 'object' && item.role_name" class="task-owner-chip mono">@{{ item.role_name }}</span>
                </div>
                <p v-if="ledgerItemDetail(item)" class="ledger-row-detail">{{ ledgerItemDetail(item) }}</p>
              </li>
            </ul>
          </section>

          <section v-if="dedupedLedger.artifacts.length" class="ledger-section">
            <h4 class="ledger-section-head">
              {{ t('team.ledgerArtifacts') }}
              <span class="tasks-ledger-count mono">{{ dedupedLedger.artifacts.length }}</span>
            </h4>
            <ul class="ledger-list">
              <li v-for="item in dedupedLedger.artifacts" :key="ledgerItemKey(item)" class="ledger-row">
                <div class="ledger-row-top">
                  <code class="ledger-row-code">{{ ledgerItemTitle(item) }}</code>
                  <span v-if="item && typeof item === 'object' && item.role_name" class="task-owner-chip mono">@{{ item.role_name }}</span>
                </div>
                <p v-if="ledgerItemDetail(item)" class="ledger-row-detail">{{ ledgerItemDetail(item) }}</p>
              </li>
            </ul>
          </section>

          <section v-if="dedupedLedger.evidence_refs.length" class="ledger-section">
            <h4 class="ledger-section-head">
              {{ t('team.ledgerEvidence') }}
              <span class="tasks-ledger-count mono">{{ dedupedLedger.evidence_refs.length }}</span>
            </h4>
            <ul class="ledger-list">
              <li v-for="item in dedupedLedger.evidence_refs" :key="ledgerItemKey(item)" class="ledger-row">
                <div class="ledger-row-top">
                  <code class="ledger-row-code">{{ ledgerItemTitle(item) }}</code>
                  <span v-if="item && typeof item === 'object' && item.role_name" class="task-owner-chip mono">@{{ item.role_name }}</span>
                </div>
                <p v-if="ledgerItemDetail(item)" class="ledger-row-detail">{{ ledgerItemDetail(item) }}</p>
              </li>
            </ul>
          </section>
        </div>
      </div>
    </WorkbenchModal>

    <!-- ===================== Team Sandboxes ===================== -->
    <WorkbenchModal
      :open="showTeamSandboxes"
      :title="t('team.teamSandbox')"
      size="md"
      @close="showTeamSandboxes = false"
    >
      <div v-if="teamSandboxesLoading" class="team-sandbox-state">{{ t('common.loading') }}</div>
      <div v-else-if="!teamSandboxes.length" class="team-sandbox-state">{{ t('team.noSandboxes') }}</div>
      <template v-else>
        <div class="team-sandbox-summary">
          <span class="pill">{{ t('team.teamSandbox') }}: {{ teamSandboxSummary.count }}</span>
          <span>{{ t('team.sandboxStats', { files: teamSandboxSummary.files, size: formatBytes(teamSandboxSummary.size) }) }}</span>
        </div>
        <div class="team-sandbox-list">
          <div
            v-for="(row, idx) in teamSandboxes"
            :key="row.agent_id || row.session_id || `${row.kind}-${idx}`"
            class="team-sandbox-row"
            :class="{
              'is-shared': row.kind === 'team',
              'is-empty': !row.exists || !(row.file_count > 0),
            }"
          >
            <span
              class="member-avatar"
              :class="row.kind === 'team' ? 'is-shared-mark' : avatarToneClass(row.role)"
            >
              <svg v-if="row.kind === 'team'" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <circle cx="9" cy="8" r="3"/>
                <circle cx="17" cy="9.5" r="2.3"/>
                <path d="M3.5 19a5.5 5.5 0 0 1 11 0"/>
                <path d="M15 19a4 4 0 0 1 6 0"/>
              </svg>
              <span v-else>{{ monogram(row.role) }}</span>
            </span>
            <div class="team-sandbox-copy">
              <div class="team-sandbox-title-row">
                <strong :title="row.kind === 'team' ? t('team.sharedSandbox') : row.role">
                  {{ row.kind === 'team' ? t('team.sharedSandbox') : row.role }}
                </strong>
              </div>
              <small class="team-sandbox-meta">
                <span class="team-sandbox-stats-text">
                  <template v-if="row.exists">
                    {{ t('team.sandboxStats', { files: row.file_count || 0, size: formatBytes(row.total_size || row.size || 0) }) }}
                  </template>
                  <template v-else>{{ t('team.sandboxEmpty') }}</template>
                </span>
                <span v-if="row.session_id" class="mono team-sandbox-short-id" :title="row.session_id">
                  · #{{ String(row.session_id).replace(/^agent-/, '').slice(0, 8) }}
                </span>
              </small>
              <small v-if="row.error" class="team-sandbox-error" :title="row.error">{{ row.error }}</small>
            </div>
            <button
              type="button"
              class="ghost sm team-sandbox-browse"
              :disabled="!row.session_id"
              @click="browseMemberSandbox(row)"
            >
              {{ t('team.browseSandbox') }}
            </button>
          </div>
        </div>
      </template>
    </WorkbenchModal>

    <!-- ===================== Create Team Modal ===================== -->
    <WorkbenchModal
      :open="showCreateTeam"
      :title="t('team.create')"
      :description="t('team.createModalDesc')"
      size="md"
      :busy="creatingTeam"
      @close="showCreateTeam = false"
    >
      <div class="form">
        <div class="field">
          <label>{{ t('team.presetLabel') }}</label>
          <div class="preset-grid">
            <button
              v-for="p in presetOptions"
              :key="p.value"
              type="button"
              class="preset-card"
              :class="{ active: newTeamPreset === p.value }"
              @click="selectPreset(p)"
            >
              <strong>{{ p.label }}</strong>
              <small class="mono">{{ p.desc }}</small>
            </button>
          </div>
        </div>
        <div class="field">
          <label>{{ t('team.name') }}</label>
          <input
            v-model="newTeamName"
            type="text"
            autofocus
            :placeholder="t('team.namePlaceholder')"
            @keydown="onNewTeamNameKeydown"
          />
        </div>
        <div class="field">
          <label>{{ t('team.objective') }}</label>
          <textarea
            v-model="newTeamObjective"
            rows="3"
            :placeholder="t('team.objectivePlaceholder')"
          ></textarea>
          <div v-if="newTeamPreset" class="hint">{{ t('team.presetObjectiveHint') }}</div>
        </div>
      </div>
      <template #footer>
        <button type="button" class="ghost" :disabled="creatingTeam" @click="showCreateTeam = false">
          {{ t('common.cancel') }}
        </button>
        <button type="button" class="primary" :disabled="creatingTeam || !newTeamName.trim()" @click="createTeam">
          {{ t('team.create') }}
        </button>
      </template>
    </WorkbenchModal>

    <!-- ===================== Edit Team Modal ===================== -->
    <WorkbenchModal
      :open="showEditTeam"
      :title="t('team.editTeam', null, 'Edit team')"
      :description="t('team.editTeamModalDesc', null, 'Update the team name and shared objective.')"
      size="md"
      :busy="savingTeam"
      @close="showEditTeam = false"
    >
      <div class="form">
        <div class="field">
          <label>{{ t('team.name') }}</label>
          <input
            v-model="editTeamName"
            type="text"
            autofocus
            :placeholder="t('team.namePlaceholder')"
            @keydown="onEditTeamNameKeydown"
          />
        </div>
        <div class="field">
          <label>{{ t('team.objective') }}</label>
          <textarea
            v-model="editTeamObjective"
            rows="3"
            :placeholder="t('team.objectivePlaceholder')"
          ></textarea>
        </div>
      </div>
      <template #footer>
        <button type="button" class="ghost" :disabled="savingTeam" @click="showEditTeam = false">
          {{ t('common.cancel') }}
        </button>
        <button type="button" class="primary" :disabled="savingTeam || !editTeamName.trim()" @click="saveTeamEdit">
          {{ t('common.save') }}
        </button>
      </template>
    </WorkbenchModal>

    <!-- ===================== Add Member Modal ===================== -->
    <WorkbenchModal
      :open="showAddMember"
      :title="editingMemberId ? t('team.editMember') : t('team.addMember')"
      :description="editingMemberId ? t('team.editMemberModalDesc') : t('team.addMemberModalDesc')"
      size="md"
      :busy="addingMember"
      @close="showAddMember = false"
    >
      <div class="form">
        <div class="field">
          <label>{{ t('team.memberBackend', null, 'Backend') }}</label>
          <div class="perm-seg">
            <button
              type="button"
              class="perm-card"
              :class="{ active: memberBackend === 'native' }"
              :disabled="Boolean(editingMemberId)"
              :aria-pressed="memberBackend === 'native'"
              @click="memberBackend = 'native'"
            >
              <span class="perm-card-top">
                <span class="perm-dot readonly" aria-hidden="true"></span>
                <strong>{{ t('team.backendNative', null, 'ArgusAI Native') }}</strong>
              </span>
              <small>{{ t('team.backendNativeDesc', null, 'Built-in multi-tool agent running on configured model endpoints.') }}</small>
            </button>
            <button
              type="button"
              class="perm-card"
              :class="{ active: memberBackend === 'acp' }"
              :disabled="Boolean(editingMemberId)"
              :aria-pressed="memberBackend === 'acp'"
              @click="memberBackend = 'acp'; loadAcpRuntimes()"
            >
              <span class="perm-card-top">
                <span class="perm-dot scoped" aria-hidden="true"></span>
                <strong>{{ t('team.backendAcp', null, 'Local Agent (ACP)') }}</strong>
              </span>
              <small>{{ t('team.backendAcpDesc', null, 'External local CLI agent connected via Agent Client Protocol.') }}</small>
            </button>
          </div>
        </div>
        <div v-if="memberBackend === 'acp'" class="field">
          <label>{{ t('team.acpRuntimeLabel', null, 'Local ACP runtime') }}</label>
          <div v-if="runtimesLoading" class="hint">{{ t('common.loading') }}</div>
          <div v-else-if="!acpRuntimes.length" class="hint">{{ t('team.noAcpRuntimes', null, 'No ACP runtimes configured. Add one in Local Agents first.') }}</div>
          <div v-else class="runtime-pick-list" role="listbox" :aria-label="t('team.acpRuntimeLabel', null, 'Local ACP runtime')">
            <button
              v-for="rt in acpRuntimes"
              :key="rt.id"
              type="button"
              role="option"
              :aria-selected="memberRuntimeId === rt.id"
              class="runtime-pick-row"
              :class="{ active: memberRuntimeId === rt.id }"
              :disabled="Boolean(editingMemberId) || rt.enabled === false"
              @click="memberRuntimeId = rt.id"
            >
              <span class="runtime-pick-copy">
                <strong :title="rt.name || rt.id">{{ rt.name || rt.id }}</strong>
                <small class="mono" :title="rt.probe?.resolved_command || rt.command || ''">
                  {{ rt.probe?.resolved_command || rt.command || rt.id }}
                </small>
              </span>
              <span class="runtime-pick-badges">
                <span v-if="warmRuntimeIds.has(rt.id)" class="pill info">{{ t('team.runtimeWarm', null, 'Warm') }}</span>
                <span class="pill" :class="rt.enabled === false ? '' : (rt.probe?.available ? 'run' : 'err')">
                  {{ rt.enabled === false
                    ? t('team.runtimeDisabled', null, 'Disabled')
                    : (rt.probe?.available ? t('localAgents.detected') : t('localAgents.notDetected')) }}
                </span>
              </span>
            </button>
          </div>
          <label v-if="!editingMemberId" class="worktree-checkbox">
            <input v-model="memberUseWorktree" type="checkbox" />
            <span>{{ t('team.useWorktree', null, 'Use isolated Git worktree') }}</span>
          </label>
          <div v-if="selectedAcpRuntime && !selectedAcpRuntime.probe?.available" class="hint warn-hint">
            {{ t('team.acpRuntimeMissingHint', null, 'Selected runtime executable was not detected on PATH; it may fail when started.') }}
          </div>
        </div>
        <div class="field">
          <label>{{ t('team.memberRole') }}</label>
          <input
            v-model="memberRole"
            type="text"
            autofocus
            :placeholder="t('team.memberRolePlaceholder')"
          />
          <div class="checks" style="margin-top: 6px">
            <button
              v-for="r in roleQuickChips"
              :key="r"
              type="button"
              class="chip"
              :class="{ on: memberRole.trim().toLowerCase() === r }"
              @click="memberRole = r"
            >{{ r }}</button>
          </div>
        </div>
        <div class="field">
          <label>{{ t('team.memberObjective') }}</label>
          <textarea
            v-model="memberObjective"
            rows="3"
            :placeholder="t('team.memberObjectivePlaceholder')"
          ></textarea>
        </div>
        <div v-if="memberBackend === 'native'" class="field">
          <label>{{ t('team.memberModel') }}</label>
          <button type="button" class="model-picker-trigger" @click="openMemberModelPicker">
            <span>
              <strong>{{ selectedMemberModelLabel }}</strong>
              <small v-if="memberModel">{{ memberModel }}</small>
            </span>
            <span class="model-picker-chevron">›</span>
          </button>
          <div class="hint">
            {{ modelsLoading ? t('common.loading') : t('team.memberModelHint') }}
          </div>
        </div>
        <div class="field">
          <label>{{ t('team.memberRuntimePolicy') }}</label>
          <div class="member-policy-row">
            <button
              type="button"
              role="switch"
              :aria-checked="memberApprovalMode === 'leader_auto'"
              class="policy-toggle"
              :class="{ active: memberApprovalMode === 'leader_auto' }"
              @click="memberApprovalMode = memberApprovalMode === 'leader_auto' ? 'manual' : 'leader_auto'"
            >
              <span class="switch-mini" :class="{ on: memberApprovalMode === 'leader_auto' }"><i></i></span>
              {{ t('team.leaderAutoApprove') }}
            </button>
            <button
              type="button"
              role="switch"
              :aria-checked="memberWebSearch"
              class="policy-toggle"
              :class="{ active: memberWebSearch }"
              @click="memberWebSearch = !memberWebSearch"
            >
              <span class="switch-mini" :class="{ on: memberWebSearch }"><i></i></span>
              {{ t('team.webSearch') }}
            </button>
          </div>
        </div>
        <div class="field">
          <label>{{ t('team.permission') }}</label>
          <div class="perm-seg">
            <button
              type="button"
              class="perm-card"
              :class="{ active: memberPermission === 'readonly' }"
              :aria-pressed="memberPermission === 'readonly'"
              @click="memberPermission = 'readonly'"
            >
              <span class="perm-card-top">
                <span class="perm-dot readonly" aria-hidden="true"></span>
                <strong>{{ t('team.permReadonlyShort') }}</strong>
              </span>
              <small>{{ t('team.permReadonlyDesc') }}</small>
            </button>
            <button
              type="button"
              class="perm-card"
              :class="{ active: memberPermission === 'scoped' }"
              :aria-pressed="memberPermission === 'scoped'"
              @click="memberPermission = 'scoped'"
            >
              <span class="perm-card-top">
                <span class="perm-dot scoped" aria-hidden="true"></span>
                <strong>{{ t('team.permScopedShort') }}</strong>
              </span>
              <small>{{ t('team.permScopedDesc') }}</small>
            </button>
          </div>
          <div class="hint perm-hint">{{ t('team.leaderAutoApproveHint') }}</div>
        </div>

        <div v-if="memberPermission === 'scoped'" class="field">
          <div class="tool-picker-head">
            <label style="margin:0">{{ t('team.requestedTools') }}</label>
            <span class="tool-picker-count">{{ t('team.toolsSelected', { n: selectedTools.size }) }}</span>
          </div>
          <div class="tool-picker-bar">
            <input
              v-model="toolSearch"
              type="search"
              class="tool-picker-search"
              :placeholder="t('team.toolSearchPlaceholder')"
            />
            <button
              type="button"
              class="ghost sm"
              :disabled="!roleSuggestionsFor(memberRole).length"
              :title="t('team.suggestByRoleHint')"
              @click="applyRoleSuggestion"
            >{{ t('team.suggestByRole') }}</button>
          </div>
          <div class="tool-picker-filters">
            <button
              v-for="opt in toolRiskFilterOptions"
              :key="opt.value"
              type="button"
              class="tool-risk-chip"
              :class="{ on: toolRiskFilter === opt.value, [opt.value]: true }"
              :aria-pressed="toolRiskFilter === opt.value"
              @click="toolRiskFilter = opt.value"
            >{{ opt.label }}</button>
            <span class="tool-picker-spacer"></span>
            <button type="button" class="ghost sm" :disabled="!filteredToolCatalog.length" @click="toggleSelectAllFiltered">
              {{ allFilteredSelected ? t('team.deselectAll') : t('team.selectAll') }}
            </button>
            <button type="button" class="ghost sm" :disabled="!selectedTools.size" @click="clearSelectedTools">
              {{ t('team.clearSelected') }}
            </button>
          </div>
          <div class="tool-picker">
            <div v-if="toolsLoading" class="tool-picker-state">{{ t('assistant.toolsLoading') }}</div>
            <div v-else-if="!filteredToolCatalog.length" class="tool-picker-state">{{ t('common.noMatch') }}</div>
            <button
              v-for="tl in filteredToolCatalog"
              :key="tl.name"
              type="button"
              class="tool-pick-row"
              :class="{ on: isToolSelected(tl.name) }"
              :aria-pressed="isToolSelected(tl.name)"
              @click="toggleTool(tl.name)"
            >
              <span class="tool-pick-check" :class="{ on: isToolSelected(tl.name) }" aria-hidden="true">
                <svg v-if="isToolSelected(tl.name)" viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 8.5l3.2 3.2L13 5"/></svg>
              </span>
              <span class="tool-pick-copy">
                <span class="tool-pick-name-row">
                  <code>{{ tl.name }}</code>
                  <span class="tool-pick-risk" :class="riskClass(tl.risk)">{{ riskLabel(tl.risk) }}</span>
                </span>
                <span class="tool-pick-desc">{{ tl.description }}</span>
              </span>
            </button>
          </div>
        </div>
      </div>
      <template #footer>
        <button type="button" class="ghost" :disabled="addingMember" @click="showAddMember = false">
          {{ t('common.cancel') }}
        </button>
        <button
          type="button"
          class="primary"
          :disabled="!canSubmitMember"
          @click="addMember"
        >{{ editingMemberId ? t('common.save') : t('team.addMember') }}</button>
      </template>
    </WorkbenchModal>

    <TeamModelPicker
      :open="showMemberModelPicker"
      :models="modelCatalog"
      :current="memberModel"
      :loading="modelsLoading"
      @close="showMemberModelPicker = false"
      @select="selectMemberModel"
      @refresh="loadModelCatalog(true)"
    />

    <Teleport to="body">
      <div
        v-if="avatarMenu"
        ref="avatarMenuEl"
        class="avatar-menu"
        role="menu"
        :style="{ left: `${avatarMenu.x}px`, top: `${avatarMenu.y}px` }"
        @pointerdown.stop
      >
        <button type="button" role="menuitem" :title="`@${avatarMenu.role}`" @click="mentionFromMenu">@{{ avatarMenu.role }}</button>
        <button type="button" role="menuitem" @click="privateChatFromMenu">{{ t('team.avatarPrivate') }}</button>
        <button type="button" role="menuitem" @click="directTargetFromMenu">{{ t('team.avatarDirect') }}</button>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.team-page {
  gap: 10px;
  padding: 18px 20px;
}
.team-page-head h2,
.team-detail-head h2 {
  font-size: 18px;
  font-weight: 600;
  letter-spacing: -0.01em;
  text-transform: none;
  color: var(--fg-strong);
}
.team-page .status-strip {
  margin-bottom: 0;
  border-block: 1px solid var(--border);
  border-inline: 0;
  border-radius: 0;
  background: transparent;
}
.team-page .status-cell {
  padding-block: 7px;
}
.team-page .status-cell-value {
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.tone-accent { color: var(--accent) !important; }
.tone-ok { color: var(--ok) !important; }
.tone-warn { color: var(--warn) !important; }

.inline-live-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  margin-right: 5px;
  border-radius: 50%;
  background: var(--accent);
  animation: team-pulse 1.2s ease-in-out infinite;
}

.team-state-box {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--muted);
  font-size: 13px;
}

/* ── Grid of Team Cards ─────────────────────────────────────────── */
.team-grid-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 2px;
}

.team-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(340px, 100%), 1fr));
  gap: 12px;
  align-content: start;
}

.team-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--card-bg);
  cursor: pointer;
  transition: border-color 140ms ease, background 140ms ease, box-shadow 140ms ease;
}
.team-card:hover {
  border-color: var(--border-strong);
  background: color-mix(in srgb, var(--panel-2) 55%, var(--card-bg));
}
.team-card.is-running {
  border-color: color-mix(in srgb, var(--accent) 38%, var(--border));
}
.team-card.is-attention {
  border-color: color-mix(in srgb, var(--warn) 42%, var(--border));
}
.team-card.is-failed {
  border-color: color-mix(in srgb, var(--err) 38%, var(--border));
}

.team-card-head {
  display: flex;
  align-items: center;
  gap: 11px;
  min-width: 0;
}

.team-badge-icon {
  position: relative;
  width: 36px;
  height: 36px;
  flex: 0 0 36px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 10px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  color: var(--muted);
}
.team-badge-icon.is-running {
  color: var(--accent);
  background: var(--accent-soft);
  border-color: color-mix(in srgb, var(--accent) 32%, var(--border));
}
.team-badge-icon.is-attention {
  color: var(--warn);
  background: color-mix(in srgb, var(--warn) 12%, transparent);
  border-color: color-mix(in srgb, var(--warn) 34%, var(--border));
}
.team-badge-icon.is-failed {
  color: var(--err);
  background: color-mix(in srgb, var(--err) 12%, transparent);
  border-color: color-mix(in srgb, var(--err) 34%, var(--border));
}
.team-badge-ring {
  position: absolute;
  inset: -3px;
  border-radius: 12px;
  border: 1.5px solid currentColor;
  opacity: 0.45;
  animation: team-ring-pulse 1.6s ease-out infinite;
  pointer-events: none;
}

.team-card-title-wrap {
  flex: 1 1 auto;
  min-width: 0;
}
.team-card-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.team-card-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--fg-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-card-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
  color: var(--muted);
  font-size: 11px;
}

.team-card-head-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}
.pill-live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  animation: team-pulse 1.1s ease-in-out infinite;
}
.team-card-del {
  width: 26px;
  height: 26px;
  padding: 0;
  border-radius: 7px;
  opacity: 0.6;
}
.team-card-del:hover {
  opacity: 1;
  color: var(--err);
}

.team-card-objective {
  margin: 0;
  color: var(--fg);
  font-size: 12px;
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 36px;
}
.team-card-objective.muted {
  color: var(--muted);
}

/* Live roster box inside each card */
.team-roster-box {
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-sunken);
}
.team-roster-row {
  position: relative;
  display: grid;
  grid-template-columns: 8px auto minmax(0, 1fr) auto auto;
  align-items: center;
  gap: 7px;
  padding: 4px 6px;
  border-radius: 6px;
  font-size: 11.5px;
}
.team-roster-row.is-running,
.team-roster-row.is-closing {
  background: color-mix(in srgb, var(--accent) 7%, transparent);
}
.roster-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--muted);
}
.roster-dot.running {
  background: var(--accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 22%, transparent);
  animation: team-pulse 1.1s ease-in-out infinite;
}
.roster-dot.closing,
.roster-dot.attention,
.roster-dot.paused {
  background: var(--warn);
}
.roster-dot.closing {
  animation: team-pulse 1.1s ease-in-out infinite;
}
.roster-dot.done {
  background: var(--ok);
}
.roster-dot.failed {
  background: var(--err);
}
.roster-dot.closed,
.roster-dot.standby {
  background: var(--muted-2);
}
.roster-role {
  color: var(--fg-strong);
  font-weight: 600;
  white-space: nowrap;
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.roster-activity {
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.roster-tools {
  color: var(--muted);
  font-size: 10px;
  white-space: nowrap;
}
.roster-state {
  font-size: 10.5px;
  font-weight: 600;
  color: var(--muted);
  white-space: nowrap;
}
.roster-state.running { color: var(--accent); }
.roster-state.closing, .roster-state.attention, .roster-state.paused { color: var(--warn); }
.roster-state.done { color: var(--ok); }
.roster-state.failed { color: var(--err); }
@container (max-width: 320px) {
  .team-roster-row {
    grid-template-columns: 8px minmax(0, 1fr) auto;
  }
  .roster-activity {
    grid-column: 2 / -1;
    order: 4;
  }
  .roster-tools {
    display: none;
  }
}

.roster-progress-bar {
  grid-column: 1 / -1;
  height: 2px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 18%, transparent);
  overflow: hidden;
}
.roster-progress-bar > i {
  display: block;
  width: 38%;
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, transparent, var(--accent), transparent);
  animation: team-indet 1.35s ease-in-out infinite;
}

.team-roster-more {
  padding: 2px 6px 0;
  color: var(--muted);
  font-size: 10.5px;
}
.team-roster-empty {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 2px 4px;
  color: var(--muted);
  font-size: 11.5px;
}
.team-roster-empty button.sm {
  padding: 3px 9px;
  font-size: 11px;
}

.team-card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 2px;
  color: var(--muted);
  font-size: 11px;
}
.team-enter-link {
  color: var(--muted);
  font-weight: 500;
  transition: color 120ms ease;
}
.team-card:hover .team-enter-link {
  color: var(--accent);
}

/* ── Team Detail Workbench (Split Rail + Chat) ───────────────────── */
.team-detail-head {
  position: relative;
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 4px;
  min-width: 0;
}
.team-detail-head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1 1 auto;
}
.team-back-btn {
  flex: 0 0 auto;
  white-space: nowrap;
}
.team-detail-title-row {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 8px;
  min-width: 0;
}
.team-detail-title-row h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.team-detail-title-row .pill,
.team-count-pill {
  flex: 0 0 auto;
  white-space: nowrap;
}
.team-detail-actions {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;
}
.team-detail-actions button {
  white-space: nowrap;
}
.objective-info-wrap {
  position: static;
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
}
.objective-info-btn {
  width: 26px;
  min-width: 26px;
  height: 26px;
  min-height: 26px;
  padding: 0 !important;
  flex: 0 0 26px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--fg);
}
.objective-info-btn svg {
  width: 15px;
  height: 15px;
  flex: 0 0 auto;
  display: block;
}
.objective-info-btn:hover,
.objective-info-btn.active {
  color: var(--accent);
  background: var(--accent-soft);
}
.objective-popover {
  position: absolute;
  top: calc(100% + 4px);
  left: 0;
  z-index: var(--z-popover);
  width: min(520px, 100%);
  max-width: min(520px, calc(100cqi - 32px));
  max-height: min(360px, calc(100dvh - 140px));
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 12px;
  background: var(--popover-bg);
  box-shadow: var(--shadow-md);
}
.objective-popover-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.objective-popover-head strong {
  color: var(--fg-strong);
  font-size: 12.5px;
}
.objective-popover-actions {
  display: flex;
  gap: 6px;
}
.objective-popover-body {
  margin: 0;
  overflow-y: auto;
  color: var(--fg);
  font-size: 12.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.team-workbench-shell {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(248px, 286px) minmax(0, 1fr);
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--card-bg);
  overflow: hidden;
}

.team-member-rail {
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--border);
  background: color-mix(in srgb, var(--card-bg) 94%, var(--page-bg));
}
.team-rail-search {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 10px 8px;
  border-bottom: 1px solid var(--border);
}
.team-rail-search input {
  flex: 1 1 auto;
  min-width: 0;
  width: 100%;
  height: 32px;
  line-height: 32px;
  padding: 0 10px;
  box-sizing: border-box;
  font-size: 12px;
}
.rail-attention-pill {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 30px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--warn) 38%, var(--border));
  background: color-mix(in srgb, var(--warn) 10%, transparent);
  color: var(--warn);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
}
.rail-attention-pill.active {
  background: color-mix(in srgb, var(--warn) 22%, var(--card-bg));
  border-color: var(--warn);
}
.rail-attention-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warn);
}
.peer-blocked-dot {
  width: 7px;
  height: 7px;
  flex: 0 0 7px;
  border-radius: 50%;
  background: var(--warn);
  opacity: 0.85;
}
.peer-blocked-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--warn) 30%, var(--border));
  background: color-mix(in srgb, var(--warn) 10%, transparent);
  color: var(--warn);
  font-size: 10.5px;
  font-weight: 500;
  white-space: nowrap;
}
.team-group-entry {
  width: auto;
  margin: 8px 8px 4px;
  padding: 9px 10px;
  display: grid;
  grid-template-columns: 34px minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  color: var(--fg);
  text-align: left;
}
.team-group-entry:hover {
  background: var(--panel-hover);
}
.team-group-entry.active {
  border-color: color-mix(in srgb, var(--accent) 34%, var(--border));
  background: color-mix(in srgb, var(--accent) 10%, var(--card-bg));
}
.team-group-mark {
  width: 34px;
  height: 34px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid color-mix(in srgb, var(--accent) 30%, var(--border));
  border-radius: 10px;
  background: var(--accent-soft);
  color: var(--accent);
}
.team-group-mark.large {
  width: 38px;
  height: 38px;
  flex: 0 0 38px;
}
.team-group-entry-copy {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.team-group-entry-copy strong {
  color: var(--fg-strong);
  font-size: 12.5px;
}
.team-group-entry-copy small {
  color: var(--muted);
  font-size: 10.5px;
}
.group-live-count {
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: var(--accent-2);
  color: #fff;
  font: 700 10.5px/1 var(--mono);
}
.team-rail-empty {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 20px;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}
.team-member-list {
  flex: 1 1 auto;
  min-height: 0;
  padding: 4px 0 8px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.team-member-item {
  display: grid;
  grid-template-columns: 32px minmax(0, 1fr);
  align-items: center;
  gap: 9px;
  margin: 0 6px;
  padding: 7px 8px;
  border-radius: 8px;
  border: 1px solid transparent;
  cursor: pointer;
  transition: background 120ms ease;
}
.team-member-item:hover {
  background: var(--panel-hover);
}
.team-member-item.active {
  border-color: color-mix(in srgb, var(--accent) 34%, var(--border));
  background: color-mix(in srgb, var(--accent) 11%, var(--card-bg));
}

.member-avatar {
  position: relative;
  width: 32px;
  height: 32px;
  flex: 0 0 32px;
  display: grid;
  place-items: center;
  border-radius: 9px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  color: var(--fg-strong);
  font: 700 11px/1 var(--mono);
  white-space: nowrap;
  overflow: hidden;
}
.member-avatar.tone-blue,
.msg-avatar.tone-blue { background: color-mix(in srgb, #3b82f6 14%, var(--panel-2)); color: #60a5fa; border: 1px solid color-mix(in srgb, #3b82f6 28%, var(--border)); }
.member-avatar.tone-violet,
.msg-avatar.tone-violet { background: color-mix(in srgb, #8b5cf6 14%, var(--panel-2)); color: #a78bfa; border: 1px solid color-mix(in srgb, #8b5cf6 28%, var(--border)); }
.member-avatar.tone-teal,
.msg-avatar.tone-teal { background: color-mix(in srgb, #14b8a6 14%, var(--panel-2)); color: #2dd4bf; border: 1px solid color-mix(in srgb, #14b8a6 28%, var(--border)); }
.member-avatar.tone-amber,
.msg-avatar.tone-amber { background: color-mix(in srgb, #f59e0b 14%, var(--panel-2)); color: #fbbf24; border: 1px solid color-mix(in srgb, #f59e0b 28%, var(--border)); }
.member-avatar.tone-rose,
.msg-avatar.tone-rose { background: color-mix(in srgb, #f43f5e 14%, var(--panel-2)); color: #fb7185; border: 1px solid color-mix(in srgb, #f43f5e 28%, var(--border)); }
.member-avatar.tone-emerald,
.msg-avatar.tone-emerald { background: color-mix(in srgb, #10b981 14%, var(--panel-2)); color: #34d399; border: 1px solid color-mix(in srgb, #10b981 28%, var(--border)); }
:root[data-theme="light"] .member-avatar.tone-blue,
:root[data-theme="light"] .msg-avatar.tone-blue { color: #2563eb; }
:root[data-theme="light"] .member-avatar.tone-violet,
:root[data-theme="light"] .msg-avatar.tone-violet { color: #7c3aed; }
:root[data-theme="light"] .member-avatar.tone-teal,
:root[data-theme="light"] .msg-avatar.tone-teal { color: #0d9488; }
:root[data-theme="light"] .member-avatar.tone-amber,
:root[data-theme="light"] .msg-avatar.tone-amber { color: #b45309; }
:root[data-theme="light"] .member-avatar.tone-rose,
:root[data-theme="light"] .msg-avatar.tone-rose { color: #e11d48; }
:root[data-theme="light"] .member-avatar.tone-emerald,
:root[data-theme="light"] .msg-avatar.tone-emerald { color: #059669; }
.member-avatar.is-running,
:root[data-theme="light"] .member-avatar.is-running {
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 40%, var(--border));
  background: var(--accent-soft);
}
.member-avatar-btn {
  padding: 0;
}
.member-avatar-btn:focus-visible,
.msg-avatar.actionable:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.member-avatar.is-attention,
.member-avatar.is-closing,
:root[data-theme="light"] .member-avatar.is-attention,
:root[data-theme="light"] .member-avatar.is-closing {
  color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 40%, var(--border));
  background: color-mix(in srgb, var(--warn) 12%, var(--panel-2));
}
.member-avatar-dot {
  position: absolute;
  right: -2px;
  bottom: -2px;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  border: 2px solid var(--card-bg);
  background: var(--muted);
}
.member-avatar-dot.running {
  background: var(--accent);
  animation: team-pulse 1.1s ease-in-out infinite;
}
.member-avatar-dot.closing,
.member-avatar-dot.attention,
.member-avatar-dot.paused {
  background: var(--warn);
}
.member-avatar-dot.closing {
  animation: team-pulse 1.1s ease-in-out infinite;
}
.member-avatar-dot.done {
  background: var(--ok);
}
.member-avatar-dot.failed {
  background: var(--err);
}
.member-avatar-dot.closed,
.member-avatar-dot.standby {
  background: var(--muted-2);
}
.member-backend-tag {
  flex: 0 0 auto;
  padding: 1px 4px;
  border-radius: 4px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--muted);
  font-size: 9.5px;
  font-weight: 600;
}
.msg-avatar.actionable,
.member-avatar {
  cursor: context-menu;
}
.stop-all-btn {
  margin-left: 4px;
  text-transform: none;
  letter-spacing: 0;
}
.avatar-menu {
  position: fixed;
  z-index: var(--z-dropdown);
  min-width: 148px;
  max-width: 240px;
  display: flex;
  flex-direction: column;
  padding: 4px;
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 10px;
  background: var(--popover-bg);
  box-shadow: var(--shadow-md);
}
.avatar-menu button {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  border: 0;
  background: transparent;
  color: var(--fg);
  text-align: left;
  font-size: 12px;
  padding: 7px 10px;
  border-radius: 7px;
  cursor: pointer;
}
.avatar-menu button:hover,
.avatar-menu button:focus-visible {
  background: var(--panel-hover);
  outline: none;
}

.member-copy {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.member-top-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.member-top-line strong {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 12.5px;
  color: var(--fg-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.member-mini-pill {
  flex: 0 0 auto;
  min-height: 18px;
  padding: 1px 6px;
  font-size: 10px;
}
.member-sub-line {
  color: var(--muted);
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* Right chat column */
.team-chat-pane {
  position: relative;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: row;
  background: var(--card-bg);
}
.team-chat-main {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.team-chat-pane > :not(.team-chat-main):not(.team-inspector-drawer):not(.team-inspector-scrim) {
  flex: 1 1 auto;
  min-width: 0;
}
.team-chat-head button.is-inspector-open {
  background: var(--accent-soft);
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 34%, var(--border));
}
.team-chat-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  background: var(--panel-2);
}
.team-chat-identity {
  display: flex;
  align-items: center;
  gap: 11px;
  min-width: 0;
}
.team-chat-title-copy {
  min-width: 0;
}
.team-chat-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.team-chat-title-row strong {
  font-size: 14px;
  color: var(--fg-strong);
}
.team-runtime-pill {
  display: inline-block;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-chat-objective {
  margin: 3px 0 0;
  color: var(--muted);
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-chat-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex: 0 0 auto;
}

.team-chat-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 18px;
}
.team-chat-stream {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 100%;
}
.team-chat-time {
  align-self: stretch;
  text-align: center;
  color: var(--muted);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
  line-height: 1.5;
}
.team-chat-search-bar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--border);
  background: var(--panel-2);
}
.team-chat-search-bar input {
  flex: 1 1 auto;
  height: 28px;
  padding: 0 10px;
  font-size: 12px;
}
.team-chat-search-count {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 11px;
  white-space: nowrap;
}
.export-menu-wrap {
  position: relative;
}
.export-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 4px);
  z-index: var(--z-dropdown);
  min-width: 140px;
  display: flex;
  flex-direction: column;
  padding: 4px;
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 9px;
  background: var(--popover-bg);
  box-shadow: var(--shadow-md);
}
.export-menu button {
  border: 0;
  background: transparent;
  color: var(--fg);
  text-align: left;
  font-size: 12px;
  padding: 6px 10px;
  border-radius: 6px;
  cursor: pointer;
}
.export-menu button:hover {
  background: var(--panel-hover);
}
.team-jump-bottom {
  position: absolute;
  left: 50%;
  bottom: 124px;
  transform: translateX(-50%);
  z-index: 4;
  border: 1px solid var(--border-strong);
  border-radius: 999px;
  background: var(--panel);
  color: var(--fg);
  font-size: 12px;
  padding: 6px 12px;
  cursor: pointer;
  box-shadow: var(--shadow-sm);
}
.team-jump-bottom:hover {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border));
  color: var(--accent);
}
.team-chat-empty {
  margin: auto;
  color: var(--muted);
  font-size: 12.5px;
  display: flex;
  max-width: 340px;
  flex-direction: column;
  align-items: center;
  gap: 7px;
  text-align: center;
}
.team-chat-empty strong {
  color: var(--fg-strong);
  font-size: 13px;
}
.team-chat-empty p {
  margin: 0;
  line-height: 1.55;
}
.team-empty-chat-icon {
  width: 46px;
  height: 46px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 14px;
  background: var(--panel-2);
  color: var(--muted-2);
}

/* Match AssistantPanel message styling */
.msg {
  max-width: 100%;
  display: flex;
  align-items: flex-start;
  gap: 9px;
}
.msg.user {
  align-self: flex-end;
  flex-direction: row-reverse;
}
.msg-avatar {
  width: 30px;
  height: 30px;
  flex: 0 0 30px;
  padding: 0;
  border: 0;
  display: grid;
  place-items: center;
  border-radius: 9px;
  font: 700 10.5px/1 var(--mono);
  background: var(--accent-2);
  color: #fff;
  white-space: nowrap;
  overflow: hidden;
}
.msg.user .msg-avatar {
  background: var(--panel-2);
  color: var(--fg-strong);
  border: 1px solid var(--border);
}
.msg-content {
  min-width: 0;
  max-width: min(820px, 88%);
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}
.msg.user .msg-content {
  align-items: flex-end;
}
.msg-label {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 10px;
  color: var(--muted);
  letter-spacing: 0.02em;
}
.msg.user .msg-label {
  justify-content: flex-end;
}
.msg-target {
  color: var(--accent);
  text-transform: none;
  letter-spacing: 0;
}
.msg-truncated-tag {
  padding: 1px 5px;
  border-radius: 4px;
  border: 1px solid color-mix(in srgb, var(--warn) 35%, var(--border));
  background: color-mix(in srgb, var(--warn) 10%, transparent);
  color: var(--warn);
  font-size: 9.5px;
  text-transform: none;
  letter-spacing: 0;
}
.msg-copy-btn {
  margin-left: auto;
  padding: 1px 6px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  font-size: 10px;
  text-transform: none;
  letter-spacing: 0;
  opacity: 0.65;
  cursor: pointer;
}
.msg.user .msg-copy-btn {
  margin-left: 4px;
}
.msg:hover .msg-copy-btn,
.msg-copy-btn:focus-visible {
  opacity: 1;
  border-color: var(--border);
  background: var(--panel-2);
  color: var(--fg);
}
.msg-text {
  min-width: 0;
  max-width: 100%;
  padding: 10px 14px;
  border-radius: 14px;
  font-size: 13px;
  line-height: 1.55;
  background: var(--panel-2);
  color: var(--fg);
  border: 1px solid var(--border);
  border-bottom-left-radius: 5px;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.msg.user .msg-text {
  background: color-mix(in srgb, var(--accent) 16%, var(--panel-2));
  color: var(--fg-strong);
  border: 1px solid color-mix(in srgb, var(--accent) 32%, var(--border));
  border-bottom-left-radius: 14px;
  border-bottom-right-radius: 5px;
}
.msg.user .msg-text :deep(a.md-link),
.msg.user .msg-text :deep(.md-link) {
  color: var(--accent);
  text-decoration: none;
  border-bottom: 1px dashed color-mix(in srgb, var(--accent) 65%, transparent);
}
.msg.user .msg-text :deep(a.md-link:hover),
.msg.user .msg-text :deep(.md-link:hover) {
  border-bottom-style: solid;
}
.msg.user.is-pending .msg-text {
  opacity: 0.78;
  transition: opacity 0.16s ease;
}
.msg.is-summary .msg-text {
  border-color: color-mix(in srgb, var(--ok) 30%, var(--border));
  background: color-mix(in srgb, var(--ok) 7%, var(--panel-2));
}
.msg-blocks {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.tool-calls {
  align-self: flex-start;
  max-width: 100%;
  color: var(--muted);
  font-size: 11px;
}
.tool-calls summary {
  cursor: pointer;
  user-select: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  list-style: none;
}
.tool-calls summary::-webkit-details-marker {
  display: none;
}
.tool-calls-panel[open] > summary {
  margin-bottom: 6px;
}
.tool-call-list-stack {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
}
.tool-calls-panel .tool-call-list-stack :deep(.assistant-card.collapsed) {
  display: flex;
  align-items: center;
  width: 100%;
  max-width: 100%;
  height: auto;
  min-height: 26px;
  padding: 2px 0;
  border-radius: 8px;
  background: color-mix(in srgb, var(--panel-2) 70%, transparent);
}
.tool-calls-panel .tool-call-list-stack :deep(.assistant-card.collapsed .card-title) {
  max-width: none;
}
.tool-calls-panel .tool-call-list-stack :deep(.assistant-card.full) {
  width: 100%;
}
.msg-attachment-list {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.msg-attachment-row {
  max-width: 260px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel-2);
  font-size: 10.5px;
}
.msg-attachment-row strong {
  min-width: 0;
  overflow: hidden;
  color: var(--fg);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.msg-attachment-row small {
  color: var(--muted);
}

.msg-tool-line {
  display: flex;
  max-width: 100%;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 10.5px;
}
.msg-tool-line code {
  overflow: hidden;
  color: var(--muted);
  font-size: 10.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.team-event-row {
  align-self: center;
  max-width: min(680px, 92%);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 4px 12px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: color-mix(in srgb, var(--panel-2) 72%, transparent);
  color: var(--muted);
  font-size: 11px;
  line-height: 1.4;
  text-align: center;
}
.team-event-text {
  min-width: 0;
  word-break: break-word;
}
.team-event-row time {
  color: var(--muted-2);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.team-event-row.is-loop-capped {
  border-color: color-mix(in srgb, var(--warn) 34%, var(--border));
  background: color-mix(in srgb, var(--warn) 8%, var(--panel-2));
  color: var(--fg);
}
.team-resume-routing-btn {
  padding: 2px 8px;
  font-size: 11px;
  border-radius: 999px;
  color: var(--accent);
}
.team-pass-row {
  align-self: center;
  max-width: min(680px, 92%);
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  color: var(--muted-2);
  font-size: 10.5px;
  line-height: 1.35;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.team-pass-role {
  font-weight: 600;
  color: var(--muted);
}
.team-pass-label {
  color: var(--muted-2);
}
.team-pass-reason {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted-2);
}
.team-pass-row time {
  flex: 0 0 auto;
  margin-left: 3px;
  color: var(--muted-2);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
}

.group-activity-row {
  align-self: flex-start;
  max-width: min(760px, 88%);
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11px;
}
.group-activity-avatar {
  width: 20px;
  height: 20px;
  flex: 0 0 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 6px;
  background: var(--accent-soft);
  color: var(--accent);
  font: 700 8px/1 var(--mono);
  white-space: nowrap;
  overflow: hidden;
}
.group-activity-copy {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.group-activity-copy strong {
  color: var(--fg);
}
.group-activity-copy code {
  color: var(--accent);
  font-size: 10.5px;
}
.group-activity-count {
  flex: 0 0 auto;
  padding: 1px 5px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent) 28%, var(--border));
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 10px;
  font-weight: 700;
}
.group-activity-row time {
  margin-left: auto;
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 10.5px;
}

.msg.is-streaming-preview .team-stream-live-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--muted);
  font-size: 10px;
  text-transform: none;
  letter-spacing: 0;
}
.team-stream-live-dot {
  width: 6px;
  height: 6px;
  flex: 0 0 6px;
  border-radius: 50%;
  background: var(--accent);
  animation: team-stream-pulse 1.5s ease-in-out infinite;
}
.team-stream-text {
  border-style: dashed;
  border-color: color-mix(in srgb, var(--accent) 42%, var(--border));
  font-size: 12.5px;
}

.group-typing-row {
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: 999px;
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11px;
}
.group-typing-avatars {
  display: inline-flex;
  padding-left: 5px;
}
.group-typing-avatar {
  min-width: 24px;
  width: auto;
  height: 22px;
  padding: 0 5px;
  margin-left: -5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 2px solid var(--panel-2);
  border-radius: 999px;
  background: var(--accent-2);
  color: #fff;
  font: 700 8.5px/1 var(--mono);
  white-space: nowrap;
}
.group-typing-dots {
  display: inline-flex;
  gap: 3px;
}
.group-typing-dots i {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--accent);
  animation: team-typing 1.2s ease-in-out infinite;
}
.group-typing-dots i:nth-child(2) { animation-delay: .15s; }
.group-typing-dots i:nth-child(3) { animation-delay: .3s; }

.team-chat-bottom-zone {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
}
.team-pending-bar {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 16px;
  border-top: 1px solid color-mix(in srgb, var(--warn) 32%, var(--border));
  background: color-mix(in srgb, var(--warn) 10%, var(--panel-2));
}
.team-pending-banner-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
  color: var(--fg-strong);
}
.team-pending-banner-list,
.team-pending-tool-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 220px;
  overflow-y: auto;
}
.team-pending-banner-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 6px 8px;
  border: 1px solid color-mix(in srgb, var(--warn) 26%, var(--border));
  border-radius: 9px;
  background: color-mix(in srgb, var(--card-bg) 82%, transparent);
}
.team-pending-banner-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.team-pending-banner-tools {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid color-mix(in srgb, var(--warn) 18%, var(--border));
}
.team-pending-banner-submit {
  display: flex;
  justify-content: flex-end;
}
.team-pending-banner-copy {
  flex: 1 1 160px;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.team-pending-banner-role {
  flex: 0 0 auto;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-pending-banner-count {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 11px;
}
.team-pending-banner-copy code {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 11px;
}
.team-pending-tool-item {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 7px 9px;
  border: 1px solid color-mix(in srgb, var(--warn) 28%, var(--border));
  border-radius: 9px;
  background: color-mix(in srgb, var(--card-bg) 86%, transparent);
}
.team-pending-tool-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.team-pending-tool-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--fg-strong);
}
.team-pending-tool-btns {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}
.team-pending-tool-btns button.is-selected {
  box-shadow: 0 0 0 2px var(--accent-soft);
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.team-pending-tool-btns button.danger.is-selected {
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--err) 22%, transparent);
  border-color: var(--err);
  background: color-mix(in srgb, var(--err) 14%, transparent);
  color: var(--err);
}
.team-pending-tool-btns button.primary.is-selected {
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--ok) 24%, transparent);
  border-color: var(--ok);
  background: color-mix(in srgb, var(--ok) 18%, transparent);
  color: var(--ok);
}
.team-pending-args-details {
  min-width: 0;
}
.team-pending-args-summary {
  padding: 2px 0;
  cursor: pointer;
  color: var(--muted);
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-pending-args-json {
  margin: 5px 0 0;
  padding: 8px 10px;
  max-height: 160px;
  overflow: auto;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--bg-sunken);
  color: var(--fg);
  font-size: 11px;
  line-height: 1.45;
  white-space: pre-wrap;
  word-break: break-word;
}

.team-composer {
  flex: 0 0 auto;
  padding: 10px 14px;
  border-top: 1px solid var(--border);
  background: var(--chrome);
}
.team-input-wrap {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--input-bg);
  transition: border-color 150ms, box-shadow 150ms;
}
.team-input-wrap:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}
.team-input-wrap textarea,
.team-input-wrap textarea:hover,
.team-input-wrap textarea:focus,
.team-input-wrap textarea:focus-visible {
  border: 0 !important;
  outline: none !important;
  padding: 2px 4px;
  min-height: 38px;
  max-height: 160px;
  overflow-y: auto;
  resize: none;
  background: transparent !important;
  box-shadow: none !important;
  font-family: var(--ui);
  font-size: 13px;
}
.team-file-input {
  display: none;
}
.team-attachment-strip {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  padding-bottom: 2px;
}
.team-attachment-chip {
  max-width: 240px;
  min-height: 28px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 5px 3px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel-2);
  font-size: 11px;
}
.team-attachment-name {
  min-width: 0;
  overflow: hidden;
  color: var(--fg);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-attachment-chip small {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 10.5px;
}
.team-attachment-chip button {
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--muted);
}
.mention-menu {
  position: absolute;
  left: 0;
  bottom: calc(100% + 8px);
  z-index: var(--z-popover);
  width: min(340px, 100%);
  max-height: 280px;
  overflow-y: auto;
  padding: 5px;
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 11px;
  background: var(--popover-bg);
  box-shadow: var(--shadow-md);
}
.mention-menu-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 8px 8px;
  color: var(--muted);
  font-size: 10.5px;
}
.mention-menu-head strong {
  color: var(--fg-strong);
  font-size: 11px;
}
.mention-option {
  width: 100%;
  min-height: 42px;
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  align-items: center;
  gap: 9px;
  padding: 6px 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  text-align: left;
}
.mention-option:hover,
.mention-option.active {
  background: var(--accent-soft);
}
.mention-avatar {
  width: 28px;
  height: 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 8px;
  background: var(--panel-2);
  color: var(--muted);
  font: 700 10.5px/1 var(--mono);
  white-space: nowrap;
  overflow: hidden;
}
.mention-avatar.running,
.mention-avatar.all {
  background: var(--accent-soft);
  color: var(--accent);
}
.mention-avatar.attention,
.mention-avatar.closing,
.mention-avatar.paused {
  background: color-mix(in srgb, var(--warn) 12%, transparent);
  color: var(--warn);
}
.mention-avatar.done {
  background: color-mix(in srgb, var(--ok) 12%, transparent);
  color: var(--ok);
}
.mention-avatar.failed {
  background: color-mix(in srgb, var(--err) 12%, transparent);
  color: var(--err);
}
.mention-copy {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.mention-copy strong {
  overflow: hidden;
  color: var(--fg-strong);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mention-copy small {
  color: var(--muted);
  font-size: 10.5px;
}
.mention-empty {
  padding: 20px;
  color: var(--muted);
  font-size: 11px;
  text-align: center;
}
.team-input-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 8px;
}
.team-composer-controls {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}
.team-input-bar > .primary {
  flex: 0 0 auto;
}
.composer-mini {
  min-height: 28px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font-size: 10.5px;
}
.composer-mini:hover {
  border-color: var(--border);
}
.composer-mini.active {
  border-color: color-mix(in srgb, var(--accent) 28%, transparent);
  background: var(--accent-soft);
  color: var(--accent);
}
.team-composer-target {
  min-width: 0;
  flex: 1 1 200px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px 7px;
  color: var(--muted);
  font-size: 11px;
}
.team-composer-target > span {
  flex: 0 0 auto;
  font-weight: 600;
}
.private-target-pill {
  display: inline-block;
  min-width: 0;
  max-width: min(260px, 100%);
  min-height: 28px;
  line-height: 26px;
  padding: 0 9px;
  border: 1px solid color-mix(in srgb, var(--accent) 30%, var(--border));
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: middle;
}
.team-composer-target small {
  min-width: 0;
  overflow: hidden;
  color: var(--muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-composer-target :deep(.list-dd-trigger) {
  height: 28px;
  min-width: 140px;
  font-size: 11px;
}

button.sm {
  padding: 5px 10px;
  font-size: 12px;
  border-radius: 8px;
}

/* Team sandbox selector */
.team-sandbox-state {
  padding: 48px 18px;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}
.team-sandbox-summary {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  color: var(--muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.team-sandbox-list {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
  background: var(--card-bg);
}
.team-sandbox-row {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 10px 13px;
  border-top: 1px solid var(--border);
  transition: background 120ms ease;
}
.team-sandbox-row:first-child { border-top: 0; }
.team-sandbox-row:hover {
  background: var(--panel-hover);
}
.team-sandbox-row.is-empty {
  opacity: 0.78;
}
.team-sandbox-row.is-empty:hover {
  opacity: 1;
}
.member-avatar.is-shared-mark {
  background: var(--accent-soft);
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 30%, var(--border));
}
.team-sandbox-copy {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.team-sandbox-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.team-sandbox-copy strong {
  color: var(--fg-strong);
  font-size: 12.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.team-sandbox-meta {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  color: var(--muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  overflow: hidden;
}
.team-sandbox-stats-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-sandbox-short-id {
  flex: 0 0 auto;
  color: var(--muted);
  opacity: 0.78;
  font-size: 10.5px;
  white-space: nowrap;
}
.team-sandbox-error {
  color: var(--err);
  font-size: 10.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.team-sandbox-browse {
  flex: 0 0 auto;
  white-space: nowrap;
}
.team-token-total {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  margin-bottom: 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
}
.team-token-total > div {
  padding: 10px 12px;
  border-left: 1px solid var(--border);
}
.team-token-total > div:first-child { border-left: 0; }
.team-token-total span,
.team-token-row small {
  display: block;
  color: var(--muted);
  font-size: 10px;
}
.team-token-total strong {
  display: block;
  margin-top: 3px;
  color: var(--fg-strong);
  font-size: 15px;
}
.team-token-list {
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
}
.team-token-row {
  display: grid;
  grid-template-columns: 32px minmax(110px, 1fr) repeat(3, minmax(58px, auto));
  align-items: center;
  gap: 10px;
  padding: 9px 12px;
  border-top: 1px solid var(--border);
}
.team-token-row > span:nth-child(n + 3) {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.team-token-row:first-child { border-top: 0; }
.team-token-copy {
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.team-token-copy strong,
.team-token-copy small {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.team-token-copy strong {
  color: var(--fg-strong);
  font-size: 12px;
}
.team-token-row b { display: block; margin-top: 2px; font-size: 11px; }
@container (max-width: 440px) {
  .team-token-row {
    grid-template-columns: 32px repeat(3, minmax(0, 1fr));
  }
  .team-token-copy {
    grid-column: 2 / -1;
  }
  .team-token-row > span:nth-child(n + 3) {
    text-align: left;
  }
  .team-token-row > span:nth-child(3) {
    grid-column: 2;
  }
}

/* Modal presets */
.preset-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.preset-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
  padding: 9px 11px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel-2);
  text-align: left;
  white-space: normal;
}
.preset-card strong {
  font-size: 12.5px;
  color: var(--fg-strong);
}
.preset-card small {
  font-size: 10.5px;
  color: var(--muted);
}
.preset-card.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.model-picker-trigger {
  width: 100%;
  min-height: 42px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--input-bg);
  text-align: left;
}
.model-picker-trigger:hover {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border));
}
.model-picker-trigger > span:first-child {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.model-picker-trigger strong,
.model-picker-trigger small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.model-picker-trigger strong {
  color: var(--fg-strong);
  font-size: 12px;
}
.model-picker-trigger small {
  color: var(--muted);
  font: 10px/1.3 var(--mono);
}
.model-picker-chevron {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 20px;
}

/* Permission segmented control */
.perm-seg {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.perm-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel-2);
  text-align: left;
  white-space: normal;
}
.perm-card-top {
  display: flex;
  align-items: center;
  gap: 7px;
}
.perm-card strong { font-size: 12.5px; color: var(--fg-strong); }
.perm-card small { font-size: 10.5px; color: var(--muted); line-height: 1.45; }
.perm-card.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.perm-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: 0 0 auto;
}
.perm-dot.readonly { background: var(--ok); }
.perm-dot.scoped { background: var(--warn); }
.perm-hint { margin-top: 7px; }
.member-policy-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.policy-toggle {
  min-height: 34px;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11.5px;
}
.policy-toggle.active {
  border-color: color-mix(in srgb, var(--accent) 32%, var(--border));
  background: var(--accent-soft);
  color: var(--accent);
}
.switch-mini {
  position: relative;
  width: 26px;
  height: 14px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--fg) 18%, transparent);
}
.switch-mini i {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: #fff;
  transition: left 140ms ease;
}
.switch-mini.on { background: var(--accent); }
.switch-mini.on i { left: 14px; }

/* Tool picker */
.tool-picker-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}
.tool-picker-count {
  font-size: 11px;
  color: var(--accent);
  font-weight: 600;
}
.tool-picker-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
}
.tool-picker-search {
  flex: 1 1 auto;
  height: 30px;
  padding: 0 10px;
  font-size: 12px;
}
.tool-picker-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}
.tool-picker-spacer { flex: 1 1 auto; }
.tool-risk-chip {
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11px;
  cursor: pointer;
  user-select: none;
}
.tool-risk-chip:hover { color: var(--fg); border-color: var(--border-strong); }
.tool-risk-chip.on { color: var(--accent); background: var(--accent-soft); border-color: color-mix(in srgb, var(--accent) 32%, transparent); }
.tool-risk-chip.on.low { color: var(--ok); background: color-mix(in srgb, var(--ok) 11%, transparent); border-color: color-mix(in srgb, var(--ok) 32%, transparent); }
.tool-risk-chip.on.medium { color: var(--warn); background: color-mix(in srgb, var(--warn) 11%, transparent); border-color: color-mix(in srgb, var(--warn) 32%, transparent); }
.tool-risk-chip.on.high { color: var(--err); background: color-mix(in srgb, var(--err) 11%, transparent); border-color: color-mix(in srgb, var(--err) 32%, transparent); }
.tool-picker {
  max-height: 260px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-sunken);
  padding: 4px;
}
.tool-picker-state {
  padding: 24px;
  text-align: center;
  color: var(--muted);
  font-size: 12px;
}
.tool-pick-row {
  display: grid;
  grid-template-columns: 18px minmax(0, 1fr);
  align-items: start;
  gap: 9px;
  width: 100%;
  padding: 8px 9px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.tool-pick-row:hover { background: var(--panel-hover); }
.tool-pick-row.on {
  background: color-mix(in srgb, var(--accent) 9%, transparent);
  border-color: color-mix(in srgb, var(--accent) 24%, var(--border));
}
.tool-pick-check {
  width: 16px;
  height: 16px;
  margin-top: 1px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 5px;
  color: #fff;
  background: var(--input-bg);
}
.tool-pick-check.on {
  border-color: var(--accent-2);
  background: var(--accent-2);
}
.tool-pick-copy { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.tool-pick-name-row { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.tool-pick-name-row code {
  font-size: 12px;
  font-weight: 600;
  color: var(--fg-strong);
}
.tool-pick-risk {
  font-size: 10.5px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 5px;
  color: var(--muted);
  background: var(--panel-2);
}
.tool-pick-risk.high { color: var(--err); background: color-mix(in srgb, var(--err) 11%, transparent); }
.tool-pick-risk.medium { color: var(--warn); background: color-mix(in srgb, var(--warn) 11%, transparent); }
.tool-pick-risk.low { color: var(--ok); background: color-mix(in srgb, var(--ok) 11%, transparent); }
.tool-pick-desc {
  font-size: 11px;
  color: var(--muted);
  line-height: 1.45;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* Member Inspector & Worktree Diff Drawer */
.team-inspector-scrim {
  display: none;
}
.team-inspector-drawer {
  flex: 0 0 340px;
  width: 340px;
  max-width: 44%;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  border-left: 1px solid var(--border);
  background: var(--card-bg);
}
@media (max-width: 1180px) {
  .team-inspector-scrim {
    display: block;
    position: absolute;
    inset: 0;
    z-index: calc(var(--z-popover) - 11);
    background: rgba(0, 0, 0, 0.28);
  }
  .team-inspector-drawer {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: calc(var(--z-popover) - 10);
    width: min(360px, 100%);
    max-width: 100%;
    box-shadow: var(--shadow-md);
  }
}
.inspector-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--panel-2);
}
.inspector-head > div {
  min-width: 0;
  flex: 1 1 auto;
}
.inspector-head strong {
  display: block;
  color: var(--fg-strong);
  font-size: 13.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.inspector-head small {
  color: var(--muted);
  font-size: 11px;
}
.inspector-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 14px;
}
.inspector-section {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding-bottom: 11px;
  border-bottom: 1px solid var(--border);
}
.inspector-section:last-child {
  border-bottom: 0;
}
.inspector-section h4 {
  margin: 0;
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}
.inspector-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
}
.inspector-kv {
  margin: 0;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 5px 10px;
  font-size: 11.5px;
  align-items: center;
}
.inspector-kv dt {
  color: var(--muted);
  white-space: nowrap;
}
.inspector-kv dd {
  margin: 0;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.inspector-usage-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}
.inspector-usage-grid > div {
  padding: 7px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-sunken);
}
.inspector-usage-grid span {
  display: block;
  color: var(--muted);
  font-size: 10px;
}
.inspector-usage-grid strong {
  display: block;
  margin-top: 2px;
  color: var(--fg-strong);
  font-size: 12.5px;
}
.inspector-sublabel {
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 600;
}
.inspector-text {
  margin: 0;
  color: var(--fg);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}
.inspector-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.inspector-chip {
  padding: 2px 6px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: var(--bg-sunken);
  color: var(--fg);
  font-size: 11px;
}
.inspector-error {
  margin: 0;
  color: var(--err);
  font-size: 11.5px;
}
.inspector-muted {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
}
.inspector-diff-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.inspector-diff-files {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  font-size: 10.5px;
  color: var(--muted);
}
.inspector-diff-files span {
  padding: 1px 6px;
  border-radius: 5px;
  border: 1px solid var(--border);
  background: var(--panel-2);
}
.inspector-diff {
  margin: 0;
  padding: 8px;
  max-height: 280px;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-sunken);
  font-size: 11px;
  line-height: 1.45;
}
.inspector-diff span {
  display: block;
  padding: 0 4px;
  white-space: pre;
  min-width: 100%;
  width: max-content;
  box-sizing: border-box;
}
.inspector-diff .diff-add {
  background: color-mix(in srgb, var(--ok) 14%, transparent);
  color: var(--ok);
}
.inspector-diff .diff-del {
  background: color-mix(in srgb, var(--err) 14%, transparent);
  color: var(--err);
}
.inspector-diff .diff-hunk {
  color: var(--accent);
}
.inspector-diff .diff-meta {
  color: var(--muted);
  font-weight: 600;
}
.inspector-events {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.inspector-events li {
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-sunken);
}
.inspector-event-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.inspector-event-type {
  font-size: 11px;
  font-weight: 600;
  color: var(--accent);
}
.inspector-event-top time {
  color: var(--muted);
  font-size: 10px;
}
.inspector-event-msg {
  margin: 3px 0 0;
  color: var(--fg);
  font-size: 11.5px;
  line-height: 1.45;
  word-break: break-word;
}

/* ACP Runtime Picker */
.runtime-pick-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 260px;
  overflow-y: auto;
  padding-right: 2px;
}
.runtime-pick-row {
  width: 100%;
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--panel-2);
  text-align: left;
  cursor: pointer;
}
.runtime-pick-row:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--accent) 42%, var(--border));
}
.runtime-pick-row.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.runtime-pick-row:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.runtime-pick-copy {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.runtime-pick-copy strong {
  color: var(--fg-strong);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.runtime-pick-copy small {
  color: var(--muted);
  font-size: 10.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.runtime-pick-badges {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.worktree-checkbox {
  margin-top: 10px;
  display: flex !important;
  flex-direction: row;
  align-items: center;
  gap: 8px;
  width: 100%;
  color: var(--fg);
  font-size: 12.5px;
  font-weight: 400;
  white-space: nowrap;
  cursor: pointer;
}
.worktree-checkbox input[type="checkbox"] {
  width: 15px !important;
  height: 15px;
  flex: 0 0 auto;
  margin: 0;
  padding: 0;
  accent-color: var(--accent);
}
.worktree-checkbox span {
  white-space: nowrap;
}
.warn-hint {
  color: var(--warn);
}

/* Tasks & Ledger modal */
.tasks-ledger-tabs {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
}
.tasks-ledger-tablist {
  display: flex;
  align-items: center;
  gap: 6px;
}
.tasks-ledger-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--muted);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
}
.tasks-ledger-tab:hover {
  background: var(--panel-hover);
  color: var(--fg);
}
.tasks-ledger-tab.active {
  border-color: color-mix(in srgb, var(--accent) 34%, var(--border));
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.tasks-ledger-count {
  padding: 1px 5px;
  border-radius: 999px;
  background: var(--panel-2);
  color: var(--muted);
  font-size: 10.5px;
}
.tasks-pane,
.ledger-pane {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.task-create-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.task-create-input {
  flex: 1 1 auto;
  min-width: 0;
  height: 32px;
  padding: 0 10px;
  font-size: 12.5px;
}
.task-owner-select {
  flex: 0 0 auto;
  width: auto;
  min-width: 112px;
  max-width: 190px;
  height: 32px;
  padding: 0 28px 0 8px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background-color: var(--card-bg);
  color: var(--fg);
  font-size: 12px;
}
.task-create-row button {
  flex: 0 0 auto;
  white-space: nowrap;
}
.task-board-list,
.ledger-list {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
  background: var(--card-bg);
}
.task-board-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-top: 1px solid var(--border);
}
.task-board-row:first-child,
.ledger-row:first-child {
  border-top: 0;
}
.task-board-row.is-completed {
  opacity: 0.72;
}
.task-board-main {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.task-board-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  min-width: 0;
}
.task-board-title {
  font-size: 12.5px;
  color: var(--fg-strong);
  word-break: break-word;
}
.task-owner-chip {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  color: var(--muted);
  font-size: 10.5px;
}
.task-blocked-row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.task-blocked-pill {
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--warn) 32%, var(--border));
  background: color-mix(in srgb, var(--warn) 10%, transparent);
  color: var(--warn);
  font-size: 10.5px;
}
.ledger-sections {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.ledger-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ledger-section-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--fg-strong);
}
.ledger-row {
  padding: 9px 12px;
  border-top: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.ledger-row-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}
.ledger-row-title {
  font-size: 12.5px;
  color: var(--fg-strong);
  word-break: break-word;
}
.ledger-row-code {
  font-size: 11.5px;
  color: var(--accent);
  word-break: break-all;
}
.ledger-row-detail {
  margin: 0;
  font-size: 11.5px;
  color: var(--muted);
  line-height: 1.45;
  word-break: break-word;
}

@container (max-width: 820px) {
  .team-detail-head {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
  }
  .team-detail-head-left {
    width: 100%;
    flex: 0 0 auto;
  }
  .team-detail-actions {
    width: 100%;
    flex-wrap: wrap;
    justify-content: flex-start;
  }
  .team-workbench-shell {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(0, 220px) minmax(0, 1fr);
    min-height: 0;
    overflow: hidden;
  }
  .team-member-rail {
    min-height: 0;
    max-height: 220px;
    overflow: hidden;
    display: flex;
    flex-direction: column;
    border-right: 0;
    border-bottom: 1px solid var(--border);
  }
  .team-member-rail .team-member-list {
    min-height: 0;
    flex: 1;
    overflow-y: auto;
  }
}

@media (max-width: 600px) {
  .preset-grid,
  .perm-seg {
    grid-template-columns: 1fr;
  }
}

@keyframes team-pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.38; transform: scale(0.84); }
}
@keyframes team-ring-pulse {
  0% { transform: scale(0.95); opacity: 0.65; }
  100% { transform: scale(1.22); opacity: 0; }
}
@keyframes team-indet {
  0% { margin-left: -38%; }
  100% { margin-left: 100%; }
}
@keyframes team-typing {
  0%, 60%, 100% { opacity: .3; transform: translateY(0); }
  30% { opacity: 1; transform: translateY(-2px); }
}
@keyframes team-stream-pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: .35; transform: scale(.82); }
}

@media (prefers-reduced-motion: reduce) {
  .inline-live-dot,
  .team-badge-ring,
  .pill-live-dot,
  .roster-dot.running,
  .roster-dot.closing,
  .roster-progress-bar > i,
  .member-avatar-dot.running,
  .member-avatar-dot.closing,
  .team-stream-live-dot,
  .group-typing-dots i {
    animation: none !important;
  }
  .team-card,
  .team-enter-link,
  .team-member-item,
  .team-input-wrap,
  .switch-mini i {
    transition: none !important;
  }
}
</style>
