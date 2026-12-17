<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  api,
  type AgentGrantConstraints,
  type AgentGrantCreateBody,
  type AgentGrantIssued,
  type AgentGrantItem,
  type AgentGrantScope,
  type AgentGrantStatus,
} from '../api'
import { formatDate } from '../format'

const SCOPE_LABELS: Record<AgentGrantScope, string> = {
  'quality:read': 'Чтение ответов и трейсов',
  'quality:propose': 'Создание инцидентов и предложений',
  'quality:evaluate': 'Запуск eval-прогонов',
}

const STATUS_LABELS: Record<AgentGrantStatus, string> = {
  pending_claim: 'ожидает обмена',
  active: 'активен',
  expired: 'истёк',
  revoked: 'отозван',
}

const items = ref<AgentGrantItem[]>([])
const loading = ref(true)
const busy = ref(false)
const revoking = ref<string | null>(null)
const error = ref('')
const info = ref('')
const issued = ref<AgentGrantIssued | null>(null)
const copied = ref(false)

const reason = ref('')
const scopes = ref<AgentGrantScope[]>(['quality:read'])
const showConstraints = ref(false)
const sessionId = ref('')
const messageId = ref('')
const incidentId = ref('')
const channel = ref('')

const canCreate = computed(
  () => reason.value.trim().length > 0 && scopes.value.length > 0 && !busy.value,
)

onMounted(load)

async function load() {
  loading.value = true
  error.value = ''
  try {
    items.value = (await api.agentGrants()).items
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось загрузить доступы'
  } finally {
    loading.value = false
  }
}

function toggleScope(scope: AgentGrantScope) {
  scopes.value = scopes.value.includes(scope)
    ? scopes.value.filter((item) => item !== scope)
    : [...scopes.value, scope]
}

function constraintsPayload(): AgentGrantConstraints | null {
  const result: AgentGrantConstraints = {}
  if (sessionId.value.trim()) result.session_id = sessionId.value.trim()
  if (messageId.value.trim()) {
    const parsed = Number(messageId.value)
    if (!Number.isInteger(parsed) || parsed <= 0) {
      error.value = 'message_id должен быть положительным целым числом'
      return null
    }
    result.message_id = parsed
  }
  if (incidentId.value.trim()) result.incident_id = incidentId.value.trim()
  if (channel.value.trim()) result.channel = channel.value.trim()
  if (result.message_id && !result.session_id) {
    error.value = 'Для ограничения по сообщению укажите session_id'
    return null
  }
  return result
}

async function create() {
  if (!reason.value.trim()) {
    error.value = 'Укажите причину выдачи доступа'
    return
  }
  if (!scopes.value.length) {
    error.value = 'Выберите хотя бы одно право'
    return
  }
  if (showConstraints.value) {
    const constraints = constraintsPayload()
    if (constraints === null) return
  }
  busy.value = true
  error.value = ''
  info.value = ''
  copied.value = false
  try {
    const constraints = showConstraints.value ? constraintsPayload() || {} : {}
    const body: AgentGrantCreateBody = {
      reason: reason.value.trim(),
      scopes: scopes.value,
      ...(Object.keys(constraints).length ? { constraints } : {}),
    }
    issued.value = await api.createAgentGrant(body)
    reason.value = ''
    sessionId.value = ''
    messageId.value = ''
    incidentId.value = ''
    channel.value = ''
    info.value = 'Доступ выдан. Claim-код показывается один раз — скопируйте его сейчас.'
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось выдать доступ'
  } finally {
    busy.value = false
  }
}

async function revoke(item: AgentGrantItem) {
  if (!confirm(`Отозвать доступ «${item.reason}»?`)) return
  revoking.value = item.id
  error.value = ''
  info.value = ''
  try {
    await api.revokeAgentGrant(item.id)
    info.value = 'Доступ отозван'
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось отозвать доступ'
  } finally {
    revoking.value = null
  }
}

