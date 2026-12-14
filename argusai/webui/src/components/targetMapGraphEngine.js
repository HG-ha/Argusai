// Pure-JS Neural Topology Physics & Multi-Layout Engine for ArgusAI Target Map.
// Zero external dependencies; Node-importable for deterministic unit testing.

export const KIND_META = {
  target: { dark: '#56b6ff', light: '#0284c7', glyph: '◎', layer: 0 },
  host: { dark: '#60a5fa', light: '#2563eb', glyph: 'H', layer: 1 },
  subdomain: { dark: '#4ea8de', light: '#0369a1', glyph: 'D', layer: 1 },
  service: { dark: '#3ec9b0', light: '#0d9488', glyph: 'S', layer: 1 },
  url: { dark: '#8c9eff', light: '#4f46e5', glyph: 'U', layer: 2 },
  api: { dark: '#818cf8', light: '#4338ca', glyph: '/', layer: 2 },
  code_module: { dark: '#4ec9b0', light: '#059669', glyph: '{}', layer: 2 },
  auth_role: { dark: '#e2b368', light: '#d97706', glyph: 'K', layer: 3 },
  crypto_signer: { dark: '#b794f4', light: '#7c3aed', glyph: '#', layer: 3 },
  data_object: { dark: '#d68c64', light: '#ea580c', glyph: '◈', layer: 3 },
  hypothesis: { dark: '#d8b96a', light: '#b45309', glyph: '?', layer: 4 },
  finding: { dark: '#ef5a68', light: '#dc2626', glyph: '!', layer: 4 },
  other: { dark: '#7e8a9a', light: '#64748b', glyph: '·', layer: 2 },
}

export const STATUS_META = {
  confirmed: { dark: '#ef5a68', light: '#dc2626', rank: 5, activePulse: true },
  suspect: { dark: '#e5a94c', light: '#d97706', rank: 4, activePulse: true },
  probing: { dark: '#56b6ff', light: '#0284c7', rank: 3, activePulse: true },
  clean: { dark: '#4ec9b0', light: '#059669', rank: 2, activePulse: false },
  blocked: { dark: '#7e8a9a', light: '#64748b', rank: 1, activePulse: false },
  untested: { dark: '#64748b', light: '#94a3b8', rank: 0, activePulse: false },
}

export const LAYOUT_MODES = ['neural', 'radial', 'hierarchy']

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5))
const STRUCTURAL_RELATIONS = new Set(['exposes', 'hosts', 'contains', 'has_finding', 'belongs_to', 'calls'])

function hashString(str) {
  let h = 2166136261
  const s = String(str || '')
  for (let i = 0; i < s.length; i += 1) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return Math.abs(h)
}

export function edgeKey(source, relation, target) {
  return `${source}::${String(relation || 'related_to').toLowerCase()}::${target}`
}

export function kindMeta(kind) {
  return KIND_META[kind] || KIND_META.other
}

export function statusMeta(status) {
  return STATUS_META[status] || STATUS_META.untested
}

function nodeSignature(node) {
  return [
    node.kind || 'other',
    node.status || 'untested',
    node.label || '',
    node.value || '',
    node.summary || '',
    node.parent_id || '',
    (node.tags || []).join(','),
    (node.finding_refs || []).join(','),
    (node.evidence_refs || []).join(','),
    (node.artifact_refs || []).join(','),
  ].join('|')
}

