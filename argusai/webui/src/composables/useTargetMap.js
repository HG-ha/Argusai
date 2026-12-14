import { reactive } from 'vue'
import { onLiveChannel } from '../livebus.js'

const state = reactive({
  open: false,
  sessionId: '',
  taskId: '',
  caseId: '',
  target: '',
  title: '',
  refreshSeq: 0,
})

// Live per-context activity tracker so quick-view buttons on conversations
// and targets display subtle live counts & unseen-update pulse dots even
// while the Target Map modal is closed.
const liveMeta = reactive({
  bySession: {}, // sessionId -> { count, edges, unseen, updatedAt }
  byTask: {}, // taskId -> { count, edges, unseen, updatedAt }
  byCase: {}, // caseId -> { count, edges, unseen, updatedAt }
})

let liveWired = false

function ensureLiveTracker() {
  if (liveWired) return
  liveWired = true
  onLiveChannel('target_map', (payload) => {
    if (!payload || typeof payload !== 'object') return
    const sid = String(payload.session_id || '')
    const tid = String(payload.task_id || '')
    const cid = String(payload.case_id || '')
    const totalNodes = payload.total_nodes != null ? Number(payload.total_nodes) : null
    const totalEdges = payload.total_edges != null ? Number(payload.total_edges) : null
    const delta = (
      Number(payload.added_nodes || 0)
      + Number(payload.updated_nodes || 0)
      + Number(payload.added_edges || 0)
    )
    const now = Date.now()

    const bump = (bucket, key, isCurrentlyViewed) => {
      if (!key) return
      const prev = bucket[key] || { count: 0, edges: 0, unseen: false, updatedAt: 0 }
      bucket[key] = {
        count: totalNodes != null ? totalNodes : Math.max(prev.count, prev.count + Number(payload.added_nodes || 0)),
        edges: totalEdges != null ? totalEdges : Math.max(prev.edges, prev.edges + Number(payload.added_edges || 0)),
        unseen: isCurrentlyViewed ? false : (prev.unseen || delta > 0 || totalNodes != null),
        updatedAt: now,
      }
    }

    bump(liveMeta.bySession, sid, state.open && state.sessionId === sid)
    bump(liveMeta.byTask, tid, state.open && state.taskId === tid)
    bump(liveMeta.byCase, cid, state.open && state.caseId === cid)
  })
}

export function useTargetMap() {
  ensureLiveTracker()

  function markSeen(opts = {}) {
    const sid = String(opts.sessionId || state.sessionId || '')
    const tid = String(opts.taskId || state.taskId || '')
    const cid = String(opts.caseId || state.caseId || '')
    if (sid && liveMeta.bySession[sid]) liveMeta.bySession[sid].unseen = false
    if (tid && liveMeta.byTask[tid]) liveMeta.byTask[tid].unseen = false
    if (cid && liveMeta.byCase[cid]) liveMeta.byCase[cid].unseen = false
  }

  function recordLoadedStats({ sessionId = '', taskId = '', caseId = '', totalNodes = 0, totalEdges = 0 } = {}) {
    const now = Date.now()
    const apply = (bucket, key) => {
      if (!key) return
      bucket[key] = {
        count: Number(totalNodes || 0),
        edges: Number(totalEdges || 0),
        unseen: false,
        updatedAt: now,
      }
    }
    apply(liveMeta.bySession, String(sessionId || ''))
    apply(liveMeta.byTask, String(taskId || ''))
    apply(liveMeta.byCase, String(caseId || ''))
  }

  function getLiveBadge({ sessionId = '', taskId = '', caseId = '' } = {}) {
    const s = sessionId ? liveMeta.bySession[String(sessionId)] : null
    const t = taskId ? liveMeta.byTask[String(taskId)] : null
    const c = caseId ? liveMeta.byCase[String(caseId)] : null
    const picked = [s, t, c].filter(Boolean).sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))[0]
    return picked || { count: 0, edges: 0, unseen: false, updatedAt: 0 }
  }

  function openTargetMap(opts = {}) {
    state.sessionId = String(opts.sessionId || '')
    state.taskId = String(opts.taskId || '')
    state.caseId = String(opts.caseId || '')
    state.target = String(opts.target || '')
    state.title = String(opts.title || '')
    state.open = true
    state.refreshSeq += 1
    markSeen(opts)
  }

  function toggleTargetMap(opts = {}) {
    const sid = String(opts.sessionId || '')
    const tid = String(opts.taskId || '')
    const cid = String(opts.caseId || '')
    if (
      state.open
      && state.sessionId === sid
      && state.taskId === tid
      && (!cid || state.caseId === cid)
    ) {
      state.open = false
      return
    }
    openTargetMap(opts)
  }

  function closeTargetMap() {
    state.open = false
  }

  return {
    state,
    liveMeta,
    openTargetMap,
    toggleTargetMap,
    closeTargetMap,
    markSeen,
    recordLoadedStats,
    getLiveBadge,
  }
}