async function copyClaim() {
  if (!issued.value) return
  try {
    await navigator.clipboard.writeText(issued.value.claim_code)
    copied.value = true
    setTimeout(() => (copied.value = false), 2000)
  } catch {
    error.value = 'Не удалось скопировать автоматически — выделите код вручную'
  }
}

function onConstraintsToggle(event: Event) {
  showConstraints.value = (event.target as HTMLDetailsElement).open
}

function statusClass(status: AgentGrantStatus): string {
  if (status === 'active') return 'badge--ok'
  if (status === 'pending_claim') return 'badge--warn'
  if (status === 'revoked') return 'badge--no'
  return 'badge--muted'
}

function statusText(item: AgentGrantItem): string {
  if (item.status === 'pending_claim') {
    return `ожидает обмена до ${formatDate(item.claim_expires_at)}`
  }
  if (item.status === 'active' && item.token_expires_at) {
    return `действует до ${formatDate(item.token_expires_at)}`
  }
  return STATUS_LABELS[item.status]
}

function constraintsText(item: AgentGrantItem): string {
  const parts: string[] = []
  if (item.constraints.session_id) parts.push(`сессия ${item.constraints.session_id}`)
  if (item.constraints.message_id) parts.push(`сообщение ${item.constraints.message_id}`)
  if (item.constraints.incident_id) parts.push(`инцидент ${item.constraints.incident_id}`)
  if (item.constraints.channel) parts.push(`канал ${item.constraints.channel}`)
  return parts.length ? parts.join(', ') : 'без ограничений'
}
</script>

<template>
  <div class="agent-access">
    <p class="hint">
      Временный доступ для AI-агента: ссылка, токен и права на чтение или подготовку изменений.
      Claim-код показывается один раз. После обмена агент получает bearer-токен на 60 минут;
      продлить его нельзя, доступ можно отозвать в любой момент. Токен не открывает админку и
      не позволяет активировать промпты, навыки или другие изменения.
    </p>

    <section class="card create">
      <div class="toolbar">
        <strong>Выдать доступ агенту</strong>
        <span class="toolbar__spacer" />
        <span class="toolbar__hint">TTL токена — 60 минут</span>
      </div>
      <div class="create__body">
        <label class="field">
          Причина выдачи
          <input
            v-model="reason"
            maxlength="500"
            placeholder="Например: разбор ответа в сессии администратора"
          />
        </label>

        <fieldset class="scopes">
          <legend>Права</legend>
          <label v-for="scope in (Object.keys(SCOPE_LABELS) as AgentGrantScope[])" :key="scope" class="check">
            <input
              type="checkbox"
              :checked="scopes.includes(scope)"
              @change="toggleScope(scope)"
            />
            <span>
              {{ SCOPE_LABELS[scope] }}
              <code>{{ scope }}</code>
            </span>
          </label>
        </fieldset>

        <details class="constraints" @toggle="onConstraintsToggle">
          <summary>Ограничить доступ конкретным объектом</summary>
          <div class="constraints__grid">
            <label class="field">
              session_id
              <input v-model="sessionId" maxlength="128" placeholder="необязательно" />
            </label>
            <label class="field">
              message_id
              <input
                v-model="messageId"
                type="number"
                min="1"
                placeholder="необязательно"
                :disabled="!sessionId.trim()"
              />
            </label>
            <label class="field">
              incident_id
              <input v-model="incidentId" maxlength="128" placeholder="необязательно" />
            </label>
            <label class="field">
              Канал
              <select v-model="channel">
                <option value="">любой</option>
                <option value="widget">widget</option>
                <option value="vk">vk</option>
                <option value="max">max</option>
                <option value="email">email</option>
                <option value="sms">sms</option>
              </select>
            </label>
          </div>
          <p class="hint">
            Ограничения проверяются платформой при каждом вызове агента. message_id требует
            session_id.
          </p>
        </details>

        <div class="create__actions">
          <button class="btn btn--primary" type="button" :disabled="!canCreate" @click="create">
            <span v-if="busy" class="spinner" />
            Выдать доступ
          </button>
          <span class="toolbar__hint">После выдачи код нельзя будет посмотреть повторно</span>
        </div>
      </div>
      <p v-if="error" class="notice notice--error">{{ error }}</p>
      <p v-if="info" class="notice notice--success">{{ info }}</p>

      <div v-if="issued" class="claim">
        <p class="claim__title">Claim-код — показывается один раз</p>
        <div class="claim__code">
          <code>{{ issued.claim_code }}</code>
          <button class="btn btn--small" type="button" @click="copyClaim">
            {{ copied ? 'Скопировано' : 'Скопировать' }}
          </button>
        </div>
        <p class="claim__hint">
          Действует до {{ formatDate(issued.claim_expires_at) }}. Агент обменивает его на токен
          через <code>POST /v1/agent/grants/exchange</code>; токен будет действовать
          {{ issued.token_ttl_minutes }} минут.
        </p>
      </div>
    </section>

    <section class="card list">
      <div class="toolbar">
        <strong>Выданные доступы</strong>
        <span class="toolbar__spacer" />
        <button class="btn btn--small" type="button" :disabled="loading" @click="load">
          Обновить
        </button>
      </div>
      <p v-if="loading" class="empty"><span class="spinner" /> Загрузка…</p>
      <p v-else-if="!items.length" class="empty">Доступов агенту пока нет</p>
      <div v-else class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Причина</th>
              <th>Права</th>
              <th>Ограничения</th>
              <th>Статус</th>
              <th>Создан</th>
              <th />
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in items" :key="item.id">
              <td>
                {{ item.reason }}
                <span class="sub">выдал: {{ item.issued_by }}</span>
              </td>
              <td>
                <span v-for="scope in item.scopes" :key="scope" class="badge badge--format">
                  {{ scope }}
                </span>
              </td>
              <td>{{ constraintsText(item) }}</td>
              <td>
                <span class="badge" :class="statusClass(item.status)">{{ statusText(item) }}</span>
              </td>
              <td class="nowrap">{{ formatDate(item.created_at) }}</td>
              <td class="actions">
                <button
                  v-if="item.status !== 'revoked'"
                  class="btn btn--small btn--danger"
                  type="button"
                  :disabled="revoking === item.id"
                  @click="revoke(item)"
                >
                  <span v-if="revoking === item.id" class="spinner" />
                  Отозвать
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>

