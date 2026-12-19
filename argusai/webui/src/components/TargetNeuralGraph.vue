<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { t } from '../i18n.js'
import { isImeKeydown } from '../ime.js'
import { showToast } from '../state.js'
import {
  KIND_META,
  computeBounds,
  computeFocusNeighborhood,
  createGraphEngine,
  edgeControlPoint,
  hitTestEdge,
  hitTestNode,
  kindMeta,
  pointOnEdge,
  releaseAllPins,
  setLayoutMode,
  statusMeta,
  stepSimulation,
  syncEngineState,
} from './targetMapGraphEngine.js'

const props = defineProps({
  mapData: { type: Object, default: null },
  selectedNodeId: { type: String, default: '' },
  liveTicker: { type: Object, default: null },
})

const emit = defineEmits(['select-node', 'ask-node', 'graph-delta'])

const stageRef = ref(null)
const canvasRef = ref(null)

const layoutMode = ref('hierarchy')
const showAllEdgeLabels = ref(false)
const searchText = ref('')
const activeKindFilter = ref('')
const hopDepth = ref(1)
const isolateSubgraph = ref(false)
const hoveredNodeId = ref('')
const hoveredEdgeKey = ref('')
const selectedEdgeKey = ref('')
const isLightTheme = ref(false)
const canvasSize = reactive({ w: 900, h: 560 })
const camera = reactive({ x: 0, y: 0, scale: 1 })
const reducedMotion = ref(false)
const isDragging = ref(false)

// Trigger Vue reactivity when engine nodes/edges mutate
const engineVersion = ref(0)
const recentChangedIds = ref([])

const engine = createGraphEngine('hierarchy')
let rafId = 0
let lastFrameMs = 0
let resizeObs = null
let themeObs = null
let cameraAnim = null
let userCameraMoved = false
let pointerState = null
let searchCycleIdx = 0

function detectTheme() {
  if (typeof document === 'undefined') return
  isLightTheme.value = document.documentElement?.dataset?.theme === 'light'
}

const scalePercent = computed(() => `${Math.round(camera.scale * 100)}%`)

const selectedNode = computed(() => {
  void engineVersion.value
  if (!props.selectedNodeId) return null
  return engine.nodesById.get(props.selectedNodeId) || null
})

const selectedEdge = computed(() => {
  void engineVersion.value
  if (!selectedEdgeKey.value) return null
  return engine.edgesByKey.get(selectedEdgeKey.value) || null
})

const selectedNodeInEdges = computed(() => {
  void engineVersion.value
  if (!selectedNode.value) return []
  return (engine.inEdges.get(selectedNode.value.id) || []).map((e) => ({
    ...e,
    other: engine.nodesById.get(e.source) || null,
  }))
})

const selectedNodeOutEdges = computed(() => {
  void engineVersion.value
  if (!selectedNode.value) return []
  return (engine.outEdges.get(selectedNode.value.id) || []).map((e) => ({
    ...e,
    other: engine.nodesById.get(e.target) || null,
  }))
})

const searchMatches = computed(() => {
  void engineVersion.value
  const q = searchText.value.trim().toLowerCase()
  if (!q) return []
  return engine.nodes.filter((n) => (
    !n.isVirtualCore
    && [n.id, n.label, n.value, n.summary, n.kind, ...(n.tags || [])]
      .filter(Boolean)
      .some((v) => String(v).toLowerCase().includes(q))
  ))
})

const searchMatchIds = computed(() => new Set(searchMatches.value.map((n) => n.id)))

const kindLegend = computed(() => {
  void engineVersion.value
  const counts = new Map()
  for (const n of engine.nodes) {
    if (n.isVirtualCore) continue
    counts.set(n.kind, (counts.get(n.kind) || 0) + 1)
  }
  return Array.from(counts.entries())
    .sort((a, b) => (kindMeta(a[0]).layer - kindMeta(b[0]).layer) || (b[1] - a[1]))
    .map(([kind, count]) => ({
      kind,
      count,
      color: isLightTheme.value ? kindMeta(kind).light : kindMeta(kind).dark,
      label: kindLabel(kind),
    }))
})

const focusCenterId = computed(() => hoveredNodeId.value || props.selectedNodeId || '')

const focusNeighborhood = computed(() => {
  void engineVersion.value
  if (!focusCenterId.value) return { nodeIds: new Set(), edgeKeys: new Set() }
  const hops = hoveredNodeId.value && hoveredNodeId.value !== props.selectedNodeId ? 1 : hopDepth.value
  return computeFocusNeighborhood(engine, focusCenterId.value, hops)
})

const visibleNodeSet = computed(() => {
  void engineVersion.value
  const all = new Set()
  const isolated = isolateSubgraph.value && props.selectedNodeId
  const isoSet = isolated
    ? computeFocusNeighborhood(engine, props.selectedNodeId, hopDepth.value).nodeIds
    : null
  for (const n of engine.nodes) {
    if (isoSet && !isoSet.has(n.id)) continue
    if (activeKindFilter.value && !n.isVirtualCore && n.kind !== activeKindFilter.value) {
      // Keep direct neighbors of matching kind faintly visible only if not isolated; here filter strictly except core
      continue
    }
    all.add(n.id)
  }
  return all
})

