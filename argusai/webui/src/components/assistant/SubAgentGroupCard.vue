<script>
let nextSubAgentGroupId = 0
</script>

<script setup>
import { computed } from 'vue'
import { i18n, t } from '../../i18n.js'

const props = defineProps({
  agents: { type: Array, default: () => [] },
  details: { type: Object, default: () => ({}) },
  decisionBusy: { type: Object, default: () => ({}) },
  compact: { type: Boolean, default: false },
  // The composer dock already shows a count + summary in its own toolbar;
  // suppress this component's own header there to avoid a redundant nested
  // title bar (two boxed headers stacked on top of each other reads like a
  // markdown callout nested inside another one).
  hideHeader: { type: Boolean, default: false },
})

const emit = defineEmits(['confirm', 'open-agent', 'open-center', 'pause-agent', 'resume-agent', 'stop-agent'])

const activeStates = new Set(['queued', 'running', 'closing'])
const titleId = `subagent-group-title-${++nextSubAgentGroupId}`

function tt(key, zhFallback, enFallback, vars) {
  const fb = String(i18n.locale || '').startsWith('zh') ? zhFallback : enFallback
  return t(key, vars, fb)
}

function agentKey(agent, index = 0) {
  const id = String(agent?.agent_id || '')
  return id || `__idx_${index}`
}

function detailFor(agent) {
  const id = String(agent?.agent_id || '')
  return (id && props.details?.[id]) || agent || {}
}

function pendingTools(agent) {
  const tools = agent?.pending_confirmation?.pending_tools
  return Array.isArray(tools) ? tools.filter(item => item && typeof item === 'object') : []
}

function pendingBlocks(agent) {
  const blocks = agent?.pending_confirmation?.pending_blocks
  return Array.isArray(blocks) ? blocks.filter(item => item && typeof item === 'object') : []
}

function visibleHistoryBlocks(detail) {
  const history = detail?.history
  if (!Array.isArray(history)) return []
  return history.flatMap(message => Array.isArray(message?.blocks) ? message.blocks : [])
}

function latestTodoBlock(blocks, historyBlocks) {
  const combined = [...blocks, ...historyBlocks]
  for (let index = combined.length - 1; index >= 0; index -= 1) {
    if (combined[index]?.type === 'todo_list') return combined[index]
  }
  return null
}

function flattenTodos(items, rows = []) {
  for (const item of Array.isArray(items) ? items : []) {
    if (!item || typeof item !== 'object') continue
    rows.push(item)
    flattenTodos(item.children, rows)
  }
  return rows
}

function computeProgress(agent, detail, blocks, historyBlocks) {
  const explicit = detail?.progress || agent?.progress
  if (explicit && typeof explicit === 'object') {
    const current = Number(explicit.current)
    const total = Number(explicit.total)
    if (Number.isFinite(current) || Number.isFinite(total)) {
      return {
        current: Number.isFinite(current) ? current : null,
        total: Number.isFinite(total) ? total : null,
        label: String(explicit.label || explicit.status || '').trim(),
        source: 'progress',
      }
    }
  }

  const todoBlock = latestTodoBlock(blocks, historyBlocks)
  if (todoBlock) {
    const flat = Array.isArray(todoBlock.flat) && todoBlock.flat.length
      ? todoBlock.flat
      : flattenTodos(todoBlock.todos)
    if (flat.length) {
      const completed = flat.filter(todo => todo?.status === 'completed').length
      const current = todoBlock.current && typeof todoBlock.current === 'object'
        ? String(todoBlock.current.title || todoBlock.current.content || todoBlock.current.id || '').trim()
        : ''
      return {
        current: completed,
        total: flat.length,
        label: current,
        source: 'todo',
      }
    }
  }

  return null
}

function unresolvedUserDecision(historyBlocks) {
  for (let index = historyBlocks.length - 1; index >= 0; index -= 1) {
    const block = historyBlocks[index]
    if (!['user_decision', 'user_decision_batch'].includes(block?.type)) continue
    if (block.submitted_response) continue
    return block
  }
  return null
}

function requestKind(block, tool) {
  if (block?.type === 'user_decision' || block?.type === 'user_decision_batch') return 'user_decision'
  if (block?.type === 'command_plan') return 'command'
  if (String(tool?.name || block?.name || '').startsWith('user_todo_')) return 'tool'
  return 'tool'
}