export function buildNormalizedGraph(mapData) {
  const rawNodes = Array.isArray(mapData?.nodes) ? mapData.nodes : []
  const rawEdges = Array.isArray(mapData?.edges) ? mapData.edges : []
  const nodeMap = new Map()

  for (const raw of rawNodes) {
    if (!raw || !raw.id) continue
    const id = String(raw.id)
    nodeMap.set(id, {
      id,
      kind: String(raw.kind || 'other'),
      status: String(raw.status || 'untested'),
      label: String(raw.label || raw.value || id),
      value: String(raw.value || ''),
      summary: String(raw.summary || ''),
      parent_id: String(raw.parent_id || ''),
      tags: Array.isArray(raw.tags) ? raw.tags.map(String) : [],
      artifact_refs: Array.isArray(raw.artifact_refs) ? raw.artifact_refs.map(String) : [],
      evidence_refs: Array.isArray(raw.evidence_refs) ? raw.evidence_refs.map(String) : [],
      finding_refs: Array.isArray(raw.finding_refs) ? raw.finding_refs.map(String) : [],
      metadata: raw.metadata && typeof raw.metadata === 'object' ? { ...raw.metadata } : {},
      updated_at: String(raw.updated_at || ''),
      isVirtualCore: false,
    })
  }

  const edges = []
  const seenEdgeKeys = new Set()
  const pairSet = new Set()

  function ensureGhostNode(id) {
    if (!id || nodeMap.has(id)) return
    const colon = id.indexOf(':')
    const maybeKind = colon > 0 ? id.slice(0, colon) : 'other'
    const kind = KIND_META[maybeKind] ? maybeKind : 'other'
    const label = colon > 0 ? id.slice(colon + 1) || id : id
    nodeMap.set(id, {
      id,
      kind,
      status: 'untested',
      label,
      value: label,
      summary: '',
      parent_id: '',
      tags: [],
      artifact_refs: [],
      evidence_refs: [],
      finding_refs: [],
      metadata: {},
      updated_at: '',
      isVirtualCore: false,
    })
  }

  for (const raw of rawEdges) {
    if (!raw) continue
    const source = String(raw.source_ref || raw.source || '').trim()
    const target = String(raw.target_ref || raw.target || '').trim()
    const relation = String(raw.relation || 'related_to').trim().toLowerCase()
    if (!source || !target || source === target) continue
    ensureGhostNode(source)
    ensureGhostNode(target)
    const key = edgeKey(source, relation, target)
    if (seenEdgeKeys.has(key)) continue
    seenEdgeKeys.add(key)
    pairSet.add(`${source}<->${target}`)
    pairSet.add(`${target}<->${source}`)
    edges.push({
      id: String(raw.id || key),
      key,
      source,
      target,
      relation,
      note: String(raw.note || ''),
      inferred: false,
    })
  }

  // Synthesize implicit parent_id edges so hierarchical trees form connected neural graphs
  for (const node of nodeMap.values()) {
    const pid = node.parent_id
    if (!pid || pid === node.id || !nodeMap.has(pid)) continue
    if (pairSet.has(`${pid}<->${node.id}`)) continue
    const rel = node.kind === 'finding' ? 'has_finding' : 'exposes'
    const key = edgeKey(pid, rel, node.id)
    if (seenEdgeKeys.has(key)) continue
    seenEdgeKeys.add(key)
    pairSet.add(`${pid}<->${node.id}`)
    pairSet.add(`${node.id}<->${pid}`)
    edges.push({
      id: key,
      key,
      source: pid,
      target: node.id,
      relation: rel,
      note: '',
      inferred: true,
    })
  }

  // Identify roots (nodes with no incoming structural edge and no valid parent_id)
  const hasIncomingStructural = new Set()
  for (const e of edges) {
    if (STRUCTURAL_RELATIONS.has(e.relation)) {
      hasIncomingStructural.add(e.target)
    }
  }
  const roots = []
  for (const node of nodeMap.values()) {
    const hasParent = node.parent_id && nodeMap.has(node.parent_id)
    if (!hasParent && !hasIncomingStructural.has(node.id)) {
      roots.push(node)
    }
  }

  // If multiple disconnected roots exist (or nodes have no root hub), anchor them gently to a luminous Target Core
  if (nodeMap.size > 0 && roots.length > 1) {
    const coreLabel = String(
      mapData?.target?.value
      || mapData?.title
      || 'Target Core',
    ).trim()
    const coreId = '__target_core__'
    nodeMap.set(coreId, {
      id: coreId,
      kind: 'target',
      status: 'probing',
      label: coreLabel.length > 44 ? `${coreLabel.slice(0, 42)}…` : coreLabel,
      value: String(mapData?.target?.value || coreLabel),
      summary: String(mapData?.digest || '').split('\n')[0] || '',
      parent_id: '',
      tags: ['core'],
      artifact_refs: [],
      evidence_refs: [],
      finding_refs: [],
      metadata: { virtual: true },
      updated_at: String(mapData?.updated_at || ''),
      isVirtualCore: true,
    })
    for (const r of roots) {
      const key = edgeKey(coreId, 'contains', r.id)
      if (!seenEdgeKeys.has(key)) {
        seenEdgeKeys.add(key)
        edges.push({
          id: key,
          key,
          source: coreId,
          target: r.id,
          relation: 'contains',
          note: '',
          inferred: true,
          isCoreTether: true,
        })
      }
    }
  }

  // Compute degree & parallel curve offsets
  const degreeMap = new Map()
  const pairGroups = new Map()
  for (const e of edges) {
    degreeMap.set(e.source, (degreeMap.get(e.source) || 0) + 1)
    degreeMap.set(e.target, (degreeMap.get(e.target) || 0) + 1)
    const canonPair = e.source < e.target ? `${e.source}||${e.target}` : `${e.target}||${e.source}`
    if (!pairGroups.has(canonPair)) pairGroups.set(canonPair, [])
    pairGroups.get(canonPair).push(e)
  }

  for (const group of pairGroups.values()) {
    const total = group.length
    group.forEach((e, idx) => {
      if (total === 1) {
        // Gentle deterministic organic curve so synapses look neural, not rigid straight wires
        e.curveOffset = e.isCoreTether ? 0 : (((hashString(e.key) % 2) === 0 ? 1 : -1) * 14)
      } else {
        const centered = idx - (total - 1) / 2
        e.curveOffset = centered * 32
      }
    })
  }

  const nodes = Array.from(nodeMap.values()).map((n) => {
    const deg = degreeMap.get(n.id) || 0
    const base = n.isVirtualCore
      ? 10.5
      : n.kind === 'host' || n.kind === 'target'
        ? 7.8
        : n.kind === 'api' || n.kind === 'service' || n.kind === 'code_module'
          ? 6.4
          : n.kind === 'finding'
            ? (n.status === 'confirmed' ? 6.0 : n.status === 'suspect' ? 5.2 : 4.2)
            : 5.6
    const radius = Math.min(14.5, base + Math.sqrt(deg) * 1.15)
    return {
      ...n,
      degree: deg,
      radius,
      signature: nodeSignature(n),
    }
  })

  return { nodes, edges }
}

