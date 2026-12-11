<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, type SessionSummary, type SessionTranscript } from '../api'
import { formatDate } from '../format'
import { adminRoute, navigate } from '../router'
import TraceModal from './TraceModal.vue'

type ChannelFilter = 'all' | 'widget' | 'max' | 'vk' | 'sms'

const CHANNEL_LABELS: Record<string, string> = {
  widget: 'Виджет',
  max: 'MAX',
  vk: 'VK',
  sms: 'SMS',
  email: 'Email',
}

const STATUS_LABELS: Record<string, string> = {
  stored: 'сохранено',
  received: 'входящее',
  queued: 'в очереди',
  sent: 'отправлено',
  delivered: 'доставлено',
  failed: 'ошибка',
  shadow: 'тень',
  mock_sent: 'mock',
}

const KIND_LABELS: Record<string, string> = {
  nudge: 'возврат к теме',
  contact_ask: 'просьба контакта',
  outreach: 'инициация',
  invite: 'приглашение',
  dialog: '',
  system: 'система',
}

const items = ref<SessionSummary[]>([])
const nextBefore = ref<string | null>(null)
const selectedId = computed(() => adminRoute.sessionId)
const transcript = ref<SessionTranscript | null>(null)
const loadingList = ref(false)
const loadingTranscript = ref(false)
const error = ref('')
const channelFilter = ref<ChannelFilter>('all')
const traceMessageId = ref<number | null>(null)

let disposed = false
let transcriptRequest = 0

watch(
  () => adminRoute.sessionId,
  async (id) => {
    const request = ++transcriptRequest
    error.value = ''
    if (!id) {
      transcript.value = null
      loadingTranscript.value = false
      return
    }

    loadingTranscript.value = true
    try {
      const result = await api.session(id)
      if (request !== transcriptRequest) return
      transcript.value = result
    } catch (exc) {
      if (request !== transcriptRequest) return
      transcript.value = null
      error.value = exc instanceof Error ? exc.message : 'Не удалось открыть диалог'
    } finally {
      if (request === transcriptRequest) loadingTranscript.value = false
    }
  },
  { immediate: true },
)

watch(
  () => adminRoute.traceId,
  (value) => {
    traceMessageId.value = value
  },
  { immediate: true },
)

watch(channelFilter, () => {
  items.value = []
  nextBefore.value = null
  void loadList()
})

onMounted(() => {
  void loadList()
})

onBeforeUnmount(() => {
  disposed = true
  transcriptRequest += 1
})

async function loadList(before?: string) {
  loadingList.value = true
  error.value = ''
  try {
    const channel = channelFilter.value === 'all' ? undefined : channelFilter.value
    const page = await api.sessions(before, channel)
    if (disposed) return
    items.value = before ? [...items.value, ...page.items] : page.items
    nextBefore.value = page.next_before
    if (!adminRoute.sessionId && adminRoute.tab === 'sessions' && items.value.length) {
      navigate(
        { tab: 'sessions', sessionId: items.value[0].session_id },
        { replace: true },
      )
    }
  } catch (exc) {
    if (disposed) return
    error.value = exc instanceof Error ? exc.message : 'Не удалось загрузить диалоги'
  } finally {
    loadingList.value = false
  }
}

function selectSession(id: string) {
  if (id === adminRoute.sessionId) return
  navigate({ tab: 'sessions', sessionId: id, traceId: null })
}

function openTrace(messageId: number) {
  if (!transcript.value) return
  navigate({ tab: 'sessions', sessionId: transcript.value.session_id, traceId: messageId })
}

function closeTrace() {
  traceMessageId.value = null
  if (!transcript.value) return
  navigate(
    { tab: 'sessions', sessionId: transcript.value.session_id, traceId: null },
    { replace: true },
  )
}

function sourceTitle(source: { title?: string; index?: number }): string {
  return source.title || (source.index ? `Документ ${source.index}` : 'Документ')
}

function openProfile(profileId: number) {
  navigate({ tab: 'profiles', profileId })
}

