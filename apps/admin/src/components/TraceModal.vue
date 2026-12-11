<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiError, api } from '../api'
import { formatDate } from '../format'
import type { AnswerTraceResponse } from '../types'

const props = defineProps<{ sessionId: string; messageId: number }>()
const emit = defineEmits<{ close: [] }>()

const loading = ref(true)
const error = ref('')
const data = ref<AnswerTraceResponse | null>(null)

const trace = computed(() => data.value?.trace ?? null)
const skills = computed(() => trace.value?.routing?.skills ?? [])
const rewrite = computed(() => trace.value?.routing?.rewrite ?? null)
const chunks = computed(() => trace.value?.retrieval?.chunks ?? [])
const promptMessages = computed(() => trace.value?.prompt?.messages ?? [])
const sources = computed(() => trace.value?.result?.sources ?? [])

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await api.trace(props.sessionId, props.messageId)
  } catch (exc) {
    data.value = null
    error.value =
      exc instanceof ApiError && exc.status === 404
        ? 'Трейс не найден: файла нет или он удалён по retention.'
        : exc instanceof Error
          ? exc.message
          : 'Не удалось загрузить трейс'
  } finally {
    loading.value = false
  }
}

function close() {
  emit('close')
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') close()
}

function statusLabel(status?: string): string {
  if (status === 'ok') return 'ok'
  if (status === 'direct') return 'без LLM'
  if (status === 'fallback') return 'fallback'
  if (status === 'error') return 'ошибка'
  return status || '—'
}

function roleLabel(role: string): string {
  if (role === 'system') return 'system'
  if (role === 'user') return 'user'
  return 'assistant'
}

function sourceTitle(source: { index?: number; title?: string }): string {
  return source.title || (source.index ? `Документ ${source.index}` : 'Документ')
}

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const area = document.createElement('textarea')
    area.value = text
    document.body.appendChild(area)
    area.select()
    document.execCommand('copy')
    area.remove()
  }
}

onMounted(() => {
  document.addEventListener('keydown', onKeydown)
  void load()
})