export function createGraphEngine(layoutMode = 'hierarchy') {
  return {
    layoutMode: LAYOUT_MODES.includes(layoutMode) ? layoutMode : 'neural',
    nodes: [],
    edges: [],
    nodesById: new Map(),
    edgesByKey: new Map(),
    adj: new Map(), // id -> Set<neighborId>
    inEdges: new Map(), // id -> Edge[]
    outEdges: new Map(), // id -> Edge[]
    alpha: 0,
    alphaMin: 0.008,
    alphaDecay: 0.022,
    ticks: 0,
    layoutTargets: new Map(), // id -> { x, y } for radial / hierarchy
    sparks: [], // traveling synaptic light pulses
    initialized: false,
  }
}

function rebuildAdjacency(engine) {
  engine.adj.clear()
  engine.inEdges.clear()
  engine.outEdges.clear()
  for (const n of engine.nodes) {
    engine.adj.set(n.id, new Set())
    engine.inEdges.set(n.id, [])
    engine.outEdges.set(n.id, [])
  }
  for (const e of engine.edges) {
    if (!engine.nodesById.has(e.source) || !engine.nodesById.has(e.target)) continue
    engine.adj.get(e.source).add(e.target)
    engine.adj.get(e.target).add(e.source)
    engine.outEdges.get(e.source).push(e)
    engine.inEdges.get(e.target).push(e)
  }
}

function seedSparks(engine) {
  const existingByEdge = new Map()
  for (const sp of engine.sparks) {
    if (!existingByEdge.has(sp.edgeKey)) existingByEdge.set(sp.edgeKey, [])
    existingByEdge.get(sp.edgeKey).push(sp)
  }
  const next = []
  for (const e of engine.edges) {
    const src = engine.nodesById.get(e.source)
    const dst = engine.nodesById.get(e.target)
    if (!src || !dst) continue
    const energetic = (
      statusMeta(dst.status).activePulse
      || statusMeta(src.status).activePulse
      || !e.inferred
    )
    const prevList = existingByEdge.get(e.key)
    if (prevList && prevList.length) {
      next.push(...prevList.slice(0, energetic ? 2 : 1))
    } else if (energetic || next.length < 48) {
      const h = hashString(e.key)
      next.push({
        edgeKey: e.key,
        t: (h % 1000) / 1000,
        speed: 0.16 + ((h % 17) * 0.011),
      })
    }
  }
  engine.sparks = next.slice(0, 140)
}