function kindLabel(kind) {
  const k = String(kind || 'other')
  if (k === 'target') return t('targetMap.kind.target')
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

function screenToWorld(sx, sy) {
  return {
    x: (sx - canvasSize.w / 2 - camera.x) / camera.scale,
    y: (sy - canvasSize.h / 2 - camera.y) / camera.scale,
  }
}

function startCameraTween(targetX, targetY, targetScale, durationMs = 340) {
  const clampedScale = Math.min(3.5, Math.max(0.2, targetScale))
  if (reducedMotion.value) {
    camera.x = targetX
    camera.y = targetY
    camera.scale = clampedScale
    cameraAnim = null
    return
  }
  cameraAnim = {
    startMs: performance.now(),
    durationMs,
    fromX: camera.x,
    fromY: camera.y,
    fromScale: camera.scale,
    toX: targetX,
    toY: targetY,
    toScale: clampedScale,
  }
}

function fitNodes(nodeList, { animate = true, maxScale = 1.32 } = {}) {
  const list = nodeList && nodeList.length ? nodeList : engine.nodes
  if (!list.length || canvasSize.w < 40 || canvasSize.h < 40) return
  const bounds = computeBounds(list)
  const inspectorReserve = (props.selectedNodeId || selectedEdgeKey.value) ? 280 : 0
  const availW = Math.max(220, canvasSize.w - inspectorReserve - 96)
  const availH = Math.max(180, canvasSize.h - 110)
  const targetScale = Math.min(maxScale, Math.max(0.24, Math.min(availW / bounds.width, availH / bounds.height)))
  const offsetX = inspectorReserve ? -inspectorReserve / 2 : 0
  const tx = -bounds.cx * targetScale + offsetX
  const ty = -bounds.cy * targetScale
  if (animate) {
    startCameraTween(tx, ty, targetScale, 360)
  } else {
    camera.x = tx
    camera.y = ty
    camera.scale = targetScale
    cameraAnim = null
  }
}

function flyToNode(nodeId, targetScale = null) {
  const node = engine.nodesById.get(nodeId)
  if (!node) return
  const inspectorReserve = 280
  const scale = targetScale ?? Math.max(camera.scale, 1.12)
  const clamped = Math.min(2.4, Math.max(0.65, scale))
  const tx = -node.x * clamped - inspectorReserve / 2
  const ty = -node.y * clamped
  startCameraTween(tx, ty, clamped, 360)
}

function focusRecentUpdates() {
  const ids = recentChangedIds.value
  const nodes = ids.map((id) => engine.nodesById.get(id)).filter(Boolean)
  if (nodes.length === 1) {
    selectNodeAndFly(nodes[0].id)
  } else if (nodes.length > 1) {
    fitNodes(nodes, { animate: true, maxScale: 1.45 })
  }
}

function selectNodeAndFly(nodeId) {
  selectedEdgeKey.value = ''
  emit('select-node', nodeId)
  flyToNode(nodeId)
}

function switchLayout(mode) {
  if (layoutMode.value === mode) return
  layoutMode.value = mode
  setLayoutMode(engine, mode)
  engineVersion.value += 1
  userCameraMoved = false
  window.setTimeout(() => {
    fitNodes(engine.nodes, { animate: true })
  }, 160)
}

function resetLayoutAndFit() {
  releaseAllPins(engine)
  userCameraMoved = false
  isolateSubgraph.value = false
  activeKindFilter.value = ''
  engineVersion.value += 1
  window.setTimeout(() => {
    fitNodes(engine.nodes, { animate: true })
  }, 120)
}

function zoomBy(factor, anchorX = null, anchorY = null) {
  cameraAnim = null
  const nextScale = Math.min(3.5, Math.max(0.2, camera.scale * factor))
  if (nextScale === camera.scale) return
  const ax = anchorX == null ? canvasSize.w / 2 : anchorX
  const ay = anchorY == null ? canvasSize.h / 2 : anchorY
  const wx = (ax - canvasSize.w / 2 - camera.x) / camera.scale
  const wy = (ay - canvasSize.h / 2 - camera.y) / camera.scale
  camera.scale = nextScale
  camera.x = ax - canvasSize.w / 2 - wx * nextScale
  camera.y = ay - canvasSize.h / 2 - wy * nextScale
  userCameraMoved = true
}

function onSearchEnter() {
  const matches = searchMatches.value
  if (!matches.length) return
  const picked = matches[searchCycleIdx % matches.length]
  searchCycleIdx += 1
  selectNodeAndFly(picked.id)
}

function togglePinSelected() {
  const n = selectedNode.value
  if (!n) return
  if (n.pinned) {
    n.pinned = false
    n.fx = null
    n.fy = null
    engine.alpha = Math.max(engine.alpha, 0.25)
  } else {
    n.pinned = true
    n.fx = n.x
    n.fy = n.y
  }
  engineVersion.value += 1
}

function askAiAboutSelected() {
  const n = selectedNode.value
  if (!n) return
  const relLines = [
    ...selectedNodeInEdges.value.slice(0, 8).map((e) => `  <- [${e.relation}] ${e.source}${e.note ? ` (${e.note})` : ''}`),
    ...selectedNodeOutEdges.value.slice(0, 8).map((e) => `  -> [${e.relation}] ${e.target}${e.note ? ` (${e.note})` : ''}`),
  ]
  emit('ask-node', {
    node: n,
    relationsText: relLines.join('\n'),
  })
}

async function exportPng() {
  const canvas = canvasRef.value
  if (!canvas) return
  try {
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'))
    if (!blob) throw new Error('canvas export failed')
    if (navigator.clipboard?.write && typeof ClipboardItem !== 'undefined') {
      try {
        await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })])
        showToast(t('assistant.tableCopiedImage'), 'ok')
        return
      } catch {
        // Fallback to download
      }
    }
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `argusai-target-map-${Date.now()}.png`
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    showToast(t('assistant.tableDownloadedImage'), 'ok')
  } catch (e) {
    showToast(t('toast.error', { msg: e?.message || e }), 'error')
  }
}

// ---------------------------------------------------------------------------
// Pointer & Wheel interaction handlers
// ---------------------------------------------------------------------------
function getLocalCoords(e) {
  const rect = canvasRef.value?.getBoundingClientRect()
  if (!rect) return { sx: 0, sy: 0 }
  return { sx: e.clientX - rect.left, sy: e.clientY - rect.top }
}

function onWheel(e) {
  e.preventDefault()
  e.stopPropagation()
  const { sx, sy } = getLocalCoords(e)
  const factor = Math.exp(-e.deltaY * 0.00145)
  zoomBy(factor, sx, sy)
}

function onPointerDown(e) {
  if (e.button !== 0) return
  const { sx, sy } = getLocalCoords(e)
  const world = screenToWorld(sx, sy)
  const hitN = hitTestNode(engine, world.x, world.y, visibleNodeSet.value, 8.5 / Math.max(0.45, camera.scale))
  cameraAnim = null

  if (hitN) {
    pointerState = {
      type: 'node',
      node: hitN,
      startSx: sx,
      startSy: sy,
      moved: false,
      wasPinned: hitN.pinned,
    }
  } else {
    pointerState = {
      type: 'pan',
      startSx: sx,
      startSy: sy,
      camX: camera.x,
      camY: camera.y,
      moved: false,
    }
  }
  e.currentTarget?.setPointerCapture?.(e.pointerId)
}

function onPointerMove(e) {
  const { sx, sy } = getLocalCoords(e)
  const world = screenToWorld(sx, sy)

  if (pointerState) {
    const dist = Math.hypot(sx - pointerState.startSx, sy - pointerState.startSy)
    if (dist > 3) {
      pointerState.moved = true
      isDragging.value = true
    }

    if (pointerState.type === 'node' && pointerState.moved) {
      const n = pointerState.node
      n.x = world.x
      n.y = world.y
      n.fx = world.x
      n.fy = world.y
      n.pinned = true
      n.vx = 0
      n.vy = 0
      engine.alpha = Math.max(engine.alpha, 0.24)
      return
    }
    if (pointerState.type === 'pan' && pointerState.moved) {
      camera.x = pointerState.camX + (sx - pointerState.startSx)
      camera.y = pointerState.camY + (sy - pointerState.startSy)
      userCameraMoved = true
      return
    }
  }

  const hitN = hitTestNode(engine, world.x, world.y, visibleNodeSet.value, 8.5 / Math.max(0.45, camera.scale))
  if (hitN) {
    if (hoveredNodeId.value !== hitN.id) hoveredNodeId.value = hitN.id
    if (hoveredEdgeKey.value) hoveredEdgeKey.value = ''
  } else {
    if (hoveredNodeId.value) hoveredNodeId.value = ''
    const hitE = hitTestEdge(engine, world.x, world.y, visibleNodeSet.value, 9 / Math.max(0.45, camera.scale))
    const nextEk = hitE ? hitE.key : ''
    if (hoveredEdgeKey.value !== nextEk) hoveredEdgeKey.value = nextEk
  }
}

function onPointerUp(e) {
  if (!pointerState) return
  const ps = pointerState
  pointerState = null
  isDragging.value = false
  const { sx, sy } = getLocalCoords(e)

  if (!ps.moved) {
    if (ps.type === 'node') {
      selectedEdgeKey.value = ''
      const nextId = props.selectedNodeId === ps.node.id ? '' : ps.node.id
      emit('select-node', nextId)
      if (!nextId) isolateSubgraph.value = false
    } else {
      const world = screenToWorld(sx, sy)
      const hitE = hitTestEdge(engine, world.x, world.y, visibleNodeSet.value, 9 / Math.max(0.45, camera.scale))
      if (hitE) {
        emit('select-node', '')
        isolateSubgraph.value = false
        selectedEdgeKey.value = selectedEdgeKey.value === hitE.key ? '' : hitE.key
      } else {
        selectedEdgeKey.value = ''
        if (props.selectedNodeId) {
          emit('select-node', '')
          isolateSubgraph.value = false
        }
      }
    }
  } else if (ps.type === 'node') {
    engineVersion.value += 1
  }
}

function onDoubleClick(e) {
  const { sx, sy } = getLocalCoords(e)
  const world = screenToWorld(sx, sy)
  const hitN = hitTestNode(engine, world.x, world.y, visibleNodeSet.value, 8.5 / Math.max(0.45, camera.scale))
  if (hitN) {
    if (hitN.pinned) {
      hitN.pinned = false
      hitN.fx = null
      hitN.fy = null
      engine.alpha = Math.max(engine.alpha, 0.35)
      engineVersion.value += 1
    } else {
      selectNodeAndFly(hitN.id, 1.45)
    }
    return
  }
  userCameraMoved = false
  fitNodes(engine.nodes, { animate: true })
}

