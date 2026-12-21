<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../api.js'
import { t } from '../i18n.js'
import { isImeKeydown } from '../ime.js'
import { showToast } from '../state.js'
import { useLiveChannel } from '../composables/useLiveChannel.js'
import { useTargetMap } from '../composables/useTargetMap.js'
import TargetNeuralGraph from './TargetNeuralGraph.vue'
import MindmapView from './assistant/MindmapView.vue'
import { parseMindmap } from './assistant/mindmapParse.js'

const { state, closeTargetMap, openTargetMap, markSeen, recordLoadedStats } = useTargetMap()

const initialLoading = ref(false)
const syncing = ref(false)
const error = ref('')
const mapData = ref(null)
const viewMode = ref('neural') // 'neural' | 'mindmap' | 'list'
const statusFilter = ref('')
const searchQuery = ref('')
const selectedNodeId = ref('')
const autoSync = ref(true)
const pendingChanges = ref(0)
const liveTicker = ref(null)
const neuralRef = ref(null)
const modalEl = ref(null)
const closeBtnEl = ref(null)

let previousFocus = null

let reqSeq = 0
let tickerTimer = null
let fallbackPollTimer = null

function clearTickerTimer() {
  if (tickerTimer) {
    window.clearTimeout(tickerTimer)
    tickerTimer = null
  }
}

function showLiveTicker(text) {
  if (!text) return
  liveTicker.value = { text, ts: Date.now() }
  clearTickerTimer()
  tickerTimer = window.setTimeout(() => {
    liveTicker.value = null
  }, 5600)
}

function formatDeltaSummary(addedNodes, updatedNodes, addedEdges) {
  const parts = []
  if (addedNodes > 0) parts.push(t('targetMap.deltaAddedNodes', { n: addedNodes }))
  if (updatedNodes > 0) parts.push(t('targetMap.deltaUpdatedNodes', { n: updatedNodes }))
  if (addedEdges > 0) parts.push(t('targetMap.deltaAddedEdges', { n: addedEdges }))
  if (!parts.length) return ''
  return `${t('targetMap.liveUpdatedPrefix')} · ${parts.join(' / ')}`
}

async function loadMap({ silent = false } = {}) {
  if (!state.open) return
  const seq = ++reqSeq
  if (!silent && !mapData.value) {
    initialLoading.value = true
  } else if (silent) {
    syncing.value = true
  }
  if (!silent) error.value = ''

  try {
    const res = await api.getTargetMap({
      session_id: state.sessionId,
      task_id: state.taskId,
      case_id: state.caseId,
      target: state.target,
      status_filter: statusFilter.value,
    })
    if (seq !== reqSeq) return
    if (!res?.ok) throw new Error(res?.error || t('targetMap.loadFailed'))

    const prevRev = mapData.value?.revision || ''
    const nextRev = res.revision || ''
    const prevCase = mapData.value?.case_id || ''
    const nextCase = res.case_id || ''

    // Skip redundant object replacement on identical silent background poll
    if (silent && mapData.value && prevRev && nextRev && prevRev === nextRev && prevCase === nextCase) {
      pendingChanges.value = 0
      return
    }

    mapData.value = res
    pendingChanges.value = 0
    error.value = ''

    recordLoadedStats({
      sessionId: state.sessionId,
      taskId: state.taskId,
      caseId: res.case_id || state.caseId,
      totalNodes: res.stats?.total_nodes || 0,
      totalEdges: res.stats?.total_edges || 0,
    })
    markSeen({
      sessionId: state.sessionId,
      taskId: state.taskId,
      caseId: res.case_id || state.caseId,
    })

    if (
      selectedNodeId.value
      && selectedNodeId.value !== '__target_core__'
      && !(res.nodes || []).some((n) => n.id === selectedNodeId.value)
    ) {
      selectedNodeId.value = ''
    }
  } catch (e) {
    if (seq !== reqSeq) return
    if (!silent) {
      error.value = String(e?.message || e)
    }
  } finally {
    if (seq === reqSeq) {
      initialLoading.value = false
      syncing.value = false
    }
  }
}