export function computeStructuredTargets(engine, mode) {
  const targets = new Map()
  const nodes = engine.nodes
  if (!nodes.length) return targets

  const core = (
    nodes.find(n => n.isVirtualCore)
    || [...nodes].sort((a, b) => (
      (kindMeta(a.kind).layer - kindMeta(b.kind).layer)
      || (b.degree - a.degree)
    ))[0]
  )

  if (mode === 'radial') {
    const rings = new Map() // ringIdx -> node[]
    for (const n of nodes) {
      let ringIdx = n.id === core.id ? 0 : Math.max(1, kindMeta(n.kind).layer)
      if (!rings.has(ringIdx)) rings.set(ringIdx, [])
      rings.get(ringIdx).push(n)
    }
    const ringOrder = Array.from(rings.keys()).sort((a, b) => a - b)
    const angleById = new Map()
    ringOrder.forEach((ringIdx, seqIdx) => {
      const list = rings.get(ringIdx)
      if (ringIdx === 0 && list.length === 1) {
        targets.set(list[0].id, { x: 0, y: 0 })
        angleById.set(list[0].id, 0)
        return
      }
      // Order nodes by parent angle so children radiate near their parent's sector
      list.sort((a, b) => {
        const pa = angleById.has(a.parent_id) ? angleById.get(a.parent_id) : 99
        const pb = angleById.has(b.parent_id) ? angleById.get(b.parent_id) : 99
        if (pa !== pb) return pa - pb
        if (a.kind !== b.kind) return a.kind.localeCompare(b.kind)
        return a.label.localeCompare(b.label)
      })
      const baseR = seqIdx === 0 ? 0 : 125 + (seqIdx - 1) * 118
      const circumR = Math.max(baseR, (list.length * 64) / (Math.PI * 2))
      const step = (Math.PI * 2) / Math.max(1, list.length)
      const phase = seqIdx * 0.42 - Math.PI / 2
      list.forEach((n, idx) => {
        const angle = phase + idx * step
        angleById.set(n.id, angle)
        targets.set(n.id, {
          x: Math.cos(angle) * circumR,
          y: Math.sin(angle) * circumR,
        })
      })
    })
    return targets
  }

  if (mode === 'hierarchy') {
    // BFS depth from roots, falling back to semantic kind layer
    const depthMap = new Map()
    const queue = []
    if (core) {
      depthMap.set(core.id, 0)
      queue.push(core.id)
    }
    while (queue.length) {
      const cur = queue.shift()
      const d = depthMap.get(cur)
      const outs = engine.outEdges.get(cur) || []
      for (const e of outs) {
        if (!depthMap.has(e.target)) {
          depthMap.set(e.target, Math.min(5, d + 1))
          queue.push(e.target)
        }
      }
    }
    for (const n of nodes) {
      if (!depthMap.has(n.id)) {
        depthMap.set(n.id, Math.max(1, kindMeta(n.kind).layer))
      }
    }

    const cols = new Map()
    for (const n of nodes) {
      const col = depthMap.get(n.id) || 0
      if (!cols.has(col)) cols.set(col, [])
      cols.get(col).push(n)
    }
    const colKeys = Array.from(cols.keys()).sort((a, b) => a - b)
    const yById = new Map()
    const colGap = 255
    const xStart = -((colKeys.length - 1) * colGap) / 2

    colKeys.forEach((col, ci) => {
      const list = cols.get(col)
      list.sort((a, b) => {
        const aIn = (engine.inEdges.get(a.id) || []).map(e => yById.get(e.source)).filter(v => v != null)
        const bIn = (engine.inEdges.get(b.id) || []).map(e => yById.get(e.source)).filter(v => v != null)
        const ya = aIn.length ? aIn.reduce((s, v) => s + v, 0) / aIn.length : 0
        const yb = bIn.length ? bIn.reduce((s, v) => s + v, 0) / bIn.length : 0
        if (ya !== yb) return ya - yb
        return (statusMeta(b.status).rank - statusMeta(a.status).rank) || a.label.localeCompare(b.label)
      })
      const rowGap = list.length > 14 ? 46 : list.length > 9 ? 54 : 66
      const yStart = -((list.length - 1) * rowGap) / 2
      const x = xStart + ci * colGap
      list.forEach((n, ri) => {
        const y = yStart + ri * rowGap
        yById.set(n.id, y)
        targets.set(n.id, { x, y })
      })
    })
    return targets
  }

  return targets
}