// ---------------------------------------------------------------------------
// High-DPI Canvas Renderer
// ---------------------------------------------------------------------------
function drawRoundedRect(ctx, x, y, w, h, r) {
  ctx.beginPath()
  ctx.moveTo(x + r, y)
  ctx.lineTo(x + w - r, y)
  ctx.quadraticCurveTo(x + w, y, x + w, y + r)
  ctx.lineTo(x + w, y + h - r)
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h)
  ctx.lineTo(x + r, y + h)
  ctx.quadraticCurveTo(x, y + h, x, y + h - r)
  ctx.lineTo(x, y + r)
  ctx.quadraticCurveTo(x, y, x + r, y)
  ctx.closePath()
}

function hexToRgba(hex, alpha) {
  const clean = String(hex || '#38bdf8').replace('#', '')
  const r = parseInt(clean.slice(0, 2), 16) || 56
  const g = parseInt(clean.slice(2, 4), 16) || 189
  const b = parseInt(clean.slice(4, 6), 16) || 248
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

function nodeAccentHex(n, light) {
  if (n.kind === 'finding') {
    if (n.status === 'confirmed') return light ? '#dc2626' : '#ef5a68'
    if (n.status === 'suspect') return light ? '#d97706' : '#e5a94c'
    return light ? '#64748b' : '#7a889b'
  }
  const km = kindMeta(n.kind)
  return light ? km.light : km.dark
}

function renderFrame(nowMs) {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return

  const dpr = Math.min(window.devicePixelRatio || 1, 2)
  const w = canvasSize.w
  const h = canvasSize.h
  if (w < 10 || h < 10) return
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr)
    canvas.height = Math.round(h * dpr)
  }

  // Update camera tween
  if (cameraAnim) {
    const p = Math.min(1, (nowMs - cameraAnim.startMs) / cameraAnim.durationMs)
    const ease = 1 - Math.pow(1 - p, 3)
    camera.x = cameraAnim.fromX + (cameraAnim.toX - cameraAnim.fromX) * ease
    camera.y = cameraAnim.fromY + (cameraAnim.toY - cameraAnim.fromY) * ease
    camera.scale = cameraAnim.fromScale + (cameraAnim.toScale - cameraAnim.fromScale) * ease
    if (p >= 1) cameraAnim = null
  }

  const light = isLightTheme.value
  const bgColor = light ? '#f6f8fb' : '#0c0e12'

  ctx.save()
  ctx.scale(dpr, dpr)

  // 1. Sleek obsidian / studio backdrop (restrained, technical, zero candy gradients)
  ctx.fillStyle = bgColor
  ctx.fillRect(0, 0, w, h)

  const g1 = ctx.createRadialGradient(w * 0.5, h * 0.45, 24, w * 0.5, h * 0.45, Math.max(w, h) * 0.68)
  g1.addColorStop(0, light ? 'rgba(37, 99, 235, 0.04)' : 'rgba(86, 182, 255, 0.045)')
  g1.addColorStop(1, 'rgba(0, 0, 0, 0)')
  ctx.fillStyle = g1
  ctx.fillRect(0, 0, w, h)

  // Precision micro dot matrix
  const spacing = Math.max(26, Math.min(58, 36 * camera.scale))
  const offX = ((w / 2 + camera.x) % spacing + spacing) % spacing
  const offY = ((h / 2 + camera.y) % spacing + spacing) % spacing
  ctx.fillStyle = light ? 'rgba(15, 23, 42, 0.06)' : 'rgba(148, 163, 184, 0.055)'
  for (let gx = offX; gx < w; gx += spacing) {
    for (let gy = offY; gy < h; gy += spacing) {
      ctx.fillRect(gx - 0.5, gy - 0.5, 1, 1)
    }
  }

  // Enter world transform
  ctx.save()
  ctx.translate(w / 2 + camera.x, h / 2 + camera.y)
  ctx.scale(camera.scale, camera.scale)

  // Subtle concentric hairline guides in radial mode
  if (layoutMode.value === 'radial' && engine.nodes.length > 1) {
    ctx.save()
    ctx.strokeStyle = light ? 'rgba(15, 23, 42, 0.06)' : 'rgba(148, 163, 184, 0.08)'
    ctx.lineWidth = 0.8 / camera.scale
    ctx.setLineDash([3 / camera.scale, 6 / camera.scale])
    for (const rad of [125, 243, 361, 479]) {
      ctx.beginPath()
      ctx.arc(0, 0, rad, 0, Math.PI * 2)
      ctx.stroke()
    }
    ctx.restore()
  }

  const vis = visibleNodeSet.value
  const hasFocus = Boolean(focusCenterId.value)
  const focusNodes = focusNeighborhood.value.nodeIds
  const focusEdges = focusNeighborhood.value.edgeKeys
  const hasSearch = searchText.value.trim().length > 0
  const matches = searchMatchIds.value
  const selEdge = selectedEdgeKey.value
  const hovEdge = hoveredEdgeKey.value

  // 2. Render gossamer hairline neural filaments (edges)
  const labelQueue = []
  for (const e of engine.edges) {
    if (!vis.has(e.source) || !vis.has(e.target)) continue
    const a = engine.nodesById.get(e.source)
    const b = engine.nodesById.get(e.target)
    if (!a || !b) continue

    const isSelectedEdge = e.key === selEdge || e.key === hovEdge
    const isFocusedEdge = hasFocus && focusEdges.has(e.key)
    const isFresh = e.pulseUntil > nowMs
    const dimmed = (
      (hasFocus && !isFocusedEdge && !isSelectedEdge)
      || (selEdge && e.key !== selEdge)
      || (hasSearch && !matches.has(e.source) && !matches.has(e.target))
    )

    const c = edgeControlPoint(a, b, e.curveOffset)
    const activeColor = (
      e.relation === 'has_finding' || e.relation === 'leads_to'
        ? nodeAccentHex(b, light)
        : e.relation === 'signed_by' || e.relation === 'encrypts'
          ? (light ? '#7c3aed' : '#b794f4')
          : e.relation === 'authenticates_as' || e.relation === 'tests_access'
            ? (light ? '#d97706' : '#e2b368')
            : nodeAccentHex(b, light)
    )
    const neutralHex = light ? '#64748b' : '#8b9ab0'
    const strokeHex = (isSelectedEdge || isFocusedEdge || isFresh) ? activeColor : neutralHex

    const baseAlpha = dimmed
      ? (light ? 0.06 : 0.055)
      : isSelectedEdge
        ? 0.92
        : isFocusedEdge || isFresh
          ? 0.72
          : e.isCoreTether
            ? (light ? 0.16 : 0.14)
            : e.inferred
              ? (light ? 0.20 : 0.19)
              : (light ? 0.30 : 0.27)

    ctx.save()
    ctx.beginPath()
    ctx.moveTo(a.x, a.y)
    if (layoutMode.value === 'hierarchy') {
      const dx = b.x - a.x
      const handle = Math.max(48, Math.abs(dx) * 0.46)
      const dir = dx >= 0 ? 1 : -1
      ctx.bezierCurveTo(a.x + dir * handle, a.y, b.x - dir * handle, b.y, b.x, b.y)
    } else {
      ctx.quadraticCurveTo(c.cx, c.cy, b.x, b.y)
    }
    if (e.isCoreTether) {
      ctx.setLineDash([2.5, 4.5])
    } else if (e.inferred && !isFocusedEdge && !isSelectedEdge) {
      ctx.setLineDash([4, 4])
    }

    ctx.strokeStyle = hexToRgba(strokeHex, baseAlpha)
    const baseW = isSelectedEdge ? 1.85 : isFocusedEdge || isFresh ? 1.35 : e.isCoreTether ? 0.75 : 0.95
    ctx.lineWidth = baseW / Math.max(0.65, Math.min(1.6, camera.scale))
    ctx.stroke()
    ctx.restore()

    // Minimalist micro-chevron arrow (shown on focused/selected edges or zoomed in)
    if (!e.isCoreTether && !dimmed && (isSelectedEdge || isFocusedEdge || camera.scale >= 1.15)) {
      const distAB = Math.hypot(b.x - a.x, b.y - a.y)
      if (distAB > a.radius + b.radius + 14) {
        const arrowT = Math.max(0.55, Math.min(0.94, 1 - (b.radius + 5) / distAB))
        const pt = pointOnEdge(a, b, e, layoutMode.value, arrowT)
        const prevPt = pointOnEdge(a, b, e, layoutMode.value, Math.max(0, arrowT - 0.04))
        const ang = Math.atan2(pt.y - prevPt.y, pt.x - prevPt.x)
        const head = isSelectedEdge || isFocusedEdge ? 5.2 : 4.2
        ctx.save()
        ctx.translate(pt.x, pt.y)
        ctx.rotate(ang)
        ctx.beginPath()
        ctx.moveTo(0, 0)
        ctx.lineTo(-head, -head * 0.52)
        ctx.lineTo(-head * 0.65, 0)
        ctx.lineTo(-head, head * 0.52)
        ctx.closePath()
        ctx.fillStyle = hexToRgba(strokeHex, Math.min(0.92, baseAlpha + 0.18))
        ctx.fill()
        ctx.restore()
      }
    }

    const shouldShowLabel = (
      !e.isCoreTether
      && (
        isSelectedEdge
        || isFocusedEdge
        || (showAllEdgeLabels.value && !dimmed && camera.scale >= 0.6)
      )
    )
    if (shouldShowLabel) {
      const mid = pointOnEdge(a, b, e, layoutMode.value, 0.5)
      labelQueue.push({
        x: mid.x,
        y: mid.y,
        text: e.relation,
        accent: activeColor,
        strong: isSelectedEdge,
      })
    }
  }

  // 3. Delicate pinpoint synaptic signal pulses
  if (!reducedMotion.value && engine.sparks.length) {
    for (const sp of engine.sparks) {
      const e = engine.edgesByKey.get(sp.edgeKey)
      if (!e || !vis.has(e.source) || !vis.has(e.target)) continue
      const isFocusedEdge = hasFocus && focusEdges.has(e.key)
      if (hasFocus && !isFocusedEdge && !sp.burst) continue
      const a = engine.nodesById.get(e.source)
      const b = engine.nodesById.get(e.target)
      if (!a || !b) continue
      const pt = pointOnEdge(a, b, e, layoutMode.value, sp.t)
      const col = nodeAccentHex(b, light)
      const sr = sp.burst ? 2.4 : (isFocusedEdge ? 1.9 : 1.35)

      const grad = ctx.createRadialGradient(pt.x, pt.y, 0.2, pt.x, pt.y, sr * 2.5)
      grad.addColorStop(0, light ? hexToRgba(col, 0.9) : 'rgba(241, 245, 249, 0.92)')
      grad.addColorStop(0.45, hexToRgba(col, 0.55))
      grad.addColorStop(1, hexToRgba(col, 0))
      ctx.fillStyle = grad
      ctx.beginPath()
      ctx.arc(pt.x, pt.y, sr * 2.5, 0, Math.PI * 2)
      ctx.fill()
    }
  }

  // 4. Crisp minimal edge relation labels
  if (labelQueue.length) {
    ctx.save()
    const fontSize = Math.max(9, Math.min(10.5, 10 / Math.sqrt(Math.max(0.7, camera.scale))))
    ctx.font = `500 ${fontSize}px ui-monospace, SFMono-Regular, Menlo, monospace`
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    for (const item of labelQueue.slice(0, 50)) {
      const tw = ctx.measureText(item.text).width
      const pw = tw + 8
      const ph = fontSize + 5
      drawRoundedRect(ctx, item.x - pw / 2, item.y - ph / 2, pw, ph, 4)
      ctx.fillStyle = light ? 'rgba(255, 255, 255, 0.92)' : 'rgba(15, 18, 24, 0.88)'
      ctx.fill()
      ctx.strokeStyle = hexToRgba(item.accent, item.strong ? 0.8 : 0.35)
      ctx.lineWidth = item.strong ? 1.1 : 0.75
      ctx.stroke()
      ctx.fillStyle = item.strong ? item.accent : (light ? '#475569' : '#9aa7b8')
      ctx.fillText(item.text, item.x, item.y + 0.5)
    }
    ctx.restore()
  }

  // 5. Render precision obsidian-style neural star nodes (clean geometry, no cartoon glyphs)
  const pulseTime = nowMs * 0.0026
  const nodeLabelCandidates = []

  for (const n of engine.nodes) {
    if (!vis.has(n.id)) continue
    const sm = statusMeta(n.status)
    const kColor = nodeAccentHex(n, light)
    const sColor = light ? sm.light : sm.dark

    const isSelected = n.id === props.selectedNodeId
    const isHovered = n.id === hoveredNodeId.value
    const isNeighbor = hasFocus && focusNodes.has(n.id)
    const isSearchHit = hasSearch && matches.has(n.id)
    const isSelEdgeEnd = selEdge && (
      engine.edgesByKey.get(selEdge)?.source === n.id
      || engine.edgesByKey.get(selEdge)?.target === n.id
    )
    const dimmed = (
      (hasFocus && !isNeighbor && !isSelected && !isHovered)
      || (selEdge && !isSelEdgeEnd)
      || (hasSearch && !isSearchHit)
    )

    const nodeAlpha = dimmed ? 0.16 : 1
    const r = n.radius * (isSelected || isHovered ? 1.18 : 1)

    ctx.save()
    ctx.globalAlpha = nodeAlpha

    // Subtle expanding radar ripple ONLY on newly added / updated nodes during live sync
    if (n.pulseUntil > nowMs && !reducedMotion.value) {
      const remain = Math.max(0, (n.pulseUntil - nowMs) / 4800)
      const wave = (1 - remain) * 2.2 % 1
      ctx.beginPath()
      ctx.arc(n.x, n.y, r + 4 + wave * 24, 0, Math.PI * 2)
      ctx.strokeStyle = hexToRgba(kColor, (1 - wave) * remain * 0.7)
      ctx.lineWidth = 1.25 * (1 - wave)
      ctx.stroke()
    }

    // Tight, subtle technical glow (only noticeable on hubs, confirmed, hovered, selected)
    if (isSelected || isHovered || n.isVirtualCore || n.status === 'confirmed' || n.degree >= 4) {
      const glowR = r * (isSelected || isHovered ? 2.5 : 1.95)
      const glow = ctx.createRadialGradient(n.x, n.y, r * 0.5, n.x, n.y, glowR)
      glow.addColorStop(0, hexToRgba(kColor, light ? 0.18 : 0.26))
      glow.addColorStop(1, hexToRgba(kColor, 0))
      ctx.fillStyle = glow
      ctx.beginPath()
      ctx.arc(n.x, n.y, glowR, 0, Math.PI * 2)
      ctx.fill()
    }

    // Precision outer reticle / orbital hairline
    if (n.isVirtualCore) {
      ctx.beginPath()
      ctx.arc(n.x, n.y, r + 4.5, 0, Math.PI * 2)
      ctx.strokeStyle = hexToRgba(kColor, light ? 0.35 : 0.38)
      ctx.lineWidth = 1
      ctx.stroke()
    } else if (n.status === 'probing' && !reducedMotion.value) {
      ctx.save()
      ctx.translate(n.x, n.y)
      ctx.rotate(pulseTime)
      ctx.beginPath()
      ctx.arc(0, 0, r + 3.5, 0, Math.PI * 1.45)
      ctx.strokeStyle = hexToRgba(sColor, 0.78)
      ctx.lineWidth = 1.15
      ctx.stroke()
      ctx.restore()
    } else if (isSelected || isHovered || isSearchHit) {
      ctx.beginPath()
      ctx.arc(n.x, n.y, r + 3.8, 0, Math.PI * 2)
      ctx.strokeStyle = hexToRgba(isSearchHit && !isSelected ? '#facc15' : kColor, 0.88)
      ctx.lineWidth = 1.35
      ctx.stroke()
    } else if (n.kind === 'host' || n.kind === 'auth_role' || n.kind === 'crypto_signer') {
      ctx.beginPath()
      ctx.arc(n.x, n.y, r + 2.8, 0, Math.PI * 2)
      ctx.strokeStyle = hexToRgba(kColor, light ? 0.28 : 0.32)
      ctx.lineWidth = 0.85
      ctx.stroke()
    } else if (n.status === 'confirmed') {
      ctx.beginPath()
      ctx.arc(n.x, n.y, r + 3.2, 0, Math.PI * 2)
      ctx.strokeStyle = hexToRgba(sColor, 0.55)
      ctx.lineWidth = 1
      ctx.stroke()
    }

    // Crisp geometric node core (diamond for findings, sleek circle for assets)
    if (n.kind === 'finding') {
      const dr = r * 1.12
      ctx.beginPath()
      ctx.moveTo(n.x, n.y - dr)
      ctx.lineTo(n.x + dr, n.y)
      ctx.lineTo(n.x, n.y + dr)
      ctx.lineTo(n.x - dr, n.y)
      ctx.closePath()
      ctx.fillStyle = kColor
      ctx.fill()
      ctx.strokeStyle = light ? '#ffffff' : '#0c0e12'
      ctx.lineWidth = 1
      ctx.stroke()
    } else {
      ctx.beginPath()
      ctx.arc(n.x, n.y, r, 0, Math.PI * 2)
      ctx.fillStyle = kColor
      ctx.fill()
      // Subtle specular center dot on hub/core nodes
      if (n.isVirtualCore || n.degree >= 3) {
        ctx.beginPath()
        ctx.arc(n.x, n.y, r * 0.36, 0, Math.PI * 2)
        ctx.fillStyle = light ? 'rgba(255,255,255,0.85)' : 'rgba(248,250,252,0.88)'
        ctx.fill()
      }
      ctx.strokeStyle = light ? 'rgba(255,255,255,0.9)' : 'rgba(12,14,18,0.85)'
      ctx.lineWidth = 1
      ctx.stroke()
    }

    // Tiny subtle pin indicator dot
    if (n.pinned) {
      ctx.beginPath()
      ctx.arc(n.x + r + 2, n.y - r - 1, 2.2, 0, Math.PI * 2)
      ctx.fillStyle = '#e5a94c'
      ctx.fill()
    }

    ctx.restore()

    if (!dimmed) {
      const priority = (
        (isSelected ? 1000 : 0)
        + (isHovered ? 900 : 0)
        + (isSearchHit ? 800 : 0)
        + (n.isVirtualCore ? 700 : 0)
        + (isNeighbor ? 500 : 0)
        + (n.pulseUntil > nowMs ? 450 : 0)
        + (n.kind === 'host' ? 350 : 0)
        + (n.kind === 'api' || n.kind === 'service' ? 240 : 0)
        + (n.status === 'confirmed' ? 210 : n.status === 'suspect' ? 140 : 0)
        + Math.min(80, n.degree * 12)
      )
      nodeLabelCandidates.push({
        n,
        r,
        kColor,
        isSelected,
        isHovered,
        isNeighbor,
        isSearchHit,
        priority,
        forceShow: isSelected || isHovered || isSearchHit || n.isVirtualCore || n.pulseUntil > nowMs,
      })
    }
  }

  ctx.restore() // Exit world space -> render crisp pixel-aligned borderless typography in screen space!

  // 6. Screen-space collision-culled crisp typography (Obsidian Graph style — zero overlap!)
  nodeLabelCandidates.sort((a, b) => b.priority - a.priority)
  const placedRects = []
  const padX = 5
  const padY = 3

  for (const item of nodeLabelCandidates) {
    const { n, r, kColor, isSelected, isHovered, isNeighbor, isSearchHit, forceShow } = item
    // Only show low-priority labels when zoomed in enough or when focused
    if (!forceShow && !isNeighbor && camera.scale < 0.58 && n.degree < 2 && n.status !== 'confirmed') {
      continue
    }
    const sx = w / 2 + camera.x + n.x * camera.scale
    const sy = h / 2 + camera.y + n.y * camera.scale
    if (sx < -120 || sx > w + 120 || sy < -60 || sy > h + 60) continue

    const rawText = n.label || n.id
    const maxChars = isSelected || isHovered ? 46 : (camera.scale >= 1.15 ? 30 : 22)
    const text = rawText.length > maxChars ? `${rawText.slice(0, maxChars - 1)}…` : rawText
    const fSize = isSelected || isHovered || n.isVirtualCore ? 11.5 : 10.5
    ctx.font = `${isSelected || isHovered || n.isVirtualCore ? 600 : 450} ${fSize}px -apple-system, BlinkMacSystemFont, "PingFang SC", "Segoe UI", sans-serif`
    const tw = ctx.measureText(text).width
    const ly = sy + r * camera.scale + 11
    const rect = {
      x1: sx - tw / 2 - padX,
      y1: ly - fSize / 2 - padY,
      x2: sx + tw / 2 + padX,
      y2: ly + fSize / 2 + padY,
    }

    if (!forceShow) {
      let overlaps = false
      for (const prev of placedRects) {
        if (rect.x1 < prev.x2 && rect.x2 > prev.x1 && rect.y1 < prev.y2 && rect.y2 > prev.y1) {
          overlaps = true
          break
        }
      }
      if (overlaps) continue
    }
    placedRects.push(rect)

    ctx.save()
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'

    if (isSelected || isHovered || isSearchHit) {
      const pw = tw + 12
      const ph = fSize + 7
      drawRoundedRect(ctx, sx - pw / 2, ly - ph / 2, pw, ph, 5)
      ctx.fillStyle = light ? 'rgba(255, 255, 255, 0.96)' : 'rgba(18, 21, 28, 0.94)'
      ctx.fill()
      ctx.strokeStyle = hexToRgba(kColor, 0.65)
      ctx.lineWidth = 1
      ctx.stroke()
      ctx.fillStyle = light ? '#0f172a' : '#f1f5f9'
      ctx.fillText(text, sx, ly + 0.5)
    } else {
      // Clean borderless typography with subtle backdrop stroke halo
      ctx.lineWidth = 3.2
      ctx.lineJoin = 'round'
      ctx.strokeStyle = light ? 'rgba(246, 248, 251, 0.92)' : 'rgba(12, 14, 18, 0.88)'
      ctx.strokeText(text, sx, ly)
      ctx.fillStyle = light
        ? (n.isVirtualCore ? '#0f172a' : 'rgba(30, 41, 59, 0.84)')
        : (n.isVirtualCore ? '#f1f5f9' : 'rgba(215, 222, 232, 0.80)')
      ctx.fillText(text, sx, ly)
    }
    ctx.restore()
  }

  ctx.restore()
}