function requestTypeLabel(kind) {
  return {
    tool: t('subAgentGroup.toolCall'),
    command: t('subAgentGroup.commandPlan'),
    user_decision: t('subAgentGroup.userDecision'),
  }[kind] || t('subAgentGroup.unknownType')
}

function valueOrUnknown(value) {
  if (value == null || value === '') return t('subAgentGroup.unknown')
  if (Array.isArray(value)) return value.length ? value.join(', ') : '[]'
  if (typeof value === 'object') {
    try {
      return Object.keys(value).length ? JSON.stringify(value) : '{}'
    } catch (_) {
      return String(value)
    }
  }
  return String(value)
}

function requestNameFor(kind, block, tool) {
  if (kind === 'user_decision') return block?.question || block?.title || t('subAgentGroup.unknown')
  if (kind === 'command') {
    return block?.command || block?.arguments?.command || block?.name || tool?.name || t('subAgentGroup.unknown')
  }
  return tool?.name || block?.name || t('subAgentGroup.unknown')
}

function requestArgumentsFor(kind, block, tool) {
  if (kind === 'user_decision') {
    const questions = Array.isArray(block?.questions) ? block.questions : undefined
    return {
      options: Array.isArray(block?.options) ? block.options : undefined,
      questions,
      input_required: block?.input_required,
    }
  }
  return tool?.arguments ?? block?.arguments
}

function buildRequestRows(agent, detail, tools, nonTodoBlocks, historyBlocks) {
  const rows = tools.map((tool, index) => {
    const toolId = String(tool?.id || '')
    const block = (toolId && nonTodoBlocks.find(item => String(item?.confirm_id || '') === toolId))
      || nonTodoBlocks[index]
      || {}
    return decorateRequestRow(agent, detail, String(tool.id || block.confirm_id || `${index}`), tool, block)
  })

  nonTodoBlocks.forEach((block, index) => {
    const paired = rows.some(row => row.block === block)
    if (!paired && ['confirm', 'command_plan', 'user_decision', 'user_decision_batch'].includes(block?.type)) {
      rows.push(decorateRequestRow(
        agent,
        detail,
        String(block.id || block.confirm_id || `block-${index}`),
        null,
        block,
      ))
    }
  })

  if (!rows.some(row => row.kind === 'user_decision')) {
    const decision = unresolvedUserDecision(historyBlocks)
    const stopped = String(detail?.stopped_reason || '')
    if (decision && (String(agent?.status || '') === 'paused' || stopped.includes('decision'))) {
      rows.push(decorateRequestRow(
        agent,
        detail,
        String(decision.id || 'user-decision'),
        null,
        decision,
      ))
    }
  }
  return rows
}

function decorateRequestRow(agent, detail, key, tool, block) {
  const kind = requestKind(block, tool)
  const name = requestNameFor(kind, block, tool)
  const args = requestArgumentsFor(kind, block, tool)
  const scope = block?.scope
    ?? (args && typeof args === 'object' ? (args.scope ?? args.scope_ref ?? args.target_url ?? args.url) : null)
    ?? detail?.scope_ref
  const permission = block?.permission_key || block?.permission || tool?.permission || detail?.permission
  const risk = block?.risk || tool?.risk
  return {
    key,
    tool,
    block,
    kind,
    typeLabel: requestTypeLabel(kind),
    name,
    argsText: valueOrUnknown(args),
    scopeText: valueOrUnknown(scope),
    permissionText: valueOrUnknown(permission),
    riskText: valueOrUnknown(risk),
    riskClass: `risk-${String(risk || 'unknown').toLowerCase()}`,
  }
}

function computeCanAllowSession(tools, nonTodoBlocks) {
  if (!tools.length) return false
  return tools.every((tool, index) => {
    const toolId = String(tool?.id || '')
    const block = (toolId && nonTodoBlocks.find(item => String(item?.confirm_id || '') === toolId))
      || nonTodoBlocks[index]
    return Array.isArray(block?.actions)
      && block.actions.some(action => action?.value === 'allow_session')
  })
}

function computeStatusKind(agent, requests) {
  if (requests.length) return 'waiting'
  const status = String(agent?.status || '')
  if (activeStates.has(status)) return 'active'
  if (status === 'completed') return 'completed'
  if (status === 'failed') return 'failed'
  if (status === 'closed') return 'closed'
  return status === 'paused' ? 'paused' : 'unknown'
}