export function syncEngineState(engine, mapData, nowMs = Date.now()) {
  const { nodes: nextRawNodes, edges: nextRawEdges } = buildNormalizedGraph(mapData)
  const prevNodesById = engine.nodesById
  const prevEdgesByKey = engine.edgesByKey
  const wasInitialized = engine.initialized && prevNodesById.size > 0

  const addedNodeIds = []
  const updatedNodeIds = []
  const removedNodeIds = []
  const addedEdgeKeys = []

  // Build quick neighbor lookup from incoming edges so new nodes spawn near connected existing nodes
  const incomingParents = new Map()
  for (const e of nextRawEdges) {
    if (!incomingParents.has(e.target)) incomingParents.set(e.target, [])
    incomingParents.get(e.target).push(e.source)
    if (!incomingParents.has(e.source)) incomingParents.set(e.source, [])
    incomingParents.get(e.source).push(e.target)
  }

  // Compute centroid of existing nodes for fallback spawns
  let cx = 0
  let cy = 0
  if (prevNodesById.size > 0) {
    for (const prev of prevNodesById.values()) {
      cx += prev.x
      cy += prev.y
    }
    cx /= prevNodesById.size
    cy /= prevNodesById.size
  }

  const nextNodes = []
  const nextNodesById = new Map()
  let spawnCounter = 0

  for (const raw of nextRawNodes) {
    const prev = prevNodesById.get(raw.id)
    if (prev) {
      const changed = prev.signature !== raw.signature
      const merged = {
        ...prev,
        ...raw,
        x: prev.x,
        y: prev.y,
        vx: prev.vx,
        vy: prev.vy,
        pinned: prev.pinned,
        fx: prev.fx,
        fy: prev.fy,
        bornAt: prev.bornAt,
        pulseUntil: changed && wasInitialized ? nowMs + 4200 : prev.pulseUntil,
        pulseKind: changed && wasInitialized ? 'updated' : prev.pulseKind,
      }
      if (changed && wasInitialized && !raw.isVirtualCore) {
        updatedNodeIds.push(raw.id)
      }
      nextNodes.push(merged)
      nextNodesById.set(raw.id, merged)
    } else {
      spawnCounter += 1
      let anchor = null
      if (raw.parent_id && prevNodesById.has(raw.parent_id)) {
        anchor = prevNodesById.get(raw.parent_id)
      } else {
        const candidates = incomingParents.get(raw.id) || []
        for (const cid of candidates) {
          if (prevNodesById.has(cid)) {
            anchor = prevNodesById.get(cid)
            break
          }
        }
      }
      let x = 0
      let y = 0
      let vx = 0
      let vy = 0
      if (raw.isVirtualCore) {
        x = cx
        y = cy
      } else if (anchor) {
        const angle = (hashString(raw.id) % 360) * (Math.PI / 180) + spawnCounter * GOLDEN_ANGLE
        const dist = 78 + (hashString(raw.id) % 42)
        x = anchor.x + Math.cos(angle) * dist
        y = anchor.y + Math.sin(angle) * dist
        vx = Math.cos(angle) * 1.6
        vy = Math.sin(angle) * 1.6
      } else {
        const idx = nextNodes.length + spawnCounter
        const layer = kindMeta(raw.kind).layer
        const r = 55 + layer * 46 + Math.sqrt(idx) * 24
        const angle = idx * GOLDEN_ANGLE + layer * 0.7
        x = cx + Math.cos(angle) * r
        y = cy + Math.sin(angle) * r
      }
      const created = {
        ...raw,
        x,
        y,
        vx,
        vy,
        pinned: false,
        fx: null,
        fy: null,
        bornAt: nowMs,
        pulseUntil: wasInitialized ? nowMs + 4800 : 0,
        pulseKind: wasInitialized ? 'added' : '',
      }
      if (wasInitialized && !raw.isVirtualCore) {
        addedNodeIds.push(raw.id)
      }
      nextNodes.push(created)
      nextNodesById.set(raw.id, created)
    }
  }

  for (const prevId of prevNodesById.keys()) {
    if (!nextNodesById.has(prevId)) {
      removedNodeIds.push(prevId)
    }
  }

  const nextEdges = []
  const nextEdgesByKey = new Map()
  for (const raw of nextRawEdges) {
    const prev = prevEdgesByKey.get(raw.key)
    const isNew = wasInitialized && !prev
    const edge = {
      ...raw,
      pulseUntil: isNew ? nowMs + 4800 : (prev?.pulseUntil || 0),
    }
    if (isNew && !raw.isCoreTether) {
      addedEdgeKeys.push(raw.key)
    }
    nextEdges.push(edge)
    nextEdgesByKey.set(raw.key, edge)
  }

  engine.nodes = nextNodes
  engine.edges = nextEdges
  engine.nodesById = nextNodesById
  engine.edgesByKey = nextEdgesByKey
  rebuildAdjacency(engine)
  seedSparks(engine)

  if (engine.layoutMode !== 'neural') {
    engine.layoutTargets = computeStructuredTargets(engine, engine.layoutMode)
  }

  const changed = !wasInitialized || addedNodeIds.length > 0 || updatedNodeIds.length > 0 || removedNodeIds.length > 0 || addedEdgeKeys.length > 0

  if (!wasInitialized && nextNodes.length > 0) {
    engine.initialized = true
    if (engine.layoutMode === 'neural') {
      engine.alpha = 1.0
      for (let i = 0; i < 110; i += 1) {
        stepSimulation(engine, 1, { updateSparks: false })
      }
      engine.alpha = 0.16
    } else {
      for (const n of engine.nodes) {
        const t = engine.layoutTargets.get(n.id)
        if (t) {
          n.x = t.x
          n.y = t.y
        }
      }
      engine.alpha = 0.08
    }
  } else if (changed && nextNodes.length > 0) {
    // Gentle reheat preserves existing mental map while giving new nodes room to breathe
    engine.alpha = Math.max(engine.alpha, 0.34)
    if (addedEdgeKeys.length > 0) {
      for (const k of addedEdgeKeys.slice(0, 12)) {
        engine.sparks.push({ edgeKey: k, t: 0, speed: 0.42, burst: true })
      }
    }
  }

  return {
    addedNodeIds,
    updatedNodeIds,
    removedNodeIds,
    addedEdgeKeys,
    changed,
    isInitial: !wasInitialized,
  }
}