function channelLabel(channel: string): string {
  return CHANNEL_LABELS[channel] || channel
}

function statusLabel(status: string): string {
  return STATUS_LABELS[status] || status
}

function kindLabel(kind: string): string {
  return KIND_LABELS[kind] || kind
}

function statusClass(status: string): string {
  if (status === 'failed') return 'badge--error'
  if (status === 'shadow' || status === 'mock_sent') return 'badge--muted'
  if (status === 'queued' || status === 'stored') return 'badge--warning'
  if (status === 'sent' || status === 'delivered' || status === 'received') return 'badge--ok'
  return 'badge--muted'
}

function channelsOf(item: SessionSummary): string[] {
  return item.channels?.length ? item.channels : [item.last_channel || 'widget']
}
</script>

<template>
  <div class="sessions">
    <p class="hint">
      Здесь видны диалоги всех каналов: виджет, MAX и SMS. У каждого сообщения указан канал и статус
      доставки; ошибки и shadow-сообщения видны отдельно.
    </p>
    <p v-if="error" class="err">{{ error }}</p>

    <div class="filters" role="group" aria-label="Фильтр по каналу">
      <button
        v-for="filter in (['all', 'widget', 'max', 'vk', 'sms'] as ChannelFilter[])"
        :key="filter"
        type="button"
        class="filter"
        :class="{ 'is-active': channelFilter === filter }"
        @click="channelFilter = filter"
      >
        {{ filter === 'all' ? 'Все' : channelLabel(filter) }}
      </button>
    </div>

    <div class="board">
      <aside class="list card">
        <p v-if="!items.length && !loadingList" class="empty">Диалогов пока нет</p>
        <button
          v-for="item in items"
          :key="item.session_id"
          type="button"
          class="list__item"
          :class="{ 'is-active': item.session_id === selectedId }"
          @click="selectSession(item.session_id)"
        >
          <span class="list__channels">
            <span
              v-for="channel in channelsOf(item)"
              :key="channel"
              class="badge"
              :class="`badge--${channel}`"
            >
              {{ channelLabel(channel) }}
            </span>
            <span v-if="item.delivery?.failed_count" class="badge badge--error">
              {{ item.delivery.failed_count }} ошибка
            </span>
          </span>
          <span class="list__preview">{{ item.preview }}</span>
          <span class="list__meta">{{ formatDate(item.updated_at) }} · {{ item.message_count }}</span>
        </button>
        <button
          v-if="nextBefore"
          class="btn btn--small list__more"
          type="button"
          :disabled="loadingList"
          @click="loadList(nextBefore || undefined)"
        >
          {{ loadingList ? 'Загрузка…' : 'Ещё' }}
        </button>
      </aside>

      <section class="thread card">
        <p v-if="loadingTranscript" class="empty">Загрузка…</p>
        <p v-else-if="!transcript" class="empty">Выберите диалог</p>
        <template v-else>
          <div class="thread__head">
            <p v-if="transcript.topic" class="topic">Тема: {{ transcript.topic }}</p>
            <div class="thread__meta">
              <span
                v-for="channel in transcript.channels"
                :key="channel"
                class="badge"
                :class="`badge--${channel}`"
              >
                {{ channelLabel(channel) }}
              </span>
              <a
                v-if="transcript.profile_id"
                class="thread__profile"
                :href="`/admin/profiles/${transcript.profile_id}`"
                @click.prevent="openProfile(transcript.profile_id)"
              >
                Профиль #{{ transcript.profile_id }}
              </a>
            </div>
          </div>
          <article
            v-for="(message, index) in transcript.messages"
            :key="`${message.id || message.created_at}-${index}`"
            class="turn"
            :class="`turn--${message.role}`"
          >
            <header>
              <span>{{ message.role === 'user' ? 'Пользователь' : 'Ассистент' }}</span>
              <span class="badge" :class="`badge--${message.channel}`">
                {{ channelLabel(message.channel) }}
              </span>
              <span class="badge" :class="statusClass(message.delivery.status)">
                {{ statusLabel(message.delivery.status) }}
              </span>
              <span v-if="kindLabel(message.delivery.kind)" class="badge badge--kind">
                {{ kindLabel(message.delivery.kind) }}
              </span>
              <button
                v-if="message.role === 'assistant' && message.trace_available"
                class="btn btn--small turn__trace"
                type="button"
                @click="openTrace(message.id)"
              >
                Трассировка
              </button>
              <time>{{ formatDate(message.created_at) }}</time>
            </header>
            <p>{{ message.content }}</p>
            <p v-if="message.delivery.error" class="turn__error">
              {{ message.delivery.error }}
            </p>
            <ul v-if="message.sources.length">
              <li v-for="source in message.sources" :key="`${source.index}-${source.title}`">
                {{ sourceTitle(source) }}
              </li>
            </ul>
          </article>
        </template>
      </section>
    </div>
    <TraceModal
      v-if="traceMessageId && transcript"
      :session-id="transcript.session_id"
      :message-id="traceMessageId"
      @close="closeTrace"
    />
  </div>
