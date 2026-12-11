export type ConversionStatus = 'converted' | 'outdated' | 'not_converted' | 'unsupported'

export interface SourceItem {
  name: string
  title: string
  format: string
  size_bytes: number
  modified_at: string
  supported: boolean
  conversion_status: ConversionStatus
  document: string | null
}

export interface SourcesResponse {
  items: SourceItem[]
  supported_formats: string[]
  max_upload_mb: number
}

export interface ConvertResultItem {
  source: string
  document: string
  status: 'created' | 'updated' | 'skipped' | 'failed'
  message: string
}

export interface DocumentItem {
  name: string
  size_bytes: number
  modified_at: string
  converted_at: string | null
  source_file: string | null
  in_index: boolean
}

export interface DocumentsResponse {
  items: DocumentItem[]
  chunk_count: number
}

export interface DocumentContent {
  name: string
  content: string
  size_bytes: number
  modified_at: string
  converted_at: string | null
  source_file: string | null
  in_index: boolean
}

export interface PromptVersion {
  id: string
  created_at: string
  note: string
  content: string
  active: boolean
}

export interface PromptState {
  content: string
  mode: 'default' | 'version'
  active_version_id: string | null
  default_content: string
  versions: PromptVersion[]
}

export interface IngestState {
  status: 'idle' | 'running' | 'succeeded' | 'failed'
  phase: 'preparing' | 'embedding' | 'swapping' | null
  started_at: string | null
  finished_at: string | null
  documents: number
  chunks_total: number
  chunks_done: number
  duration_seconds: number | null
  error: string | null
}

export interface TraceChunk {
  source: string
  chunk_index: number | null
  score: number | null
  content: string
  in_context: boolean
  cited: boolean
  hidden: boolean
}

export interface TraceSkill {
  name: string
  title?: string
  type?: string
  score?: number
  sticky?: boolean
}

export interface TracePromptMessage {
  role: string
  content: string
}

export interface TraceSource {
  index?: number
  title?: string
  url?: string | null
  score?: number | null
}

export interface AnswerTrace {
  schema_version: number
  kind: string
  trace_id: string
  created_at: string
  truncated?: boolean
  truncated_fields?: string[]
  redaction?: { applied?: boolean; fields?: string[] }
  build?: Record<string, unknown>
  tenant?: { id?: number | null; slug?: string }
  session?: {
    id?: string
    channel?: string
    message_id?: number
    created_at?: string
  }
  request?: { question?: string; stream?: boolean }
  routing?: {
    branch?: string
    continuation?: boolean
    search_query?: string
    skills?: TraceSkill[]
    skill_effects?: {
      search_query_changed?: boolean
      boost_sources?: string[]
      system_prompt_changed?: boolean
      suggestions?: string[]
    }
    rewrite?: {
      used?: boolean
      reason?: string
      system?: string | null
      user?: string | null
      response?: string | null
      fallback?: boolean
      latency_ms?: number | null
    }
    workflow?: { mode?: string; action?: string | null; answer_suffix?: string } | null
  }
  retrieval?: {
    query?: string
    top_k?: number
    fetch_k?: number
    max_distance?: string | number | null
    boost_sources?: string[]
    exact_lookup?: boolean
    found?: number
    chunks?: TraceChunk[]
    dropped?: { by_distance?: number; by_diversity?: number; duplicates?: number }
  }
  prompt?: {
    mode?: string
    version_id?: string | null
    version_created_at?: string | null
    system?: string
    messages?: TracePromptMessage[]
    history_messages?: number
    memory_block?: boolean
    care_card?: boolean
    style_suffix_applied?: boolean
    exact_lookup_block?: boolean
    show_sources?: boolean
  }
  model?: {
    provider?: string
    name?: string
    temperature?: number
    max_tokens?: number
    timeout_seconds?: number
  }
  result?: {
    status?: string
    llm_called?: boolean
    answer?: string
    raw_answer?: string
    reason?: string | null
    sources?: TraceSource[]
    citations?: { raw?: number[]; valid?: number[]; removed?: number[]; hidden?: number[] }
    tokens_in?: number | null
    tokens_out?: number | null
    latency_ms?: number | null
    first_token_ms?: number | null
    error?: string | null
    attempts?: number
    disconnected?: boolean
  }
}

export interface AnswerTraceResponse {
  message: {
    id: number
    session_id: string
    role: string
    created_at: string
    channel: string
  }
  trace: AnswerTrace
  cache: { path: string; sha256: string; bytes: number }
}
