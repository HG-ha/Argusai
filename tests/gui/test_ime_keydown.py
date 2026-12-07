"""Verify macOS WKWebView and cross-platform IME Enter/Escape handling."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
IME_MODULE = ROOT / "argusai/webui/src/ime.js"
ASSISTANT_PANEL = ROOT / "argusai/webui/src/components/AssistantPanel.vue"
PET_CHAT_JS = ROOT / "argusai/gui/pet_assets/chat.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(not NODE, reason="local Node is required")

SCRIPT = r"""
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const { createImeTracker, isImeKeydown } = await import(imeModuleUrl);

// 1. Direct IME flags & macOS WKWebView post-compositionend trailing Enter/Escape.
{
  let clock = 1000;
  const tracker = createImeTracker({ now: () => clock });
  const input = { contains: (node) => node === child };
  const child = {};

  // Standard Chromium/Firefox: keydown during composition
  tracker.onCompositionStart({ target: input });
  const stdEnter = { key: 'Enter', isComposing: true, keyCode: 229, target: input };
  tracker.onKeydown(stdEnter);
  assert.equal(isImeKeydown(stdEnter), true);

  // macOS WKWebView raw-letter commit: compositionend fires BEFORE keydown(Enter),
  // and keydown arrives in the same turn with isComposing === false (keyCode 229 or 13).
  clock = 1050;
  tracker.onCompositionEnd({ target: child });
  clock = 1054;
  const wkTrailingEnter = { key: 'Enter', isComposing: false, keyCode: 13, target: input };
  tracker.onKeydown(wkTrailingEnter);
  assert.equal(isImeKeydown(wkTrailingEnter), true);

  // Pressing Enter a second time right afterward MUST send normally.
  clock = 1060;
  const secondEnter = { key: 'Enter', isComposing: false, keyCode: 13, target: input };
  tracker.onKeydown(secondEnter);
  assert.equal(isImeKeydown(secondEnter), false);

  // Selecting a Chinese candidate with Space/digit clears the post-end window
  // immediately so a fast follow-up Enter is never swallowed.
  tracker.onCompositionStart({ target: input });
  clock = 2000;
  tracker.onCompositionEnd({ target: input });
  clock = 2001;
  tracker.onKeyup({ key: ' ', code: 'Space', target: input });
  clock = 2005;
  const fastEnterAfterSpace = { key: 'Enter', isComposing: false, keyCode: 13, target: input };
  tracker.onKeydown(fastEnterAfterSpace);
  assert.equal(isImeKeydown(fastEnterAfterSpace), false);

  // Cancelling Pinyin pre-edit with Escape in WKWebView: first Escape is consumed
  // by IME, second Escape reaches UI handlers.
  tracker.onCompositionStart({ target: input });
  clock = 3000;
  tracker.onCompositionEnd({ target: input });
  clock = 3003;
  const wkTrailingEsc = { key: 'Escape', isComposing: false, keyCode: 27, target: input };
  tracker.onKeydown(wkTrailingEsc);
  assert.equal(isImeKeydown(wkTrailingEsc), true);

  clock = 3010;
  const realEsc = { key: 'Escape', isComposing: false, keyCode: 27, target: input };
  tracker.onKeydown(realEsc);
  assert.equal(isImeKeydown(realEsc), false);
}