function tickLoop(nowMs) {
  const dt = lastFrameMs ? Math.min(40, nowMs - lastFrameMs) / 16.67 : 1
  lastFrameMs = nowMs
  stepSimulation(engine, dt, { updateSparks: !reducedMotion.value })
  renderFrame(nowMs)
  rafId = window.requestAnimationFrame(tickLoop)
}

function measureStage() {
  const el = stageRef.value
  if (!el) return
  const rect = el.getBoundingClientRect()
  if (rect.width > 10 && rect.height > 10) {
    canvasSize.w = Math.round(rect.width)
    canvasSize.h = Math.round(rect.height)
  }
}

watch(
  () => props.mapData,
  (next) => {
    if (!next) return
    const delta = syncEngineState(engine, next, performance.now())
    engineVersion.value += 1
    if (delta.addedNodeIds.length || delta.updatedNodeIds.length) {
      recentChangedIds.value = [...delta.addedNodeIds, ...delta.updatedNodeIds].slice(0, 20)
    }
    if (!delta.isInitial && delta.changed) {
      emit('graph-delta', delta)
    }
    if (delta.isInitial && engine.nodes.length > 0) {
      nextTick(() => {
        measureStage()
        fitNodes(engine.nodes, { animate: false })
      })
    } else if (!userCameraMoved && delta.addedNodeIds.length > 0 && !props.selectedNodeId) {
      // Gently re-frame only if user hasn't manually positioned the camera or locked a node
      window.setTimeout(() => {
        if (!userCameraMoved && !props.selectedNodeId) {
          fitNodes(engine.nodes, { animate: true })
        }
      }, 260)
    }
  },
  { immediate: true },
)

