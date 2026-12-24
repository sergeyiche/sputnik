import { onMounted, onUnmounted, reactive, ref } from 'vue'

export interface ChatSource {
  index: number
  title: string
  url: string | null
  format?: string | null
  size_bytes?: number | null
}

export interface ChatMessage {
  id: string
  serverId?: number
  role: 'user' | 'assistant'
  content: string
  streaming?: boolean
  sources?: ChatSource[]
  channel?: string
  careKind?: string
  deliveryStatus?: string
  greeting?: boolean
  failed?: boolean
}

export interface UseChatOptions {
  apiUrl?: string
  fallbackSuggestions?: string[]
  suggestionCount?: number
}

function generateId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`
}

const SESSION_KEY = 'sputnik_session'
const MIN_TYPING_MS = 3000

function newSessionId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  // randomUUID есть только на HTTPS и localhost. На http://*.spootnik.local его нет.
  const bytes = new Uint8Array(16)
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    crypto.getRandomValues(bytes)
  } else {
    for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256)
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

export function sessionHeaders(json: boolean): HeadersInit {
  let id = localStorage.getItem(SESSION_KEY)
  if (!id) {
    id = newSessionId()
    localStorage.setItem(SESSION_KEY, id)
  }
  const headers: Record<string, string> = { 'X-Session-Id': id }
  if (json) headers['Content-Type'] = 'application/json'
  return headers
}

export function resolveApiUrl(apiUrl?: string): string {
  const raw = (apiUrl ?? '').trim()
  if (!raw) {
    return window.location.origin
  }
  return raw.replace(/\/$/, '')
}

export function useChat(options: UseChatOptions) {
  const messages = ref<ChatMessage[]>([])
  const isOpen = ref(false)
  const isLoading = ref(false)
  const restoring = ref(true)
  const error = ref<string | null>(null)
  const suggestions = ref<string[]>([])
  const suggestionCount = options.suggestionCount ?? 3
  let historyToken = 0
  let suggestionToken = 0
  let afterId = 0
  let greetingShown = false
  let careTimer: ReturnType<typeof setInterval> | undefined
  let carePolling = false

  function apiBase(): string {
    return resolveApiUrl(options.apiUrl)
  }

  function sourceUrl(path: string): string {
    return /^https?:\/\//i.test(path) ? path : `${apiBase()}${path}`
  }

  function startSuggestionsIfEmpty() {
    if (isOpen.value && !restoring.value && !messages.value.length && !suggestions.value.length) {
      loadStarterSuggestions()
    }
  }

  async function loadStarterSuggestions() {
    const token = suggestionToken
    try {
      const response = await fetch(
        `${apiBase()}/v1/suggestions/starter?count=${suggestionCount}`,
        { credentials: 'omit', headers: sessionHeaders(false) },
      )
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const data = await response.json()
      const items = Array.isArray(data?.suggestions) ? data.suggestions : []
      // Стартовые вопросы уместны только в пустом диалоге: ответ на первое
      // сообщение уже принесёт подсказки продолжения.
      if (token !== suggestionToken || messages.value.length) return
      suggestions.value = items
    } catch {
      if (token === suggestionToken && !messages.value.length) suggestions.value = []
    }
  }

  function toggle() {
    isOpen.value = !isOpen.value
    if (isOpen.value) {
      startCare()
      startSuggestionsIfEmpty()
    } else {
      stopCare()
    }
  }

  function open() {
    isOpen.value = true
    startCare()
    startSuggestionsIfEmpty()
  }

  function close() {
    isOpen.value = false
    stopCare()
  }

  function rememberSession(id: unknown) {
    if (typeof id === 'string' && id) localStorage.setItem(SESSION_KEY, id)
  }

  function seenServerId(id: number | undefined): boolean {
    return typeof id === 'number' && messages.value.some((item) => item.serverId === id)
  }

  function appendServerMessage(item: {
    id?: number
    role?: string
    content?: unknown
    sources?: ChatSource[]
    channel?: string
    care_kind?: string
    delivery_status?: string
  }) {
    if ((item.role !== 'user' && item.role !== 'assistant') || typeof item.content !== 'string') return
    if (seenServerId(item.id)) return
    messages.value.push({
      id: item.id ? `srv-${item.id}` : generateId(),
      serverId: item.id,
      role: item.role,
      content: item.content,
      sources: Array.isArray(item.sources) ? item.sources : [],
      channel: item.channel || 'widget',
      careKind: item.care_kind || '',
      deliveryStatus: item.delivery_status || '',
    })
  }

  function clearChat() {
    historyToken += 1
    suggestionToken += 1
    messages.value = []
    error.value = null
    restoring.value = false
    afterId = 0
    localStorage.setItem(SESSION_KEY, newSessionId())
    suggestions.value = []
    loadStarterSuggestions()
    if (isOpen.value) startCare()
  }

  async function loadHistory() {
    const token = ++historyToken
    suggestionToken += 1
    restoring.value = true
    try {
      const response = await fetch(`${apiBase()}/v1/session`, {
        credentials: 'omit',
        headers: sessionHeaders(false),
      })
      if (token !== historyToken) return
      if (!response.ok) return
      const data = await response.json()
      rememberSession(data?.session_id)
      const items = Array.isArray(data?.messages) ? data.messages : []
      if (messages.value.length) return
      messages.value = items
        .filter(
          (item: { role?: string; content?: unknown }) =>
            (item?.role === 'user' || item?.role === 'assistant') && typeof item.content === 'string',
        )
        .map((item: {
          id?: number
          role: 'user' | 'assistant'
          content: string
          sources?: ChatSource[]
          channel?: string
        }) => ({
          id: item.id ? `srv-${item.id}` : generateId(),
          serverId: item.id,
          role: item.role,
          content: item.content,
          sources: Array.isArray(item.sources) ? item.sources : [],
          channel: item.channel || 'widget',
        }))
      afterId = messages.value.reduce((max, item) => Math.max(max, item.serverId || 0), 0)
    } catch {
      /* the panel stays empty and the next message starts from what the server still has */
    } finally {
      if (token === historyToken) {
        restoring.value = false
        startSuggestionsIfEmpty()
      }
    }
  }

  async function sendPresence(open: boolean, visible: boolean, typing = false) {
    try {
      await fetch(`${apiBase()}/v1/care/presence`, {
        method: 'POST',
        credentials: 'omit',
        keepalive: true,
        headers: sessionHeaders(true),
        body: JSON.stringify({ open, visible, typing }),
      })
    } catch {
      /* presence is best-effort */
    }
  }

  async function pollCare() {
    if (!isOpen.value || carePolling || isLoading.value || restoring.value || document.visibilityState === 'hidden') return
    carePolling = true
    try {
      const response = await fetch(`${apiBase()}/v1/care/poll?after_id=${afterId}`, {
        credentials: 'omit',
        headers: sessionHeaders(false),
      })
      if (!response.ok) return
      const data = await response.json()
      const items = Array.isArray(data?.messages) ? data.messages : []
      for (const item of items) appendServerMessage(item)
      const next = Number(data?.last_message_id)
      if (Number.isFinite(next) && next > afterId) afterId = next
    } catch {
      /* polling is best-effort */
    } finally {
      carePolling = false
    }
  }

  function startCare() {
    if (careTimer) return
    void sendPresence(true, true)
    void pollCare()
    careTimer = setInterval(() => {
      if (!isOpen.value || document.visibilityState === 'hidden') {
        void sendPresence(false, false)
        return
      }
      void sendPresence(true, true)
      void pollCare()
    }, 5000)
  }

  function stopCare() {
    if (careTimer) {
      clearInterval(careTimer)
      careTimer = undefined
    }
    void sendPresence(false, false)
  }

  function onVisibilityChange() {
    if (!isOpen.value) return
    const visible = document.visibilityState === 'visible'
    void sendPresence(visible, visible)
    if (visible) {
      void pollCare()
    }
  }

  function onBeforeUnload() {
    void sendPresence(false, false)
  }

  onMounted(() => {
    document.addEventListener('visibilitychange', onVisibilityChange)
    window.addEventListener('beforeunload', onBeforeUnload)
  })

  onUnmounted(() => {
    document.removeEventListener('visibilitychange', onVisibilityChange)
    window.removeEventListener('beforeunload', onBeforeUnload)
    stopCare()
  })

  const historyReady = loadHistory()

  async function showGreeting(text: string) {
    const content = (text || '').trim()
    if (!content || greetingShown) return
    await historyReady
    if (greetingShown || messages.value.length) return
    greetingShown = true
    messages.value.push({
      id: generateId(),
      role: 'assistant',
      content,
      channel: 'widget',
      greeting: true,
    })
  }

  async function sendMessage(
    text: string,
  ): Promise<{ message: ChatMessage; ok: boolean } | undefined> {
    const trimmed = text.trim()
    if (!trimmed || isLoading.value) return
    await historyReady

    error.value = null
    isLoading.value = true
    suggestions.value = []
    suggestionToken += 1

    const userMsg: ChatMessage = {
      id: generateId(),
      role: 'user',
      content: trimmed,
      channel: 'widget',
    }
    messages.value.push(userMsg)

    // Must be reactive: content/streaming/failed are mutated after the push.
    // A plain object would leave computeds such as lastAssistantMessage stale.
    const assistantMsg = reactive<ChatMessage>({
      id: generateId(),
      role: 'assistant',
      content: '',
      streaming: true,
      channel: 'widget',
    })
    messages.value.push(assistantMsg)

    const startedAt = Date.now()
    let ok = true
    try {
      // stream:false — надёжнее для встраивания; ответ целиком как JSON
      const response = await fetch(`${apiBase()}/v1/chat`, {
        method: 'POST',
        credentials: 'omit',
        headers: sessionHeaders(true),
        body: JSON.stringify({ message: trimmed, stream: false }),
      })

      if (!response.ok) {
        let detail = `Ошибка сервера: ${response.status}`
        try {
          const errBody = await response.json()
          if (errBody?.detail) detail = String(errBody.detail)
        } catch {
          /* ignore */
        }
        throw new Error(detail)
      }

      const data = await response.json()
      rememberSession(data?.session_id)
      const elapsed = Date.now() - startedAt
      if (elapsed < MIN_TYPING_MS) {
        await new Promise((resolve) => setTimeout(resolve, MIN_TYPING_MS - elapsed))
      }
      assistantMsg.content = data.answer || 'Пустой ответ от сервера.'
      assistantMsg.sources = Array.isArray(data.sources) ? data.sources : []
      assistantMsg.streaming = false
      const lastId = Number(data?.last_message_id)
      if (Number.isFinite(lastId) && lastId > afterId) afterId = lastId
      const next = Array.isArray(data.suggestions) ? data.suggestions : []
      suggestions.value = next
        .filter((item: unknown): item is string => typeof item === 'string' && item.trim().length > 0)
        .slice(0, suggestionCount)
    } catch (e) {
      ok = false
      assistantMsg.failed = true
      assistantMsg.content = 'Извините, у меня не получилось обработать запрос, попробуйте позже'
      assistantMsg.streaming = false
      error.value = e instanceof Error ? e.message : 'Unknown error'
    } finally {
      isLoading.value = false
    }
    return { message: assistantMsg, ok }
  }

  return {
    messages,
    isOpen,
    isLoading,
    restoring,
    error,
    suggestions,
    sourceUrl,
    toggle,
    open,
    close,
    clearChat,
    sendMessage,
    showGreeting,
  }
}