function computeStatusLabel(agent, kind) {
  if (kind === 'waiting') return t('subAgentGroup.statusWaiting')
  return {
    queued: t('subAgentGroup.statusQueued'),
    running: t('subAgentGroup.statusRunning'),
    closing: t('subAgentGroup.statusClosing'),
    paused: t('subAgentGroup.statusPaused'),
    completed: t('subAgentGroup.statusCompleted'),
    failed: t('subAgentGroup.statusFailed'),
    closed: t('subAgentGroup.statusClosed'),
  }[agent?.status] || t('subAgentGroup.statusUnknown')
}

function emptyCounts() {
  return { active: 0, waiting: 0, paused: 0, completed: 0, failed: 0, closed: 0, unknown: 0 }
}

function buildAgentView(agent, index) {
  const detail = detailFor(agent)
  const tools = pendingTools(agent)
  const blocks = pendingBlocks(agent)
  const nonTodoBlocks = blocks.filter(item => item?.type !== 'todo_list')
  const historyBlocks = visibleHistoryBlocks(detail)
  const requests = buildRequestRows(agent, detail, tools, nonTodoBlocks, historyBlocks)
  const confirmable = requests.filter(row => row.kind !== 'user_decision')
  const statusKind = computeStatusKind(agent, requests)
  const rawStatus = String(agent?.status || '')
  const canShowStream = rawStatus === 'running' || rawStatus === 'queued'
  const rawStreamPreview = agent?.streaming_preview !== undefined
    ? agent.streaming_preview
    : detail?.streaming_preview
  const rawStreamStatus = agent?.streaming_status !== undefined
    ? agent.streaming_status
    : detail?.streaming_status
  const streamPreview = canShowStream ? String(rawStreamPreview || '').replace(/\s+/g, ' ').trim() : ''
  const streamStatus = canShowStream ? String(rawStreamStatus || '').replace(/\s+/g, ' ').trim() : ''
  return {
    key: agentKey(agent, index),
    agent,
    statusKind,
    statusLabel: computeStatusLabel(agent, statusKind),
    progress: computeProgress(agent, detail, blocks, historyBlocks),
    requests,
    confirmable,
    canAllowSession: computeCanAllowSession(tools, nonTodoBlocks),
    summary: detail.summary || agent?.summary || detail.status_message || agent?.status_message || t('subAgentGroup.unknown'),
    streamingLine: streamPreview || streamStatus,
    streamingTitle: [streamStatus, streamPreview].filter(Boolean).join(' · '),
    canPause: rawStatus === 'queued' || rawStatus === 'running',
    canResume: rawStatus === 'paused' && confirmable.length === 0,
    canStop: rawStatus === 'queued' || rawStatus === 'running' || rawStatus === 'paused',
  }
}

const agentViews = computed(() => props.agents.map((agent, index) => buildAgentView(agent, index)))

// Group by team tag so a spawn_team squad reads as one team instead of a flat
// list of loose threads. Named teams first; ungrouped singles collapse into a
// trailing keyless group with no header.
const teamGroups = computed(() => {
  const map = new Map()
  for (const view of agentViews.value) {
    const key = String(view.agent?.team || '')
    if (!map.has(key)) map.set(key, { team: key, items: [], counts: emptyCounts() })
    const group = map.get(key)
    group.items.push(view)
    group.counts[view.statusKind] = (group.counts[view.statusKind] || 0) + 1
  }
  return Array.from(map.values())
    .sort((a, b) => (a.team ? 0 : 1) - (b.team ? 0 : 1))
})

const totals = computed(() => {
  const counts = emptyCounts()
  for (const group of teamGroups.value) {
    for (const key of Object.keys(counts)) counts[key] += group.counts[key]
  }
  return counts
})

const hasTeams = computed(() => teamGroups.value.some(group => group.team))

// In the focused single-agent detail pane (compact + exactly one agent) the
// surrounding overlay chrome already identifies the agent, so "子 Agent · 1
// 个线程" reads as noise; show the role directly instead.
const groupTitle = computed(() => {
  if (props.compact && props.agents.length === 1) {
    return props.agents[0]?.role || t('subAgentGroup.subAgent')
  }
  const named = teamGroups.value.filter(group => group.team)
  if (named.length === 1 && named[0].items.length === props.agents.length) {
    return `${named[0].team} · ${props.agents.length}`
  }
  return t('subAgentGroup.groupTitle', { count: props.agents.length })
})
const groupEyebrow = computed(() => (hasTeams.value ? t('subAgentGroup.teamEyebrow') : t('subAgentGroup.liveGroup')))
</script>