function onGraphKeydown(e) {
  if (e.key !== 'Escape' || e.defaultPrevented || isImeKeydown(e)) return
  if (document.querySelector('.media-preview-overlay, .sb-explain-popover, .sb-ctx-menu, .workbench-overlay, .n-dialog, .n-modal, .n-popconfirm, .n-base-select-menu, .n-dropdown-menu')) {
    return
  }
  if (selectedEdgeKey.value) {
    e.preventDefault()
    e.stopPropagation()
    selectedEdgeKey.value = ''
    return
  }
  if (props.selectedNodeId) {
    e.preventDefault()
    e.stopPropagation()
    emit('select-node', '')
    isolateSubgraph.value = false
  }
}

onMounted(() => {
  detectTheme()
  window.addEventListener('keydown', onGraphKeydown, true)
  if (typeof window !== 'undefined' && window.matchMedia) {
    reducedMotion.value = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  }
  measureStage()
  nextTick(() => {
    measureStage()
    if (engine.nodes.length > 0 && !userCameraMoved) {
      fitNodes(engine.nodes, { animate: false })
    }
  })

  if (typeof ResizeObserver !== 'undefined' && stageRef.value) {
    resizeObs = new ResizeObserver(() => {
      measureStage()
      if (!userCameraMoved && engine.nodes.length > 0) {
        fitNodes(engine.nodes, { animate: false })
      }
    })
    resizeObs.observe(stageRef.value)
  }

  if (typeof MutationObserver !== 'undefined' && document.documentElement) {
    themeObs = new MutationObserver(() => detectTheme())
    themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
  }

  rafId = window.requestAnimationFrame(tickLoop)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onGraphKeydown, true)
  if (rafId) window.cancelAnimationFrame(rafId)
  if (resizeObs) resizeObs.disconnect()
  if (themeObs) themeObs.disconnect()
})

