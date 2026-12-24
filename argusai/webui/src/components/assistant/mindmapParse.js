/** Detect and lay out mind maps from fenced Agent markdown (no mermaid runtime). */

const NODE_MAX_W = 176
const NODE_PAD_X = 20
const NODE_PAD_Y = 12
const LINE_H = 16
const H_GAP = 52
const V_GAP = 16
const WORLD_PAD = 18
const MAX_MINDMAP_NODES = 400
const MAX_MINDMAP_DEPTH = 24

const FONT_STACK = '12px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif'

let measureCtx = null

function canvasMeasure(text) {
  if (typeof document !== 'undefined') {
    if (!measureCtx) {
      measureCtx = document.createElement('canvas').getContext('2d')
      if (measureCtx) measureCtx.font = FONT_STACK
    }
    if (measureCtx) return measureCtx.measureText(String(text || '')).width
  }
  let w = 0
  for (const ch of String(text || '')) {
    w += /[\u4e00-\u9fff]/.test(ch) ? 12 : 7.15
  }
  return w
}

export function isMindmapSource(lang, body) {
  const l = String(lang || '').trim().toLowerCase()
  if (l === 'mindmap' || l === 'markmap') return true
  const first = String(body || '').split(/\r?\n/).find((line) => line.trim()) || ''
  const head = first.trim()
  if (l === 'mermaid') return /^mindmap\b/i.test(head)
  if (!l && /^mindmap\s*$/i.test(head)) return true
  return false
}

function isBalancedDelimWrapper(str, openSeq, closeSeq) {
  const openCh = openSeq[0]
  const closeCh = closeSeq[0]
  const n = openSeq.length
  if (!str.startsWith(openSeq) || !str.endsWith(closeSeq) || str.length < n * 2 + 1) {
    return false
  }
  let depth = 0
  for (let i = 0; i < str.length; i += 1) {
    if (str[i] === openCh) depth += 1
    else if (str[i] === closeCh) depth -= 1
    if (depth === 0 && i < str.length - 1) return false
    if (n > 1 && i >= n - 1 && i < str.length - n && depth < n) return false
    if (depth < 0) return false
  }
  return depth === 0
}

function stripMermaidShape(text) {
  const raw = String(text || '').trim()
  // Double-delimiter Mermaid node shapes may include an id prefix (e.g. root((Title))).
  const doubleShapes = [
    ['((', '))'],
    ['{{', '}}'],
    ['[[', ']]'],
  ]
  const idMatch = raw.match(/^([A-Za-z0-9_.-]*)([\s\S]+)$/)
  const rest = idMatch ? idMatch[2] : raw
  for (const [openSeq, closeSeq] of doubleShapes) {
    const startIdx = raw.indexOf(openSeq)
    if (startIdx >= 0 && /^[A-Za-z0-9_.-]*$/.test(raw.slice(0, startIdx))) {
      const wrapped = raw.slice(startIdx)
      if (isBalancedDelimWrapper(wrapped, openSeq, closeSeq)) {
        return wrapped.slice(openSeq.length, -closeSeq.length).trim()
      }
      if (startIdx === 0 && wrapped.startsWith(openSeq) && wrapped.endsWith(closeSeq)) {
        return raw
      }
    }
  }
  // Single-delimiter wrappers only when bare (no id prefix) so API(v1) and
  // b(foo) and (bar) stay intact.
  const singleShapes = [
    ['(', ')'],
    ['[', ']'],
    ['{', '}'],
  ]
  for (const [openSeq, closeSeq] of singleShapes) {
    if (isBalancedDelimWrapper(rest, openSeq, closeSeq) && rest === raw) {
      return raw.slice(1, -1).trim()
    }
  }
  if (/^"([^"]+)"$/.test(raw)) return raw.slice(1, -1).trim()
  if (/^'([^']+)'$/.test(raw)) return raw.slice(1, -1).trim()
  return raw
}