watch(
  () => [props.sessionId, props.messageId],
  () => {
    void load()
  },
)

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div class="trace-backdrop" @click.self="close">
      <section
        class="trace-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="trace-title"
      >
        <header class="trace-head">
          <div>
            <h2 id="trace-title" class="trace-title">
              Трассировка ответа
              <span class="trace-id">#{{ props.messageId }}</span>
            </h2>
            <p v-if="trace" class="trace-sub">
              {{ formatDate(trace.created_at) }} · {{ trace.session?.channel || 'widget' }} ·
              <span class="status" :class="`status--${trace.result?.status || 'unknown'}`">
                {{ statusLabel(trace.result?.status) }}
              </span>
            </p>
          </div>
          <div class="trace-actions">
            <button
              class="btn btn--small"
              type="button"
              :disabled="!trace"
              @click="copy(JSON.stringify(trace, null, 2))"
            >
              Скопировать JSON
            </button>
            <button class="btn btn--small" type="button" aria-label="Закрыть" @click="close">
              Закрыть
            </button>
          </div>
        </header>

        <div class="trace-body">
          <p v-if="loading" class="empty"><span class="spinner" /> Загрузка…</p>
          <p v-else-if="error" class="notice notice--error" role="alert">{{ error }}</p>

          <template v-else-if="trace">
            <section class="summary">
              <div><span class="label">Статус</span>{{ statusLabel(trace.result?.status) }}</div>
              <div><span class="label">LLM</span>{{ trace.result?.llm_called ? 'вызывалась' : 'не вызывалась' }}</div>
              <div><span class="label">Модель</span>{{ trace.model?.name || '—' }}</div>
              <div><span class="label">Токены</span>{{ trace.result?.tokens_in ?? 'н/д' }} / {{ trace.result?.tokens_out ?? 'н/д' }}</div>
              <div><span class="label">Латентность</span>{{ trace.result?.latency_ms ?? '—' }} мс</div>
              <div><span class="label">Промпт</span>{{ trace.prompt?.mode || '—' }}<template v-if="trace.prompt?.version_id"> · {{ trace.prompt.version_id }}</template></div>
              <div><span class="label">Сессия</span><code>{{ trace.session?.id }}</code></div>
              <div><span class="label">Канал</span>{{ trace.session?.channel || '—' }}</div>
            </section>

            <section class="block">
              <h3>Навыки</h3>
              <p v-if="!skills.length" class="empty">Навыки не сработали.</p>
              <ul v-else class="skills">
                <li v-for="skill in skills" :key="skill.name">
                  <strong>{{ skill.title || skill.name }}</strong>
                  <code>{{ skill.name }}</code>
                  <span v-if="skill.type">{{ skill.type }}</span>
                  <span v-if="skill.score !== undefined">score {{ skill.score }}</span>
                  <span v-if="skill.sticky">sticky</span>
                </li>
              </ul>
              <p v-if="trace.routing?.skill_effects" class="muted">
                Поисковый запрос изменён: {{ trace.routing.skill_effects.search_query_changed ? 'да' : 'нет' }} ·
                boost: {{ (trace.routing.skill_effects.boost_sources || []).join(', ') || 'нет' }}
              </p>
            </section>

            <section v-if="rewrite?.used" class="block">
              <h3>Переформулировка вопроса</h3>
              <p class="muted">Причина: {{ rewrite.reason || '—' }}<template v-if="rewrite.fallback"> · fallback</template></p>
              <details v-if="rewrite.system">
                <summary>system</summary>
                <pre>{{ rewrite.system }}</pre>
              </details>
              <details v-if="rewrite.user">
                <summary>user</summary>
                <pre>{{ rewrite.user }}</pre>
              </details>
              <details v-if="rewrite.response">
                <summary>ответ rewrite</summary>
                <pre>{{ rewrite.response }}</pre>
              </details>
            </section>

            <section class="block">
              <h3>Поиск и База Знаний</h3>
              <div class="search-line">
                <span class="label">Запрос</span>
                <code>{{ trace.retrieval?.query || '—' }}</code>
              </div>
              <p class="muted">
                top_k {{ trace.retrieval?.top_k ?? '—' }} · fetch_k {{ trace.retrieval?.fetch_k ?? '—' }} ·
                найдено {{ trace.retrieval?.found ?? '—' }} ·
                отброшено по distance {{ trace.retrieval?.dropped?.by_distance ?? 0 }} ·
                по diversity {{ trace.retrieval?.dropped?.by_diversity ?? 0 }}
              </p>
              <p v-if="!chunks.length" class="empty">Поиск ничего не нашёл.</p>
              <ol v-else class="chunks">
                <li v-for="(chunk, index) in chunks" :key="`${chunk.source}-${chunk.chunk_index}-${index}`">
                  <div class="chunk-head">
                    <strong>{{ chunk.source }}</strong>
                    <span v-if="chunk.chunk_index !== null">#{{ chunk.chunk_index }}</span>
                    <span v-if="chunk.score !== null">score {{ chunk.score }}</span>
                    <span class="badge" :class="{ 'badge--ok': chunk.in_context }">в контексте</span>
                    <span v-if="chunk.cited" class="badge badge--ok">цитата</span>
                    <span v-if="chunk.hidden" class="badge badge--muted">скрыт</span>
                  </div>
                  <details>
                    <summary>фрагмент</summary>
                    <pre>{{ chunk.content }}</pre>
                  </details>
                </li>
              </ol>
            </section>

            <section class="block">
              <h3>Итоговый промпт</h3>
              <p class="muted">
                история: {{ trace.prompt?.history_messages ?? 0 }} сообщений ·
                suffix: {{ trace.prompt?.style_suffix_applied ? 'да' : 'нет' }} ·
                память: {{ trace.prompt?.memory_block ? 'да' : 'нет' }} ·
                care-card: {{ trace.prompt?.care_card ? 'да' : 'нет' }}
              </p>
              <details open>
                <summary>system</summary>
                <pre>{{ trace.prompt?.system || '—' }}</pre>
              </details>
              <details v-for="(message, index) in promptMessages" :key="index">
                <summary>{{ roleLabel(message.role) }}</summary>
                <pre>{{ message.content }}</pre>
              </details>
            </section>

            <section class="block">
              <h3>Результат</h3>
              <p class="muted">
                статус: {{ statusLabel(trace.result?.status) }} ·
                латентность: {{ trace.result?.latency_ms ?? '—' }} мс<template v-if="trace.result?.first_token_ms"> · первый токен: {{ trace.result.first_token_ms }} мс</template>
                <template v-if="trace.result?.error"> · ошибка: {{ trace.result.error }}</template>
              </p>
              <pre class="answer">{{ trace.result?.answer || '—' }}</pre>
              <div v-if="sources.length" class="sources">
                <p class="label">Источники</p>
                <ul>
                  <li v-for="source in sources" :key="`${source.index}-${source.title}`">
                    <a v-if="source.url" :href="source.url" target="_blank" rel="noopener">{{ sourceTitle(source) }}</a>
                    <span v-else>{{ sourceTitle(source) }} — файл не приложен</span>
                  </li>
                </ul>
              </div>
            </section>

            <section class="block">
              <h3>Технические данные</h3>
              <dl class="tech">
                <dt>cache</dt><dd><code>{{ data?.cache.path || '—' }}</code></dd>
                <dt>sha256</dt><dd><code>{{ data?.cache.sha256 || '—' }}</code></dd>
                <dt>bytes</dt><dd>{{ data?.cache.bytes ?? '—' }}</dd>
                <dt>commit</dt><dd>{{ trace.build?.commit || 'unknown' }}</dd>
                <dt>index_id</dt><dd>{{ trace.build?.index_id || 'н/д' }}</dd>
                <dt>trace_id</dt><dd><code>{{ trace.trace_id }}</code></dd>
              </dl>
            </section>
          </template>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.trace-backdrop {
  position: fixed;
  inset: 0;
  z-index: 50;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgb(15 23 42 / 55%);
}