defineExpose({ fitNodes, flyToNode, focusRecentUpdates, exportPng })
</script>

<template>
  <div ref="stageRef" class="tng-stage" :class="{ 'has-inspector': Boolean(selectedNode || selectedEdge) }">
    <canvas
      ref="canvasRef"
      class="tng-canvas"
      :class="{
        'is-pointer': Boolean(hoveredNodeId || hoveredEdgeKey),
        'is-grabbing': isDragging,
      }"
      @wheel="onWheel"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="onPointerUp"
      @dblclick="onDoubleClick"
    />

    <!-- Top HUD: Layout, Search & Live Update Ticker -->
    <div class="tng-hud-top">
      <div class="tng-hud-tl">
        <div class="tng-seg" role="group" :aria-label="t('targetMap.layoutLabel')">
          <button
            type="button"
            :class="{ active: layoutMode === 'hierarchy' }"
            :aria-pressed="layoutMode === 'hierarchy'"
            @click="switchLayout('hierarchy')"
          >{{ t('targetMap.layoutHierarchy') }}</button>
          <button
            type="button"
            :class="{ active: layoutMode === 'neural' }"
            :aria-pressed="layoutMode === 'neural'"
            @click="switchLayout('neural')"
          >{{ t('targetMap.layoutNeural') }}</button>
          <button
            type="button"
            :class="{ active: layoutMode === 'radial' }"
            :aria-pressed="layoutMode === 'radial'"
            @click="switchLayout('radial')"
          >{{ t('targetMap.layoutRadial') }}</button>
        </div>

        <div class="tng-search-box">
          <input
            v-model="searchText"
            type="search"
            class="tng-search-input"
            :placeholder="t('targetMap.searchGraphPlaceholder')"
            :aria-label="t('targetMap.searchGraphPlaceholder')"
            @keydown.enter.prevent="onSearchEnter"
          />
          <span v-if="searchText.trim()" class="tng-search-count">
            {{ searchMatches.length }}
          </span>
        </div>

        <button
          type="button"
          class="tng-pill-btn"
          :class="{ active: showAllEdgeLabels }"
          :aria-pressed="showAllEdgeLabels"
          :title="t('targetMap.toggleRelationLabels')"
          @click="showAllEdgeLabels = !showAllEdgeLabels"
        >{{ t('targetMap.relationLabels') }}</button>

        <button
          type="button"
          class="tng-pill-btn"
          :title="t('targetMap.relayoutTitle')"
          @click="resetLayoutAndFit"
        >{{ t('targetMap.relayout') }}</button>
      </div>

      <!-- Live Update Ticker -->
      <transition name="tng-fade">
        <div v-if="liveTicker" class="tng-live-ticker" role="status" aria-live="polite">
          <span class="tng-live-pulse" aria-hidden="true"></span>
          <span>{{ liveTicker.text }}</span>
          <button
            v-if="recentChangedIds.length"
            type="button"
            class="tng-ticker-btn"
            @click="focusRecentUpdates"
          >{{ t('targetMap.focusNew') }}</button>
        </div>
      </transition>
    </div>

    <!-- Bottom-Left Interactive Asset Kind Legend -->
    <div v-if="kindLegend.length" class="tng-legend">
      <button
        v-for="item in kindLegend"
        :key="item.kind"
        type="button"
        class="tng-legend-chip"
        :class="{
          active: activeKindFilter === item.kind,
          dimmed: activeKindFilter && activeKindFilter !== item.kind,
        }"
        :aria-pressed="activeKindFilter === item.kind"
        @click="activeKindFilter = activeKindFilter === item.kind ? '' : item.kind"
      >
        <span class="tng-legend-dot" :style="{ background: item.color }"></span>
        <span>{{ item.label }}</span>
        <small>{{ item.count }}</small>
      </button>
    </div>

    <!-- Bottom-Right Zoom & Export Controls -->
    <div class="tng-hud-br">
      <button type="button" class="tng-icon-btn" :title="t('assistant.mindmapZoomOut')" :aria-label="t('assistant.mindmapZoomOut')" @click="zoomBy(1 / 1.22)">−</button>
      <span class="tng-scale-readout">{{ scalePercent }}</span>
      <button type="button" class="tng-icon-btn" :title="t('assistant.mindmapZoomIn')" :aria-label="t('assistant.mindmapZoomIn')" @click="zoomBy(1.22)">+</button>
      <button type="button" class="tng-icon-btn wide" @click="fitNodes(engine.nodes, { animate: true })">{{ t('assistant.mindmapFit') }}</button>
      <button type="button" class="tng-icon-btn wide" :title="t('assistant.copyTableImage')" :aria-label="t('assistant.copyTableImage')" @click="exportPng">PNG</button>
    </div>

    <!-- Right Glass Inspector Drawer (Selected Node) -->
    <transition name="tng-slide">
      <aside v-if="selectedNode" class="tng-inspector">
        <header class="tng-insp-head">
          <div class="tng-insp-badges">
            <span class="tng-kind-pill" :style="{ '--kc': isLightTheme ? kindMeta(selectedNode.kind).light : kindMeta(selectedNode.kind).dark }">
              <i class="dot"></i>{{ kindLabel(selectedNode.kind) }}
            </span>
            <span class="tng-status-pill" :class="`st-${selectedNode.status || 'untested'}`">
              {{ statusLabel(selectedNode.status) }}
            </span>
          </div>
          <div class="tng-insp-tools">
            <button
              type="button"
              class="tng-mini-btn"
              :class="{ active: selectedNode.pinned }"
              :aria-pressed="Boolean(selectedNode.pinned)"
              :title="selectedNode.pinned ? t('targetMap.unpinNode') : t('targetMap.pinNode')"
              :aria-label="selectedNode.pinned ? t('targetMap.unpinNode') : t('targetMap.pinNode')"
              @click="togglePinSelected"
            >
              <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
                <path d="M9.8 2.2 13.8 6.2 12.6 7.4 11.4 6.8 8.9 9.3 9.4 11.4 8.3 12.5 5.9 10.1 2.7 13.3 2 12.6 5.2 9.4 2.8 7 3.9 5.9 6 6.4 8.5 3.9 7.9 2.7Z" fill="none" stroke="currentColor" stroke-width="1.25" stroke-linejoin="round" />
              </svg>
            </button>
            <button
              type="button"
              class="tng-mini-btn"
              :aria-label="t('common.close')"
              @click="emit('select-node', ''); isolateSubgraph = false"
            >
              <svg viewBox="0 0 12 12" width="11" height="11" aria-hidden="true">
                <path d="M2.5 2.5l7 7M9.5 2.5l-7 7" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
              </svg>
            </button>
          </div>
        </header>

        <div class="tng-insp-body">
          <h4 class="tng-insp-title">{{ selectedNode.label }}</h4>
          <div v-if="selectedNode.value && selectedNode.value !== selectedNode.label" class="tng-insp-val mono">
            {{ selectedNode.value }}
          </div>
          <p v-if="selectedNode.summary" class="tng-insp-summary">{{ selectedNode.summary }}</p>

          <!-- Relation Scope Controls -->
          <div class="tng-scope-row">
            <button
              type="button"
              class="tng-scope-btn"
              :class="{ active: hopDepth === 1 }"
              :aria-pressed="hopDepth === 1"
              @click="hopDepth = 1"
            >{{ t('targetMap.hop1') }}</button>
            <button
              type="button"
              class="tng-scope-btn"
              :class="{ active: hopDepth === 2 }"
              :aria-pressed="hopDepth === 2"
              @click="hopDepth = 2"
            >{{ t('targetMap.hop2') }}</button>
            <button
              type="button"
              class="tng-scope-btn"
              :class="{ active: isolateSubgraph }"
              :aria-pressed="isolateSubgraph"
              @click="isolateSubgraph = !isolateSubgraph"
            >{{ t('targetMap.isolateSubgraph') }}</button>
          </div>

          <!-- Outgoing Relations -->
          <section v-if="selectedNodeOutEdges.length" class="tng-rel-section">
            <h5>{{ t('targetMap.outgoingRelations', { n: selectedNodeOutEdges.length }) }}</h5>
            <div class="tng-rel-list">
              <button
                v-for="edge in selectedNodeOutEdges"
                :key="edge.key"
                type="button"
                class="tng-rel-item"
                @click="edge.other && selectNodeAndFly(edge.other.id)"
              >
                <span class="tng-rel-verb">{{ edge.relation }}</span>
                <span class="tng-rel-arrow">→</span>
                <span class="tng-rel-target">{{ edge.other?.label || edge.target }}</span>
              </button>
            </div>
          </section>

          <!-- Incoming Relations -->
          <section v-if="selectedNodeInEdges.length" class="tng-rel-section">
            <h5>{{ t('targetMap.incomingRelations', { n: selectedNodeInEdges.length }) }}</h5>
            <div class="tng-rel-list">
              <button
                v-for="edge in selectedNodeInEdges"
                :key="edge.key"
                type="button"
                class="tng-rel-item"
                @click="edge.other && selectNodeAndFly(edge.other.id)"
              >
                <span class="tng-rel-target">{{ edge.other?.label || edge.source }}</span>
                <span class="tng-rel-arrow">→</span>
                <span class="tng-rel-verb">{{ edge.relation }}</span>
              </button>
            </div>
          </section>

          <p v-if="!selectedNodeInEdges.length && !selectedNodeOutEdges.length" class="tng-insp-muted">
            {{ t('targetMap.noEdges') }}
          </p>

          <!-- Evidence / Finding / Artifact refs -->
          <section
            v-if="(selectedNode.finding_refs?.length || selectedNode.evidence_refs?.length || selectedNode.artifact_refs?.length)"
            class="tng-rel-section"
          >
            <h5>{{ t('targetMap.linkedRefs') }}</h5>
            <div class="tng-ref-tags">
              <span v-for="r in selectedNode.finding_refs || []" :key="`f-${r}`" class="mono">finding:{{ r }}</span>
              <span v-for="r in selectedNode.evidence_refs || []" :key="`e-${r}`" class="mono">{{ r }}</span>
              <span v-for="r in selectedNode.artifact_refs || []" :key="`a-${r}`" class="mono">{{ r }}</span>
            </div>
          </section>
        </div>

        <footer v-if="!selectedNode.isVirtualCore" class="tng-insp-foot">
          <button type="button" class="tng-ask-btn" @click="askAiAboutSelected">
            {{ t('targetMap.askAiNode') }}
          </button>
        </footer>
      </aside>

      <!-- Selected Edge Card -->
      <aside v-else-if="selectedEdge" class="tng-inspector compact">
        <header class="tng-insp-head">
          <span class="tng-rel-verb">{{ selectedEdge.relation }}</span>
          <button type="button" class="tng-mini-btn" :aria-label="t('common.close')" @click="selectedEdgeKey = ''">
            <svg viewBox="0 0 12 12" width="11" height="11" aria-hidden="true">
              <path d="M2.5 2.5l7 7M9.5 2.5l-7 7" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
            </svg>
          </button>
        </header>
        <div class="tng-insp-body">
          <div class="tng-edge-jump">
            <button type="button" class="tng-rel-item" @click="selectNodeAndFly(selectedEdge.source)">
              <span class="tng-edge-role">FROM</span>
              <span class="tng-rel-target">{{ engine.nodesById.get(selectedEdge.source)?.label || selectedEdge.source }}</span>
            </button>
            <div class="tng-edge-dir">↓ {{ selectedEdge.relation }}</div>
            <button type="button" class="tng-rel-item" @click="selectNodeAndFly(selectedEdge.target)">
              <span class="tng-edge-role">TO</span>
              <span class="tng-rel-target">{{ engine.nodesById.get(selectedEdge.target)?.label || selectedEdge.target }}</span>
            </button>
          </div>
          <p v-if="selectedEdge.note" class="tng-insp-summary">{{ selectedEdge.note }}</p>
        </div>
      </aside>
    </transition>
  </div>