<template>
  <section
    class="subagent-group"
    :class="{ compact }"
    :aria-labelledby="!hideHeader ? titleId : undefined"
    :aria-label="hideHeader ? groupTitle : undefined"
  >
    <header v-if="!hideHeader" class="subagent-group-head">
      <div>
        <span class="subagent-eyebrow">{{ groupEyebrow }}</span>
        <h3 :id="titleId">{{ groupTitle }}</h3>
      </div>
      <div class="subagent-group-counts" aria-live="polite">
        <span v-if="totals.active" class="state-chip active">{{ t('subAgentGroup.activeCount', { count: totals.active }) }}</span>
        <span v-if="totals.waiting" class="state-chip waiting">{{ t('subAgentGroup.waitingCount', { count: totals.waiting }) }}</span>
        <span v-if="totals.paused" class="state-chip paused">{{ tt('subAgentGroup.pausedCount', '{count} 暂停', '{count} paused', { count: totals.paused }) }}</span>
        <span v-if="totals.completed" class="state-chip completed">{{ t('subAgentGroup.completedCount', { count: totals.completed }) }}</span>
        <span v-if="totals.failed" class="state-chip failed">{{ tt('subAgentGroup.failedCount', '{count} 失败', '{count} failed', { count: totals.failed }) }}</span>
        <span v-if="totals.closed" class="state-chip closed">{{ tt('subAgentGroup.closedCount', '{count} 关闭', '{count} closed', { count: totals.closed }) }}</span>
        <span v-if="totals.unknown" class="state-chip unknown">{{ tt('subAgentGroup.unknownCount', '{count} 未知', '{count} unknown', { count: totals.unknown }) }}</span>
      </div>
    </header>

    <div class="subagent-list" role="list" :aria-label="t('subAgentGroup.listAria')">
      <template v-for="group in teamGroups" :key="group.team || '_solo'">
        <div v-if="group.team" class="subagent-team-head">
          <span class="subagent-team-name">{{ group.team }}</span>
          <span class="subagent-team-counts">
            <span v-if="group.counts.active" class="state-chip active">{{ t('subAgentGroup.activeCount', { count: group.counts.active }) }}</span>
            <span v-if="group.counts.waiting" class="state-chip waiting">{{ t('subAgentGroup.waitingCount', { count: group.counts.waiting }) }}</span>
            <span v-if="group.counts.paused" class="state-chip paused">{{ tt('subAgentGroup.pausedCount', '{count} 暂停', '{count} paused', { count: group.counts.paused }) }}</span>
            <span v-if="group.counts.completed" class="state-chip completed">{{ t('subAgentGroup.completedCount', { count: group.counts.completed }) }}</span>
            <span v-if="group.counts.failed" class="state-chip failed">{{ tt('subAgentGroup.failedCount', '{count} 失败', '{count} failed', { count: group.counts.failed }) }}</span>
            <span v-if="group.counts.closed" class="state-chip closed">{{ tt('subAgentGroup.closedCount', '{count} 关闭', '{count} closed', { count: group.counts.closed }) }}</span>
            <span v-if="group.counts.unknown" class="state-chip unknown">{{ tt('subAgentGroup.unknownCount', '{count} 未知', '{count} unknown', { count: group.counts.unknown }) }}</span>
          </span>
        </div>
        <article
          v-for="view in group.items"
          :key="view.key"
          class="subagent-row"
          :class="`is-${view.statusKind}`"
          role="listitem"
        >
          <div class="subagent-row-top">
            <button
              type="button"
              class="subagent-row-main"
              :aria-label="t('subAgentGroup.viewDetailsAria', { role: view.agent.role || t('subAgentGroup.subAgent') })"
              @click="emit('open-agent', view.agent)"
            >
              <span class="state-dot" :class="view.statusKind" aria-hidden="true"></span>
              <span class="subagent-copy">
                <span class="subagent-role-line">
                  <strong>{{ view.agent.role || t('subAgentGroup.unknownRole') }}</strong>
                  <span class="state-text" :class="view.statusKind">{{ view.statusLabel }}</span>
                </span>
                <span class="subagent-objective" :title="view.agent.objective || t('subAgentGroup.unknownObjective')">{{ view.agent.objective || t('subAgentGroup.unknownObjective') }}</span>
                <span class="subagent-summary" :title="view.summary">{{ view.summary }}</span>
                <span
                  v-if="view.streamingLine"
                  class="subagent-streaming-preview"
                  :title="view.streamingTitle"
                >
                  <span class="subagent-streaming-text">{{ view.streamingLine }}</span>
                  <span class="subagent-streaming-caret" aria-hidden="true"></span>
                </span>
              </span>
              <span v-if="view.progress" class="subagent-progress-copy">
                <span
                  v-if="view.progress.total != null && view.progress.total > 0"
                  class="progress-track"
                  role="progressbar"
                  :aria-label="t('subAgentGroup.progressAria', { role: view.agent.role || t('subAgentGroup.subAgent') })"
                  aria-valuemin="0"
                  :aria-valuemax="view.progress.total"
                  :aria-valuenow="view.progress.current ?? 0"
                >
                  <i :style="{ width: `${Math.min(100, Math.max(0, ((view.progress.current ?? 0) / view.progress.total) * 100))}%` }"></i>
                </span>
                <span class="progress-value">
                  <template v-if="view.progress.current != null || view.progress.total != null">
                    {{ view.progress.current ?? t('subAgentGroup.unknown') }} / {{ view.progress.total ?? t('subAgentGroup.unknown') }}
                  </template>
                  <template v-else>{{ view.progress.label || t('subAgentGroup.unknown') }}</template>
                </span>
              </span>
            </button>

            <div
              v-if="view.canPause || view.canResume || view.canStop"
              class="subagent-row-controls"
              :aria-label="tt('subAgentGroup.controlsAria', '{role} 控制', '{role} controls', { role: view.agent.role || t('subAgentGroup.subAgent') })"
            >
              <button
                v-if="view.canPause"
                type="button"
                class="lifecycle-btn"
                :disabled="Boolean(decisionBusy[view.agent.agent_id])"
                :aria-busy="Boolean(decisionBusy[view.agent.agent_id])"
                :title="t('assistant.pause')"
                :aria-label="t('assistant.pauseAgent')"
                @click.stop="emit('pause-agent', view.agent)"
              >
                <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
                  <rect x="3.5" y="2.5" width="3.2" height="11" rx="0.9" fill="currentColor" />
                  <rect x="9.3" y="2.5" width="3.2" height="11" rx="0.9" fill="currentColor" />
                </svg>
              </button>
              <button
                v-if="view.canResume"
                type="button"
                class="lifecycle-btn resume"
                :disabled="Boolean(decisionBusy[view.agent.agent_id])"
                :aria-busy="Boolean(decisionBusy[view.agent.agent_id])"
                :title="tt('subAgentGroup.resume', '恢复', 'Resume')"
                :aria-label="tt('subAgentGroup.resumeAgent', '恢复子 Agent', 'Resume sub-agent')"
                @click.stop="emit('resume-agent', view.agent)"
              >
                <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
                  <path d="M4.5 2.75l8.25 5.25-8.25 5.25V2.75z" fill="currentColor" />
                </svg>
              </button>
              <button
                v-if="view.canStop"
                type="button"
                class="lifecycle-btn danger"
                :disabled="Boolean(decisionBusy[view.agent.agent_id])"
                :aria-busy="Boolean(decisionBusy[view.agent.agent_id])"
                :title="t('assistant.stop')"
                :aria-label="t('assistant.stopAgent')"
                @click.stop="emit('stop-agent', view.agent)"
              >
                <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
                  <rect x="3" y="3" width="10" height="10" rx="1.8" fill="currentColor" />
                </svg>
              </button>
            </div>
          </div>

          <div
            v-if="view.requests.length"
            class="request-stack"
            :aria-label="t('subAgentGroup.pendingRequestsAria', { role: view.agent.role || t('subAgentGroup.subAgent') })"
          >
            <section
              v-for="row in view.requests"
              :key="row.key"
              class="request-card"
              :class="`kind-${row.kind}`"
            >
              <div class="request-title">
                <span class="request-kind" :class="`kind-${row.kind}`">{{ row.typeLabel }}</span>
                <strong :title="row.name">{{ row.name }}</strong>
                <span class="risk-chip" :class="row.riskClass">
                  {{ t('subAgentGroup.riskValue', { risk: row.riskText }) }}
                </span>
              </div>
              <dl class="request-facts">
                <div><dt>{{ t('subAgentGroup.factArguments') }}</dt><dd :title="row.argsText"><code>{{ row.argsText }}</code></dd></div>
                <div><dt>{{ t('subAgentGroup.factScope') }}</dt><dd :title="row.scopeText">{{ row.scopeText }}</dd></div>
                <div><dt>{{ t('subAgentGroup.factPermission') }}</dt><dd :title="row.permissionText">{{ row.permissionText }}</dd></div>
              </dl>
            </section>

            <div v-if="view.confirmable.length" class="request-actions">
              <span class="request-action-note">
                {{ view.confirmable.length > 1
                  ? t('subAgentGroup.actionsApplyTo', { count: view.confirmable.length })
                  : t('subAgentGroup.confirmationVersionNote') }}
              </span>
              <button
                type="button"
                class="request-action danger"
                :disabled="Boolean(decisionBusy[view.agent.agent_id])"
                :aria-busy="Boolean(decisionBusy[view.agent.agent_id])"
                @click="emit('confirm', view.agent, 'deny')"
              >{{ t('assistant.deny') }}</button>
              <button
                type="button"
                class="request-action allow-once"
                :disabled="Boolean(decisionBusy[view.agent.agent_id])"
                :aria-busy="Boolean(decisionBusy[view.agent.agent_id])"
                @click="emit('confirm', view.agent, 'allow')"
              >{{ t(view.confirmable.length > 1 ? 'subAgentGroup.allowAllOnce' : 'subAgentGroup.allowOnce') }}</button>
              <button
                v-if="view.canAllowSession"
                type="button"
                class="request-action session"
                :disabled="Boolean(decisionBusy[view.agent.agent_id])"
                :aria-busy="Boolean(decisionBusy[view.agent.agent_id])"
                :title="t('subAgentGroup.allowSessionHint')"
                @click="emit('confirm', view.agent, 'allow_session')"
              >{{ t('subAgentGroup.allowSession') }}</button>
            </div>
            <div v-else class="request-actions">
              <span class="request-action-note">
                {{ compact
                  ? tt('subAgentGroup.decisionReplyHintCompact', '此问题需要文字决策：请使用下方引导输入框回复后继续。', 'This decision needs input: reply using the steering box below to continue.')
                  : tt('subAgentGroup.decisionReplyHint', '此问题需要文字决策：请在运行中心发送引导消息回复并继续。', 'This decision needs input: open Run Center to reply with a steering message and continue.') }}
              </span>
              <button
                v-if="!compact"
                type="button"
                class="request-action reply-action"
                @click="emit('open-agent', view.agent)"
              >{{ tt('subAgentGroup.replyInCenter', '去回复', 'Reply') }}</button>
            </div>
          </div>
        </article>
      </template>
    </div>

    <footer class="subagent-group-foot">
      <span>{{ t('subAgentGroup.todoHint') }}</span>
      <button type="button" class="open-center" @click="emit('open-center')">{{ t('subAgentGroup.openRunCenter') }}</button>
    </footer>
  </section>