function handleLiveEvent(payload, channel = 'target_map') {
  if (!state.open) return
  if (channel === 'tasks') {
    const tid = String(payload?.task_id || '')
    if (!state.taskId || (tid && tid !== state.taskId)) return
  } else {
    const matches = (
      !payload
      || (state.caseId && payload.case_id === state.caseId)
      || (mapData.value?.case_id && payload.case_id === mapData.value.case_id)
      || (state.sessionId && payload.session_id === state.sessionId)
      || (state.taskId && payload.task_id === state.taskId)
      || (!payload.case_id && !payload.session_id && !payload.task_id)
    )
    if (!matches) return
  }

  if (!autoSync.value) {
    pendingChanges.value += 1
    return
  }
  loadMap({ silent: true })
}

useLiveChannel('target_map', (payload) => handleLiveEvent(payload, 'target_map'), { debounceMs: 240 })
useLiveChannel('tasks', (payload) => handleLiveEvent(payload, 'tasks'), { debounceMs: 550 })

function onGraphDelta(delta) {
  if (!delta || !delta.changed || delta.isInitial) return
  const msg = formatDeltaSummary(
    delta.addedNodeIds?.length || 0,
    delta.updatedNodeIds?.length || 0,
    delta.addedEdgeKeys?.length || 0,
  )
  if (msg) showLiveTicker(msg)
}

function toggleAutoSync() {
  autoSync.value = !autoSync.value
  if (autoSync.value && pendingChanges.value > 0) {
    loadMap({ silent: true })
  }
}

function syncPendingNow() {
  pendingChanges.value = 0
  loadMap({ silent: true })
}

function startFallbackPoll() {
  stopFallbackPoll()
  fallbackPollTimer = window.setInterval(() => {
    if (!state.open || !autoSync.value || document.hidden) return
    loadMap({ silent: true })
  }, 4500)
}

function stopFallbackPoll() {
  if (fallbackPollTimer) {
    window.clearInterval(fallbackPollTimer)
    fallbackPollTimer = null
  }
}

watch(
  () => [state.open, state.sessionId, state.taskId, state.caseId, state.target, state.refreshSeq],
  ([isOpen], prev) => {
    if (isOpen) {
      const ctxChanged = !prev || prev[1] !== state.sessionId || prev[2] !== state.taskId || prev[3] !== state.caseId || prev[4] !== state.target
      if (ctxChanged) {
        mapData.value = null
        selectedNodeId.value = ''
        liveTicker.value = null
        pendingChanges.value = 0
      }
      loadMap({ silent: false })
      startFallbackPoll()
      if (!prev || !prev[0]) {
        previousFocus = typeof document !== 'undefined' && document.activeElement instanceof HTMLElement
          ? document.activeElement
          : null
        nextTick(() => closeBtnEl.value?.focus?.())
      }
    } else {
      stopFallbackPoll()
      clearTickerTimer()
      if (prev && prev[0]) {
        const returnTarget = previousFocus
        previousFocus = null
        nextTick(() => {
          if (returnTarget?.isConnected && typeof returnTarget.focus === 'function') {
            returnTarget.focus()
          }
        })
      }
    }
  },
  { immediate: true },
)

watch(statusFilter, () => {
  if (state.open) {
    loadMap({ silent: true })
  }
})

const stats = computed(() => mapData.value?.stats || {
  total_nodes: 0,
  total_edges: 0,
  artifact_count: 0,
  evidence_count: 0,
  codec_count: 0,
  by_status: {},
})

const statusChips = computed(() => {
  const by = stats.value.by_status || {}
  return [
    { key: '', label: t('targetMap.statusAll'), count: stats.value.total_nodes || 0, tone: 'all' },
    { key: 'confirmed', label: t('targetMap.status.confirmed'), count: by.confirmed || 0, tone: 'danger' },
    { key: 'suspect', label: t('targetMap.status.suspect'), count: by.suspect || 0, tone: 'warn' },
    { key: 'probing', label: t('targetMap.status.probing'), count: by.probing || 0, tone: 'info' },
    { key: 'untested', label: t('targetMap.status.untested'), count: by.untested || 0, tone: 'muted' },
    { key: 'clean', label: t('targetMap.status.clean'), count: by.clean || 0, tone: 'ok' },
  ]
})

const mindmapTree = computed(() => {
  const src = String(mapData.value?.mindmap || '').trim()
  if (!src) return null
  return parseMindmap(src)
})

const displayTitle = computed(() => (
  mapData.value?.title
  || state.title
  || mapData.value?.target?.value
  || state.target
  || t('targetMap.title')
))

const displayTarget = computed(() => (
  mapData.value?.target?.value || state.target || ''
))