</template>

<style scoped>
.sessions {
  display: grid;
  gap: 12px;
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

.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.filter {
  padding: 6px 12px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--bg);
  color: var(--muted);
  cursor: pointer;
  font: inherit;
}

.filter.is-active {
  border-color: var(--brand);
  background: var(--brand-soft);
  color: var(--brand-ink);
}

.board {
  display: grid;
  grid-template-columns: 320px 1fr;
  gap: 16px;
  align-items: start;
}

.list,
.thread {
  min-height: 240px;
}

.list {
  display: grid;
  align-content: start;
  padding: 8px;
}

.list__item {
  display: grid;
  gap: 4px;
  width: 100%;
  padding: 10px 12px;
  border: none;
  border-radius: 8px;
  background: none;
  text-align: left;
  cursor: pointer;
}

.list__item:hover,
.list__item.is-active {
  background: var(--brand-soft);
}

.list__channels,
.thread__meta,
.turn header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.list__preview {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.list__meta,
.topic,
.thread__profile,
.turn time {
  color: var(--muted);
  font-size: 0.85rem;
}

a.thread__profile {
  color: var(--brand-dark);
  text-decoration: underline;
  text-underline-offset: 2px;
}

a.thread__profile:hover {
  color: var(--brand);
}

.list__more {
  margin: 8px;
}

.thread {
  display: grid;
  gap: 12px;
  padding: 16px;
}

.thread__head {
  display: grid;
  gap: 6px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
}

.topic {
  margin: 0;
}

.badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--bg);
  color: var(--muted);
  font-size: 0.75rem;
  line-height: 1.6;
  white-space: nowrap;
}

.badge--widget {
  background: #eef2ff;
  color: #3730a3;
}

.badge--max {
  background: #e8f7ee;
  color: #166534;
}

.badge--vk {
  background: #e8f0fe;
  color: #1d4ed8;
}

.badge--sms {
  background: #fff7e6;
  color: #92400e;
}

.badge--ok {
  background: #e8f7ee;
  color: #166534;
}

.badge--warning {
  background: #fff7e6;
  color: #92400e;
}

.badge--error {
  background: #fdecec;
  color: #b91c1c;
}

.badge--muted {
  background: #f1f5f9;
  color: #475569;
}

.badge--kind {
  background: #f3e8ff;
  color: #6b21a8;
}

.turn {
  display: grid;
  gap: 6px;
}

.turn header {
  font-size: 0.8rem;
  font-weight: 600;
  color: var(--muted);
}

.turn p {
  margin: 0;
  white-space: pre-wrap;
}

.turn--user p {
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--bg);
}

.turn__trace {
  margin-left: auto;
}

.turn__error {
  color: var(--danger);
  font-size: 0.85rem;
}

.turn ul {
  margin: 0;
  padding-left: 18px;
  color: var(--muted);
  font-size: 0.85rem;
}

@media (max-width: 800px) {
  .board {
    grid-template-columns: 1fr;
  }
}
</style>