</template>

<style scoped>
.subagent-group {
  container-type: inline-size;
  width: 100%;
  min-width: 0;
  margin: 10px 0 4px;
  overflow: hidden;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--card-bg);
  color: var(--fg);
}
.subagent-group-head,
.subagent-group-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
}
.subagent-group-head {
  border-bottom: 1px solid var(--border);
}
.subagent-eyebrow {
  display: block;
  margin-bottom: 2px;
  color: var(--muted);
  font-size: 10px;
  letter-spacing: .08em;
  text-transform: uppercase;
}
.subagent-group h3 {
  margin: 0;
  color: var(--fg-strong);
  font-size: 13px;
}
.subagent-group-counts {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 5px;
}
.state-chip,
.request-kind,
.risk-chip {
  display: inline-flex;
  align-items: center;
  min-height: 20px;
  padding: 2px 7px;
  border-radius: 6px;
  font-size: 10px;
  font-weight: 650;
}
.state-chip.active {
  color: var(--accent);
  background: color-mix(in srgb, var(--accent) 12%, transparent);
}
.state-chip.waiting,
.state-chip.paused {
  color: var(--warn);
  background: color-mix(in srgb, var(--warn) 13%, transparent);
}
.state-chip.completed {
  color: var(--ok);
  background: color-mix(in srgb, var(--ok) 12%, transparent);
}
.state-chip.failed {
  color: var(--err);
  background: color-mix(in srgb, var(--err) 12%, transparent);
}
.state-chip.closed,
.state-chip.unknown {
  color: var(--muted);
  background: color-mix(in srgb, var(--fg) 7%, transparent);
}
/* request-kind is colored per operation type so 工具调用 / command_plan /
   user_decision stay visually distinguishable everywhere this card renders. */
