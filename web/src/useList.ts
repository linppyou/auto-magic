import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { api, messageOf, type Page } from './api'

export function useList<T, Result extends Page<T> = Page<T>>(endpoint: () => string, { pageSize = 20, live = false } = {}) {
  const loading = ref(false)
  const page = ref(1)
  const data = shallowRef<Result>()
  const refreshed = ref<Date>()
  const error = ref('')
  const url = computed(() => {
    const path = endpoint()
    return path + (path.includes('?') ? '&' : '?') + new URLSearchParams({
      page: String(page.value), page_size: String(pageSize),
    })
  })
  // Prevent a late response for an old page or filter from overwriting the visible list.
  let epoch = 0
  async function refresh() {
    const id = ++epoch
    loading.value = true
    try {
      const result = await api<Result>(url.value)
      if (id !== epoch) return
      const lastPage = Math.max(1, Math.ceil(result.total / pageSize))
      if (page.value > lastPage) {
        page.value = lastPage
        return
      }
      data.value = result
      refreshed.value = new Date()
      error.value = ''
    } catch (e) {
      if (id === epoch) error.value = messageOf(e)
    } finally {
      if (id === epoch) loading.value = false
    }
  }

  watch(url, () => {
    data.value = undefined
    refreshed.value = undefined
    error.value = ''
    void refresh()
  }, { immediate: true })
  function poll() {
    if (!document.hidden && !loading.value) void refresh()
  }
  // SSE carries invalidations only. Coalesce bursts without starving a busy list.
  let feed: EventSource | undefined
  let pending: number | undefined
  function invalidate() {
    if (pending !== undefined) return
    pending = window.setTimeout(() => {
      pending = undefined
      if (loading.value) invalidate()
      else poll()
    }, 300)
  }
  function connect() {
    feed?.close()
    if (!live || document.hidden || typeof EventSource === 'undefined') return
    feed = new EventSource('/api/v1/dashboard/presence')
    feed.onmessage = invalidate
  }
  let timer: number
  onMounted(() => {
    connect()
    timer = window.setInterval(poll, 10_000)
    document.addEventListener('visibilitychange', connect)
    document.addEventListener('visibilitychange', poll)
  })
  onUnmounted(() => {
    epoch++
    feed?.close()
    window.clearTimeout(pending)
    window.clearInterval(timer)
    document.removeEventListener('visibilitychange', connect)
    document.removeEventListener('visibilitychange', poll)
  })
  return { data, error, loading, refreshed, page, refresh }
}