export function setLayoutMode(engine, mode) {
  const next = LAYOUT_MODES.includes(mode) ? mode : 'neural'
  engine.layoutMode = next
  if (next === 'neural') {
    engine.layoutTargets.clear()
    engine.alpha = Math.max(engine.alpha, 0.72)
  } else {
    engine.layoutTargets = computeStructuredTargets(engine, next)
    engine.alpha = Math.max(engine.alpha, 0.85)
  }
}

export function releaseAllPins(engine) {
  for (const n of engine.nodes) {
    n.pinned = false
    n.fx = null
    n.fy = null
  }
  if (engine.layoutMode !== 'neural') {
    engine.layoutTargets = computeStructuredTargets(engine, engine.layoutMode)
  }
  engine.alpha = Math.max(engine.alpha, 0.78)
}

export function stepSimulation(engine, dtScale = 1, opts = {}) {
  const nodes = engine.nodes
  const edges = engine.edges
  const nLen = nodes.length

  if (opts.updateSparks !== false && engine.sparks.length) {
    const dt = Math.min(2, Math.max(0.2, dtScale)) * 0.016
    const kept = []
    for (const sp of engine.sparks) {
      if (!engine.edgesByKey.has(sp.edgeKey)) continue
      sp.t += sp.speed * dt
      if (sp.t >= 1) {
        if (sp.burst) continue
        sp.t -= 1
      }
      kept.push(sp)
    }
    engine.sparks = kept
  }

  if (!nLen || engine.alpha < engine.alphaMin) return false

  const alpha = engine.alpha
  engine.ticks += 1

  if (engine.layoutMode !== 'neural') {
    const lerp = Math.min(0.28, 0.14 * dtScale + alpha * 0.12)
    let maxDist = 0
    for (const n of nodes) {
      if (n.pinned && n.fx != null && n.fy != null) {
        n.x = n.fx
        n.y = n.fy
        n.vx = 0
        n.vy = 0
        continue
      }
      const target = engine.layoutTargets.get(n.id)
      if (!target) continue
      const dx = target.x - n.x
      const dy = target.y - n.y
      n.x += dx * lerp
      n.y += dy * lerp
      n.vx = dx * lerp
      n.vy = dy * lerp
      const dist = Math.hypot(dx, dy)
      if (dist > maxDist) maxDist = dist
    }
    engine.alpha *= 0.94
    if (maxDist < 0.35) engine.alpha = 0
    return true
  }

  // Force-directed Neural Constellation physics
  const repulsionBase = nLen > 80 ? 4400 : 6200
  const maxRepelDist2 = 760 * 760

  // 1. Pairwise charge repulsion + soft collision spacing
  for (let i = 0; i < nLen; i += 1) {
    const a = nodes[i]
    for (let j = i + 1; j < nLen; j += 1) {
      const b = nodes[j]
      let dx = b.x - a.x
      let dy = b.y - a.y
      let d2 = dx * dx + dy * dy
      if (d2 > maxRepelDist2) continue
      if (d2 < 0.25) {
        const ang = ((i * 7 + j * 13) % 360) * (Math.PI / 180)
        dx = Math.cos(ang) * 0.8
        dy = Math.sin(ang) * 0.8
        d2 = dx * dx + dy * dy
      }
      const dist = Math.sqrt(d2)
      const nx = dx / dist
      const ny = dy / dist
      const degWeight = 1 + Math.min(2.4, (a.degree + b.degree) * 0.1)
      const force = ((repulsionBase * degWeight) / (d2 + 220)) * alpha
      a.vx -= nx * force
      a.vy -= ny * force
      b.vx += nx * force
      b.vy += ny * force

      // Airy spacing so star clusters and borderless typography stay crisp
      const minGap = a.radius + b.radius + 54
      if (dist < minGap) {
        const push = ((minGap - dist) / minGap) * 2.4 * alpha
        a.vx -= nx * push
        a.vy -= ny * push
        b.vx += nx * push
        b.vy += ny * push
      }
    }
  }

  // 2. Spring attraction along synapses
  for (const e of edges) {
    const a = engine.nodesById.get(e.source)
    const b = engine.nodesById.get(e.target)
    if (!a || !b) continue
    const dx = b.x - a.x
    const dy = b.y - a.y
    const dist = Math.sqrt(dx * dx + dy * dy) || 0.01
    const restLen = e.isCoreTether ? 190 : (e.inferred ? 136 : 122)
    const k = e.isCoreTether ? 0.020 : (e.inferred ? 0.042 : 0.052)
    const diff = (dist - restLen) * k * alpha
    const fx = (dx / dist) * diff
    const fy = (dy / dist) * diff
    a.vx += fx
    a.vy += fy
    b.vx -= fx
    b.vy -= fy
  }

  // 3. Soft centering gravity + subtle kind-layer radial ring hint
  for (const n of nodes) {
    if (n.pinned && n.fx != null && n.fy != null) {
      n.x = n.fx
      n.y = n.fy
      n.vx = 0
      n.vy = 0
      continue
    }
    const grav = n.isVirtualCore ? 0.09 : 0.012
    n.vx -= n.x * grav * alpha
    n.vy -= n.y * grav * alpha

    // Velocity damping & clamp
    n.vx *= 0.82
    n.vy *= 0.82
    const speed = Math.hypot(n.vx, n.vy)
    const maxSpeed = 24
    if (speed > maxSpeed) {
      n.vx = (n.vx / speed) * maxSpeed
      n.vy = (n.vy / speed) * maxSpeed
    }
    n.x += n.vx * Math.min(1.5, dtScale)
    n.y += n.vy * Math.min(1.5, dtScale)
  }

  engine.alpha *= (1 - engine.alphaDecay)
  if (engine.alpha < engine.alphaMin) engine.alpha = 0
  return true
}