.request-kind {
  color: var(--muted);
  background: color-mix(in srgb, var(--fg) 8%, transparent);
}
.request-kind.kind-tool {
  color: var(--accent);
  background: color-mix(in srgb, var(--accent) 14%, transparent);
}
.request-kind.kind-command {
  color: var(--fg-strong);
  background: color-mix(in srgb, var(--fg) 13%, transparent);
}
.request-kind.kind-user_decision {
  color: var(--warn);
  background: color-mix(in srgb, var(--warn) 16%, transparent);
}
.subagent-list {
  display: flex;
  flex-direction: column;
}
.subagent-team-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 12px;
  background: color-mix(in srgb, var(--accent) 7%, transparent);
  border-top: 1px solid var(--border);
}
.subagent-team-head:first-child {
  border-top: 0;
}
.subagent-team-name {
  color: var(--accent);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: .03em;
}
.subagent-team-counts {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 5px;
}
.subagent-row + .subagent-row {
  border-top: 1px solid var(--border);
}
.subagent-row-top {
  display: flex;
  align-items: flex-start;
  min-width: 0;
}
.subagent-row-main {
  display: grid;
  flex: 1 1 auto;
  min-width: 0;
  grid-template-columns: 8px minmax(0, 1fr) auto;
  gap: 9px;
  align-items: start;
  padding: 10px 12px;
  border: 0;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}