// 2. Exercise real AssistantPanel.vue handlers.
{
  const source = readFileSync(new URL(panelUrl), 'utf8');
  function extract(name) {
    const match = new RegExp('^(?:async )?function ' + name + '\\(', 'm').exec(source);
    assert.ok(match, `Missing function ${name} in AssistantPanel.vue`);
    const tail = source.slice(match.index + match[0].length);
    const end = /^(?:(?:async )?function |const |let |watch\(|onMounted\()/m.exec(tail);
    return source.slice(match.index, end ? match.index + match[0].length + end.index : source.length);
  }

  let sent = 0;
  let queuedSent = [];
  let picked = [];
  let cancelledEdit = 0;
  let editedSubmitted = 0;
  const isComposingInput = { value: false };
  const sessionFilter = { value: '测试' };
  const modelSearch = { value: 'claude' };
  const showSessionList = { value: true };

  const services = {
    isImeKeydown,
    isComposingInput,
    voiceState: { value: 'idle' },
    cancelVoiceRecording() {},
    finishVoiceRecording() {},
    send() { sent += 1; },
    sendQueuedNow(i) { queuedSent.push(i); },
    sessionFilter,
    cancelEditUserMessage() { cancelledEdit += 1; },
    submitEditedUserMessage() { editedSubmitted += 1; },
    modelSearch,
    clearModelSearch() { modelSearch.value = ''; },
    visibleSessionModelGroups: { value: [{ models: ['m1'] }] },
    pickModel(m) { picked.push(m); },
    props: { visible: true },
    emit() {},
    sideQuestion: { open: false },
    closeSideQuestion() {},
    agentPanelOpen: { value: false },
    closeAgentCenter() {},
    showToolList: { value: false },
    showSessionList,
    showTokenUsage: { value: false },
    showThinkingMenu: { value: false },
    messageContextMenu: { open: false },
    closeMessageContextMenu() {},
    tabContextMenu: { open: false },
    closeTabContextMenu() {},
    document: { activeElement: null },
    addTab() {},
    nextTick: (fn) => fn?.(),
    onCEInput() {},
  };

  const fns = [
    'onCECompositionStart',
    'onCECompositionEnd',
    'onKeydown',
    'onQueuedInputKeydown',
    'onSessionFilterKeydown',
    'onMessageEditKeydown',
    'onModelSearchKeydown',
    'onGlobalKey',
  ];
  const ui = new Function(
    'services',
    'with (services) {\n' + fns.map(extract).join('\n') + '\nreturn {' + fns.join(',') + '};\n}',
  )(services);

  let clock = 5000;
  const tracker = createImeTracker({ now: () => clock });
  const ce = {};

  // User types pinyin in main composer and presses Enter while letters are underlined:
  tracker.onCompositionStart({ target: ce });
  ui.onCECompositionStart();
  clock = 5020;
  tracker.onCompositionEnd({ target: ce });
  ui.onCECompositionEnd();
  clock = 5022;
  let prevented = false;
  const imeCommitEnter = {
    key: 'Enter',
    shiftKey: false,
    isComposing: false,
    keyCode: 13,
    target: ce,
    preventDefault() { prevented = true; },
  };
  tracker.onKeydown(imeCommitEnter);
  ui.onKeydown(imeCommitEnter);
  assert.equal(sent, 0);
  assert.equal(prevented, false);

  // Next genuine Enter press sends immediately:
  clock = 5100;
  const realEnter = {
    key: 'Enter',
    shiftKey: false,
    isComposing: false,
    keyCode: 13,
    target: ce,
    preventDefault() { prevented = true; },
  };
  tracker.onKeydown(realEnter);
  ui.onKeydown(realEnter);
  assert.equal(sent, 1);
  assert.equal(prevented, true);

  // Queued input, model search, message edit Escape during IME:
  ui.onQueuedInputKeydown({ key: 'Enter', isComposing: false, keyCode: 229, preventDefault() {} }, 0);
  assert.deepEqual(queuedSent, []);
  ui.onQueuedInputKeydown({ key: 'Enter', isComposing: false, keyCode: 13, preventDefault() {} }, 0);
  assert.deepEqual(queuedSent, [0]);

  ui.onModelSearchKeydown({ key: 'Enter', isComposing: false, keyCode: 229, preventDefault() {} });
  assert.deepEqual(picked, []);
  ui.onModelSearchKeydown({ key: 'Enter', isComposing: false, keyCode: 13, preventDefault() {} });
  assert.deepEqual(picked, ['m1']);

  ui.onMessageEditKeydown({ key: 'Escape', isComposing: false, keyCode: 229, stopPropagation() {}, preventDefault() {} }, {});
  assert.equal(cancelledEdit, 0);
  ui.onGlobalKey({ key: 'Escape', isComposing: false, keyCode: 229, preventDefault() {} });
  assert.equal(showSessionList.value, true);
}

// 3. Verify desktop pet chat.js standalone WKWebView IME guard.
{
  const petSource = readFileSync(new URL(petChatUrl), 'utf8');
  assert.match(petSource, /function isPetImeKeydown\(e\)/);
  const fnMatch = /let imeComposing=false,imeEndedAt=-Infinity;[\s\S]*?function isPetImeKeydown\(e\)\{[^\n]+\}/.exec(petSource);
  assert.ok(fnMatch, 'Expected pet IME tracker block in chat.js');
  let clock = 8000;
  const listeners = {};
  const fakeInput = {
    addEventListener(type, cb) { listeners[type] = cb; },
  };
  const runPet = new Function('$', 'performance', fnMatch[0] + '\nreturn { isPetImeKeydown };')(
    () => fakeInput,
    { now: () => clock },
  );
  listeners.compositionstart();
  clock = 8010;
  listeners.compositionend();
  clock = 8015;
  assert.equal(runPet.isPetImeKeydown({ key: 'Enter', isComposing: false, keyCode: 13 }), true);
  clock = 8025;
  assert.equal(runPet.isPetImeKeydown({ key: 'Enter', isComposing: false, keyCode: 13 }), false);
}
"""


def test_macos_wkwebview_ime_keydown_guard() -> None:
    script = (
        f"const imeModuleUrl = {json.dumps(IME_MODULE.resolve().as_uri())};\n"
        f"const panelUrl = {json.dumps(ASSISTANT_PANEL.resolve().as_uri())};\n"
        f"const petChatUrl = {json.dumps(PET_CHAT_JS.resolve().as_uri())};\n"
        + SCRIPT
    )
    result = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