<style scoped>
.agent-access {
  display: grid;
  gap: 16px;
}

.hint {
  margin: 0;
  color: var(--muted);
  line-height: 1.5;
}

.create__body {
  padding: 16px;
  display: grid;
  gap: 14px;
}

.field {
  display: grid;
  gap: 6px;
  color: var(--muted);
  font-size: 0.9rem;
}

.field input,
.field select {
  width: 100%;
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  background: #fff;
}

.scopes {
  border: 0;
  padding: 0;
  margin: 0;
  display: grid;
  gap: 8px;
}

.scopes legend {
  padding: 0;
  margin-bottom: 8px;
  color: var(--muted);
  font-size: 0.9rem;
}

.check {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  cursor: pointer;
}

.check code {
  margin-left: 6px;
  color: var(--muted);
  font-size: 0.8rem;
}

.constraints {
  border-top: 1px solid var(--border);
  padding-top: 12px;
}

.constraints summary {
  cursor: pointer;
  color: var(--brand-dark);
  font-weight: 600;
}

.constraints__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
  margin: 14px 0 8px;
}

.create__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.claim {
  margin: 0 16px 16px;
  padding: 14px 16px;
  border: 1px solid var(--brand);
  border-radius: 10px;
  background: var(--brand-soft);
}

.claim__title {
  margin: 0 0 8px;
  font-weight: 700;
  color: var(--brand-dark);
}

.claim__code {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.claim__code code {
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid var(--border);
  word-break: break-all;
}

.claim__hint {
  margin: 10px 0 0;
  color: var(--muted);
  font-size: 0.85rem;
}

.claim__hint code {
  color: var(--text);
}

.list .badge {
  margin-right: 4px;
}
</style>