.subagent-row-controls {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 2px;
  padding: 8px 8px 0 0;
}
.lifecycle-btn {
  display: inline-flex;
  width: 24px;
  height: 24px;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.lifecycle-btn:hover:not(:disabled) {
  background: color-mix(in srgb, var(--accent) 12%, transparent);
  color: var(--fg-strong);
}
.lifecycle-btn.resume:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ok) 14%, transparent);
  color: var(--ok);
}
.lifecycle-btn.danger:hover:not(:disabled) {
  background: color-mix(in srgb, var(--err) 14%, transparent);
  color: var(--err);
}
.lifecycle-btn:disabled {
  opacity: .45;
  cursor: not-allowed;
}
.subagent-row-main:hover {
  background: color-mix(in srgb, var(--accent) 6%, transparent);
}
.subagent-row-main:focus-visible,
.lifecycle-btn:focus-visible,
.request-action:focus-visible,
.open-center:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}
.state-dot {
  width: 8px;
  height: 8px;
  margin-top: 5px;
  border-radius: 50%;
  background: var(--muted);
}
.state-dot.active {
  background: var(--accent);
  animation: subagent-pulse 1.5s ease-in-out infinite;
}
.state-dot.waiting,
.state-dot.paused {
  background: var(--warn);
}
.state-dot.completed {
  background: var(--ok);
}
.state-dot.failed {
  background: var(--err);
}
.state-dot.closed,
.state-dot.unknown {
  background: var(--muted);
}
.subagent-copy {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 3px;
}
.subagent-role-line {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 7px;
}
.subagent-role-line strong,
.subagent-objective,
.subagent-summary {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subagent-role-line strong {
  color: var(--fg-strong);
  font-size: 12px;
}
.state-text {
  color: var(--muted);
  font-size: 10px;
}
.state-text.completed { color: var(--ok); }
.state-text.failed { color: var(--err); }
.state-text.waiting,
.state-text.paused { color: var(--warn); }
.subagent-objective {
  font-size: 11.5px;
}
.subagent-summary {
  color: var(--muted);
  font-size: 10.5px;
}
.subagent-streaming-preview {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 4px;
  color: var(--muted);
  font: 10.5px/1.35 var(--mono);
  opacity: .9;
}
.subagent-streaming-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subagent-streaming-caret {
  width: 4px;
  height: 10px;
  flex: 0 0 auto;
  border-radius: 1px;
  background: color-mix(in srgb, var(--accent) 75%, transparent);
  animation: subagent-caret-blink 1.1s steps(2, start) infinite;
}
.subagent-progress-copy {
  display: flex;
  width: 92px;
  flex-direction: column;
  gap: 4px;
  align-items: flex-end;
}
.progress-track {
  width: 76px;
  height: 4px;
  overflow: hidden;
  border-radius: 999px;
  background: color-mix(in srgb, var(--fg) 12%, transparent);
}
.progress-track i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
}
.progress-value {
  max-width: 100%;
  overflow: hidden;
  color: var(--muted);
  font: 10px/1.2 var(--mono);
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* Each pending request is its own flat card (border + thin warn accent on the
   left edge). Earlier this wrapped every card in a second, tinted, rounded
   outer box — a "box inside a box" that read like a markdown admonition/tip
   callout rather than a settings-app status row. One flat card per request,
   indented under its agent row, is enough to say "needs you". */
.request-stack {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0 12px 8px 29px;
}
.request-card {
  min-width: 0;
  padding: 8px 8px 8px 9px;
  border: 1px solid var(--border);
  border-left: 3px solid color-mix(in srgb, var(--warn) 55%, var(--border));
  border-radius: 8px;
  background: var(--card-bg);
}
.request-title {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.request-title strong {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  color: var(--fg-strong);
  font: 11px/1.4 var(--mono);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.risk-chip {
  color: var(--muted);
  background: color-mix(in srgb, var(--fg) 7%, transparent);
}
.risk-chip.risk-high,
.risk-chip.risk-critical {
  color: var(--err);
  background: color-mix(in srgb, var(--err) 11%, transparent);
}
.risk-chip.risk-medium,
.risk-chip.risk-medium-high {
  color: var(--warn);
  background: color-mix(in srgb, var(--warn) 11%, transparent);
}
.request-facts {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 5px 10px;
  margin: 8px 0 0;
}
.request-facts div {
  display: grid;
  min-width: 0;
  grid-template-columns: 66px minmax(0, 1fr);
  gap: 6px;
}
.request-facts dt {
  color: var(--muted);
  font-size: 10px;
}
.request-facts dd {
  min-width: 0;
  overflow: hidden;
  margin: 0;
  font-size: 10.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.request-facts code {
  color: inherit;
  font-size: 10px;
}
.request-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 6px;
}
.request-action-note {
  min-width: 0;
  flex: 1;
  color: var(--muted);
  font-size: 10px;
}
.request-action,
.open-center {
  min-height: 27px;
  padding: 0 9px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: transparent;
  color: var(--fg);
  font-size: 11px;
  cursor: pointer;
}
.request-action:hover,
.open-center:hover {
  background: color-mix(in srgb, var(--fg) 7%, transparent);
}
.request-action.danger {
  color: var(--err);
  border-color: color-mix(in srgb, var(--err) 35%, var(--border));
}
.request-action.allow-once,
.request-action.session {
  color: var(--warn);
  border-color: color-mix(in srgb, var(--warn) 38%, var(--border));
}
.request-action.reply-action {
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 38%, var(--border));
}
.request-action:disabled {
  opacity: .5;
  cursor: not-allowed;
}
.subagent-group-foot {
  border-top: 1px solid var(--border);
  color: var(--muted);
  font-size: 10.5px;
}
.open-center {
  flex: 0 0 auto;
  color: var(--accent);
}
.compact {
  margin: 0;
}
/* compact is only ever used for the single-agent focus-layer detail pane
   (see AssistantPanel's assistant-agent-center-detail): the surrounding
   overlay chrome already frames "子 Agent 运行中心" and identifies the agent,
   so the group eyebrow/counts and the "打开运行中心" footer are redundant. */
.compact .subagent-group-head {
  padding: 8px 12px;
}
.compact .subagent-eyebrow,
.compact .subagent-group-counts {
  display: none;
}
.compact .subagent-group-foot {
  display: none;
}
.compact .subagent-objective,
.compact .subagent-summary {
  white-space: normal;
  overflow-wrap: anywhere;
}
@keyframes subagent-pulse {
  50% { opacity: .35; transform: scale(.82); }
}
@keyframes subagent-caret-blink {
  50% { opacity: .2; }
}
@container (max-width: 560px) {
  .subagent-group-head,
  .subagent-group-foot {
    align-items: flex-start;
    flex-direction: column;
  }
  .subagent-group-counts {
    justify-content: flex-start;
  }
  .subagent-row-top {
    flex-wrap: wrap;
  }
  .subagent-row-main {
    grid-template-columns: 8px minmax(0, 1fr);
  }
  .subagent-row-controls {
    padding: 4px 10px 8px 26px;
  }
  .subagent-progress-copy {
    width: 100%;
    grid-column: 2;
    align-items: flex-start;
  }
  .progress-track {
    width: min(180px, 100%);
  }
  .request-stack {
    margin-left: 12px;
  }
  .request-facts {
    grid-template-columns: 1fr;
  }
  .request-action-note {
    flex-basis: 100%;
  }
}
@media (prefers-reduced-motion: reduce) {
  .state-dot.active,
  .state-dot.waiting,
  .subagent-streaming-caret {
    animation: none;
  }
}
</style>
