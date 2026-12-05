<script setup lang="ts">
import { useToast } from '@nuxt/ui/runtime/composables/useToast.js'
import { useSeoMeta } from '@unhead/vue'
import { ref, reactive, computed, nextTick, onMounted, onUnmounted, watch } from 'vue'

const toast = useToast()

interface PlaylistTrackItem {
  title?: string
  audio?: string
  sequence?: string
}

interface PsdCueRow {
  cueNumber: number
  title: string
  isLive: boolean
  isNext: boolean
  isPast: boolean
}

// Telemetry State
const cpu_usage = ref<number>(0)
const ram_usage = ref<number>(0)
const cpu_temp = ref<number>(0)
const isBackendConnected = ref<boolean>(true)
const system_state = ref<string>('')

const node_status = ref<Record<string, boolean>>({
  'sACN Listener': false,
  'Show Control': false,
  Scheduler: false,
  'Web Backend': false,
})

const current_song = ref('')
const next_song = ref('')

// Button Loading States
const isMacroLoading = reactive<Record<string, boolean>>({
  start_show: false,
  all_on: false,
  blackout: false,
  panic: false,
  reset: false,
})

const isHostLoading = reactive<Record<string, boolean>>({
  restart_service: false,
  reboot: false,
  shutdown: false,
})

const isNodeRestarting = reactive<Record<string, boolean>>({})

const selected_playlist = ref<string>('')
const playlists = ref<string[]>([])
const playlistTracksMap = ref<Record<string, PlaylistTrackItem[]>>({})
const psdContainerRef = ref<HTMLElement | null>(null)

const isShowRunning = computed(() => system_state.value === 'SHOW_RUNNING')

const activePsdPlaylist = computed(() => {
  if (isShowRunning.value && current_song.value) {
    const selectedTracks = playlistTracksMap.value[selected_playlist.value] ?? []
    if (selectedTracks.some((t) => (t.title ?? '') === current_song.value)) {
      return selected_playlist.value
    }
    const matched = Object.entries(playlistTracksMap.value).find(([, tracks]) =>
      tracks.some((t) => (t.title ?? '') === current_song.value),
    )
    if (matched) return matched[0]
  }
  return selected_playlist.value
})

const baseCues = computed(() => {
  const tracks = playlistTracksMap.value[activePsdPlaylist.value] ?? []
  return tracks.map((track, idx) => ({
    cueNumber: idx + 1,
    title: track.title?.trim() || `Track ${idx + 1}`,
  }))
})

const liveSourceIndex = computed(() => {
  if (!isShowRunning.value || !current_song.value) return -1
  return baseCues.value.findIndex((cue) => cue.title === current_song.value)
})

const nextSourceIndex = computed(() => {
  if (!isShowRunning.value) return -1
  if (next_song.value) {
    const byName = baseCues.value.findIndex(
      (cue, idx) => cue.title === next_song.value && idx !== liveSourceIndex.value,
    )
    if (byName !== -1) return byName
  }
  if (liveSourceIndex.value >= 0 && liveSourceIndex.value + 1 < baseCues.value.length) {
    return liveSourceIndex.value + 1
  }
  return -1
})

const psdCues = computed<PsdCueRow[]>(() => {
  const cues = baseCues.value
  const liveIdx = liveSourceIndex.value
  const nextIdx = nextSourceIndex.value

  const visibleCues = isShowRunning.value && liveIdx >= 0 ? cues.slice(liveIdx) : cues

  return visibleCues.map((cue) => {
    const origIdx = cue.cueNumber - 1
    return {
      cueNumber: cue.cueNumber,
      title: cue.title,
      isLive: isShowRunning.value && origIdx === liveIdx,
      isNext: isShowRunning.value && origIdx === nextIdx,
      isPast: false,
    }
  })
})

watch([liveSourceIndex, activePsdPlaylist, isShowRunning], async ([idx, , running]) => {
  if (running && idx >= 0) {
    await nextTick()
    if (psdContainerRef.value) {
      psdContainerRef.value.scrollTop = 0
    }
  }
})

