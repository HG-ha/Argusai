// Cross-platform IME composition guard for keyboard shortcuts (Enter / Escape).
//
// Why `event.isComposing` alone is insufficient on macOS:
// pywebview on macOS runs inside `WKWebView` (WebKit). When the user types
// Pinyin and presses Return (or Escape) while raw underlined letters are still
// in pre-edit, WebKit commits/cancels the marked text and dispatches
// `compositionend` *before* dispatching the `keydown` event for that physical
// key. By the time component `@keydown` handlers run, `event.isComposing` is
// already `false` (usually with `keyCode === 229`, and in some WebKit / third-
// party macOS IME combinations even `keyCode === 13` within the same turn).

const imeEvents = new WeakSet()

// Short window covering same-turn / back-to-back UIProcess -> WebContent IPC
// delivery between `compositionend` and its trailing `keydown` in WKWebView,
// while staying cleared immediately on candidate-selection keys (Space / 0-9).
export const POST_COMPOSITION_END_WINDOW_MS = 40

function defaultNow() {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

function sameOrContainedTarget(recorded, current) {
  if (!recorded || !current || recorded === true) return true
  if (recorded === current) return true
  return Boolean(recorded.contains?.(current) || current.contains?.(recorded))
}

function isCandidateCommitReleaseKey(event) {
  const key = String(event?.key || '')
  return (
    key === ' '
    || event?.code === 'Space'
    || key === 'Enter'
    || key === 'Escape'
    || /^[0-9]$/.test(key)
  )
}

export function createImeTracker({
  now = defaultNow,
  postEndWindowMs = POST_COMPOSITION_END_WINDOW_MS,
} = {}) {
  let composingTarget = null
  let endedTarget = null
  let endedAt = -Infinity

  function onCompositionStart(event) {
    composingTarget = event?.target || true
    endedTarget = null
    endedAt = -Infinity
  }

  function onCompositionUpdate(event) {
    composingTarget = event?.target || composingTarget || true
  }

  function onCompositionEnd(event) {
    composingTarget = null
    endedTarget = event?.target || true
    endedAt = now()
  }

  function onKeydown(event) {
    if (!event || typeof event !== 'object') return
    const directIme = Boolean(event.isComposing)
      || event.keyCode === 229
      || event.which === 229
      || event.key === 'Process'
    const inActiveComposition = Boolean(
      composingTarget && sameOrContainedTarget(composingTarget, event.target),
    )
    const elapsed = now() - endedAt
    const withinPostEndWindow = endedAt > -Infinity
      && elapsed >= 0
      && elapsed < postEndWindowMs
      && sameOrContainedTarget(endedTarget, event.target)

    // The first keydown after `compositionend` consumes the one-shot window:
    // - if Return/Escape itself ended composition in WebKit, this tags it once
    //   and lets the *next* Return/Escape execute normally;
    // - if Space/digit ended composition and emitted a trailing keydown, this
    //   clears the window immediately so a fast follow-up Return still sends.
    endedAt = -Infinity
    endedTarget = null

    if (
      directIme
      || inActiveComposition
      || (withinPostEndWindow && (event.key === 'Enter' || event.key === 'Escape'))
    ) {
      imeEvents.add(event)
    }
  }

  function onKeyup(event) {
    if (isCandidateCommitReleaseKey(event)) {
      endedAt = -Infinity
      endedTarget = null
    }
  }

  function onBlur() {
    composingTarget = null
    endedTarget = null
    endedAt = -Infinity
  }

  return {
    onCompositionStart,
    onCompositionUpdate,
    onCompositionEnd,
    onKeydown,
    onKeyup,
    onBlur,
    isImeKeydown: (event, composingFlag = false) => isImeKeydown(event, composingFlag),
  }
}

export function isImeKeydown(event, composingFlag = false) {
  if (!event || typeof event !== 'object') return Boolean(composingFlag)
  return Boolean(
    composingFlag
    || imeEvents.has(event)
    || event.isComposing
    || event.keyCode === 229
    || event.which === 229
    || event.key === 'Process',
  )
}

const installedTargets = new WeakSet()

export function installImeTracker(target = globalThis.document, options = {}) {
  if (!target || typeof target.addEventListener !== 'function') return null
  if (installedTargets.has(target)) return null
  const tracker = createImeTracker(options)
  target.addEventListener('compositionstart', tracker.onCompositionStart, true)
  target.addEventListener('compositionupdate', tracker.onCompositionUpdate, true)
  target.addEventListener('compositionend', tracker.onCompositionEnd, true)
  target.addEventListener('keydown', tracker.onKeydown, true)
  target.addEventListener('keyup', tracker.onKeyup, true)
  if (typeof globalThis.window?.addEventListener === 'function' && target === globalThis.document) {
    globalThis.window.addEventListener('blur', tracker.onBlur, true)
  } else {
    target.addEventListener('blur', tracker.onBlur, true)
  }
  installedTargets.add(target)
  return tracker
}

installImeTracker()
