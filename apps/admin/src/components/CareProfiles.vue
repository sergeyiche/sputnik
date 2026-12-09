<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { api, type CareProfileDetail, type CareProfileSummary } from '../api'
import { formatDate } from '../format'
import { adminRoute, navigate } from '../router'

const items = ref<CareProfileSummary[]>([])
const total = ref(0)
const loading = ref(false)
const loadingMore = ref(false)
const error = ref('')
const selectedId = ref<number | null>(null)
const detail = ref<CareProfileDetail | null>(null)
const detailLoading = ref(false)

const ROLE_LABELS: Record<string, string> = {
  patient: 'пациент',
  caregiver: 'близкий',
  other: 'другое',
  unknown: 'неизвестно',
}

const STATUS_LABELS: Record<string, string> = {
  active: 'активен',
  paused: 'пауза',
  closed: 'закрыт',
}

const CONTACT_LABELS: Record<string, string> = {
  phone: 'Телефон',
  email: 'Email',
  max: 'MAX',
  vk: 'VK',
}

const CONTACT_STATUS: Record<string, string> = {
  unverified: 'не подтверждён',
  invited: 'приглашён',
  bound: 'привязан',
  blocked: 'заблокирован',
  invalid: 'неверный',
}

const CONSENT_SCOPES: Record<string, string> = {
  profile_storage: 'хранение карточки',
  care_messaging: 'сообщения',
  health_data: 'данные о здоровье',
}

onMounted(() => {
  void load()
})

watch(
  () => adminRoute.profileId,
  (id) => {
    if (id && id !== selectedId.value) void select(id, true)
  },
)

async function load(offset = 0) {
  if (offset) loadingMore.value = true
  else loading.value = true
  error.value = ''
  try {
    const page = await api.careProfiles(50, offset)
    items.value = offset ? [...items.value, ...page.items] : page.items
    total.value = page.total
    const target = adminRoute.profileId
    if (target) {
      if (selectedId.value !== target || !detail.value) void select(target, true)
    } else if (!selectedId.value && items.value.length) {
      void select(items.value[0].id, true)
    }
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось загрузить профили'
  } finally {
    loading.value = false
    loadingMore.value = false
  }
}

async function select(id: number, replaceUrl = false) {
  if (selectedId.value === id && detail.value) return
  selectedId.value = id
  if (adminRoute.profileId !== id) {
    navigate({ tab: 'profiles', profileId: id }, { replace: replaceUrl })
  }
  detailLoading.value = true
  error.value = ''
  try {
    detail.value = await api.careProfile(id)
  } catch (exc) {
    detail.value = null
    error.value = exc instanceof Error ? exc.message : 'Не удалось открыть профиль'
  } finally {
    detailLoading.value = false
  }
}

function channelLabel(channel: string): string {
  return CONTACT_LABELS[channel] || channel
}

function consentOn(value: boolean | undefined): string {
  return value ? 'да' : 'нет'
}

function consentClass(value: boolean | undefined): string {
  return value ? 'badge--ok' : 'badge--muted'
}

function sessionHref(sessionId: string): string {
  return `/admin/sessions?session=${encodeURIComponent(sessionId)}`
}

function openSession(sessionId: string) {
  navigate({ tab: 'sessions', sessionId })
}
</script>