// Log Viewer State
const logNodes = [
  'main',
  'web',
  'scheduler',
  'sacn_listener',
  'show_control',
  'sacn_transmitter',
  'audio',
]
const selectedLogNode = ref<string>('main')
const logContent = ref<string>('Loading logs...')
const isLogAutoRefresh = ref<boolean>(true)
const isLogWrap = ref<boolean>(false)
const isLogLoading = ref<boolean>(false)
const logViewerRef = ref<HTMLElement | null>(null)

let pollInterval: ReturnType<typeof setInterval> | null = null
let logPollInterval: ReturnType<typeof setInterval> | null = null

const restartableNodeSlug: Record<string, string> = {
  'sACN Listener': 'sacn_listener',
  Scheduler: 'scheduler',
  'Web Backend': 'web_server',
}

const loadPlaylistConfig = async () => {
  try {
    const res = await fetch('/api/config/playlist')
    if (!res.ok) return
    const data = await res.json()

    const parsed = JSON.parse(data.content)
    if (parsed.playlists && typeof parsed.playlists === 'object') {
      playlistTracksMap.value = parsed.playlists
      playlists.value = Object.keys(parsed.playlists)
      if (!selected_playlist.value || !playlists.value.includes(selected_playlist.value)) {
        selected_playlist.value = playlists.value[0] || ''
      }
    }
  } catch {
    toast.add({ title: 'Error', description: 'Failed to fetch playlist.json', color: 'error' })
  }
}

// Poll backend telemetry quietly
const fetchTelemetry = async () => {
  try {
    const res = await fetch('/api/telemetry')
    if (!res.ok) {
      isBackendConnected.value = false
      return
    }
    const data = await res.json()

    cpu_usage.value = data.cpu_usage
    ram_usage.value = data.ram_usage
    cpu_temp.value = data.cpu_temp
    current_song.value = data.now_playing
    next_song.value = data.next_up
    system_state.value = data.system_state

    if (data.node_status) {
      node_status.value = data.node_status
    }
    isBackendConnected.value = true
  } catch {
    isBackendConnected.value = false
  }
}

const fetchLogs = async (manual = false) => {
  if (manual) isLogLoading.value = true
  try {
    const res = await fetch(`/api/logs/${selectedLogNode.value}?lines=200`)
    if (!res.ok) return
    const data = await res.json()
    const wasAtBottom =
      !logViewerRef.value ||
      logViewerRef.value.scrollHeight -
        logViewerRef.value.scrollTop -
        logViewerRef.value.clientHeight <
        40

    logContent.value = data.content || '[Log file is empty]'

    if (wasAtBottom && logViewerRef.value) {
      requestAnimationFrame(() => {
        if (logViewerRef.value) {
          logViewerRef.value.scrollTop = logViewerRef.value.scrollHeight
        }
      })
    }
  } catch {
    // Quietly ignore transient network drops
  } finally {
    if (manual) isLogLoading.value = false
  }
}

const downloadLog = (target: string) => {
  window.open(`/api/logs/${target}/download`, '_blank')
}

const restartNode = async (displayLabel: string, action: 'stop' | 'start' | 'restart') => {
  const slug = restartableNodeSlug[displayLabel]
  if (!slug) return

  isNodeRestarting[displayLabel] = true
  try {
    const res = await fetch(`/api/node/${slug}/${action}`, { method: 'POST' })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(data.error || `Server returned status ${res.status}`)

    toast.add({
      title:
        action === 'restart'
          ? 'Node Restarted'
          : action === 'start'
            ? 'Node Started'
            : 'Node Stopped',
      description: data.message || `${displayLabel} restarted.`,
      color: 'success',
    })
    await fetchTelemetry()
  } catch (err) {
    toast.add({
      title: 'Node Action Failed',
      description: `${err}`,
      color: 'error',
    })
  } finally {
    isNodeRestarting[displayLabel] = false
  }
}

