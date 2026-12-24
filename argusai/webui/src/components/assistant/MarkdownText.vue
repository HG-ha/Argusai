<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../../api.js'
import { i18n, t } from '../../i18n.js'
import { useMediaPreview } from '../../composables/useMediaPreview.js'
import MindmapView from './MindmapView.vue'
import { isMindmapSource, parseMindmap } from './mindmapParse.js'
import { copyTableAsImage } from './tableCopyImage.js'

const props = defineProps({
  text: { type: String, default: '' },
  sessionId: { type: String, default: '' },
})
const mediaPreview = useMediaPreview()

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

const KNOWN_PATH_PREFIXES = [
  'argusai', 'scripts', 'tests', 'docs', 'src',
  'webui', 'core', 'skills', 'vendor', 'dist',
  'data_root', '.cursor', '.claude', '.venv', 'node_modules',
]

const PREVIEWABLE_EXTS = new Set([
  'png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp',
  'pdf',
  'mp4', 'webm', 'mov', 'm4v', 'avi', 'mkv',
  'mp3', 'wav', 'ogg', 'm4a', 'flac', 'aac',
  'txt', 'log', 'md', 'json', 'jsonl', 'csv', 'yaml', 'yml',
  'toml', 'ini', 'py', 'js', 'ts', 'html', 'css', 'xml', 'sql',
])

const KNOWN_FILE_EXTS = new Set([
  ...PREVIEWABLE_EXTS,
  'vue', 'mjs', 'cjs', 'tsx', 'jsx',
  'cfg', 'htm', 'scss',
  'zip', 'tar', 'gz', '7z',
  'wasm', 'wat', 'map',
  'sh', 'ps1', 'bat', 'cmd',
  'proto',
])

const BARE_FILENAME_DENY = new Set([
  'index.js', 'package.json', 'readme.md',
  'res.json', 'resp.json', 'response.json', 'req.json',
  'console.log', 'arr.map', 'array.map', 'self.log', 'logger.log',
  'window.map', 'obj.map', 'this.map', 'e.map', 'item.map',
  'source.map', 'env.cfg', 'app.cfg',
  'node.js', 'vue.js', 'next.js', 'react.js', 'express.js', 'jquery.js',
])

function hasKnownExt(s) {
  const dot = s.lastIndexOf('.')
  if (dot <= 0) return false
  if (dot < s.lastIndexOf('/')) return false
  if (dot < s.lastIndexOf('\\')) return false
  const ext = s.slice(dot + 1).toLowerCase().replace(/[^a-z0-9]+$/, '')
  return Boolean(ext) && KNOWN_FILE_EXTS.has(ext)
}