function cleanLabel(s) {
  let text = String(s || '').trim()
  text = text.replace(/::icon\([^)]*\)/gi, '')
  text = text.replace(/:::[\w-]+/g, '')
  text = text.replace(/<br\s*\/?>/gi, '\n')
  text = stripMermaidShape(text)
  text = text.replace(/\[([^\]]+)\]\((?:<[^>\n]+>|[^)\s]+)\)/g, '$1')
  text = text.replace(/\*\*(.+?)\*\*/g, '$1')
  text = text.replace(/__(.+?)__/g, '$1')
  text = text.replace(/~~(.+?)~~/g, '$1')
  text = text.replace(/(?<![A-Za-z0-9*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![A-Za-z0-9*])/g, '$1')
  text = text.replace(/(?<![A-Za-z0-9_])_(?!\s)([^_\n]+?)(?<!\s)_(?![A-Za-z0-9_])/g, '$1')
  text = text.replace(/`([^`]+)`/g, '$1')
  return text.trim()
}

function indentDepth(ws) {
  return Math.floor(String(ws || '').replace(/\t/g, '  ').length / 2)
}

function collectItems(source, lang = '') {
  const l = String(lang || '').trim().toLowerCase()
  const isExplicitMindmap = l === 'mindmap' || l === 'markmap'
  const lines = String(source || '').replace(/\r\n/g, '\n').split('\n')
  const hasHeading = lines.some((line) => /^#{1,6}\s+\S/.test(line))
  const items = []
  let lastHeadingDepth = 0

  for (const raw of lines) {
    if (items.length >= MAX_MINDMAP_NODES) break
    if (!raw.trim()) continue
    const trimmed = raw.trim()
    if (trimmed.startsWith('%%')) continue
    if (/^classDef\s+\S/.test(trimmed)) continue
    if (/^class\s+[\w-]+,[\w,-]+\s+[\w-]+$/.test(trimmed)) continue
    if (!isExplicitMindmap && /^mindmap\s*$/i.test(trimmed) && items.length === 0) continue

    const heading = raw.match(/^(#{1,6})\s+(.+)$/)
    if (heading) {
      lastHeadingDepth = heading[1].length - 1
      const text = cleanLabel(heading[2])
      if (text) items.push({ depth: Math.min(MAX_MINDMAP_DEPTH, lastHeadingDepth), text })
      continue
    }

    const list = raw.match(/^(\s*)[-*+]\s+(.+)$/)
    if (list) {
      const extra = indentDepth(list[1])
      const depth = hasHeading ? lastHeadingDepth + 1 + extra : extra
      const text = cleanLabel(list[2])
      if (text) items.push({ depth: Math.min(MAX_MINDMAP_DEPTH, depth), text })
      continue
    }

    const plain = raw.match(/^(\s*)(\S.*)$/)
    if (!plain) continue
    const text = cleanLabel(plain[2])
    if (text) items.push({ depth: Math.min(MAX_MINDMAP_DEPTH, indentDepth(plain[1])), text })
  }

  return items
}

function buildTree(items) {
  if (!items.length) return null
  const root = { text: items[0].text, children: [] }
  const stack = [{ depth: Math.min(MAX_MINDMAP_DEPTH, Math.max(0, items[0].depth)), node: root }]
  let nodeCount = 1
  for (let i = 1; i < items.length && nodeCount < MAX_MINDMAP_NODES; i += 1) {
    const item = items[i]
    const clampedDepth = Math.min(MAX_MINDMAP_DEPTH, Math.max(0, item.depth))
    while (stack.length && clampedDepth <= stack[stack.length - 1].depth) stack.pop()
    while (stack.length > MAX_MINDMAP_DEPTH) stack.pop()
    const parent = stack.length ? stack[stack.length - 1].node : root
    const node = { text: item.text, children: [] }
    parent.children.push(node)
    stack.push({ depth: clampedDepth, node })
    nodeCount += 1
  }
  return root
}

export function parseMindmap(source, lang = '') {
  return buildTree(collectItems(source, lang))
}

function wrapLines(text, maxWidth, measure) {
  const paragraphs = String(text || '').split('\n')
  const lines = []
  const chars = (s) => Array.from(s)

  for (const paragraph of paragraphs) {
    if (!paragraph) {
      lines.push('')
      continue
    }
    let current = ''
    const tokens = paragraph.split(/(\s+)/)
    const flushLong = (token) => {
      for (const ch of chars(token)) {
        if (current && measure(current + ch) > maxWidth) {
          lines.push(current)
          current = ch
        } else {
          current += ch
        }
      }
    }
    for (const token of tokens) {
      if (!token) continue
      const trial = current + token
      if (measure(trial) <= maxWidth) {
        current = trial
        continue
      }
      if (measure(token) > maxWidth) {
        if (current.trim()) lines.push(current.replace(/\s+$/, ''))
        current = ''
        flushLong(token)
      } else {
        if (current.trim()) lines.push(current.replace(/\s+$/, ''))
        current = token.replace(/^\s+/, '')
      }
    }
    if (current) lines.push(current.replace(/\s+$/, ''))
  }
  return lines.length ? lines : ['']
}

function measureNode(root, measure) {
  const wrap = (node) => {
    const lines = wrapLines(node.text, NODE_MAX_W - NODE_PAD_X, measure)
    const textW = Math.max(...lines.map((line) => measure(line)), 28)
    return {
      text: node.text,
      lines,
      w: Math.min(NODE_MAX_W, Math.max(44, textW + NODE_PAD_X)),
      h: Math.max(30, lines.length * LINE_H + NODE_PAD_Y),
      children: [],
      weight: 1,
      subtreeH: 0,
    }
  }
  const sizedRoot = wrap(root)
  // Pre-order build with explicit stack, then bottom-up weight and height pass.
  const order = [sizedRoot]
  const stack = [{ src: root, dst: sizedRoot }]
  while (stack.length) {
    const { src, dst } = stack.pop()
    const kids = src.children || []
    for (let i = 0; i < kids.length; i += 1) {
      const sizedKid = wrap(kids[i])
      dst.children.push(sizedKid)
      order.push(sizedKid)
      stack.push({ src: kids[i], dst: sizedKid })
    }
  }
  for (let i = order.length - 1; i >= 0; i -= 1) {
    const node = order[i]
    const kids = node.children
    if (!kids.length) {
      node.weight = 1
      node.subtreeH = node.h
      continue
    }
    let wSum = 1
    let hSum = V_GAP * Math.max(0, kids.length - 1)
    for (const kid of kids) {
      wSum += kid.weight
      hSum += kid.subtreeH
    }
    node.weight = wSum
    node.subtreeH = Math.max(node.h, hSum)
  }
  return sizedRoot
}

function layoutChildren(parent, dir, boxes, links, rootDepth = 0) {
  const stack = [{ node: parent, kids: parent.children || [], cx: 0, cy: 0, depth: rootDepth }]
  while (stack.length) {
    const { node, kids, cx: parentCx, cy: parentCy, depth } = stack.pop()
    if (!kids.length) continue
    const childDepth = depth + 1
    let totalH = V_GAP * Math.max(0, kids.length - 1)
    for (const kid of kids) totalH += kid.subtreeH

    let y = parentCy - totalH / 2
    for (let i = 0; i < kids.length; i += 1) {
      const kid = kids[i]
      const cy = y + kid.subtreeH / 2
      const childX = parentCx + dir * (node.w / 2 + H_GAP + kid.w / 2)
      boxes.push({
        x: childX - kid.w / 2,
        y: cy - kid.h / 2,
        w: kid.w,
        h: kid.h,
        lines: kid.lines,
        text: kid.text,
        depth: childDepth,
        root: false,
      })
      links.push({
        x1: parentCx + dir * (node.w / 2),
        y1: parentCy,
        x2: childX - dir * (kid.w / 2),
        y2: cy,
      })
      if (kid.children && kid.children.length) {
        stack.push({ node: kid, kids: kid.children, cx: childX, cy, depth: childDepth })
      }
      y += kid.subtreeH + V_GAP
    }
  }
}

function splitSides(children) {
  const left = []
  const right = []
  let leftW = 0
  let rightW = 0
  for (const child of children) {
    const weight = child.weight || 1
    if (rightW <= leftW) {
      right.push(child)
      rightW += weight
    } else {
      left.push(child)
      leftW += weight
    }
  }
  return { left, right }
}

export function layoutMindmap(tree, measure = canvasMeasure) {
  if (!tree || !String(tree.text || '').trim()) {
    return { width: 0, height: 0, boxes: [], links: [] }
  }
  const sized = measureNode(tree, measure)
  sized.depth = 0
  const { left, right } = splitSides(sized.children || [])
  const boxes = [
    {
      x: -sized.w / 2,
      y: -sized.h / 2,
      w: sized.w,
      h: sized.h,
      lines: sized.lines,
      text: sized.text,
      depth: 0,
      root: true,
    },
  ]
  const links = []
  layoutChildren({ ...sized, children: right }, 1, boxes, links, 0)
  layoutChildren({ ...sized, children: left }, -1, boxes, links, 0)

  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  for (const box of boxes) {
    minX = Math.min(minX, box.x)
    minY = Math.min(minY, box.y)
    maxX = Math.max(maxX, box.x + box.w)
    maxY = Math.max(maxY, box.y + box.h)
  }
  minX -= WORLD_PAD
  minY -= WORLD_PAD
  maxX += WORLD_PAD
  maxY += WORLD_PAD
  const dx = -minX
  const dy = -minY
  return {
    width: Math.max(1, maxX - minX),
    height: Math.max(1, maxY - minY),
    boxes: boxes.map((box, i) => ({ ...box, id: i, x: box.x + dx, y: box.y + dy })),
    links: links.map((link) => ({
      x1: link.x1 + dx,
      y1: link.y1 + dy,
      x2: link.x2 + dx,
      y2: link.y2 + dy,
    })),
  }
}

export function linkPath(link) {
  const dx = (link.x2 - link.x1) * 0.55
  return `M ${link.x1} ${link.y1} C ${link.x1 + dx} ${link.y1}, ${link.x2 - dx} ${link.y2}, ${link.x2} ${link.y2}`
}