export function computeFocusNeighborhood(engine, nodeId, hops = 1) {
  const nodeIds = new Set()
  const edgeKeys = new Set()
  if (!nodeId || !engine.nodesById.has(nodeId)) {
    return { nodeIds, edgeKeys }
  }
  const maxHops = Math.max(1, Math.min(3, Number(hops) || 1))
  let frontier = new Set([nodeId])
  nodeIds.add(nodeId)

  for (let h = 0; h < maxHops; h += 1) {
    const nextFrontier = new Set()
    for (const cur of frontier) {
      for (const e of engine.outEdges.get(cur) || []) {
        edgeKeys.add(e.key)
        if (!nodeIds.has(e.target)) {
          nodeIds.add(e.target)
          nextFrontier.add(e.target)
        }
      }
      for (const e of engine.inEdges.get(cur) || []) {
        edgeKeys.add(e.key)
        if (!nodeIds.has(e.source)) {
          nodeIds.add(e.source)
          nextFrontier.add(e.source)
        }
      }
    }
    frontier = nextFrontier
    if (!frontier.size) break
  }

  // Also include intra-set edges between discovered nodes
  for (const e of engine.edges) {
    if (nodeIds.has(e.source) && nodeIds.has(e.target)) {
      edgeKeys.add(e.key)
    }
  }
  return { nodeIds, edgeKeys }
}