const restartServiceStack = async () => {
  if (!confirm('Restart the LightShow service stack?')) return

  isHostLoading.restart_service = true
  try {
    const res = await fetch('/api/service/restart', { method: 'POST' })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(data.error || `Server returned status ${res.status}`)

    toast.add({
      title: 'Service Restarting',
      description: data.message || 'LightShow service stack is restarting...',
      color: 'warning',
    })
  } catch (err) {
    toast.add({
      title: 'Service Restart Failed',
      description: `${err}`,
      color: 'error',
    })
  } finally {
    isHostLoading.restart_service = false
  }
}

const startShow = async () => {
  if (!selected_playlist.value) {
    toast.add({
      title: 'Command Failed',
      description: `Could not execute 'Start Show', please select a playlist.`,
      color: 'error',
    })
    return
  }
  isMacroLoading['start_show'] = true
  try {
    const res = await fetch('/api/show/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ playlist: selected_playlist.value }),
    })

    if (!res.ok) throw new Error(`Server returned status ${res.status}`)

    toast.add({
      title: 'Macro Sent',
      description: `Action: 'Start Show' successfully dispatched.`,
      color: 'success',
    })
  } catch (err) {
    toast.add({
      title: 'Command Failed',
      description: `Could not execute 'Start Show'. Error: ${err}`,
      color: 'error',
    })
  } finally {
    isMacroLoading['start_show'] = false
  }
}

// Trigger Show Macros with loading state & toast notifications
const sendMacro = async (action: string) => {
  isMacroLoading[action] = true
  try {
    const res = await fetch('/api/macro', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action }),
    })

    if (!res.ok) throw new Error(`Server returned status ${res.status}`)

    toast.add({
      title: 'Macro Sent',
      description: `Action '${action}' successfully dispatched.`,
      color: 'success',
    })
  } catch (err) {
    toast.add({
      title: 'Command Failed',
      description: `Could not execute '${action}'. Error: ${err}`,
      color: 'error',
    })
  } finally {
    isMacroLoading[action] = false
  }
}

// Trigger Host Power Actions
const executeHostAction = async (cmd: 'reboot' | 'shutdown') => {
  if (!confirm(`Are you sure you want to ${cmd} the Pi host?`)) return

  isHostLoading[cmd] = true
  try {
    const res = await fetch(`/api/host/${cmd}`, { method: 'POST' })
    if (!res.ok) throw new Error(`Server returned status ${res.status}`)

    toast.add({
      title: 'Host Control Initiated',
      description: `Pi is executing ${cmd}...`,
      color: 'warning',
    })
  } catch {
    toast.add({
      title: 'Host Action Failed',
      description: `Could not trigger host ${cmd}.`,
      color: 'error',
    })
  } finally {
    isHostLoading[cmd] = false
  }
}

watch(selectedLogNode, () => {
  fetchLogs(true)
})

onMounted(() => {
  loadPlaylistConfig()
  fetchTelemetry()
  fetchLogs(true)
  pollInterval = setInterval(fetchTelemetry, 1000)
  logPollInterval = setInterval(() => {
    if (isLogAutoRefresh.value) fetchLogs(false)
  }, 2500)
})

onUnmounted(() => {
  if (pollInterval) clearInterval(pollInterval)
  if (logPollInterval) clearInterval(logPollInterval)
})

useSeoMeta({
  title: 'Dashboard',
  description: 'An overview of system status.',
})
</script>