</template>

<style scoped>
.tng-stage {
  position: relative;
  flex: 1 1 auto;
  width: 100%;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  container-type: inline-size;
  container-name: target-neural;
  border-radius: 10px;
  border: 1px solid var(--border);
  user-select: none;
  -webkit-user-select: none;
}
.tng-canvas {
  display: block;
  width: 100%;
  height: 100%;
  cursor: grab;
  touch-action: none;
}
.tng-canvas.is-pointer {
  cursor: pointer;
}
.tng-canvas.is-grabbing {
  cursor: grabbing;
}

.tng-hud-top {
  position: absolute;
  top: 12px;
  left: 12px;
  right: 12px;
  z-index: 4;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  pointer-events: none;
}
.tng-stage.has-inspector .tng-hud-top {
  padding-right: 304px;
}
.tng-hud-tl {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
  pointer-events: auto;
}
.tng-seg {
  display: inline-flex;
  padding: 2px;
  border-radius: 9px;
  border: 1px solid var(--border-strong);
  background: var(--popover-bg);
}
.tng-seg button {
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 7px;
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}
.tng-seg button.active {
  background: color-mix(in srgb, var(--accent) 22%, var(--panel-2));
  color: var(--fg-strong);
}
.tng-search-box {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.tng-search-input {
  width: 175px;
  padding: 5px 28px 5px 10px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: var(--popover-bg);
  color: var(--fg-strong);
  font-size: 12px;
}
.tng-search-input:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
  border-color: var(--accent);
}
.tng-search-count {
  position: absolute;
  right: 8px;
  font-size: 10.5px;
  font-weight: 700;
  color: var(--accent);
  pointer-events: none;
}
.tng-pill-btn {
  padding: 5px 10px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: var(--popover-bg);
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}
.tng-pill-btn:hover {
  color: var(--fg-strong);
  border-color: var(--accent);
}
.tng-pill-btn.active {
  color: var(--fg-strong);
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 18%, var(--panel));
}