export function edgeControlPoint(a, b, curveOffset = 0) {
  const mx = (a.x + b.x) / 2
  const my = (a.y + b.y) / 2
  if (!curveOffset) return { cx: mx, cy: my }
  const dx = b.x - a.x
  const dy = b.y - a.y
  const len = Math.hypot(dx, dy) || 1
  const nx = -dy / len
  const ny = dx / len
  return {
    cx: mx + nx * curveOffset,
    cy: my + ny * curveOffset,
  }
}

export function pointOnQuadBezier(a, c, b, t) {
  const u = 1 - t
  return {
    x: u * u * a.x + 2 * u * t * c.cx + t * t * b.x,
    y: u * u * a.y + 2 * u * t * c.cy + t * t * b.y,
  }
}

export function hitTestNode(engine, worldX, worldY, visibleSet = null, pad = 6) {
  // Check in reverse order so top-rendered nodes win
  for (let i = engine.nodes.length - 1; i >= 0; i -= 1) {
    const n = engine.nodes[i]
    if (visibleSet && !visibleSet.has(n.id)) continue
    const dx = worldX - n.x
    const dy = worldY - n.y
    const r = n.radius + pad
    if (dx * dx + dy * dy <= r * r) {
      return n
    }
  }
  return null
}

export function pointOnEdge(a, b, e, layoutMode, t) {
  if (layoutMode === 'hierarchy') {
    const dx = b.x - a.x
    const handle = Math.max(48, Math.abs(dx) * 0.46)
    const c1x = a.x + (dx >= 0 ? handle : -handle)
    const c1y = a.y
    const c2x = b.x - (dx >= 0 ? handle : -handle)
    const c2y = b.y
    const u = 1 - t
    return {
      x: u * u * u * a.x + 3 * u * u * t * c1x + 3 * u * t * t * c2x + t * t * t * b.x,
      y: u * u * u * a.y + 3 * u * u * t * c1y + 3 * u * t * t * c2y + t * t * t * b.y,
    }
  }
  const c = edgeControlPoint(a, b, e.curveOffset)
  return pointOnQuadBezier(a, c, b, t)
}

export function hitTestEdge(engine, worldX, worldY, visibleSet = null, tolerance = 8) {
  const tol2 = tolerance * tolerance
  let best = null
  let bestDist2 = tol2
  for (const e of engine.edges) {
    if (visibleSet && (!visibleSet.has(e.source) || !visibleSet.has(e.target))) continue
    const a = engine.nodesById.get(e.source)
    const b = engine.nodesById.get(e.target)
    if (!a || !b) continue
    for (let s = 1; s <= 11; s += 1) {
      const p = pointOnEdge(a, b, e, engine.layoutMode, s / 12)
      const d2 = (worldX - p.x) ** 2 + (worldY - p.y) ** 2
      if (d2 < bestDist2) {
        bestDist2 = d2
        best = e
      }
    }
  }
  return best
}

export function computeBounds(nodes) {
  if (!nodes || !nodes.length) {
    return { minX: -200, maxX: 200, minY: -150, maxY: 150, width: 400, height: 300, cx: 0, cy: 0 }
  }
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const n of nodes) {
    const r = (n.radius || 14) + 34
    if (n.x - r < minX) minX = n.x - r
    if (n.x + r > maxX) maxX = n.x + r
    if (n.y - r < minY) minY = n.y - r
    if (n.y + r > maxY) maxY = n.y + r
  }
  return {
    minX,
    maxX,
    minY,
    maxY,
    width: Math.max(120, maxX - minX),
    height: Math.max(120, maxY - minY),
    cx: (minX + maxX) / 2,
    cy: (minY + maxY) / 2,
  }
}