.trace-modal {
  width: min(1100px, 100%);
  max-height: calc(100vh - 48px);
  overflow: auto;
  background: #fff;
  border-radius: 14px;
  box-shadow: 0 24px 80px rgb(15 23 42 / 30%);
}

.trace-head {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  justify-content: space-between;
  gap: 16px;
  padding: 16px 20px;
  background: #fff;
  border-bottom: 1px solid var(--border);
}

.trace-title {
  margin: 0;
  font-size: 1.1rem;
}

.trace-id {
  color: var(--muted);
  font-weight: 400;
}

.trace-sub {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 0.85rem;
}

.trace-actions {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}

.trace-body {
  padding: 20px;
}

.summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg);
  font-size: 0.9rem;
}

.label {
  display: block;
  color: var(--muted);
  font-size: 0.75rem;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.status--ok {
  color: #166534;
}

.status--direct {
  color: #1d4ed8;
}

.status--fallback {
  color: #92400e;
}

.status--error {
  color: #b91c1c;
}

.block {
  margin-top: 20px;
}

.block h3 {
  margin: 0 0 8px;
  font-size: 1rem;
}

.muted,
.empty {
  color: var(--muted);
  font-size: 0.9rem;
}

.skills,
.sources ul {
  margin: 0;
  padding-left: 18px;
}

.skills li {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 4px;
}

.search-line {
  display: flex;
  gap: 10px;
  align-items: baseline;
}

.search-line .label {
  flex: 0 0 auto;
}

.chunks {
  display: grid;
  gap: 8px;
  margin: 0;
  padding-left: 20px;
}

.chunk-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.badge {
  padding: 1px 7px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #475569;
  font-size: 0.75rem;
}

.badge--ok {
  background: #e8f7ee;
  color: #166534;
}

.badge--muted {
  background: #f1f5f9;
  color: #64748b;
}

pre {
  max-height: 320px;
  overflow: auto;
  margin: 8px 0;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: #f8fafc;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 0.82rem;
}

.answer {
  max-height: 420px;
}

details summary {
  cursor: pointer;
  color: var(--brand-dark);
  margin: 6px 0;
}

.tech {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 6px 14px;
  font-size: 0.85rem;
}

.tech dt {
  color: var(--muted);
}

.tech dd {
  margin: 0;
  overflow-wrap: anywhere;
}

@media (max-width: 800px) {
  .trace-backdrop {
    padding: 0;
  }

  .trace-modal {
    max-height: 100vh;
    min-height: 100vh;
    border-radius: 0;
  }

  .trace-head {
    flex-direction: column;
  }
}
</style>