<template>
  <UPage>
    <UPageHero title="Dashboard" :ui="{ title: 'mx-0! text-left' }" />

    <UPageSection :ui="{ container: 'pt-0! space-y-6' }">
      <UPageGrid class="grid-cols-1 sm:grid-cols-2 lg:grid-cols-2">
        <!-- Show Status -->
        <UPageCard title="Show Status" variant="subtle">
          <UBadge
            v-if="!isBackendConnected"
            color="error"
            variant="soft"
            icon="i-lucide-octagon-alert"
          >
            Backend Offline (Retrying...)
          </UBadge>
          <div v-for="(value, key) in node_status" :key="key">
            <div
              class="flex justify-between items-center py-1 px-3 rounded-lg my-1 text-neutral-200"
              :class="{
                'bg-green-800/80': isBackendConnected && value,
                'bg-gray-800/80':
                  key === 'Show Control' &&
                  system_state !== 'SHOW_RUNNING' &&
                  isBackendConnected &&
                  !value,
                'bg-red-800/80':
                  !isBackendConnected ||
                  (!value && key !== 'Show Control') ||
                  (key === 'Show Control' && system_state === 'SHOW_RUNNING' && !value),
              }"
            >
              <div class="flex items-center gap-2">
                <UIcon
                  :name="
                    isBackendConnected && value
                      ? 'i-lucide-circle-check'
                      : system_state !== 'SHOW_RUNNING' && key === 'Show Control'
                        ? 'i-lucide-circle-dashed'
                        : 'i-lucide-octagon-alert'
                  "
                />
                <span>{{ key }}</span>
              </div>
              <div class="flex flex-row justify-end gap-2">
                <UButton
                  v-if="restartableNodeSlug[key]"
                  size="xs"
                  color="neutral"
                  variant="soft"
                  icon="i-lucide-rotate-cw"
                  :loading="isNodeRestarting[key]"
                  :disabled="
                    !isBackendConnected ||
                    !value ||
                    system_state === 'SHOW_RUNNING' ||
                    system_state === 'PANIC' ||
                    (system_state === 'STATIC_ON' && key === 'sACN Listener')
                  "
                  @click="restartNode(String(key), 'restart')"
                />
                <UButton
                  v-if="restartableNodeSlug[key] && key !== 'Web Backend'"
                  size="xs"
                  color="neutral"
                  variant="soft"
                  :icon="value ? 'i-lucide-square' : 'i-lucide-play'"
                  :loading="isNodeRestarting[key]"
                  :disabled="
                    !isBackendConnected ||
                    system_state === 'SHOW_RUNNING' ||
                    system_state === 'PANIC' ||
                    (system_state === 'STATIC_ON' && key === 'sACN Listener')
                  "
                  @click="restartNode(String(key), value ? 'stop' : 'start')"
                />
              </div>
            </div>
          </div>
          <span>System State:</span>
          <div
            class="flex justify-between items-center py-1 px-4 rounded-lg text-neutral-200"
            :class="{
              'bg-blue-800/80': isBackendConnected && system_state === 'STATIC_ON',
              'bg-gray-800/80': isBackendConnected && system_state === 'OFF',
              'bg-red-800/80': !isBackendConnected || system_state === 'PANIC' || !system_state,
              'bg-green-800/80': isBackendConnected && system_state === 'SHOW_RUNNING',
            }"
          >
            <span>{{
              system_state === 'STATIC_ON'
                ? 'Lights On'
                : system_state === 'OFF'
                  ? 'Lights Off'
                  : system_state === 'SHOW_RUNNING'
                    ? 'Show Running'
                    : system_state === 'PANIC'
                      ? 'System Panic'
                      : 'Disconnected'
            }}</span>
            <UIcon
              :name="
                isBackendConnected && system_state === 'STATIC_ON'
                  ? 'i-lucide-lightbulb'
                  : isBackendConnected && system_state === 'OFF'
                    ? 'i-lucide-lightbulb-off'
                    : isBackendConnected && system_state === 'SHOW_RUNNING'
                      ? 'i-lucide-play'
                      : 'i-lucide-octagon-alert'
              "
            />
          </div>
        </UPageCard>

        <!-- Show Control -->
        <UPageCard
          title="Show Control"
          variant="subtle"
          class="items-start min-w-0"
          :ui="{ root: 'min-w-0', container: 'min-w-0', body: 'min-w-0' }"
        >
          <div class="w-full flex flex-row justify-between gap-3">
            <USelect
              v-model="selected_playlist"
              :items="playlists"
              placeholder="Select a Playlist"
              class="w-full"
              color="neutral"
              :disabled="
                !isBackendConnected || system_state === 'SHOW_RUNNING' || system_state === 'PANIC'
              "
            />
            <UButton
              icon="i-lucide-rotate-cw"
              :disabled="
                !isBackendConnected || system_state === 'SHOW_RUNNING' || system_state === 'PANIC'
              "
              variant="outline"
              color="neutral"
              class="px-2"
              @click="loadPlaylistConfig()"
            />
          </div>
          <div class="flex flex-wrap gap-4">
            <UButton
              class="justify-center text-neutral-900 h-8"
              :loading="isMacroLoading.start_show"
              :disabled="
                !isBackendConnected || system_state === 'SHOW_RUNNING' || system_state === 'PANIC'
              "
              @click="startShow()"
            >
              Start Show
            </UButton>

            <UButton
              color="info"
              class="justify-center text-neutral-900 h-8"
              :loading="isMacroLoading.all_on"
              :disabled="!isBackendConnected || system_state === 'PANIC'"
              @click="sendMacro('all_on')"
            >
              All On
            </UButton>
            <UButton
              color="error"
              class="justify-center text-neutral-900 h-8"
              :loading="isMacroLoading.blackout"
              :disabled="!isBackendConnected || system_state === 'PANIC'"
              @click="sendMacro('blackout')"
            >
              Blackout
            </UButton>
          </div>

          <div
            class="w-full min-w-0 rounded-lg border border-neutral-800 bg-neutral-950 h-50 overflow-hidden"
          >
            <div
              class="flex items-center justify-between gap-2 px-3 pb-0 bg-neutral-900 border-b border-neutral-800 text-xs font-mono min-w-0"
            >
              <div class="flex items-center gap-3 text-neutral-400 my-1 shrink-0">
                <span class="w-8 font-semibold text-neutral-300">TRACK</span>
                <span class="font-semibold text-neutral-300">LABEL</span>
              </div>
              <span class="text-[11px] text-neutral-400 truncate min-w-0 max-w-[50%]">
                {{ activePsdPlaylist || 'No Playlist' }}
              </span>
            </div>

            <div
              ref="psdContainerRef"
              :class="[
                'max-h-44 divide-y divide-neutral-900 font-mono text-xs min-w-0',
                isShowRunning ? 'overflow-y-hidden' : 'overflow-y-auto',
              ]"
            >
              <div
                v-for="cue in psdCues"
                :key="`${activePsdPlaylist}-${cue.cueNumber}-${cue.title}`"
                class="flex items-center gap-3 px-3 py-1.5 min-w-0 transition-colors"
                :class="
                  cue.isLive ? 'bg-amber-400/15 text-amber-300 font-semibold' : 'text-neutral-200'
                "
              >
                <span class="w-8 shrink-0 tabular-nums opacity-80">{{ cue.cueNumber }}</span>
                <span class="truncate grow min-w-0">{{ cue.title }}</span>
                <span
                  v-if="cue.isLive"
                  class="shrink-0 text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-amber-400/20 text-amber-300"
                >
                  Live
                </span>
                <span
                  v-else-if="cue.isNext"
                  class="shrink-0 text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-neutral-800/60 text-neutral-400"
                >
                  Next
                </span>
              </div>

              <div v-if="!psdCues.length" class="px-3 py-4 text-center text-neutral-500">
                No tracks loaded.
              </div>
            </div>
          </div>
        </UPageCard>

        <!-- Host Status -->
        <UPageCard title="Host Status" variant="subtle">
          <UProgress :max="100" color="info" :model-value="cpu_usage" />
          CPU Usage: {{ cpu_usage }}%
          <UProgress :max="100" color="primary" :model-value="ram_usage" />
          RAM Usage: {{ ram_usage }}%
          <UProgress :max="100" color="error" :model-value="cpu_temp" />
          CPU Temp: {{ cpu_temp }} °C
        </UPageCard>

        <!-- Host Control -->
        <UPageCard title="Host Control" variant="subtle">
          <div class="flex flex-col justify-between gap-3">
            <UButton
              color="warning"
              class="justify-center text-neutral-900 h-8"
              :loading="isMacroLoading.panic"
              :disabled="system_state === 'PANIC'"
              @click="sendMacro('panic')"
            >
              Emergency Shutoff
            </UButton>
            <UButton
              color="primary"
              class="justify-center text-neutral-900 h-8"
              :loading="isMacroLoading.reset"
              :disabled="system_state !== 'PANIC'"
              @click="sendMacro('reset')"
            >
              Reset Panic
            </UButton>
            <UButton
              color="info"
              class="justify-center text-neutral-900 h-8"
              :loading="isHostLoading.restart_service"
              :disabled="
                !isBackendConnected || system_state === 'SHOW_RUNNING' || system_state === 'PANIC'
              "
              @click="restartServiceStack()"
            >
              Restart LightShow Service
            </UButton>
            <UButton
              color="neutral"
              class="justify-center h-8"
              :loading="isHostLoading.reboot"
              @click="executeHostAction('reboot')"
            >
              Reboot Host
            </UButton>
            <UButton
              color="error"
              class="justify-center text-neutral-900 h-8"
              :loading="isHostLoading.shutdown"
              @click="executeHostAction('shutdown')"
            >
              Shutdown Host
            </UButton>
          </div>
        </UPageCard>
        <UPageCard
          title="System Logs"
          variant="subtle"
          class="col-span-full"
          :ui="{ root: 'min-w-0 overflow-hidden', container: 'min-w-0', body: 'min-w-0' }"
        >
          <div class="flex flex-col gap-2 mb-3 min-w-0">
            <!-- Row 1: Node dropdown + Refresh -->
            <div class="flex items-center gap-2 min-w-0">
              <USelect v-model="selectedLogNode" :items="logNodes" class="flex-1 min-w-0" />
              <UButton
                size="sm"
                color="neutral"
                variant="outline"
                icon="i-lucide-rotate-cw"
                :loading="isLogLoading"
                @click="fetchLogs(true)"
              >
                <span class="hidden sm:inline">Refresh</span>
              </UButton>
            </div>

            <!-- Row 2: Live toggle, Wrap toggle, Download single, Download zip -->
            <div class="grid grid-cols-2 sm:flex sm:flex-wrap items-center gap-2 min-w-0">
              <UButton
                size="sm"
                :color="isLogAutoRefresh ? 'success' : 'neutral'"
                :variant="isLogAutoRefresh ? 'soft' : 'outline'"
                class="justify-center"
                @click="isLogAutoRefresh = !isLogAutoRefresh"
              >
                {{ isLogAutoRefresh ? 'Live: ON' : 'Live: OFF' }}
              </UButton>
              <UButton
                size="sm"
                color="neutral"
                :variant="isLogWrap ? 'soft' : 'outline'"
                class="justify-center"
                @click="isLogWrap = !isLogWrap"
              >
                {{ isLogWrap ? 'Wrap: ON' : 'Wrap: OFF' }}
              </UButton>
              <UButton
                size="sm"
                color="neutral"
                variant="outline"
                icon="i-lucide-download"
                class="justify-center min-w-0"
                @click="downloadLog(selectedLogNode)"
              >
                <span class="truncate">{{ selectedLogNode }}.log</span>
              </UButton>
              <UButton
                size="sm"
                color="primary"
                variant="soft"
                icon="i-lucide-archive"
                class="justify-center min-w-0"
                @click="downloadLog('all')"
              >
                <span>All (.zip)</span>
              </UButton>
            </div>
          </div>

          <div
            ref="logViewerRef"
            role="log"
            :class="[
              'w-full max-w-full rounded-lg border border-neutral-800 bg-neutral-950 p-2.5 sm:p-3 text-[11px] sm:text-xs leading-relaxed font-mono text-neutral-200 h-64 sm:h-80 overflow-y-auto',
              isLogWrap ? 'whitespace-pre-wrap break-all' : 'whitespace-pre overflow-x-auto',
            ]"
          >
            {{ logContent }}
          </div>
        </UPageCard>
      </UPageGrid>
    </UPageSection>
  </UPage>
</template>