<template>
  <section class="card panel">
    <div class="panel__head">
      <h2>Профили</h2>
      <span class="hint">Всего: {{ total }}</span>
      <button class="btn btn--small" type="button" :disabled="loading" @click="load()">
        Обновить
      </button>
    </div>
    <p class="hint">
      Контакты и согласия, которые «Забота» сохранила по этому тенанту. В списке значения
      замаскированы; в карточке профиля видны полностью.
    </p>
    <p v-if="error" class="err">{{ error }}</p>
    <p v-if="loading" class="hint">Загрузка…</p>

    <div class="profiles">
      <aside class="profiles__list">
        <p v-if="!items.length && !loading" class="empty">Профилей пока нет</p>
        <button
          v-for="item in items"
          :key="item.id"
          type="button"
          class="profile-row"
          :class="{ 'is-active': selectedId === item.id }"
          @click="select(item.id)"
        >
          <span class="profile-row__top">
            <strong>{{ item.name || 'Без имени' }}</strong>
            <span class="badge" :class="`badge--${item.status}`">
              {{ STATUS_LABELS[item.status] || item.status }}
            </span>
          </span>
          <span class="profile-row__meta">
            {{ ROLE_LABELS[item.role] || item.role }} · {{ formatDate(item.last_activity_at) }}
          </span>
          <span class="profile-row__channels">
            <span v-for="channel in item.channels" :key="channel" class="badge badge--channel">
              {{ channelLabel(channel) }}
            </span>
            <span v-if="!item.channels.length" class="hint">контактов нет</span>
            <span v-if="item.consent_state.profile_storage" class="badge badge--ok">карточка</span>
          </span>
          <span v-if="item.summary" class="profile-row__summary">{{ item.summary }}</span>
        </button>
        <button
          v-if="items.length < total"
          class="btn btn--small"
          type="button"
          :disabled="loadingMore"
          @click="load(items.length)"
        >
          {{ loadingMore ? 'Загрузка…' : 'Показать ещё' }}
        </button>
      </aside>

      <div class="profiles__detail">
        <p v-if="detailLoading" class="hint">Загрузка профиля…</p>
        <p v-else-if="!detail" class="empty">Выберите профиль</p>
        <template v-else>
          <div class="detail__head">
            <div>
              <h3>{{ detail.name || 'Без имени' }}</h3>
              <p class="hint">
                {{ ROLE_LABELS[detail.role] || detail.role }} ·
                {{ STATUS_LABELS[detail.status] || detail.status }} ·
                карточка v{{ detail.card_version }}
              </p>
            </div>
            <span class="badge badge--muted">{{ formatDate(detail.last_activity_at) }}</span>
          </div>

          <h4>Контакты</h4>
          <p v-if="!detail.contacts.length" class="hint">Контактов пока нет.</p>
          <table v-else class="table">
            <thead>
              <tr>
                <th>Канал</th>
                <th>Значение</th>
                <th>Статус</th>
                <th>Источник</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="contact in detail.contacts" :key="`${contact.channel}-${contact.value}`">
                <td>{{ channelLabel(contact.channel) }}</td>
                <td><code>{{ contact.value }}</code></td>
                <td>{{ CONTACT_STATUS[contact.status] || contact.status }}</td>
                <td class="hint">{{ contact.source }}</td>
              </tr>
            </tbody>
          </table>

          <h4>Согласия</h4>
          <div class="consents">
            <span class="badge" :class="consentClass(detail.consent_state.profile_storage)">
              Карточка: {{ consentOn(detail.consent_state.profile_storage) }}
            </span>
            <span
              v-for="(value, channel) in detail.consent_state.care_messaging"
              :key="channel"
              class="badge"
              :class="consentClass(value)"
            >
              {{ channelLabel(String(channel)) }}: {{ consentOn(value) }}
            </span>
          </div>
          <details v-if="detail.consents.length" class="history">
            <summary>История согласий ({{ detail.consents.length }})</summary>
            <ul>
              <li v-for="(item, index) in detail.consents" :key="index">
                {{ CONSENT_SCOPES[item.scope] || item.scope }}
                <template v-if="item.channel">/{{ channelLabel(item.channel) }}</template>
                — {{ item.granted ? 'выдано' : 'отозвано' }}
                · {{ item.source }} · {{ formatDate(item.created_at) }}
              </li>
            </ul>
          </details>

          <h4>Сессии</h4>
          <p v-if="!detail.sessions.length" class="hint">Сессий пока нет.</p>
          <ul v-else class="session-links">
            <li v-for="session in detail.sessions" :key="session.session_id">
              <a :href="sessionHref(session.session_id)" @click.prevent="openSession(session.session_id)">
                {{ session.session_id }}
              </a>
              <span class="hint">· {{ formatDate(session.linked_at) }}</span>
            </li>
          </ul>

          <h4>Резюме</h4>
          <p v-if="detail.summary" class="summary">{{ detail.summary }}</p>
          <p v-else class="hint">Резюме кейса пока не заполнено.</p>
          <p v-if="detail.digest" class="digest">{{ detail.digest }}</p>
        </template>
      </div>
    </div>
  </section>
</template>

<style scoped>
.panel {
  display: grid;
  gap: 12px;
  padding: 16px;
}

.panel__head,
.profile-row__top,
.detail__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.panel__head h2,
.detail__head h3 {
  margin: 0;
}

.panel__head .btn {
  margin-left: auto;
}

h4 {
  margin: 14px 0 6px;
  font-size: 0.95rem;
}

.hint,
.empty {
  margin: 0;
  color: var(--muted);
}

.err {
  margin: 0;
  color: var(--danger);
}

.profiles {
  display: grid;
  grid-template-columns: minmax(280px, 380px) 1fr;
  gap: 16px;
  align-items: start;
}

.profiles__list {
  display: grid;
  align-content: start;
  gap: 6px;
  max-height: 640px;
  overflow: auto;
}

.profile-row {
  display: grid;
  gap: 4px;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: var(--bg);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.profile-row:hover,
.profile-row.is-active {
  border-color: var(--brand);
  background: var(--brand-soft);
}

.profile-row__meta,
.profile-row__summary,
.digest {
  color: var(--muted);
  font-size: 0.85rem;
}

.profile-row__summary {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.profile-row__channels,
.consents {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.profiles__detail {
  display: grid;
  gap: 6px;
  min-width: 0;
}

.table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.9rem;
}

.table th,
.table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  vertical-align: top;
}

.table th {
  color: var(--muted);
  font-weight: 600;
}

.history summary {
  cursor: pointer;
  color: var(--muted);
}

.history ul {
  margin: 6px 0 0;
  padding-left: 18px;
  color: var(--muted);
  font-size: 0.85rem;
}

.session-links {
  margin: 0;
  padding-left: 18px;
  font-size: 0.9rem;
}

.session-links li {
  margin: 4px 0;
}

.session-links a {
  color: var(--brand-dark);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.summary {
  margin: 0;
  white-space: pre-wrap;
}

.digest {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--bg);
  white-space: pre-wrap;
}

.badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--bg);
  color: var(--muted);
  font-size: 0.75rem;
  white-space: nowrap;
}

.badge--ok {
  background: #e8f7ee;
  color: #166534;
}

.badge--muted {
  background: #f1f5f9;
  color: #475569;
}

.badge--channel {
  background: #eef2ff;
  color: #3730a3;
}

.badge--vk {
  background: #e8f0fe;
  color: #1d4ed8;
}

.badge--active {
  background: #e8f7ee;
  color: #166534;
}

.badge--paused {
  background: #fff7e6;
  color: #92400e;
}

@media (max-width: 900px) {
  .profiles {
    grid-template-columns: 1fr;
  }
}
</style>
