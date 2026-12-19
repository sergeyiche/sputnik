import { reactive, readonly } from 'vue'

export const ADMIN_TABS = [
  { id: 'sources', label: 'База знаний' },
  { id: 'import', label: 'Импорт' },
  { id: 'prompt', label: 'Промпт' },
  { id: 'questions', label: 'Вопросы' },
  { id: 'skills', label: 'Навыки' },
  { id: 'widget', label: 'Виджет' },
  { id: 'care', label: 'Забота' },
  { id: 'profiles', label: 'Профили' },
  { id: 'sessions', label: 'Сессии' },
  { id: 'agents', label: 'Доступ агентов' },
] as const

export type AdminTab = (typeof ADMIN_TABS)[number]['id']

export interface AdminRoute {
  tab: AdminTab
  sessionId: string | null
  traceId: number | null
  skillName: string | null
  profileId: number | null
}

export interface RouteTarget {
  tab: AdminTab
  sessionId?: string | null
  traceId?: number | null
  skillName?: string | null
  profileId?: number | null
}

const TAB_IDS = new Set<string>(ADMIN_TABS.map((tab) => tab.id))
const DEFAULT_TAB: AdminTab = 'sources'

function isTab(value: string): value is AdminTab {
  return TAB_IDS.has(value)
}

/**
 * The admin bundle is served both as /admin/ (tenant cabinet) and /console/
 * (operator console), so the base path is taken from the current URL.
 */
function routeBase(): string {
  const match = /^\/(admin|console)(?=\/|$)/.exec(window.location.pathname)
  return match ? `/${match[1]}` : '/admin'
}

function readRoute(): AdminRoute {
  const base = routeBase()
  const pathname = window.location.pathname

  let rest = pathname
  if (pathname === base || pathname === `${base}/`) {
    rest = ''
  } else if (pathname.startsWith(`${base}/`)) {
    rest = pathname.slice(base.length)
  } else if (pathname === '/') {
    rest = ''
  }

  const segments = rest.replace(/^\/+|\/+$/g, '').split('/')
  const segment = segments[0] ?? ''
  const tab = isTab(segment) ? segment : DEFAULT_TAB
  const params = new URLSearchParams(window.location.search)
  let sessionId: string | null = null
  let traceId: number | null = null
  let skillName: string | null = null
  let profileId: number | null = null

  if (tab === 'sessions') {
    const value = params.get('session')
    if (value) sessionId = value
    const trace = Number(params.get('trace'))
    if (Number.isInteger(trace) && trace > 0) traceId = trace
  }
  if (tab === 'skills') {
    const value = params.get('skill')
    if (value) skillName = value
  }
  if (tab === 'profiles' && segments[1]) {
    const value = Number(segments[1])
    if (Number.isInteger(value) && value > 0) profileId = value
  }

  return { tab, sessionId, traceId, skillName, profileId }
}

function buildUrl(route: AdminRoute): string {
  const params = new URLSearchParams(window.location.search)
  params.delete('session')
  params.delete('trace')
  params.delete('skill')
  if (route.tab === 'sessions' && route.sessionId) {
    params.set('session', route.sessionId)
  }
  if (route.tab === 'sessions' && route.traceId) {
    params.set('trace', String(route.traceId))
  }
  if (route.tab === 'skills' && route.skillName) {
    params.set('skill', route.skillName)
  }
  const search = params.toString()
  const path =
    route.tab === 'profiles' && route.profileId
      ? `${route.tab}/${route.profileId}`
      : route.tab
  return `${routeBase()}/${path}${search ? `?${search}` : ''}`
}

function sameRoute(left: AdminRoute, right: AdminRoute): boolean {
  return (
    left.tab === right.tab &&
    left.sessionId === right.sessionId &&
    left.traceId === right.traceId &&
    left.skillName === right.skillName &&
    left.profileId === right.profileId
  )
}

const state = reactive<AdminRoute>(readRoute())
let started = false

/** Current admin route. Changes on tab switches and browser back/forward. */
export const adminRoute = readonly(state)

function syncFromLocation() {
  const next = readRoute()
  state.tab = next.tab
  state.sessionId = next.sessionId
  state.traceId = next.traceId
  state.skillName = next.skillName
  state.profileId = next.profileId
}

/** Call once, before mounting the app. */
export function startRouter() {
  if (started) return
  started = true
  window.addEventListener('popstate', syncFromLocation)
}

export function navigate(next: RouteTarget, options: { replace?: boolean } = {}) {
  const target: AdminRoute = {
    tab: next.tab,
    sessionId: next.tab === 'sessions' ? (next.sessionId ?? null) : null,
    traceId: next.tab === 'sessions' ? (next.traceId ?? null) : null,
    skillName: next.tab === 'skills' ? (next.skillName ?? null) : null,
    profileId: next.tab === 'profiles' ? (next.profileId ?? null) : null,
  }
  if (sameRoute(state, target)) return

  const url = buildUrl(target)
  if (options.replace) {
    window.history.replaceState(null, '', url)
  } else {
    window.history.pushState(null, '', url)
  }

  state.tab = target.tab
  state.sessionId = target.sessionId
  state.traceId = target.traceId
  state.skillName = target.skillName
  state.profileId = target.profileId
}
