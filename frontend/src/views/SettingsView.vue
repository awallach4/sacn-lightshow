<script setup lang="ts">
import JSONEditor, { type FieldSchema } from '@/components/JSONEditor.vue'
import { useSeoMeta } from '@unhead/vue'
import { computed, onMounted, onUnmounted, ref } from 'vue'

const activeTab = ref<string>('main')
const isBackendConnected = ref<boolean>(true)
const system_state = ref<string>('')
const playlistOptions = ref<string[]>(['Winter 2026'])

let pollInterval: ReturnType<typeof setInterval> | null = null

const isDisabled = computed(() => !isBackendConnected.value || system_state.value !== 'OFF')

const tabs = [
  { label: 'Main Config', icon: 'i-lucide-cog', value: 'main', slot: 'main' },
  { label: 'Patch', icon: 'i-lucide-network', value: 'patch', slot: 'patch' },
  { label: 'Schedule', icon: 'i-lucide-calendar-clock', value: 'schedule', slot: 'schedule' },
]

const mainSchema = computed<FieldSchema[]>(() => [
  { key: 'show_name', label: 'Show Name', path: 'system.show_name', type: 'text' },
  {
    key: 'playlist_name',
    label: 'Playlist Name',
    path: 'system.playlist_name',
    type: 'select',
    options: playlistOptions.value,
  },
  {
    key: 'log_level',
    label: 'Log Level',
    path: 'system.log_level',
    type: 'select',
    options: ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
  },
  {
    key: 'sacn_listener',
    label: 'sACN Listener Enabled',
    path: 'system.services.sacn_listener',
    type: 'boolean',
  },
  {
    key: 'scheduler',
    label: 'Scheduler Enabled',
    path: 'system.services.scheduler',
    type: 'boolean',
  },
  {
    key: 'multicast',
    label: 'sACN Multicast Enabled',
    path: 'system.network.multicast',
    type: 'boolean',
  },
  {
    key: 'sacn_universe',
    label: 'sACN Starting Universe',
    path: 'system.network.sacn_universe',
    type: 'number',
  },
  {
    key: 'priority_normal',
    label: 'Normal Priority',
    path: 'system.network.priority_normal',
    type: 'number',
  },
  {
    key: 'priority_panic',
    label: 'Panic Priority',
    path: 'system.network.priority_panic',
    type: 'number',
  },
  {
    key: 'bind_address',
    label: 'Bind Address',
    path: 'system.network.bind_address',
    type: 'text',
  },
  {
    key: 'lead_time_s',
    label: 'Lead Time (s)',
    path: 'system.sync.lead_time_s',
    type: 'number',
  },
  {
    key: 'ready_timeout_s',
    label: 'Ready Timeout (s)',
    path: 'system.sync.ready_timeout_s',
    type: 'number',
  },
  {
    key: 'end_grace_s',
    label: 'End Grace (s)',
    path: 'system.sync.end_grace_s',
    type: 'number',
  },
])

const scheduleSchema = computed<FieldSchema[]>(() => [
  {
    key: 'schedule',
    label: 'Schedule (HHMMSS)',
    path: 'schedule',
    type: 'schedule_map',
    dayOptions: [
      'all',
      'weekdays',
      'weekends',
      'sunday',
      'monday',
      'tuesday',
      'wednesday',
      'thursday',
      'friday',
      'saturday',
    ],
    targetOptions: [...playlistOptions.value, 'ON', 'OFF', 'PANIC'],
  },
])

// Empty schema opens patch.json cleanly in Raw JSON until you add fields for it later
const patchSchema: FieldSchema[] = []

async function fetchTelemetry() {
  try {
    const res = await fetch('/api/telemetry')
    if (!res.ok) {
      isBackendConnected.value = false
      return
    }
    const data = await res.json()
    system_state.value = data.system_state
    isBackendConnected.value = true
  } catch {
    isBackendConnected.value = false
  }
}

async function fetchPlaylistNames() {
  try {
    const res = await fetch('/api/config/playlist')
    if (!res.ok) return
    const data = await res.json()
    const parsed = JSON.parse(data.content ?? '{}')
    if (parsed?.playlists && typeof parsed.playlists === 'object') {
      const names = Object.keys(parsed.playlists)
      if (names.length) playlistOptions.value = names
    }
  } catch {
    // Keep default options
  }
}

onMounted(() => {
  fetchTelemetry()
  fetchPlaylistNames()
  pollInterval = setInterval(fetchTelemetry, 1000)
})

onUnmounted(() => {
  if (pollInterval) clearInterval(pollInterval)
})

useSeoMeta({
  title: 'Settings',
  description: 'Configure show settings, relay patch, and schedule.',
})
</script>

<template>
  <UPage>
    <UPageHero title="Settings" :ui="{ title: 'mx-0! text-left' }" />
    <UPageBody class="mt-0">
      <UTabs v-model="activeTab" :items="tabs" class="w-full">
        <template #main>
          <div class="pt-4">
            <JSONEditor
              endpoint="/api/config/main_config"
              :schema="mainSchema"
              :active-tab="activeTab"
              tab-key="main"
              :disabled="isDisabled"
            />
          </div>
        </template>

        <template #patch>
          <div class="pt-4">
            <JSONEditor
              endpoint="/api/config/patch"
              :schema="patchSchema"
              :active-tab="activeTab"
              tab-key="patch"
              :disabled="isDisabled"
            />
          </div>
        </template>

        <template #schedule>
          <div class="pt-4">
            <JSONEditor
              endpoint="/api/config/schedule"
              :schema="scheduleSchema"
              :active-tab="activeTab"
              tab-key="schedule"
              :disabled="isDisabled"
            />
          </div>
        </template>
      </UTabs>
    </UPageBody>
  </UPage>
</template>