.tng-live-ticker {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent) 48%, var(--border));
  background: var(--popover-bg);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.28);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--fg-strong);
  pointer-events: auto;
}
.tng-live-pulse {
  width: 7px;
  height: 7px;
  flex: none;
  border-radius: 999px;
  background: var(--accent);
  box-shadow: 0 0 0 0 color-mix(in srgb, var(--accent) 70%, transparent);
  animation: tngPulse 1.6s infinite;
}
@keyframes tngPulse {
  0% { box-shadow: 0 0 0 0 color-mix(in srgb, var(--accent) 70%, transparent); }
  70% { box-shadow: 0 0 0 8px transparent; }
  100% { box-shadow: 0 0 0 0 transparent; }
}
@media (prefers-reduced-motion: reduce) {
  .tng-live-pulse {
    animation: none;
  }
}
.tng-ticker-btn {
  border: 0;
  padding: 2px 8px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 22%, transparent);
  color: var(--accent);
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}
.tng-ticker-btn:hover {
  background: color-mix(in srgb, var(--accent) 34%, transparent);
}

.tng-legend {
  position: absolute;
  left: 12px;
  bottom: 12px;
  z-index: 4;
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  max-width: calc(100% - 240px);
}
.tng-legend-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--popover-bg);
  color: var(--fg);
  font-size: 11px;
  cursor: pointer;
  transition: opacity 150ms ease, border-color 150ms ease;
}
.tng-legend-chip.dimmed {
  opacity: 0.78;
}
.tng-legend-chip.active {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 16%, var(--panel));
}
.tng-legend-chip small {
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.tng-legend-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  flex: none;
}

.tng-hud-br {
  position: absolute;
  right: 12px;
  bottom: 12px;
  z-index: 4;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px;
  border-radius: 9px;
  border: 1px solid var(--border-strong);
  background: var(--popover-bg);
}
.tng-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 24px;
  height: 24px;
  padding: 0 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
}
.tng-icon-btn.wide {
  font-size: 11px;
  padding: 0 7px;
}
.tng-icon-btn:hover {
  color: var(--fg-strong);
  background: var(--panel-hover);
}
.tng-scale-readout {
  min-width: 40px;
  text-align: center;
  font-size: 11px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.tng-inspector {
  position: absolute;
  top: 12px;
  right: 12px;
  bottom: 52px;
  width: 292px;
  z-index: 5;
  display: flex;
  flex-direction: column;
  border-radius: 12px;
  border: 1px solid var(--border-strong);
  background: var(--popover-bg);
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.32);
  overflow: hidden;
  user-select: text;
}
.tng-inspector.compact {
  bottom: auto;
  max-height: 280px;
}
.tng-insp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
}
.tng-insp-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.tng-kind-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  font-weight: 650;
  color: var(--fg-strong);
}
.tng-kind-pill .dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  background: var(--kc, var(--accent));
}
.tng-status-pill {
  font-size: 10.5px;
  font-weight: 650;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--panel-2);
  color: var(--muted);
}
.tng-status-pill.st-confirmed { color: var(--err); background: color-mix(in srgb, var(--err) 14%, transparent); }
.tng-status-pill.st-suspect { color: var(--warn); background: color-mix(in srgb, var(--warn) 16%, transparent); }
.tng-status-pill.st-probing { color: var(--accent); background: color-mix(in srgb, var(--accent) 16%, transparent); }
.tng-status-pill.st-clean { color: var(--ok); background: color-mix(in srgb, var(--ok) 14%, transparent); }
.tng-insp-tools {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.tng-mini-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  line-height: 1;
  border-radius: 6px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.tng-mini-btn:hover,
.tng-mini-btn.active {
  color: var(--fg-strong);
  background: var(--panel-2);
  border-color: var(--border);
}
.tng-insp-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.tng-insp-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--fg-strong);
  word-break: break-word;
}
.tng-insp-val {
  font-size: 11px;
  color: var(--muted);
  word-break: break-all;
  padding: 4px 7px;
  border-radius: 6px;
  background: var(--panel-2);
}
.tng-insp-summary {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--fg);
}
.tng-scope-row {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 5px;
}
.tng-scope-btn {
  padding: 4px 6px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.tng-scope-btn.active {
  border-color: var(--accent);
  color: var(--fg-strong);
  background: color-mix(in srgb, var(--accent) 16%, var(--panel-2));
}
.tng-rel-section h5 {
  margin: 0 0 6px;
  font-size: 11px;
  font-weight: 650;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.03em;
}
.tng-rel-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.tng-rel-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--fg);
  font-size: 11.5px;
  text-align: left;
  cursor: pointer;
}
.tng-rel-item:hover {
  border-color: var(--accent);
  color: var(--fg-strong);
}
.tng-rel-verb {
  flex: none;
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 18%, transparent);
  color: var(--accent);
}
:global(:root[data-theme="dark"]) .tng-rel-verb {
  color: color-mix(in srgb, var(--accent) 45%, var(--fg-strong));
}
.tng-rel-arrow {
  flex: none;
  color: var(--muted);
}
.tng-rel-target {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tng-edge-jump {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.tng-edge-role {
  flex: none;
  font-size: 10.5px;
  font-weight: 700;
  color: var(--muted);
}
.tng-edge-dir {
  text-align: center;
  font-size: 11px;
  color: var(--accent);
  font-weight: 600;
}
.tng-ref-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.tng-ref-tags span {
  font-size: 10.5px;
  padding: 2px 6px;
  border-radius: 5px;
  background: var(--panel-2);
  color: var(--muted);
}
.tng-insp-muted {
  margin: 0;
  font-size: 11.5px;
  color: var(--muted);
}
.tng-insp-foot {
  padding: 10px 12px;
  border-top: 1px solid var(--border);
}
.tng-ask-btn {
  width: 100%;
  padding: 7px 10px;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border));
  background: color-mix(in srgb, var(--accent) 18%, var(--panel-2));
  color: var(--fg-strong);
  font-size: 12px;
  font-weight: 650;
  cursor: pointer;
}
.tng-ask-btn:hover {
  background: color-mix(in srgb, var(--accent) 28%, var(--panel-2));
}

.tng-fade-enter-active,
.tng-fade-leave-active {
  transition: opacity 220ms ease, transform 220ms ease;
}
.tng-fade-enter-from,
.tng-fade-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}
.tng-slide-enter-active,
.tng-slide-leave-active {
  transition: opacity 180ms ease, transform 180ms ease;
}
.tng-slide-enter-from,
.tng-slide-leave-to {
  opacity: 0;
  transform: translateX(14px);
}
@container target-neural (max-width: 760px) {
  .tng-hud-top {
    top: 8px;
    left: 8px;
    right: 8px;
    gap: 6px;
  }
  .tng-stage.has-inspector .tng-hud-top {
    padding-right: 0;
  }
  .tng-search-input {
    width: min(160px, 100%);
  }
  .tng-legend {
    left: 8px;
    right: 8px;
    bottom: 50px;
    max-width: none;
    flex-wrap: nowrap;
    overflow-x: auto;
    scrollbar-width: thin;
  }
  .tng-legend-chip {
    flex: 0 0 auto;
  }
  .tng-stage.has-inspector .tng-legend {
    display: none;
  }
  .tng-hud-br {
    right: 8px;
    bottom: 8px;
  }
  .tng-inspector {
    top: auto;
    left: 8px;
    right: 8px;
    bottom: 50px;
    width: auto;
    max-height: 46%;
  }
}
@media (max-width: 760px) {
  .tng-stage.has-inspector .tng-hud-top {
    padding-right: 0;
  }
}
</style>