const recentCases = computed(() => (
  (mapData.value?.cases || []).filter((c) => (c.asset_count || 0) > 0 || (c.evidence_count || 0) > 0).slice(0, 12)
))

const filteredNodes = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const list = Array.isArray(mapData.value?.nodes) ? mapData.value.nodes : []
  if (!q) return list
  return list.filter((n) => (
    [n.id, n.label, n.value, n.summary, n.kind, ...(n.tags || [])]
      .filter(Boolean)
      .some((v) => String(v).toLowerCase().includes(q))
  ))
})

const filteredEdges = computed(() => {
  const list = Array.isArray(mapData.value?.edges) ? mapData.value.edges : []
  if (selectedNodeId.value) {
    return list.filter((e) => e.source_ref === selectedNodeId.value || e.target_ref === selectedNodeId.value)
  }
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return list
  return list.filter((e) => (
    [e.source_ref, e.relation, e.target_ref, e.note]
      .filter(Boolean)
      .some((v) => String(v).toLowerCase().includes(q))
  ))
})

function kindLabel(kind) {
  const k = String(kind || 'other')
  const key = `targetMap.kind.${k}`
  const out = t(key)
  return out === key ? k : out
}

function statusLabel(status) {
  const s = String(status || 'untested')
  const key = `targetMap.status.${s}`
  const out = t(key)
  return out === key ? s : out
}

function selectCase(cid) {
  if (!cid) return
  statusFilter.value = ''
  selectedNodeId.value = ''
  openTargetMap({
    caseId: cid,
    sessionId: state.sessionId,
    taskId: state.taskId,
  })
}

async function locateInNeuralGraph(nodeId) {
  if (!nodeId) return
  selectedNodeId.value = nodeId
  viewMode.value = 'neural'
  await nextTick()
  window.setTimeout(() => {
    neuralRef.value?.flyToNode?.(nodeId, 1.35)
  }, 60)
}

async function copyMindmapSource() {
  const text = String(mapData.value?.mindmap || mapData.value?.digest || '').trim()
  if (!text) return
  try {
    await navigator.clipboard.writeText('```mindmap\n' + text + '\n```')
    showToast(t('toast.copied'), 'ok')
  } catch (e) {
    showToast(t('toast.error', { msg: e.message || e }), 'error')
  }
}

function sendToAssistant() {
  const cid = mapData.value?.case_id || state.caseId || ''
  const label = `${t('targetMap.title')}: ${displayTitle.value}`
  const digest = String(mapData.value?.digest || displayTarget.value || displayTitle.value).trim()
  const text = cid
    ? `[Target Map ${cid}]\n${digest}`
    : `[Target Map]\n${digest}`
  window.dispatchEvent(new CustomEvent('argusai:open-assistant'))
  window.dispatchEvent(new CustomEvent('argusai:reference-workbench', { detail: { label, text } }))
  closeTargetMap()
}

function handleAskNode({ node, relationsText }) {
  if (!node) return
  const cid = mapData.value?.case_id || state.caseId || ''
  const label = `${kindLabel(node.kind)}: ${node.label}`
  const lines = [
    `[Target Asset${cid ? ` ${cid}` : ''}] ${node.id} (${node.kind}, status=${node.status})`,
    node.value && node.value !== node.label ? `Value: ${node.value}` : '',
    node.summary ? `Summary: ${node.summary}` : '',
    relationsText ? `Relations:\n${relationsText}` : '',
  ].filter(Boolean)
  window.dispatchEvent(new CustomEvent('argusai:open-assistant'))
  window.dispatchEvent(new CustomEvent('argusai:reference-workbench', {
    detail: { label, text: lines.join('\n') },
  }))
  closeTargetMap()
}

function trapModalFocus(e) {
  if (e.key !== 'Tab' || !modalEl.value) return
  const selector = 'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'
  const focusable = Array.from(modalEl.value.querySelectorAll(selector)).filter((el) => el.getClientRects().length > 0)
  if (!focusable.length) {
    e.preventDefault()
    modalEl.value.focus()
    return
  }
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  const active = document.activeElement
  if (!modalEl.value.contains(active)) {
    e.preventDefault()
    ;(e.shiftKey ? last : first).focus()
  } else if (e.shiftKey && active === first) {
    e.preventDefault()
    last.focus()
  } else if (!e.shiftKey && active === last) {
    e.preventDefault()
    first.focus()
  }
}

