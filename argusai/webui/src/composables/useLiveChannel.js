// Subscribe a component to a backend live-push channel (see livebus.js).
//
// On each push for `channel`, `handler(payload)` runs. Pass `sessionId`
// (a string, ref, or getter) to ignore pushes tagged for a different session.
// Pass `debounceMs` to coalesce bursts (e.g. rapid agent status changes).
// Pass `maxWaitMs` to bound starvation during sustained bursts.
// Pass `mergePayloads(prev, next)` to preserve event flags across a debounce window.

import { onMounted, onUnmounted } from 'vue'
import { onLiveChannel } from '../livebus.js'

function resolve(value) {
  if (typeof value === 'function') return value()
  if (value && typeof value === 'object' && 'value' in value) return value.value
  return value
}

export function useLiveChannel(channel, handler, options = {}) {
  let off = null
  let timer = null
  let maxTimer = null
  let pending = null
  const debounceMs = Number(options.debounceMs) || 0
  const maxWaitMs = Number(options.maxWaitMs) || 0
  const mergePayloads = typeof options.mergePayloads === 'function' ? options.mergePayloads : null

  function flush() {
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    if (maxTimer) {
      clearTimeout(maxTimer)
      maxTimer = null
    }
    if (pending === null) return
    const merged = pending
    pending = null
    handler(merged || {})
  }

  function fire(payload) {
    const next = payload || {}
    const want = resolve(options.sessionId)
    if (want && next.session_id && String(next.session_id) !== String(want)) return
    if (debounceMs > 0) {
      pending = pending !== null && mergePayloads ? mergePayloads(pending, next) : next
      if (timer) clearTimeout(timer)
      timer = setTimeout(flush, debounceMs)
      if (maxWaitMs > 0 && !maxTimer) {
        maxTimer = setTimeout(flush, maxWaitMs)
      }
    } else {
      handler(next)
    }
  }

  onMounted(() => { off = onLiveChannel(channel, fire) })
  onUnmounted(() => {
    if (off) off()
    if (timer) clearTimeout(timer)
    if (maxTimer) clearTimeout(maxTimer)
    timer = null
    maxTimer = null
    pending = null
  })
}