function isPreviewableMediaPath(raw) {
  const s = String(raw || '').split(/[?#]/, 1)[0].toLowerCase()
  const dot = s.lastIndexOf('.')
  if (dot <= 0) return false
  const ext = s.slice(dot + 1).replace(/[^a-z0-9]+$/, '')
  return PREVIEWABLE_EXTS.has(ext)
}

function looksLikePath(raw) {
  if (!raw) return false
  const s = String(raw).trim()
  if (s.length < 3 || s.length > 400) return false
  if (/\s{2,}/.test(s)) return false
  if (s.startsWith('//')) return false
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(s) || /:\/\//.test(s)) return false

  if (/^[A-Za-z]:[\\/]/.test(s)) return true
  if (s.startsWith('/') && s.length > 1 && /\/[A-Za-z0-9_.\-\u4e00-\u9fff]+/.test(s.slice(1))) {
    return true
  }

  if (/[\\/]/.test(s)) {
    const head = s.split(/[\\/]/, 1)[0].toLowerCase()
    if (KNOWN_PATH_PREFIXES.includes(head)) return true
    if (hasKnownExt(s)) return true
    return false
  }

  if (hasKnownExt(s) && /[A-Za-z0-9_\u4e00-\u9fff]/.test(s)) {
    if (BARE_FILENAME_DENY.has(s.toLowerCase())) return false
    return true
  }
  return false
}

const CJK_STOP = '。，；：！？、（）【】「」『』《》'

function trimTrailingPunct(s) {
  return s.replace(/[,;:.!?)\]}>'"`。，；：！？、（）【】「」『』《》]+$/, '')
}

function pathDisplayName(raw) {
  const s = String(raw || '').trim().replace(/[\\/]+$/, '')
  if (!s) return ''
  const parts = s.split(/[\\/]/).filter(Boolean)
  return parts[parts.length - 1] || s
}

function makePathCandidate(raw, isInsideCode) {
  const trimmed = trimTrailingPunct(raw)
  const trailing = raw.slice(trimmed.length)
  const safe = escapeHtml(trimmed)
  const cls = isInsideCode ? 'path-candidate in-code' : 'path-candidate'
  const tail = trailing ? escapeHtml(trailing) : ''
  return `<span class="${cls}" data-path="${safe}" data-state="probing">${safe}</span>${tail}`
}

const PATH_CHAR = 'A-Za-z0-9_.\\-\\u4e00-\\u9fff'
const PATH_TOKEN_RE = new RegExp(
  '(?:' +
    // Windows absolute: C:\foo\bar
    `[A-Za-z]:[\\\\/][^\\s\`<>"'*${CJK_STOP}]+` +
    '|' +
    // POSIX absolute with at least two segments
    `\\/[^\\s\`<>"'*${CJK_STOP}/]+\\/[^\\s\`<>"'*${CJK_STOP}]+` +
    '|' +
    // Relative with separators: foo/bar, foo\bar\baz
    `(?:[${PATH_CHAR}]+[\\\\/]){1,}[${PATH_CHAR}]+(?![A-Za-z0-9_])` +
    '|' +
    // Bare filename with a dot extension (e.g. report.md, 数据.json)
    `[${PATH_CHAR}]+\\.[A-Za-z0-9]{1,8}(?![A-Za-z0-9_])` +
    ')',
  'g',
)

/**
 * Detect path candidates inside a pure RAW (unescaped, tag-free, sentinel-free)
 * text segment and escape every output piece exactly once.
 */
function transformPlainText(rawSeg, isInsideCode) {
  if (!rawSeg) return ''
  let out = ''
  let lastIdx = 0
  PATH_TOKEN_RE.lastIndex = 0
  let m
  while ((m = PATH_TOKEN_RE.exec(rawSeg)) !== null) {
    const token = m[0]
    const idx = m.index
    const prevCh = idx > 0 ? rawSeg[idx - 1] : ''
    // Skip protocol-relative //cdn... and segments sliced out of paths/identifiers/entities.
    if (prevCh === '/' || prevCh === '\\') continue
    if (token.startsWith('/')) {
      if (prevCh === ':' && rawSeg[idx + 1] === '/') continue
      if (/[A-Za-z0-9_.\-]/.test(prevCh)) continue
    } else if (!/^[A-Za-z]:[\\/]/.test(token)) {
      if (/[A-Za-z0-9_.\-&:]/.test(prevCh)) continue
    }
    const cleaned = trimTrailingPunct(token)
    if (!cleaned) continue
    // Skip bare JS/Python method calls like res.json(), obj.log().
    if (!/[\\/]/.test(cleaned) && rawSeg[idx + cleaned.length] === '(') continue
    if (/:\/\//.test(cleaned)) continue
    if (!looksLikePath(cleaned)) continue
    // Inside inline code, avoid chipifying path slices of a preceding URL.
    const before = rawSeg.slice(Math.max(0, idx - 120), idx)
    if (/https?:\/\/[^\s<>"'`]*$/i.test(before)) continue

    out += escapeHtml(rawSeg.slice(lastIdx, idx))
    out += makePathCandidate(token, isInsideCode)
    lastIdx = idx + token.length
  }
  out += escapeHtml(rawSeg.slice(lastIdx))
  return out
}

/**
 * Allowlist URL schemes for images embedded in chat output.
 *
 * Inline images come from AI/MCP responses, which we treat as untrusted.
 * HTTPS, raster ``data:image/{png,jpeg,gif,webp,bmp,x-ms-bmp};``, loopback HTTP, and remote
 * HTTP (rendered with ``referrerpolicy="no-referrer"`` for MCP compatibility)
 * are allowed. ``javascript:``, ``vbscript:``, ``file:``, ``data:image/svg+xml``,
 * and all other ``data:`` URLs are rejected.
 */
function sanitizeImgUrl(rawUrl) {
  const url = String(rawUrl || '').trim()
  if (!url || url.length > 4096) return ''
  if (/[\u0000\r\n]/.test(url)) return ''
  const lower = url.toLowerCase()
  if (lower.startsWith('javascript:') || lower.startsWith('vbscript:') || lower.startsWith('file:')) return ''
  if (lower.startsWith('data:')) {
    return /^data:image\/(png|jpe?g|gif|webp|bmp|x-ms-bmp);/i.test(url) ? url : ''
  }
  if (lower.startsWith('https://')) return url
  if (lower.startsWith('http://')) {
    if (/^http:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?\b/i.test(url)) return url
    return url
  }
  return ''
}

function isSafeDataImageUrl(content) {
  return /^data:image\/(png|jpe?g|gif|webp|bmp|x-ms-bmp);/i.test(String(content || '').trim())
}

function isLocalImageRef(url) {
  const s = String(url || '').trim().replace(/^"+|"+$/g, '').replace(/^'+|'+$/g, '')
  if (!s) return false
  const normalized = s.replace(/\\/g, '/')
  if (normalized.startsWith('//') || /^(?:[\\/]|%2f|%5c|%252f|%255c){2}/i.test(s)) return false
  if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(s) && !/^[A-Za-z]:[\\/]/.test(s)) return false
  const clean = normalized.split(/[?#]/, 1)[0]
  if (/\.svg$/i.test(clean)) return false
  if (/\.(png|jpe?g|gif|webp|bmp)$/i.test(clean)) return true
  if (/(?:^|\/)_(?:images|attachments|video|audio)\//i.test(clean)) return true
  return looksLikePath(s)
}

function renderMdImage(altRaw, urlRaw, titleRaw = '') {
  const alt = String(altRaw || '').trim()
  const url = String(urlRaw || '').trim()
  const title = String(titleRaw || '').trim()
  const safe = sanitizeImgUrl(url)
  const altAttr = escapeHtml(alt)
  const titleAttr = title ? ` title="${escapeHtml(title)}"` : ''
  if (safe) {
    return `<img class="md-image" src="${escapeHtml(safe)}" alt="${altAttr}"${titleAttr} loading="lazy" referrerpolicy="no-referrer">`
  }
  if (isLocalImageRef(url)) {
    return `<img class="md-image md-image-pending" data-path="${escapeHtml(url)}" alt="${altAttr}"${titleAttr} loading="lazy">`
  }
  return `<span class="md-image-ph" role="img" aria-label="${altAttr || 'image'}"${titleAttr}></span>`
}

/**
 * Allowlist URL schemes for inline links. Stricter than images since links
 * are navigations, not just resource loads.
 */
function sanitizeLinkUrl(rawUrl) {
  const url = String(rawUrl || '').trim()
  if (!url || url.length > 4096) return ''
  if (/[\u0000\r\n]/.test(url)) return ''
  const lower = url.toLowerCase()
  if (lower.startsWith('https://') || lower.startsWith('http://') || lower.startsWith('mailto:')) return url
  return ''
}

function makeSentinel(raw) {
  let openCh = '\uE000'
  let closeCh = '\uE001'
  let nonce = 'MDX'
  if (raw.includes(openCh) || raw.includes(closeCh)) {
    let found = false
    for (let cp = 0xE002; cp <= 0xF8FD; cp += 2) {
      const a = String.fromCharCode(cp)
      const b = String.fromCharCode(cp + 1)
      if (!raw.includes(a) && !raw.includes(b)) {
        openCh = a
        closeCh = b
        found = true
        break
      }
    }
    if (!found) {
      // All BMP PUA pairs appear in raw; pick a random nonce so empty-stash
      // replacements cannot deterministically forge a pass-1 sentinel token.
      let rand = Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2)
      while (raw.includes(`${openCh}MDX${rand}`) || raw.includes(`MDX${rand}${closeCh}`)) {
        rand += Math.random().toString(36).slice(2)
      }
      nonce = `MDX${rand}`
    }
  }
  while (raw.includes(`${openCh}${nonce}`) || raw.includes(`${nonce}${closeCh}`)) {
    nonce += 'X'
  }
  const open = `${openCh}${nonce}`
  const close = `${nonce}${closeCh}`
  const re = new RegExp(`${open}(\\d+)${close}`, 'g')
  const partRe = new RegExp(`(${open}\\d+${close})`, 'g')
  return { open, close, re, partRe }
}

function splitBySentinel(str, sentinel) {
  const out = []
  const chunks = String(str || '').split(sentinel.partRe)
  for (const chunk of chunks) {
    if (!chunk) continue
    const isSentinel = chunk.startsWith(sentinel.open) && chunk.endsWith(sentinel.close)
    out.push({ isSentinel, text: chunk })
  }
  return out
}

const MD_ESCAPABLE_RE = /[\\`*[\]_~]/

/**
 * Parse inline code spans (single and multi-backtick) and backslash escapes on
 * raw text BEFORE links/images/emphasis/autolink/paths.
 */
function parseCodeAndEscapes(src, pushStash) {
  let out = ''
  let i = 0
  while (i < src.length) {
    const ch = src[i]
    if (ch === '`') {
      let tickLen = 1
      while (i + tickLen < src.length && src[i + tickLen] === '`') tickLen += 1
      let closeIdx = -1
      let j = i + tickLen
      while (j < src.length) {
        if (src[j] === '`') {
          let run = 1
          while (j + run < src.length && src[j + run] === '`') run += 1
          if (run === tickLen) {
            closeIdx = j
            break
          }
          j += run
          continue
        }
        j += 1
      }
      if (closeIdx !== -1) {
        let inner = src.slice(i + tickLen, closeIdx)
        if (inner.length >= 2 && inner.startsWith(' ') && inner.endsWith(' ') && /[^ ]/.test(inner)) {
          inner = inner.slice(1, -1)
        }
        const transformed = transformPlainText(inner, true)
        out += pushStash(`<code>${transformed}</code>`, inner)
        i = closeIdx + tickLen
        continue
      }
      out += '`'.repeat(tickLen)
      i += tickLen
      continue
    }
    if (ch === '\\' && i + 1 < src.length && MD_ESCAPABLE_RE.test(src[i + 1])) {
      const lit = src[i + 1]
      out += pushStash(escapeHtml(lit), lit)
      i += 2
      continue
    }
    out += ch
    i += 1
  }
  return out
}

const MAX_BRACKET_LABEL_SCAN = 2048

function readBracketLabel(src, openIdx) {
  let depth = 0
  const limit = Math.min(src.length, openIdx + MAX_BRACKET_LABEL_SCAN)
  for (let i = openIdx; i < limit; i += 1) {
    const ch = src[i]
    if (ch === '\n') return null
    if (ch === '[') depth += 1
    else if (ch === ']') {
      depth -= 1
      if (depth === 0) {
        return { label: src.slice(openIdx + 1, i), endIdx: i }
      }
    }
    if (depth > limit - 1 - i) return null
  }
  return null
}

function readLinkDest(src, openParenIdx) {
  let i = openParenIdx + 1
  while (i < src.length && (src[i] === ' ' || src[i] === '\t')) i += 1
  if (i >= src.length) return null

  let url = ''
  if (src[i] === '<') {
    const closeAngle = src.indexOf('>', i + 1)
    if (closeAngle === -1) return null
    const candidate = src.slice(i + 1, closeAngle)
    if (/[\r\n]/.test(candidate)) return null
    url = candidate
    i = closeAngle + 1
  } else {
    let parenDepth = 0
    const start = i
    while (i < src.length) {
      const ch = src[i]
      if (ch === '(') {
        parenDepth += 1
        i += 1
        continue
      }
      if (ch === ')') {
        if (parenDepth === 0) break
        parenDepth -= 1
        i += 1
        continue
      }
      if (/\s/.test(ch)) break
      i += 1
    }
    url = src.slice(start, i)
  }

  while (i < src.length && (src[i] === ' ' || src[i] === '\t')) i += 1

  let title = ''
  if (i < src.length && (src[i] === '"' || src[i] === "'")) {
    const quote = src[i]
    i += 1
    while (i < src.length && src[i] !== quote) {
      if (src[i] === '\\' && i + 1 < src.length && (src[i + 1] === quote || src[i + 1] === '\\')) {
        title += src[i + 1]
        i += 2
        continue
      }
      if (src[i] === '\n') return null
      title += src[i]
      i += 1
    }
    if (i >= src.length || src[i] !== quote) return null
    i += 1
    while (i < src.length && (src[i] === ' ' || src[i] === '\t')) i += 1
  }

  if (i >= src.length || src[i] !== ')') return null
  return { url, title, endIdx: i }
}

function parseLinksAndImages(src, pushStash, plainTextOf, renderLabel) {
  let out = ''
  let i = 0
  let nextCloseBracket = src.indexOf(']')
  while (i < src.length) {
    const isImg = src[i] === '!' && src[i + 1] === '['
    if (isImg || src[i] === '[') {
      const bracketStart = isImg ? i + 1 : i
      if (nextCloseBracket !== -1 && nextCloseBracket < bracketStart) {
        nextCloseBracket = src.indexOf(']', bracketStart)
      }
      if (nextCloseBracket === -1) {
        out += src.slice(i)
        break
      }
      const labelPart = nextCloseBracket - bracketStart <= MAX_BRACKET_LABEL_SCAN
        ? readBracketLabel(src, bracketStart)
        : null
      if (labelPart && src[labelPart.endIdx + 1] === '(') {
        const dest = readLinkDest(src, labelPart.endIdx + 1)
        if (dest) {
          const rawUrl = plainTextOf(dest.url).trim()
          const rawTitle = plainTextOf(dest.title).trim()
          if (isImg) {
            const altText = plainTextOf(labelPart.label)
            out += pushStash(renderMdImage(altText, rawUrl, rawTitle), altText)
          } else {
            const labelHtml = renderLabel(labelPart.label)
            const labelPlain = plainTextOf(labelPart.label)
            const safe = sanitizeLinkUrl(rawUrl)
            if (!safe) {
              out += pushStash(labelHtml, labelPlain)
            } else {
              const titleAttr = rawTitle ? ` title="${escapeHtml(rawTitle)}"` : ''
              out += pushStash(
                `<a class="md-link" data-href="${escapeHtml(safe)}" href="${escapeHtml(safe)}"${titleAttr} rel="noopener noreferrer">${labelHtml}</a>`,
                labelPlain,
              )
            }
          }
          i = dest.endIdx + 1
          continue
        }
      }
    }
    out += src[i]
    i += 1
  }
  return out
}

const isAsciiAlnum = (c) => /[A-Za-z0-9]/.test(c)
const isUnderscoreBlocked = (c) => /[A-Za-z0-9_./=?&:\-]/.test(c)

// CommonMark-inspired delimiter stack for `*`, `_`, and `~~`.
// Tighter flanking guards keep `*/v1/*`, `/* comment */`, `*.py 和 *.js`,
// `a * b * c`, and `2*3*4 = 24` literal while supporting nested `***both***`
// and `**a *b* c**`.
function applyEmphasis(input, sentinel, pushStash) {
  const parts = splitBySentinel(input, sentinel)
  const tokens = []

  const charBefore = (pi, si) => {
    if (si > 0) return parts[pi].text[si - 1]
    if (pi > 0 && parts[pi - 1].isSentinel) return '\uE001'
    return ''
  }
  const charAfter = (pi, si) => {
    if (si < parts[pi].text.length) return parts[pi].text[si]
    if (pi + 1 < parts.length && parts[pi + 1].isSentinel) return '\uE000'
    return ''
  }

  for (let pi = 0; pi < parts.length; pi += 1) {
    const part = parts[pi]
    if (part.isSentinel) {
      tokens.push({ type: 'sentinel', val: part.text })
      continue
    }
    const s = part.text
    let buf = ''
    let i = 0
    while (i < s.length) {
      const ch = s[i]
      if (ch === '*' || ch === '_' || ch === '~') {
        let len = 1
        while (i + len < s.length && s[i + len] === ch) len += 1
        if (ch === '~' && len !== 2) {
          buf += ch.repeat(len)
          i += len
          continue
        }
        if (buf) {
          tokens.push({ type: 'text', val: buf })
          buf = ''
        }
        const prev = charBefore(pi, i)
        const next = charAfter(pi, i + len)
        let canOpen = false
        let canClose = false
        if (ch === '~') {
          canOpen = Boolean(next) && !/\s/.test(next) && next !== '~'
          canClose = Boolean(prev) && !/\s/.test(prev) && prev !== '~'
        } else if (ch === '_') {
          canOpen = Boolean(next) && !/\s/.test(next) && !isUnderscoreBlocked(prev)
          canClose = Boolean(prev) && !/\s/.test(prev) && !isUnderscoreBlocked(next)
        } else if (len === 1) {
          canOpen = Boolean(next) && !/\s/.test(next) && next !== '/' && next !== '\\' && next !== '.' && !isAsciiAlnum(prev)
          canClose = Boolean(prev) && !/\s/.test(prev) && prev !== '/' && prev !== '\\' && !isAsciiAlnum(next)
        } else {
          const intraword = isAsciiAlnum(prev) && isAsciiAlnum(next)
          canOpen = Boolean(next) && !/\s/.test(next) && next !== '/' && next !== '\\' && !intraword
          canClose = Boolean(prev) && !/\s/.test(prev) && prev !== '/' && prev !== '\\' && !intraword
        }
        tokens.push({
          type: 'delim',
          ch,
          count: len,
          canOpen,
          canClose,
          openTags: [],
          closeTags: [],
        })
        i += len
        continue
      }
      buf += ch
      i += 1
    }
    if (buf) tokens.push({ type: 'text', val: buf })
  }

  for (let c = 0; c < tokens.length; c += 1) {
    const closer = tokens[c]
    if (closer.type !== 'delim' || !closer.canClose || closer.count <= 0) continue
    for (let o = c - 1; o >= 0; o -= 1) {
      const opener = tokens[o]
      if (opener.type !== 'delim' || !opener.canOpen || opener.count <= 0 || opener.ch !== closer.ch) {
        continue
      }
      if (closer.ch === '~' && (opener.count !== 2 || closer.count !== 2)) continue
      while (opener.count > 0 && closer.count > 0) {
        let useCount = 1
        let openTag = '<em>'
        let closeTag = '</em>'
        if (closer.ch === '~') {
          useCount = 2
          openTag = '<del>'
          closeTag = '</del>'
        } else if (opener.count >= 2 && closer.count >= 2) {
          useCount = 2
          openTag = '<strong>'
          closeTag = '</strong>'
        }
        opener.count -= useCount
        closer.count -= useCount
        opener.openTags.unshift(pushStash(openTag, ''))
        closer.closeTags.push(pushStash(closeTag, ''))
      }
      // Prevent crossing tags with any unmatched delimiter trapped between opener and closer.
      for (let k = o + 1; k < c; k += 1) {
        if (tokens[k].type === 'delim' && tokens[k].count > 0 && tokens[k].ch !== closer.ch) {
          tokens[k].canOpen = false
        }
      }
      if (closer.count <= 0) break
    }
  }

  return tokens.map((tok) => {
    if (tok.type === 'text' || tok.type === 'sentinel') return tok.val
    return tok.closeTags.join('') + tok.ch.repeat(tok.count) + tok.openTags.join('')
  }).join('')
}

const PLACEHOLDER_RE = /(^|[\s([{"'“‘（【「『，。；：！？、])\[(?:image|img|media)\](?=$|[\s)\]}"'”’）】」』.,;!?，。；：！？、])/gi

function applyPlaceholders(input, sentinel, pushStash) {
  return splitBySentinel(input, sentinel).map((part) => {
    if (part.isSentinel) return part.text
    return part.text.replace(
      PLACEHOLDER_RE,
      (_m, pre) => pre + pushStash('<span class="md-image-ph" role="img" aria-label="image"></span>', ''),
    )
  }).join('')
}

/**
 * Peel sentence-ending punctuation off a bare URL match.
 * Keep balanced ()/[]/{} and trailing HTML-entity semicolons intact.
 */
function peelUrlTrailing(raw) {
  let url = String(raw || '')
  let trailing = ''
  while (url.length > 10) {
    const ch = url[url.length - 1]
    if (ch === ';' && /&(?:#\d+|#x[0-9a-f]+|[a-z]{2,8});$/i.test(url)) {
      break
    }
    if (/[.,;:!?'"*»」』】》）。，；：！？、]/.test(ch)) {
      trailing = ch + trailing
      url = url.slice(0, -1)
      continue
    }
    if (ch === ')' || ch === ']' || ch === '}') {
      const open = ch === ')' ? '(' : ch === ']' ? '[' : '{'
      const body = url.slice(0, -1)
      const opens = (body.match(new RegExp(`\\${open}`, 'g')) || []).length
      const closes = (url.match(new RegExp(`\\${ch}`, 'g')) || []).length
      if (closes > opens) {
        trailing = ch + trailing
        url = body
        continue
      }
    }
    break
  }
  return { url, trailing }
}

// Allow `_` inside URLs; stop at whitespace, quotes, `*`, and CJK punctuation/brackets.
const BARE_URL_RE = /https?:\/\/[^\s<>"'`*（）【】「」『』《》，。；：！？、]+/gi

function autolinkBareUrls(input, sentinel, pushStash) {
  return splitBySentinel(input, sentinel).map((part) => {
    if (part.isSentinel) return part.text
    return part.text.replace(BARE_URL_RE, (raw) => {
      const { url, trailing } = peelUrlTrailing(raw)
      const safe = sanitizeLinkUrl(url)
      if (!safe) return raw
      const safeAttr = escapeHtml(safe)
      return pushStash(
        `<a class="md-link" data-href="${safeAttr}" href="${safeAttr}" rel="noopener noreferrer">${escapeHtml(url)}</a>`,
        url,
      ) + trailing
    })
  }).join('')
}

function inlineMd(s) {
  const raw = String(s ?? '')
  if (!raw) return ''
  const sentinel = makeSentinel(raw)
  const stash = []
  const pushStash = (html, text = '') => {
    const token = `${sentinel.open}${stash.length}${sentinel.close}`
    stash.push({ html, text })
    return token
  }
  const plainTextOf = (str) => splitBySentinel(str, sentinel)
    .map((part) => (part.isSentinel ? (stash[Number(part.text.slice(sentinel.open.length, -sentinel.close.length))]?.text ?? '') : part.text))
    .join('')
  const escapePlainSegments = (str) => splitBySentinel(str, sentinel)
    .map((part) => (part.isSentinel ? part.text : escapeHtml(part.text)))
    .join('')
  const restoreStash = (str) => {
    let out = str
    for (let pass = 0; pass < 8; pass += 1) {
      sentinel.re.lastIndex = 0
      if (!sentinel.re.test(out)) break
      sentinel.re.lastIndex = 0
      out = out.replace(sentinel.re, (_m, idx) => stash[Number(idx)]?.html ?? '')
    }
    return out
  }

  // 1. Inline code spans and backslash escapes BEFORE media/links/emphasis/autolink/paths.
  const withCode = parseCodeAndEscapes(raw, pushStash)
  // 2. Images and links (stashed before emphasis/autolink/path detection).
  const withMedia = parseLinksAndImages(
    withCode,
    pushStash,
    plainTextOf,
    (label) => restoreStash(escapePlainSegments(applyEmphasis(label, sentinel, pushStash))),
  )
  // 3. Emphasis and strikethrough (HTML tags are stashed so plain segments remain 100% raw text).
  const withEmphasis = applyEmphasis(withMedia, sentinel, pushStash)
  // 4. Standalone [image]/[img]/[media] leftovers.
  const withPlaceholders = applyPlaceholders(withEmphasis, sentinel, pushStash)
  // 5. Bare http(s) autolinks before path detection.
  const withAutolink = autolinkBareUrls(withPlaceholders, sentinel, pushStash)
  // 6. Path candidate detection on pure raw text segments, escaping each piece exactly once.
  const transformed = splitBySentinel(withAutolink, sentinel)
    .map((part) => (part.isSentinel ? part.text : transformPlainText(part.text, false)))
    .join('')

  return restoreStash(transformed)
}

function parseTableAlign(sepLine) {
  const trimmed = String(sepLine || '').trim()
  if (!trimmed || !trimmed.includes('-')) return null
  const hasPipe = trimmed.includes('|')
  if (!hasPipe) return null
  let stripped = trimmed
  if (stripped.startsWith('|')) stripped = stripped.slice(1)
  if (stripped.endsWith('|')) stripped = stripped.slice(0, -1)
  if (!stripped) return null
  const parts = stripped.split('|')
  const aligns = []
  for (const part of parts) {
    const cell = part.trim()
    if (!/^:?-{1,}:?$/.test(cell)) return null
    if (cell.startsWith(':') && cell.endsWith(':')) aligns.push('center')
    else if (cell.endsWith(':')) aligns.push('right')
    else if (cell.startsWith(':')) aligns.push('left')
    else aligns.push('')
  }
  return aligns.length ? aligns : null
}

function splitTableCells(row) {
  let s = String(row || '').trim()
  if (s.startsWith('|')) s = s.slice(1)
  if (s.endsWith('|')) {
    let bs = 0
    for (let k = s.length - 2; k >= 0 && s[k] === '\\'; k -= 1) bs += 1
    if (bs % 2 === 0) s = s.slice(0, -1)
  }
  const cells = []
  let cur = ''
  let i = 0
  let inTicks = 0
  while (i < s.length) {
    const ch = s[i]
    if (ch === '`') {
      let run = 1
      while (i + run < s.length && s[i + run] === '`') run += 1
      if (inTicks === 0) inTicks = run
      else if (inTicks === run) inTicks = 0
      cur += '`'.repeat(run)
      i += run
      continue
    }
    if (ch === '\\' && i + 1 < s.length && s[i + 1] === '|') {
      cur += '|'
      i += 2
      continue
    }
    if (ch === '\\' && i + 1 < s.length && s[i + 1] === '\\') {
      cur += '\\\\'
      i += 2
      continue
    }
    if (ch === '|' && inTicks === 0) {
      cells.push(cur.trim())
      cur = ''
      i += 1
      continue
    }
    cur += ch
    i += 1
  }
  cells.push(cur.trim())
  return cells
}

function scanUnescapedPipesOutsideCode(line) {
  let inTicks = 0
  let i = 0
  let hasPipe = false
  let hasDoublePipe = false
  while (i < line.length) {
    const ch = line[i]
    if (ch === '`') {
      let run = 1
      while (i + run < line.length && line[i + run] === '`') run += 1
      if (inTicks === 0) inTicks = run
      else if (inTicks === run) inTicks = 0
      i += run
      continue
    }
    if (ch === '\\' && i + 1 < line.length) {
      if (inTicks === 0 || line[i + 1] === '|') {
        i += 2
        continue
      }
    }
    if (ch === '|' && inTicks === 0) {
      hasPipe = true
      if (line[i + 1] === '|') hasDoublePipe = true
    }
    i += 1
  }
  return { hasPipe, hasDoublePipe }
}

function hasUnescapedPipeOutsideCode(line) {
  return scanUnescapedPipesOutsideCode(line).hasPipe
}

function isHorizontalRule(line) {
  return /^\s{0,3}(?:(\*\s*){3,}|(-\s*){3,}|(_\s*){3,})$/.test(line)
}

function isFenceOpen(line) {
  const m = String(line || '').match(/^\s{0,3}(`{3,}|~{3,})(.*)$/)
  if (!m) return null
  const fenceChar = m[1][0]
  const fenceLen = m[1].length
  const info = m[2] || ''
  if (fenceChar === '`' && info.includes('`')) return null
  const lang = info.trim().split(/\s+/, 1)[0] || ''
  return { fenceChar, fenceLen, lang }
}

function isFenceClose(line, fenceChar, fenceLen) {
  const m = String(line || '').match(/^\s{0,3}(`{3,}|~{3,})\s*$/)
  if (!m) return false
  return m[1][0] === fenceChar && m[1].length >= fenceLen
}

function isTableBodyLine(line, colCount, outerPiped) {
  const trimmed = String(line || '').trim()
  if (!trimmed) return false
  if (isFenceOpen(line)) return false
  if (/^\s{0,3}#{1,6}\s+/.test(line)) return false
  if (/^\s{0,3}>\s?/.test(line)) return false
  if (isHorizontalRule(line)) return false
  if (/^\s*(?:[-*+]|\d{1,9}\.)\s+/.test(line)) return false
  const { hasPipe, hasDoublePipe } = scanUnescapedPipesOutsideCode(trimmed)
  if (!hasPipe) return false
  if (outerPiped) {
    return trimmed.startsWith('|')
  }
  if (colCount === 1) return trimmed.startsWith('|')
  if (hasDoublePipe && !trimmed.startsWith('|')) return false
  return splitTableCells(trimmed).length >= 2
}

const EXPAND_ICON_SVG = '<svg class="md-expand-icon" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" focusable="false"><path d="M9.25 2.5h4.25V6.75M6.75 13.5H2.5V9.25M13.5 2.5l-4.2 4.2M2.5 13.5l4.2-4.2" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>'
const COPY_IMAGE_ICON_SVG = '<svg class="md-copy-image-icon" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" focusable="false"><rect x="2.25" y="3.25" width="11.5" height="9.5" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.35"/><circle cx="5.6" cy="6.35" r="1.05" fill="currentColor"/><path d="M3.4 11.15l3.05-3.05 1.85 1.85 2.15-2.45 2.15 3.65" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>'
const CHECK_ICON_SVG = '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" focusable="false"><path d="M3.4 8.3l3.05 3.05 6.15-6.3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>'

function renderExpandBtn(kind) {
  const label = escapeHtml(t('assistant.expandView'))
  return `<button type="button" class="md-table-btn md-expand-btn" data-expand="${kind}" title="${label}" aria-label="${label}">${EXPAND_ICON_SVG}</button>`
}

function renderCopyImageBtn() {
  const label = escapeHtml(t('assistant.copyTableImage'))
  return `<button type="button" class="md-table-btn md-copy-image-btn" data-copy-table-image title="${label}" aria-label="${label}">${COPY_IMAGE_ICON_SVG}</button>`
}

function renderTable(lines, start) {
  const header = lines[start]
  const sep = lines[start + 1]
  if (!header || !sep || !hasUnescapedPipeOutsideCode(header)) return null
  const aligns = parseTableAlign(sep)
  if (!aligns) return null
  const headRaw = splitTableCells(header)
  if (headRaw.length !== aligns.length) return null
  const headerTrim = header.trim()
  const outerPiped = headerTrim.startsWith('|') && headerTrim.endsWith('|')
  if (headRaw.length === 1 && !headerTrim.startsWith('|')) return null

  const colCount = headRaw.length
  const bodyRows = []
  let i = start + 2
  while (i < lines.length && isTableBodyLine(lines[i], colCount, outerPiped)) {
    const raw = splitTableCells(lines[i])
    const norm = raw.slice(0, colCount)
    while (norm.length < colCount) norm.push('')
    bodyRows.push(norm)
    i += 1
  }
  const alignAttr = (idx) => (aligns[idx] ? ` style="text-align:${aligns[idx]}"` : '')
  const thead = `<tr>${headRaw.map((c, idx) => `<th${alignAttr(idx)}>${inlineMd(c)}</th>`).join('')}</tr>`
  const tbody = bodyRows
    .map((row) => `<tr>${row.map((c, idx) => `<td${alignAttr(idx)}>${inlineMd(c)}</td>`).join('')}</tr>`)
    .join('')
  return {
    html: `<div class="md-table-frame"><div class="md-table-actions">${renderCopyImageBtn()}${renderExpandBtn('table')}</div><div class="md-table-scroll"><table><thead>${thead}</thead><tbody>${tbody}</tbody></table></div></div>`,
    next: i,
  }
}

function renderCodeBlock(code, lang = '') {
  const cleanLang = String(lang || '').trim()
  const safeLang = escapeHtml(cleanLang)
  const langAttr = cleanLang ? ` data-lang="${safeLang}"` : ''
  const langBadge = cleanLang ? `<span class="code-lang">${safeLang}</span>` : ''
  return `<div class="code-wrap"${langAttr}>${langBadge}<button class="copy-code" type="button">${escapeHtml(t('common.copy'))}</button><pre><code>${escapeHtml(code)}</code></pre></div>`
}

const MAX_BLOCKQUOTE_DEPTH = 16

function renderMarkdownBlocks(text, { allowMindmap = true, keyPrefix = '', depth = 0 } = {}) {
  const lines = String(text || '').split(/\r?\n/)
  const blocks = []
  const htmlBuf = []
  let htmlStartLine = 0
  let inCode = false
  let fenceChar = ''
  let fenceLen = 0
  let code = []
  let codeLang = ''
  let codeStartLine = 0
  const listStack = []
  let paraBuf = []
  let paraStartLine = 0

  const pushHtml = (s, lineIdx = 0) => {
    if (!htmlBuf.length) htmlStartLine = lineIdx
    htmlBuf.push(s)
  }
  const flushHtml = () => {
    if (htmlBuf.length) {
      blocks.push({
        type: 'html',
        key: `${keyPrefix}h:${htmlStartLine}`,
        html: htmlBuf.join(''),
      })
      htmlBuf.length = 0
    }
  }
  const flushPara = () => {
    if (paraBuf.length) {
      pushHtml(`<p>${paraBuf.map((l) => inlineMd(l)).join('<br>')}</p>`, paraStartLine)
      paraBuf = []
    }
  }
  const closeListsTo = (minIndent = -1) => {
    while (listStack.length && listStack[listStack.length - 1].indent > minIndent) {
      const top = listStack.pop()
      if (top.liOpen) pushHtml('</li>')
      pushHtml(`</${top.tag}>`)
    }
  }
  const closeAllLists = () => closeListsTo(-1)

  const emitFence = (body, lang, startLine) => {
    if (allowMindmap && isMindmapSource(lang, body)) {
      const tree = parseMindmap(body, lang)
      if (tree && String(tree.text || '').trim()) {
        flushHtml()
        blocks.push({ type: 'mindmap', key: `${keyPrefix}m:${startLine}`, tree })
        return
      }
    }
    pushHtml(renderCodeBlock(body, lang), startLine)
  }

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]
    if (inCode) {
      if (isFenceClose(line, fenceChar, fenceLen)) {
        emitFence(code.join('\n'), codeLang, codeStartLine)
        code = []
        inCode = false
        fenceChar = ''
        fenceLen = 0
        codeLang = ''
      } else {
        code.push(line)
      }
      continue
    }

    const fence = isFenceOpen(line)
    if (fence) {
      flushPara()
      closeAllLists()
      inCode = true
      fenceChar = fence.fenceChar
      fenceLen = fence.fenceLen
      codeLang = fence.lang
      codeStartLine = i
      continue
    }

    const table = renderTable(lines, i)
    if (table) {
      flushPara()
      closeAllLists()
      pushHtml(table.html, i)
      i = table.next - 1
      continue
    }

    if (!line.trim()) {
      flushPara()
      closeAllLists()
      continue
    }

    if (isHorizontalRule(line)) {
      flushPara()
      closeAllLists()
      pushHtml('<hr>', i)
      continue
    }

    const h = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*$/)
    if (h) {
      flushPara()
      closeAllLists()
      const level = h[1].length
      const headingText = h[2].replace(/\s+#+\s*$/, '')
      pushHtml(`<h${level}>${inlineMd(headingText)}</h${level}>`, i)
      continue
    }

    const bq = depth < MAX_BLOCKQUOTE_DEPTH ? line.match(/^\s{0,3}>\s?(.*)$/) : null
    if (bq) {
      flushPara()
      closeAllLists()
      const bqLines = [bq[1]]
      while (i + 1 < lines.length) {
        const nextBq = lines[i + 1].match(/^\s{0,3}>\s?(.*)$/)
        if (!nextBq) break
        bqLines.push(nextBq[1])
        i += 1
      }
      const inner = renderMarkdownBlocks(bqLines.join('\n'), {
        allowMindmap: false,
        keyPrefix: `${keyPrefix}q${i}:`,
        depth: depth + 1,
      })
        .map((b) => b.html)
        .join('')
      pushHtml(`<blockquote>${inner}</blockquote>`, i)
      continue
    }

    const ulMatch = line.match(/^(\s*)([-*+])\s+(.*)$/)
    const olMatch = !ulMatch ? line.match(/^(\s*)(\d{1,9})\.\s+(.*)$/) : null
    if (ulMatch || olMatch) {
      flushPara()
      const indent = (ulMatch ? ulMatch[1] : olMatch[1]).replace(/\t/g, '  ').length
      const tag = ulMatch ? 'ul' : 'ol'
      const startNum = olMatch ? Number(olMatch[2]) : 1
      const content = ulMatch ? ulMatch[3] : olMatch[3]

      closeListsTo(indent)
      let top = listStack[listStack.length - 1]
      if (!top || indent > top.indent) {
        const openTag = tag === 'ol' && startNum !== 1 ? `<ol start="${startNum}">` : `<${tag}>`
        pushHtml(openTag, i)
        top = { tag, indent, liOpen: false }
        listStack.push(top)
      } else if (top.tag !== tag) {
        if (top.liOpen) pushHtml('</li>')
        pushHtml(`</${top.tag}>`)
        listStack.pop()
        const openTag = tag === 'ol' && startNum !== 1 ? `<ol start="${startNum}">` : `<${tag}>`
        pushHtml(openTag, i)
        top = { tag, indent, liOpen: false }
        listStack.push(top)
      } else if (top.liOpen) {
        pushHtml('</li>')
      }

      const task = tag === 'ul' ? content.match(/^\[([ xX])\]\s+(.*)$/) : null
      if (task) {
        const checked = task[1].toLowerCase() === 'x'
        pushHtml(`<li class="task-item"><input type="checkbox" disabled${checked ? ' checked' : ''}><span>${inlineMd(task[2])}</span>`, i)
      } else {
        pushHtml(`<li>${inlineMd(content)}`, i)
      }
      top.liOpen = true
      continue
    }

    closeAllLists()
    if (!paraBuf.length) paraStartLine = i
    paraBuf.push(line)
  }

  flushPara()
  closeAllLists()
  if (inCode) emitFence(code.join('\n'), codeLang, codeStartLine)
  flushHtml()
  return blocks
}

const blocks = computed(() => {
  void i18n.locale
  return renderMarkdownBlocks(props.text)
})

const expand = ref(null)
const expandShellRef = ref(null)
const expandCloseRef = ref(null)
const expandTableRef = ref(null)
const expandMindmapRef = ref(null)
let expandTriggerEl = null
const lightboxCopyLabel = ref('')
let lightboxCopyTimer = null
let lightboxCopyBusy = false

const rootEl = ref(null)
// `${sessionId}\0${path}` → { exists: boolean, isDir: boolean, resolved?: string | null }
const existsCache = new Map()
let probeQueue = []
let probeTimer = null
const btnTimers = new WeakMap()
const btnOrigState = new WeakMap()
const activeTimers = new Set()
let isUnmounted = false

function trackTimer(fn, ms) {
  const id = setTimeout(() => {
    activeTimers.delete(id)
    fn()
  }, ms)
  activeTimers.add(id)
  return id
}

function clearTrackedTimer(id) {
  if (!id) return
  clearTimeout(id)
  activeTimers.delete(id)
}

function cacheKey(path, sid = props.sessionId || '') {
  return `${sid}\0${path}`
}

function getScanRoots() {
  return [rootEl.value, expandTableRef.value].filter(Boolean)
}

function upgradeCandidate(node, info) {
  if (!node) return
  const path = node.dataset.path || ''
  node.classList.remove('path-candidate')
  node.classList.add('path-chip')
  node.classList.toggle('is-dir', Boolean(info && info.isDir))
  node.dataset.state = 'ok'
  node.textContent = pathDisplayName(path) || path
  node.setAttribute('role', 'button')
  node.setAttribute('tabindex', '0')
  if (info && info.resolved) {
    node.dataset.resolved = info.resolved
    node.setAttribute('title', info.resolved)
  } else {
    node.setAttribute('title', path)
  }
}

function downgradeCandidate(node) {
  if (!node) return
  const path = node.dataset.path || ''
  const textNode = document.createTextNode(path)
  node.replaceWith(textNode)
}

function markCandidateState(path, state) {
  const sel = `.path-candidate[data-path="${CSS.escape(path)}"]`
  for (const root of getScanRoots()) {
    root.querySelectorAll(sel).forEach((node) => {
      node.dataset.state = state
    })
  }
}

function applyExistsState(path, info) {
  const sel = `.path-candidate[data-path="${CSS.escape(path)}"], .path-chip[data-path="${CSS.escape(path)}"]`
  for (const root of getScanRoots()) {
    root.querySelectorAll(sel).forEach((node) => {
      if (info && info.exists) {
        upgradeCandidate(node, info)
      } else {
        downgradeCandidate(node)
      }
    })
  }
}

async function probeOne(path) {
  if (!path) return
  const sid = props.sessionId || ''
  const key = cacheKey(path, sid)
  if (existsCache.has(key)) {
    applyExistsState(path, existsCache.get(key))
    return
  }
  try {
    const res = await api.pathExists?.(path, sid || null)
    if ((props.sessionId || '') !== sid) return
    if (!res || res.ok === false) {
      markCandidateState(path, 'error')
      return
    }
    const info = {
      exists: res.exists === true,
      isDir: res.is_dir === true,
      resolved: res.resolved || null,
    }
    existsCache.set(key, info)
    applyExistsState(path, info)
  } catch {
    if ((props.sessionId || '') === sid) {
      markCandidateState(path, 'error')
    }
  }
}

function flushQueue() {
  probeTimer = null
  const batch = Array.from(new Set(probeQueue))
  probeQueue = []
  batch.forEach((p) => { probeOne(p) })
}

function schedule(path) {
  probeQueue.push(path)
  if (!probeTimer) {
    probeTimer = setTimeout(flushQueue, 60)
  }
}

function scanCandidates() {
  const roots = getScanRoots()
  if (!roots.length) return
  for (const root of roots) {
    const nodes = root.querySelectorAll('.path-candidate[data-state="probing"], .path-candidate[data-state="error"]')
    nodes.forEach((node) => {
      const p = node.dataset.path || ''
      if (p) schedule(p)
    })
    hydratePendingImages(root)
  }
}

async function hydratePendingImages(root = rootEl.value) {
  if (!root || isUnmounted) return
  const sid = props.sessionId || ''
  const nodes = root.querySelectorAll('img.md-image-pending[data-path]')
  for (const img of nodes) {
    if (isUnmounted || (props.sessionId || '') !== sid) return
    const path = img.dataset.path || ''
    if (!path || img.dataset.hydrating === '1' || img.dataset.hydrateFailed === '1' || img.getAttribute('src')) {
      continue
    }
    img.dataset.hydrating = '1'
    try {
      const r = await api.readMediaFile(path, sid || null, 0, 65536)
      if (isUnmounted || (props.sessionId || '') !== sid) {
        delete img.dataset.hydrating
        return
      }
      const content = String(r?.content || '')
      if (
        r?.ok
        && r.kind === 'image'
        && content
        && !/^data:image\/svg\+xml/i.test(content)
        && (isSafeDataImageUrl(content) || Boolean(sanitizeImgUrl(content)))
      ) {
        img.src = content
        img.classList.remove('md-image-pending')
        delete img.dataset.hydrating
        continue
      }
    } catch {
      if (isUnmounted || (props.sessionId || '') !== sid) {
        delete img.dataset.hydrating
        return
      }
      /* mark failed below so streaming ticks don't loop */
    }
    img.dataset.hydrateFailed = '1'
    img.classList.add('md-image-missing')
    delete img.dataset.hydrating
  }
}

async function onChipActivate(path) {
  if (!path) return
  const sid = props.sessionId || ''
  const key = cacheKey(path, sid)
  try {
    const res = await api.openUserPath(path, sid || null)
    if (res && res.ok === false && /^not found:/i.test(String(res.error || '').trim())) {
      existsCache.set(key, { exists: false, isDir: false, resolved: null })
      applyExistsState(path, { exists: false })
    }
  } catch {
    // Do not permanently poison cache on transient IPC errors.
  }
}

function openTableExpand(html) {
  expandTriggerEl = document.activeElement instanceof HTMLElement ? document.activeElement : null
  lightboxCopyLabel.value = ''
  expand.value = { kind: 'table', html }
  nextTick(() => {
    expandCloseRef.value?.focus?.()
    scanCandidates()
  })
}

function flashTableCopyBtn(btn, result) {
  if (!btn) return
  if (!btnOrigState.has(btn)) {
    btnOrigState.set(btn, {
      html: btn.innerHTML,
      title: btn.getAttribute('title') || t('assistant.copyTableImage'),
    })
  }
  const orig = btnOrigState.get(btn)
  const prevTimer = btnTimers.get(btn)
  if (prevTimer) clearTrackedTimer(prevTimer)

  const ok = result === 'copied' || result === 'downloaded'
  const label = result === 'copied'
    ? t('assistant.tableCopiedImage')
    : result === 'downloaded'
      ? t('assistant.tableDownloadedImage')
      : t('assistant.tableCopyImageFail')
  btn.setAttribute('title', label)
  btn.setAttribute('aria-label', label)
  btn.classList.toggle('is-fail', !ok)
  btn.classList.toggle('is-ok', ok)
  if (ok) btn.innerHTML = CHECK_ICON_SVG
  const timer = trackTimer(() => {
    btnTimers.delete(btn)
    btn.innerHTML = orig.html
    btn.setAttribute('title', orig.title)
    btn.setAttribute('aria-label', orig.title)
    btn.classList.remove('is-fail', 'is-ok')
  }, 1400)
  btnTimers.set(btn, timer)
}

async function copyTableNode(table, btn) {
  if (!table || btn?.dataset.busy === '1') return
  if (btn) btn.dataset.busy = '1'
  try {
    const result = await copyTableAsImage(table)
    flashTableCopyBtn(btn, result)
    return result
  } catch {
    flashTableCopyBtn(btn, 'fail')
    return 'fail'
  } finally {
    if (btn) delete btn.dataset.busy
  }
}

function applyLightboxCopyResult(result) {
  lightboxCopyLabel.value = result === 'copied'
    ? t('assistant.tableCopiedImage')
    : result === 'downloaded'
      ? t('assistant.tableDownloadedImage')
      : t('assistant.tableCopyImageFail')
  if (lightboxCopyTimer) clearTimeout(lightboxCopyTimer)
  lightboxCopyTimer = setTimeout(() => { lightboxCopyLabel.value = '' }, 1600)
}

async function copyExpandedView() {
  if (lightboxCopyBusy) return
  lightboxCopyBusy = true
  try {
    if (expand.value?.kind === 'table') {
      const table = expandTableRef.value?.querySelector('table')
      if (!table) throw new Error('no table')
      applyLightboxCopyResult(await copyTableAsImage(table))
      return
    }
    if (expand.value?.kind === 'mindmap') {
      applyLightboxCopyResult(await expandMindmapRef.value?.copyAsImage?.() || 'fail')
    }
  } catch {
    applyLightboxCopyResult('fail')
  } finally {
    lightboxCopyBusy = false
  }
}

function openMindmapExpand(tree) {
  expandTriggerEl = document.activeElement instanceof HTMLElement ? document.activeElement : null
  expand.value = { kind: 'mindmap', tree }
  nextTick(() => expandCloseRef.value?.focus?.())
}

function closeExpand() {
  const prev = expandTriggerEl
  expandTriggerEl = null
  expand.value = null
  lightboxCopyLabel.value = ''
  lightboxCopyBusy = false
  nextTick(() => {
    if (prev && prev.isConnected && typeof prev.focus === 'function') prev.focus()
  })
}

function onExpandKeydown(e) {
  if (!expand.value) return
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    closeExpand()
    return
  }
  if (e.key === 'Tab' && expandShellRef.value) {
    const focusables = Array.from(expandShellRef.value.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    )).filter(el => el.offsetParent !== null)
    if (!focusables.length) return
    const first = focusables[0]
    const last = focusables[focusables.length - 1]
    const active = document.activeElement
    if (e.shiftKey) {
      if (active === first || !expandShellRef.value.contains(active)) {
        e.preventDefault()
        last.focus()
      }
    } else if (active === last || !expandShellRef.value.contains(active)) {
      e.preventDefault()
      first.focus()
    }
  }
}

async function copyCodeFromButton(copyBtn) {
  if (!navigator.clipboard?.writeText) return
  const code = copyBtn.parentElement?.querySelector('code')?.textContent || ''
  try {
    await navigator.clipboard.writeText(code)
  } catch {
    return
  }
  if (!btnOrigState.has(copyBtn)) {
    btnOrigState.set(copyBtn, { text: copyBtn.textContent })
  }
  const orig = btnOrigState.get(copyBtn)
  const prevTimer = btnTimers.get(copyBtn)
  if (prevTimer) clearTrackedTimer(prevTimer)
  copyBtn.textContent = t('assistant.copiedShort')
  const timer = trackTimer(() => {
    btnTimers.delete(copyBtn)
    copyBtn.textContent = orig.text
  }, 1000)
  btnTimers.set(copyBtn, timer)
}

function onRootClick(e) {
  const copyImageBtn = e.target?.closest?.('[data-copy-table-image]')
  if (copyImageBtn) {
    e.preventDefault()
    e.stopPropagation()
    const table = copyImageBtn.closest('.md-table-frame')?.querySelector('table')
    if (table) copyTableNode(table, copyImageBtn)
    return
  }
  const expandBtn = e.target?.closest?.('.md-expand-btn')
  if (expandBtn) {
    e.preventDefault()
    e.stopPropagation()
    const table = expandBtn.closest('.md-table-frame')?.querySelector('table')
    if (table) openTableExpand(table.outerHTML)
    return
  }
  const copyBtn = e.target?.closest?.('.copy-code')
  if (copyBtn) {
    copyCodeFromButton(copyBtn)
    return
  }
  const link = e.target?.closest?.('.md-link')
  if (link) {
    e.preventDefault()
    e.stopPropagation()
    const href = link.dataset.href || link.getAttribute('href') || ''
    if (href) api.openExternalUrl?.(href)
    return
  }
  const img = e.target?.closest?.('.md-image')
  if (img) {
    e.preventDefault()
    e.stopPropagation()
    const src = img.getAttribute('src') || ''
    const path = img.dataset.path || ''
    const alt = img.getAttribute('alt') || ''
    if (src && !/^data:image\/svg\+xml/i.test(src)) {
      if (expand.value) closeExpand()
      mediaPreview.openUrl(src, {
        kind: 'image',
        name: alt || src,
        sessionId: props.sessionId,
      })
    } else if (path) {
      if (expand.value) closeExpand()
      mediaPreview.openFile(path, {
        name: alt || path,
        sessionId: props.sessionId,
      })
    }
    return
  }
  const chip = e.target?.closest?.('.path-chip')
  if (chip) {
    e.preventDefault()
    e.stopPropagation()
    const p = chip.dataset.path || ''
    if (!chip.classList.contains('is-dir') && isPreviewableMediaPath(p)) {
      if (expand.value) closeExpand()
      mediaPreview.openFile(p, { sessionId: props.sessionId })
    } else {
      onChipActivate(p)
    }
  }
}

function onRootKeydown(e) {
  if (e.key !== 'Enter' && e.key !== ' ') return
  const chip = e.target?.closest?.('.path-chip')
  if (!chip) return
  e.preventDefault()
  const p = chip.dataset.path || ''
  if (!chip.classList.contains('is-dir') && isPreviewableMediaPath(p)) {
    if (expand.value) closeExpand()
    mediaPreview.openFile(p, { sessionId: props.sessionId })
  } else {
    onChipActivate(p)
  }
}

watch(blocks, () => { nextTick(scanCandidates) })

watch(() => props.sessionId, () => {
  probeQueue = []
  if (probeTimer) {
    clearTimeout(probeTimer)
    probeTimer = null
  }
  nextTick(scanCandidates)
})

watch(expand, (val) => {
  if (val) {
    window.addEventListener('keydown', onExpandKeydown, true)
  } else {
    window.removeEventListener('keydown', onExpandKeydown, true)
  }
})

onMounted(() => {
  scanCandidates()
})

onUnmounted(() => {
  isUnmounted = true
  window.removeEventListener('keydown', onExpandKeydown, true)
  if (probeTimer) {
    clearTimeout(probeTimer)
    probeTimer = null
  }
  if (lightboxCopyTimer) {
    clearTimeout(lightboxCopyTimer)
    lightboxCopyTimer = null
  }
  activeTimers.forEach((id) => clearTimeout(id))
  activeTimers.clear()
})
</script>

<template>
  <div
    ref="rootEl"
    class="markdown-text"
    @click="onRootClick"
    @keydown="onRootKeydown"
  >
    <template v-for="block in blocks" :key="block.key">
      <div v-if="block.type === 'html'" class="md-html" v-html="block.html"></div>
      <MindmapView
        v-else-if="block.type === 'mindmap'"
        :tree="block.tree"
        @expand="openMindmapExpand(block.tree)"
      />
    </template>
  </div>
  <Teleport to="body">
    <div
      v-if="expand"
      class="md-lightbox"
      @click.self="closeExpand"
    >
      <section
        ref="expandShellRef"
        class="md-lightbox-shell"
        :class="'kind-' + expand.kind"
        role="dialog"
        aria-modal="true"
        :aria-label="expand.kind === 'mindmap' ? t('assistant.mindmapTitle') : t('assistant.tableTitle')"
      >
        <header class="md-lightbox-head">
          <div>
            <span class="md-lightbox-kicker">{{ expand.kind === 'mindmap' ? t('assistant.mindmapTitle') : t('assistant.tableTitle') }}</span>
            <p v-if="expand.kind === 'mindmap'" class="md-lightbox-hint">{{ t('assistant.mindmapHint') }}</p>
          </div>
          <div class="md-lightbox-actions">
            <button
              v-if="expand.kind === 'table' || expand.kind === 'mindmap'"
              type="button"
              class="md-lightbox-copy"
              :title="t('assistant.copyTableImage')"
              @click="copyExpandedView"
            >{{ lightboxCopyLabel || t('assistant.copyTableImage') }}</button>
            <button
              ref="expandCloseRef"
              type="button"
              class="md-lightbox-close"
              :title="t('assistant.closeExpand')"
              @click="closeExpand"
            >{{ t('assistant.closeExpand') }}</button>
          </div>
        </header>
        <div class="md-lightbox-body">
          <MindmapView
            v-if="expand.kind === 'mindmap'"
            ref="expandMindmapRef"
            variant="overlay"
            :hide-copy="true"
            :tree="expand.tree"
          />
          <div v-else ref="expandTableRef" class="md-lightbox-table markdown-text" v-html="expand.html" @click="onRootClick" @keydown="onRootKeydown"></div>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.markdown-text :deep(h1),
.markdown-text :deep(h2),
.markdown-text :deep(h3),
.markdown-text :deep(h4),
.markdown-text :deep(h5),
.markdown-text :deep(h6) {
  margin: 8px 0 6px;
  color: var(--fg-strong);
  line-height: 1.35;
}
.markdown-text {
  user-select: text;
  -webkit-user-select: text;
  max-width: 100%;
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.markdown-text :deep(*) {
  user-select: text;
  -webkit-user-select: text;
}
.markdown-text :deep(.mm-root),
.markdown-text :deep(.mm-root *) {
  user-select: none;
  -webkit-user-select: none;
}
.markdown-text :deep(h1) { font-size: 17px; }
.markdown-text :deep(h2) { font-size: 15px; }
.markdown-text :deep(h3),
.markdown-text :deep(h4) { font-size: 13px; }
.markdown-text :deep(h5) { font-size: 12.5px; }
.markdown-text :deep(h6) { font-size: 12px; color: var(--muted); }
.markdown-text :deep(p) { margin: 6px 0; }
.markdown-text :deep(ul) { margin: 6px 0 6px 18px; padding: 0; }
.markdown-text :deep(ol) { margin: 6px 0 6px 20px; padding: 0; }
.markdown-text :deep(ul ul),
.markdown-text :deep(ul ol),
.markdown-text :deep(ol ul),
.markdown-text :deep(ol ol) { margin: 2px 0 2px 18px; }
.markdown-text :deep(li) { margin: 3px 0; }
.markdown-text :deep(li.task-item) {
  list-style: none;
  margin-left: -16px;
  display: flex;
  align-items: flex-start;
  gap: 6px;
}
.markdown-text :deep(li.task-item input[type="checkbox"]) {
  flex: 0 0 auto;
  margin: 3px 0 0;
  accent-color: var(--accent);
}
.markdown-text :deep(blockquote) {
  margin: 6px 0;
  padding: 4px 12px;
  border-left: 3px solid color-mix(in srgb, var(--accent) 55%, var(--border-strong));
  background: color-mix(in srgb, var(--fg) 3%, transparent);
  color: var(--muted);
  border-radius: 0 6px 6px 0;
}
.markdown-text :deep(blockquote > :first-child) { margin-top: 2px; }
.markdown-text :deep(blockquote > :last-child) { margin-bottom: 2px; }
.markdown-text :deep(hr) {
  border: 0;
  border-top: 1px solid var(--border);
  margin: 10px 0;
}
.markdown-text :deep(del) {
  opacity: 0.72;
  text-decoration: line-through;
}
.markdown-text :deep(code) {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--bg-sunken);
  border: 1px solid var(--border);
  font-family: var(--mono);
  font-size: 0.92em;
}
.markdown-text :deep(.code-wrap) {
  position: relative;
}
.markdown-text :deep(.code-lang) {
  position: absolute;
  top: 9px;
  left: 10px;
  font-family: var(--mono);
  font-size: 10.5px;
  line-height: 1;
  color: var(--muted-2);
  text-transform: lowercase;
  user-select: none;
  -webkit-user-select: none;
  pointer-events: none;
}
.markdown-text :deep(.copy-code) {
  position: absolute;
  top: 6px;
  right: 6px;
  padding: 3px 8px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11px;
  cursor: pointer;
  user-select: none;
  -webkit-user-select: none;
}
.markdown-text :deep(.copy-code:hover) {
  color: var(--fg);
  border-color: var(--border-strong);
}
.markdown-text :deep(pre) {
  max-height: 260px;
  max-width: 100%;
  overflow: auto;
  padding: 32px 10px 10px;
  border-radius: 10px;
  background: var(--bg-sunken);
  border: 1px solid var(--border);
  white-space: pre;
  word-break: normal;
  overflow-wrap: normal;
}
.markdown-text :deep(pre code) {
  padding: 0;
  border: none;
  background: transparent;
  font-size: 12px;
}
.markdown-text :deep(.md-html) {
  min-width: 0;
}
.markdown-text :deep(.md-table-frame) {
  position: relative;
  margin: 8px 0;
  border: 1px solid color-mix(in srgb, var(--fg) 18%, var(--border));
  border-radius: 10px;
  background: color-mix(in srgb, var(--fg) 5%, var(--card-bg, var(--panel)));
  overflow: hidden;
}
.markdown-text :deep(.md-table-scroll) {
  max-width: 100%;
  overflow-x: auto;
}
.markdown-text :deep(.md-table-frame table),
.md-lightbox-table :deep(table) {
  display: table;
  width: max-content;
  min-width: 100%;
  margin: 0;
  border-collapse: collapse;
  color: var(--fg);
  font-size: 12px;
}
.markdown-text :deep(th),
.markdown-text :deep(td),
.md-lightbox-table :deep(th),
.md-lightbox-table :deep(td) {
  border: 1px solid color-mix(in srgb, var(--fg) 14%, var(--border));
  padding: 7px 10px;
  color: var(--fg);
  background: transparent;
  text-align: left;
}
.markdown-text :deep(th),
.md-lightbox-table :deep(th) {
  color: var(--fg-strong);
  background: color-mix(in srgb, var(--fg) 9%, var(--panel));
  font-weight: 650;
}
.markdown-text :deep(tbody tr:nth-child(even) td) {
  background: color-mix(in srgb, var(--fg) 4%, transparent);
}
.markdown-text :deep(.md-table-actions) {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  padding: 5px 6px;
  border-bottom: 1px solid color-mix(in srgb, var(--fg) 10%, var(--border));
  background: color-mix(in srgb, var(--fg) 3%, var(--panel));
}
.markdown-text :deep(.md-table-frame .md-table-btn) {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border-radius: 7px;
  border: 1px solid var(--border-strong, var(--border));
  background: var(--popover-bg);
  color: var(--fg);
  cursor: pointer;
  user-select: none;
  -webkit-user-select: none;
}
.md-lightbox-close,
.md-lightbox-copy {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 10px;
  border-radius: 7px;
  border: 1px solid var(--border-strong, var(--border));
  background: var(--popover-bg);
  color: var(--fg);
  font-size: 12px;
  cursor: pointer;
  user-select: none;
  -webkit-user-select: none;
}
.markdown-text :deep(.md-table-frame .md-table-btn:hover),
.md-lightbox-close:hover,
.md-lightbox-copy:hover {
  color: var(--fg-strong);
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border-strong, var(--border)));
  background: var(--panel-2);
}
.markdown-text :deep(.md-table-frame .md-table-btn.is-ok) {
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border));
}
.markdown-text :deep(.md-table-frame .md-table-btn.is-fail) {
  color: var(--err);
  border-color: color-mix(in srgb, var(--err) 45%, var(--border));
}
.md-lightbox {
  position: fixed;
  top: var(--titlebar-h, 0);
  right: 0;
  bottom: 0;
  left: 0;
  z-index: var(--z-lightbox);
  display: flex;
  align-items: stretch;
  justify-content: stretch;
  padding: 16px;
  background: rgba(8, 10, 14, 0.64);
  backdrop-filter: blur(8px);
}
@media (prefers-reduced-transparency: reduce) {
  .md-lightbox {
    background: rgba(8, 10, 14, 0.92);
    backdrop-filter: none;
  }
}
.md-lightbox-shell {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  color: var(--fg);
  background: var(--popover-bg);
  border: 1px solid var(--border-strong, var(--border));
  border-radius: 14px;
  box-shadow: var(--shadow-md);
}
.md-lightbox-shell.kind-mindmap {
  flex: 1;
}
.md-lightbox-shell.kind-table {
  width: min(1100px, 100%);
  max-height: 100%;
  margin: auto;
}
.md-lightbox-head {
  flex: 0 0 auto;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
}
.md-lightbox-kicker {
  display: block;
  color: var(--fg-strong);
  font-size: 13px;
  font-weight: 650;
}
.md-lightbox-hint {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12px;
}
.md-lightbox-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
}
.md-lightbox-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
.md-lightbox-shell.kind-mindmap .md-lightbox-body {
  overflow: hidden;
}
.md-lightbox-table {
  padding: 12px 14px 16px;
}
.md-lightbox-table :deep(table) {
  font-size: 13px;
}
.md-lightbox-table :deep(th),
.md-lightbox-table :deep(td) {
  padding: 8px 12px;
}
.md-lightbox-table :deep(tbody tr:nth-child(even) td) {
  background: color-mix(in srgb, var(--fg) 4%, transparent);
}
.markdown-text :deep(.md-image) {
  display: block;
  max-width: 100%;
  max-height: 480px;
  margin: 8px 0;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--bg-sunken);
  cursor: zoom-in;
}
.markdown-text :deep(.md-image:hover) {
  border-color: var(--border-strong, var(--border));
}
.markdown-text :deep(.md-image-pending),
.markdown-text :deep(.md-image-missing) {
  min-width: 72px;
  min-height: 56px;
  background:
    linear-gradient(135deg, color-mix(in srgb, var(--accent) 12%, transparent), transparent 55%),
    var(--bg-sunken);
}
.markdown-text :deep(.md-image-ph) {
  display: inline-block;
  width: 1.7em;
  height: 1.25em;
  margin: 0 3px -2px;
  border-radius: 4px;
  border: 1px solid var(--border);
  background:
    linear-gradient(135deg, color-mix(in srgb, var(--accent) 16%, transparent), transparent 60%),
    var(--bg-sunken);
  vertical-align: baseline;
}
.markdown-text :deep(.md-link) {
  color: var(--accent);
  text-decoration: none;
  border-bottom: 1px dashed color-mix(in srgb, var(--accent) 45%, transparent);
  cursor: pointer;
}
.markdown-text :deep(.md-link:hover) {
  border-bottom-style: solid;
}
.markdown-text :deep(.path-candidate) {
  /* Invisible until the backend confirms the path. */
  display: inline;
  color: inherit;
  font: inherit;
  background: none;
  border: 0;
  padding: 0;
  cursor: text;
}
.markdown-text :deep(.path-chip) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 6px 1px 18px;
  margin: 0 1px;
  border-radius: 5px;
  background: color-mix(in srgb, var(--accent, #4e8cff) 10%, var(--bg-sunken, transparent));
  border: 1px solid color-mix(in srgb, var(--accent, #4e8cff) 28%, var(--border, transparent));
  color: var(--fg-strong, inherit);
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.5;
  cursor: pointer;
  text-decoration: none;
  position: relative;
  word-break: break-all;
  vertical-align: baseline;
  transition: background 120ms ease, border-color 120ms ease, transform 80ms ease;
}
.markdown-text :deep(.path-chip::before) {
  content: '';
  position: absolute;
  left: 5px;
  top: 50%;
  width: 9px;
  height: 9px;
  margin-top: -5px;
  background: currentColor;
  opacity: 0.55;
  -webkit-mask: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><path d='M4 1.75A.75.75 0 0 1 4.75 1h4.69a.75.75 0 0 1 .53.22l2.81 2.81a.75.75 0 0 1 .22.53v9.69a.75.75 0 0 1-.75.75h-7.5A.75.75 0 0 1 4 14.25zM9 2.5v2.25h2.25z' fill='black'/></svg>") center / contain no-repeat;
          mask: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><path d='M4 1.75A.75.75 0 0 1 4.75 1h4.69a.75.75 0 0 1 .53.22l2.81 2.81a.75.75 0 0 1 .22.53v9.69a.75.75 0 0 1-.75.75h-7.5A.75.75 0 0 1 4 14.25zM9 2.5v2.25h2.25z' fill='black'/></svg>") center / contain no-repeat;
}
.markdown-text :deep(.path-chip.is-dir::before) {
  -webkit-mask: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><path d='M1.5 2.75A.75.75 0 0 1 2.25 2h3.69a.75.75 0 0 1 .53.22l1.06 1.06H13.5A.75.75 0 0 1 14.25 4v8.5a.75.75 0 0 1-.75.75H2.25a.75.75 0 0 1-.75-.75v-9.75z' fill='black'/></svg>") center / contain no-repeat;
          mask: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><path d='M1.5 2.75A.75.75 0 0 1 2.25 2h3.69a.75.75 0 0 1 .53.22l1.06 1.06H13.5A.75.75 0 0 1 14.25 4v8.5a.75.75 0 0 1-.75.75H2.25a.75.75 0 0 1-.75-.75v-9.75z' fill='black'/></svg>") center / contain no-repeat;
}
.markdown-text :deep(.path-chip:hover) {
  background: color-mix(in srgb, var(--accent, #4e8cff) 20%, var(--bg-sunken, transparent));
  border-color: color-mix(in srgb, var(--accent, #4e8cff) 50%, var(--border, transparent));
}
.markdown-text :deep(.path-chip:active) {
  transform: translateY(0.5px);
}
.markdown-text :deep(.path-chip:focus-visible) {
  outline: 2px solid color-mix(in srgb, var(--accent, #4e8cff) 70%, transparent);
  outline-offset: 1px;
}
.markdown-text :deep(.path-chip.in-code) {
  font-size: 11.5px;
}
</style>