function onKeydown(e) {
  if (!state.open || isImeKeydown(e)) return
  if (e.key === 'Tab') {
    trapModalFocus(e)
    return
  }
  if (e.key === 'Escape') {
    if (
      e.defaultPrevented
      || document.querySelector('.media-preview-overlay, .sb-explain-popover, .sb-ctx-menu, .workbench-overlay, .n-dialog, .n-modal, .n-popconfirm, .n-base-select-menu, .n-dropdown-menu, .locale-dd-menu, .list-dd-menu--portal')
    ) {
      return
    }
    e.stopPropagation()
    closeTargetMap()
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  stopFallbackPoll()
  clearTickerTimer()
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="state.open"
      class="tm-overlay"
      role="dialog"
      aria-modal="true"
      :aria-label="t('targetMap.title')"
      @click.self="closeTargetMap"
    >
      <div ref="modalEl" class="tm-modal" tabindex="-1">
        <header class="tm-head">
          <div class="tm-head-top">
            <div class="tm-title-group">
              <div class="tm-title-row">
                <span class="tm-kicker">{{ t('targetMap.title') }}</span>
                <span v-if="mapData?.case_id" class="tm-pill mono">{{ mapData.case_id }}</span>
                <span v-if="stats.codec_count" class="tm-pill accent">{{ t('targetMap.codecsActive', { n: stats.codec_count }) }}</span>
                <button
                  type="button"
                  class="tm-sync-pill"
                  :class="{ live: autoSync, paused: !autoSync, syncing }"
                  :aria-pressed="autoSync"
                  :title="autoSync ? t('targetMap.pauseSyncHint') : t('targetMap.resumeSyncHint')"
                  @click="toggleAutoSync"
                >
                  <span class="tm-sync-dot" aria-hidden="true"></span>
                  <span>{{ autoSync ? t('targetMap.liveSyncOn') : t('targetMap.liveSyncPaused') }}</span>
                </button>
                <button
                  v-if="pendingChanges > 0"
                  type="button"
                  class="tm-pending-pill"
                  @click="syncPendingNow"
                >{{ t('targetMap.pendingSyncBtn', { n: pendingChanges }) }}</button>
              </div>
              <div class="tm-heading-line">
                <h3 :title="displayTitle">{{ displayTitle }}</h3>
                <span v-if="displayTarget && displayTarget !== displayTitle" class="tm-sub mono" :title="displayTarget">
                  {{ displayTarget }}
                </span>
              </div>
            </div>

            <div class="tm-head-right">
              <select
                v-if="recentCases.length > 1"
                class="tm-case-select"
                :value="mapData?.case_id || ''"
                :title="t('targetMap.switchCase')"
                :aria-label="t('targetMap.switchCase')"
                @change="selectCase($event.target.value)"
              >
                <option v-if="!mapData?.case_id" value="">{{ t('targetMap.switchCase') }}</option>
                <option v-for="c in recentCases" :key="c.id" :value="c.id">
                  {{ c.title || c.target?.value || c.id }} ({{ c.asset_count || 0 }})
                </option>
              </select>
              <button
                ref="closeBtnEl"
                type="button"
                class="tm-close"
                :title="t('common.close')"
                :aria-label="t('common.close')"
                @click="closeTargetMap"
              >
                <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true">
                  <path d="M2.5 2.5l7 7M9.5 2.5l-7 7" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
                </svg>
              </button>
            </div>
          </div>

          <div class="tm-toolbar">
            <div class="tm-tabs" role="tablist" :aria-label="t('targetMap.title')">
              <button
                type="button"
                role="tab"
                :aria-selected="viewMode === 'neural'"
                :class="{ active: viewMode === 'neural' }"
                @click="viewMode = 'neural'"
              >{{ t('targetMap.tabNeural') }}</button>
              <button
                type="button"
                role="tab"
                :aria-selected="viewMode === 'mindmap'"
                :class="{ active: viewMode === 'mindmap' }"
                @click="viewMode = 'mindmap'"
              >{{ t('targetMap.tabMindmap') }}</button>
              <button
                type="button"
                role="tab"
                :aria-selected="viewMode === 'list'"
                :class="{ active: viewMode === 'list' }"
                @click="viewMode = 'list'"
              >{{ t('targetMap.tabRelations', { n: stats.total_edges || 0 }) }}</button>
            </div>

            <div class="tm-toolbar-actions">
              <button
                v-if="mapData?.has_map"
                type="button"
                class="tm-action-btn"
                @click="copyMindmapSource"
              >{{ t('targetMap.copyMarkdown') }}</button>
              <button
                v-if="mapData?.has_map || displayTarget"
                type="button"
                class="tm-action-btn"
                @click="sendToAssistant"
              >{{ t('targetMap.sendToAi') }}</button>
              <button
                type="button"
                class="tm-action-btn"
                :disabled="initialLoading"
                @click="loadMap({ silent: Boolean(mapData) })"
              >{{ t('common.refresh') }}</button>
            </div>
          </div>
        </header>

        <div v-if="stats.total_nodes > 0 || statusFilter" class="tm-filter-bar">
          <div class="tm-status-chips">
            <button
              v-for="chip in statusChips"
              :key="chip.key || 'all'"
              type="button"
              class="tm-chip"
              :class="[`tone-${chip.tone}`, { active: statusFilter === chip.key }]"
              :aria-pressed="statusFilter === chip.key"
              @click="statusFilter = statusFilter === chip.key ? '' : chip.key"
            >
              <span>{{ chip.label }}</span>
              <strong>{{ chip.count }}</strong>
            </button>
          </div>
          <div class="tm-meta-counts">
            <span>{{ t('targetMap.nodesCount', { n: stats.total_nodes || 0 }) }}</span>
            <span>·</span>
            <span>{{ t('targetMap.edgesCount', { n: stats.total_edges || 0 }) }}</span>
            <span>·</span>
            <span>{{ t('targetMap.evidenceCount', { n: stats.evidence_count || 0 }) }}</span>
            <span>·</span>
            <span>{{ t('targetMap.artifactCount', { n: stats.artifact_count || 0 }) }}</span>
          </div>
        </div>

        <div class="tm-body">
          <div v-if="initialLoading && !mapData" class="tm-empty">
            <p>{{ t('common.loading') }}</p>
          </div>

          <div v-else-if="error && !mapData" class="tm-empty error">
            <strong>{{ t('targetMap.loadFailed') }}</strong>
            <p v-if="error !== t('targetMap.loadFailed')">{{ error }}</p>
            <button type="button" class="ghost sm" @click="loadMap({ silent: false })">{{ t('common.retry') }}</button>
          </div>

          <div v-else-if="!mapData?.has_map" class="tm-empty">
            <strong>{{ t('targetMap.emptyTitle') }}</strong>
            <p>{{ t('targetMap.emptyHint') }}</p>
            <div v-if="recentCases.length" class="tm-recent-cases">
              <span class="tm-recent-label">{{ t('targetMap.recentCases') }}</span>
              <div class="tm-recent-grid">
                <button
                  v-for="c in recentCases"
                  :key="c.id"
                  type="button"
                  class="tm-case-card"
                  @click="selectCase(c.id)"
                >
                  <strong>{{ c.title || c.id }}</strong>
                  <span class="mono">{{ c.target?.value || c.id }}</span>
                  <small>{{ t('targetMap.caseStats', { assets: c.asset_count || 0, evidence: c.evidence_count || 0 }) }}</small>
                </button>
              </div>
            </div>
          </div>

          <div v-else-if="viewMode === 'neural'" class="tm-neural-stage">
            <TargetNeuralGraph
              ref="neuralRef"
              :map-data="mapData"
              :selected-node-id="selectedNodeId"
              :live-ticker="liveTicker"
              @select-node="selectedNodeId = $event"
              @ask-node="handleAskNode"
              @graph-delta="onGraphDelta"
            />
          </div>

          <div v-else-if="viewMode === 'mindmap'" class="tm-mindmap-stage">
            <MindmapView v-if="mindmapTree" :tree="mindmapTree" variant="overlay" />
            <div v-else class="tm-empty">
              <p>{{ t('common.noMatch') }}</p>
            </div>
          </div>

          <div v-else class="tm-graph-view">
            <div class="tm-search-row">
              <input
                v-model="searchQuery"
                type="search"
                class="tm-search"
                :placeholder="t('targetMap.searchPlaceholder')"
              />
              <button
                v-if="selectedNodeId"
                type="button"
                class="ghost sm"
                @click="selectedNodeId = ''"
              >{{ t('targetMap.clearNodeFilter', { id: selectedNodeId }) }}</button>
            </div>

            <div class="tm-split">
              <section class="tm-pane">
                <header class="tm-pane-head">
                  <h4>{{ t('targetMap.nodesHeading', { n: filteredNodes.length }) }}</h4>
                </header>
                <div class="tm-scroll">
                  <article
                    v-for="node in filteredNodes"
                    :key="node.id"
                    class="tm-node-card"
                    :class="{ selected: selectedNodeId === node.id }"
                  >
                    <div class="tm-node-top">
                      <span class="tm-kind-tag">{{ kindLabel(node.kind) }}</span>
                      <div class="tm-node-top-right">
                        <span class="tm-status-badge" :class="`st-${node.status || 'untested'}`">
                          {{ statusLabel(node.status) }}
                        </span>
                        <button
                          type="button"
                          class="tm-locate-btn"
                          :title="t('targetMap.locateInGraph')"
                          @click="locateInNeuralGraph(node.id)"
                        >{{ t('targetMap.locateInGraphShort') }}</button>
                      </div>
                    </div>
                    <button
                      type="button"
                      class="tm-node-select-btn"
                      :aria-pressed="selectedNodeId === node.id"
                      @click="selectedNodeId = selectedNodeId === node.id ? '' : node.id"
                    >
                      <strong class="tm-node-label">{{ node.label || node.id }}</strong>
                      <span v-if="node.value && node.value !== node.label" class="tm-node-val mono">{{ node.value }}</span>
                      <p v-if="node.summary" class="tm-node-summary">{{ node.summary }}</p>
                      <div
                        v-if="(node.evidence_refs?.length || node.artifact_refs?.length || node.finding_refs?.length)"
                        class="tm-node-refs"
                      >
                        <span v-for="r in (node.finding_refs || []).slice(0, 3)" :key="`f-${r}`" class="mono">finding:{{ r }}</span>
                        <span v-for="r in (node.evidence_refs || []).slice(0, 3)" :key="`e-${r}`" class="mono">{{ r }}</span>
                        <span v-for="r in (node.artifact_refs || []).slice(0, 3)" :key="`a-${r}`" class="mono">{{ r }}</span>
                      </div>
                    </button>
                  </article>
                </div>
              </section>

              <section class="tm-pane">
                <header class="tm-pane-head">
                  <h4>{{ t('targetMap.edgesHeading', { n: filteredEdges.length }) }}</h4>
                </header>
                <div class="tm-scroll">
                  <div v-if="!filteredEdges.length" class="tm-pane-empty">
                    {{ t('targetMap.noEdges') }}
                  </div>
                  <div
                    v-for="edge in filteredEdges"
                    :key="edge.id || `${edge.source_ref}-${edge.relation}-${edge.target_ref}`"
                    class="tm-edge-row"
                  >
                    <div class="tm-edge-endpoints">
                      <button type="button" class="mono tm-endpoint-btn" @click="locateInNeuralGraph(edge.source_ref)">
                        {{ edge.source_ref }}
                      </button>
                      <span class="tm-rel-pill">{{ edge.relation }}</span>
                      <button type="button" class="mono tm-endpoint-btn" @click="locateInNeuralGraph(edge.target_ref)">
                        {{ edge.target_ref }}
                      </button>
                    </div>
                    <p v-if="edge.note" class="tm-edge-note">{{ edge.note }}</p>
                  </div>
                </div>
              </section>
            </div>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.tm-overlay {
  position: fixed;
  inset: var(--titlebar-h, 0px) 0 0 0;
  z-index: var(--z-target-map);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 18px;
  background: rgba(7, 10, 18, 0.62);
  backdrop-filter: blur(5px);
}
.tm-modal {
  width: min(1260px, 95vw);
  height: min(860px, 100%);
  max-height: 100%;
  display: flex;
  flex-direction: column;
  border-radius: 14px;
  border: 1px solid var(--border-strong);
  background: var(--card-bg, var(--panel));
  box-shadow: 0 28px 80px rgba(0, 0, 0, 0.48);
  overflow: hidden;
}
.tm-head {
  display: flex;
  flex-direction: column;
  border-bottom: 1px solid var(--border);
  background: var(--card-bg);
  flex: none;
}
.tm-head-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  padding: 12px 18px 10px;
}
.tm-title-group {
  min-width: 0;
  flex: 1 1 auto;
}
.tm-head-right {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 8px;
  flex: 0 0 auto;
}
.tm-title-row {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}
.tm-heading-line {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}
.tm-kicker {
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  color: var(--accent);
}
.tm-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  color: var(--muted);
}
.tm-pill.accent {
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 32%, var(--border));
}
.tm-sync-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.tm-sync-pill.live {
  color: var(--ok);
  border-color: color-mix(in srgb, var(--ok) 36%, transparent);
  background: color-mix(in srgb, var(--ok) 12%, transparent);
}
.tm-sync-pill.paused {
  color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 36%, transparent);
}
.tm-sync-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: currentColor;
}
.tm-sync-pill.live .tm-sync-dot {
  animation: tmSyncPulse 2.1s infinite;
}
.tm-sync-pill.syncing .tm-sync-dot {
  animation-duration: 0.65s;
}
@keyframes tmSyncPulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.45; transform: scale(0.8); }
}
@media (prefers-reduced-motion: reduce) {
  .tm-sync-pill.live .tm-sync-dot,
  .tm-sync-pill.syncing .tm-sync-dot {
    animation: none;
  }
}
.tm-pending-pill {
  padding: 1px 9px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent) 55%, var(--border));
  background: color-mix(in srgb, var(--accent) 20%, transparent);
  color: var(--accent);
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}
.tm-title-group h3 {
  margin: 0;
  flex: 0 1 auto;
  min-width: 0;
  font-size: 15px;
  font-weight: 700;
  line-height: 1.3;
  color: var(--fg-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tm-sub {
  margin: 0;
  flex: 0 2 auto;
  min-width: 0;
  font-size: 11.5px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tm-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
  flex-wrap: wrap;
  padding: 7px 18px;
  border-top: 1px solid color-mix(in srgb, var(--border) 68%, transparent);
  background: var(--popover-bg);
}
.tm-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.tm-action-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 10px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--fg);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  cursor: pointer;
  transition: border-color 140ms ease, background 140ms ease, color 140ms ease;
}
.tm-action-btn:hover:not(:disabled) {
  border-color: var(--border-strong);
  background: var(--panel-hover);
  color: var(--fg-strong);
}
.tm-action-btn:disabled {
  opacity: 0.48;
  cursor: not-allowed;
}
.tm-tabs {
  display: inline-flex;
  padding: 2px;
  border-radius: 8px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  flex: 0 0 auto;
}
.tm-tabs button {
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
  padding: 4px 11px;
  border-radius: 6px;
  cursor: pointer;
}
.tm-tabs button.active {
  background: var(--card-bg, var(--panel));
  color: var(--fg-strong);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.14);
}
.tm-case-select {
  width: auto;
  height: 28px;
  max-width: 210px;
  padding: 0 30px 0 8px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background-color: var(--panel-2);
  color: var(--fg-strong);
  font-size: 11.5px;
  text-overflow: ellipsis;
}
.tm-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 28px;
  height: 28px;
  padding: 0;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--muted);
  line-height: 1;
  cursor: pointer;
}
.tm-close:hover {
  color: var(--fg-strong);
  background: var(--panel-2);
}
.tm-filter-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 7px 18px;
  border-bottom: 1px solid var(--border);
  background: var(--panel);
  flex-wrap: wrap;
}
.tm-status-chips {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.tm-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11.5px;
  cursor: pointer;
}
.tm-chip strong {
  color: var(--fg-strong);
  font-variant-numeric: tabular-nums;
}
.tm-chip.active {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 14%, transparent);
  color: var(--fg-strong);
}
.tm-chip.tone-danger strong { color: var(--danger, #ef4444); }
.tm-chip.tone-warn strong { color: var(--warning, #f59e0b); }
.tm-chip.tone-info strong { color: var(--accent, #3b82f6); }
.tm-chip.tone-ok strong { color: var(--success, #22c55e); }
.tm-meta-counts {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--muted);
}
.tm-body {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.tm-neural-stage,
.tm-mindmap-stage {
  flex: 1 1 auto;
  min-height: 0;
  padding: 10px;
  display: flex;
}
.tm-mindmap-stage :deep(.mm-card) {
  flex: 1 1 auto;
  height: 100%;
  margin: 0;
}
.tm-empty {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 32px;
  text-align: center;
  color: var(--muted);
}
.tm-empty strong {
  font-size: 14px;
  color: var(--fg-strong);
}
.tm-empty p {
  max-width: 480px;
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
}
.tm-recent-cases {
  margin-top: 16px;
  width: min(680px, 100%);
  text-align: left;
}
.tm-recent-label {
  display: block;
  margin-bottom: 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
}
.tm-recent-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 8px;
}
.tm-case-card {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 10px 12px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  text-align: left;
  cursor: pointer;
}
.tm-case-card:hover {
  border-color: var(--accent);
}
.tm-case-card strong {
  font-size: 12.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tm-case-card span,
.tm-case-card small {
  font-size: 11px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tm-graph-view {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 12px 18px 16px;
  gap: 10px;
}
.tm-search-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.tm-search {
  flex: 1 1 auto;
  padding: 6px 11px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--fg-strong);
  font-size: 12.5px;
}
.tm-split {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: 12px;
}
.tm-pane {
  min-height: 0;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  overflow: hidden;
}
.tm-pane-head {
  padding: 8px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--panel-2);
}
.tm-pane-head h4 {
  margin: 0;
  font-size: 12px;
  font-weight: 650;
  color: var(--fg-strong);
}
.tm-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.tm-node-card {
  padding: 9px 11px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--card-bg, var(--panel));
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.tm-node-card:hover,
.tm-node-card.selected {
  border-color: var(--accent);
}
.tm-node-select-btn {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  width: 100%;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.tm-node-select-btn:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.tm-node-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.tm-node-top-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.tm-locate-btn {
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--accent);
  border-radius: 5px;
  padding: 1px 6px;
  font-size: 10.5px;
  font-weight: 600;
  cursor: pointer;
}
.tm-locate-btn:hover {
  border-color: var(--accent);
}
.tm-kind-tag {
  font-size: 10.5px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--panel-2);
  color: var(--muted);
}
.tm-status-badge {
  font-size: 10.5px;
  font-weight: 650;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--panel-2);
  color: var(--muted);
}
.tm-status-badge.st-confirmed { color: var(--err); background: color-mix(in srgb, var(--err) 14%, transparent); }
.tm-status-badge.st-suspect { color: var(--warn); background: color-mix(in srgb, var(--warn) 16%, transparent); }
.tm-status-badge.st-probing { color: var(--accent); background: color-mix(in srgb, var(--accent) 16%, transparent); }
.tm-status-badge.st-clean { color: var(--ok); background: color-mix(in srgb, var(--ok) 14%, transparent); }
:global(:root[data-theme="light"]) .tm-status-badge.st-clean { color: #065f46; background: color-mix(in srgb, var(--ok) 12%, #ffffff); }
.tm-node-label {
  font-size: 12.5px;
  color: var(--fg-strong);
  word-break: break-all;
}
.tm-node-val {
  font-size: 11px;
  color: var(--muted);
  word-break: break-all;
}
.tm-node-summary {
  margin: 2px 0 0;
  font-size: 11.5px;
  color: var(--fg);
  line-height: 1.45;
}
.tm-node-refs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
}
.tm-node-refs span {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--panel-2);
  color: var(--muted);
}
.tm-edge-row {
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--card-bg, var(--panel));
}
.tm-edge-endpoints {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 11.5px;
}
.tm-endpoint-btn {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--fg-strong);
  font-size: 11.5px;
  word-break: break-all;
  cursor: pointer;
  text-align: left;
}
.tm-endpoint-btn:hover {
  color: var(--accent);
  text-decoration: underline;
}
.tm-rel-pill {
  font-size: 10.5px;
  font-weight: 650;
  padding: 1px 7px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 16%, transparent);
  color: var(--accent);
}
.tm-edge-note {
  margin: 4px 0 0;
  font-size: 11.5px;
  color: var(--muted);
}
.tm-pane-empty {
  padding: 20px;
  text-align: center;
  font-size: 12px;
  color: var(--muted);
}
@media (max-width: 760px) {
  .tm-overlay {
    padding: 8px;
  }
  .tm-head-top {
    padding: 10px 12px 8px;
  }
  .tm-head-right {
    flex-wrap: wrap;
    width: 100%;
    justify-content: flex-end;
  }
  .tm-toolbar {
    padding: 7px 12px;
  }
  .tm-filter-bar {
    padding: 7px 12px;
  }
  .tm-graph-view {
    padding: 10px 12px 12px;
  }
  .tm-split {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(0, 1fr) minmax(0, 1fr);
  }
}
</style>
