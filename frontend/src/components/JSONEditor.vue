<script setup lang="ts">
import { ref, watch, nextTick, useTemplateRef, markRaw, shallowRef } from 'vue'
import { useToast } from '@nuxt/ui/runtime/composables/useToast.js'
import { Time } from '@internationalized/date'

export interface FieldSchema {
  key: string
  label: string
  path: string
  type: 'text' | 'number' | 'boolean' | 'select' | 'schedule_map' | 'playlist_map'
  options?: string[]
  dayOptions?: string[]
  targetOptions?: string[]
  audioOptions?: string[]
  sequenceOptions?: string[]
}

interface ScheduleRow {
  id: number
  day: string
  time: Time
  target: string
}

function makeTime(hour = 1, minute = 0, second = 0): Time {
  return markRaw(new Time(hour, minute, second))
}

function fromTimeValue(t: Time | null | undefined): string {
  const h = String(t?.hour ?? 0).padStart(2, '0')
  const m = String(t?.minute ?? 0).padStart(2, '0')
  const s = String(t?.second ?? 0).padStart(2, '0')
  return `${h}${m}${s}`
}

export interface PlaylistTrackRow {
  id: number
  playlist: string
  title: string
  audio: string
  sequence: string
  button_hold_s: number
  post_delay_s: number
  audio_offset_s: number
  light_speed: number
}

const props = defineProps<{
  endpoint: string
  schema: FieldSchema[]
  /** Pass the current active tab key/value from UTabs so inactive tabs don't fetch/render work */
  activeTab: string
  tabKey: string
  disabled?: boolean
}>()

const emit = defineEmits<{
  (e: 'saved'): void
}>()

const toast = useToast()

const isLoading = ref(false)
const isSaving = ref(false)
const rawMode = ref(false)
const rawJson = ref('')
const errorMsg = ref('')

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const originalObj = ref<Record<string, any>>({})
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const formData = ref<Record<string, any>>({})
const scheduleRows = shallowRef<ScheduleRow[]>([])
const playlistRows = shallowRef<PlaylistTrackRow[]>([])
let rowCounter = 1

const booleanItems = [
  { label: 'true', value: true },
  { label: 'false', value: false },
]

const playlistNames = ref<string[]>([])
const newPlaylistName = ref('')
const deletedPlaylistNames = ref<Set<string>>(new Set())

function deletePlaylist(name: string) {
  if (confirm(`Are you sure you want to delete playlist ${name}?`)) {
    const nextDeleted = new Set(deletedPlaylistNames.value)
    nextDeleted.add(name)
    deletedPlaylistNames.value = nextDeleted

    playlistNames.value = playlistNames.value.filter((n) => n !== name)
    playlistRows.value = playlistRows.value.filter((r) => r.playlist !== name)
  }
}

function syncPlaylistNames(seedOptions: string[] = [], rows: PlaylistTrackRow[] = []) {
  const names = new Set<string>()
  for (const name of seedOptions) {
    const trimmed = name.trim()
    if (trimmed && !deletedPlaylistNames.value.has(trimmed)) names.add(trimmed)
  }
  for (const name of playlistNames.value) {
    const trimmed = name.trim()
    if (trimmed && !deletedPlaylistNames.value.has(trimmed)) names.add(trimmed)
  }
  for (const row of rows) {
    const trimmed = row.playlist.trim()
    if (trimmed && !deletedPlaylistNames.value.has(trimmed)) names.add(trimmed)
  }
  playlistNames.value = Array.from(names)
}

function createPlaylist(field: FieldSchema) {
  const name = newPlaylistName.value.trim()
  if (!name) return
  const nextDeleted = new Set(deletedPlaylistNames.value)
  nextDeleted.delete(name)
  deletedPlaylistNames.value = nextDeleted
  if (!playlistNames.value.includes(name)) {
    playlistNames.value = [...playlistNames.value, name]
  }
  newPlaylistName.value = ''
  addPlaylistRow(field, name)
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function getAtPath(obj: any, path: string): any {
  return path
    .split('.')
    .reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), obj)
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function setAtPath(obj: any, path: string, value: any): void {
  const parts = path.split('.')
  let cur = obj
  for (let i = 0; i < parts.length - 1; i++) {
    if (!cur[parts[i]] || typeof cur[parts[i]] !== 'object') {
      cur[parts[i]] = {}
    }
    cur = cur[parts[i]]
  }
  cur[parts[parts.length - 1]] = value
}

const AUDIO_PREFIX = 'showfiles/music/'
const SEQUENCE_PREFIXES = ['showfiles/sequences/', 'showfiles/sequence/']

function stripAudioPrefix(value: string): string {
  return value.startsWith(AUDIO_PREFIX) ? value.slice(AUDIO_PREFIX.length) : value
}

function ensureAudioPrefix(value: string): string {
  const trimmed = value.trim()
  if (!trimmed) return ''
  return trimmed.startsWith(AUDIO_PREFIX) ? trimmed : `${AUDIO_PREFIX}${trimmed}`
}

function stripSequencePrefix(value: string): string {
  for (const prefix of SEQUENCE_PREFIXES) {
    if (value.startsWith(prefix)) return value.slice(prefix.length)
  }
  return value
}

function ensureSequencePrefix(value: string): string {
  const trimmed = value.trim()
  if (!trimmed) return ''
  if (SEQUENCE_PREFIXES.some((prefix) => trimmed.startsWith(prefix))) return trimmed
  return `showfiles/sequences/${trimmed}`
}

function populateFromJson(jsonText: string) {
  const parsed = jsonText.trim() ? JSON.parse(jsonText) : {}
  originalObj.value = parsed

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const nextForm: Record<string, any> = {}
  const nextScheduleRows: ScheduleRow[] = []
  const nextPlaylistRows: PlaylistTrackRow[] = []

  for (const field of props.schema) {
    const val = getAtPath(parsed, field.path)

    if (field.type === 'schedule_map') {
      if (val && typeof val === 'object') {
        for (const [day, entries] of Object.entries(val)) {
          if (!entries || typeof entries !== 'object') continue
          for (const [timeKey, target] of Object.entries(entries as Record<string, unknown>)) {
            if (typeof target !== 'string') continue
            const padded = timeKey.length === 4 ? `${timeKey}00` : timeKey
            nextScheduleRows.push({
              id: rowCounter++,
              day,
              time: makeTime(
                Number.parseInt(padded.slice(0, 2), 10) || 0,
                Number.parseInt(padded.slice(2, 4), 10) || 0,
                Number.parseInt(padded.slice(4, 6), 10) || 0,
              ),
              target,
            })
          }
        }
      }
    } else if (field.type === 'playlist_map') {
      if (val && typeof val === 'object') {
        for (const [playlistName, entries] of Object.entries(val)) {
          if (!Array.isArray(entries)) continue
          for (const item of entries) {
            if (!item || typeof item !== 'object') continue
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            const track = item as Record<string, any>
            nextPlaylistRows.push({
              id: rowCounter++,
              playlist: playlistName,
              title: String(track.title ?? ''),
              audio: String(track.audio ?? ''),
              sequence: String(track.sequence ?? ''),
              button_hold_s: Number(track.button_hold_s ?? 0),
              post_delay_s: Number(track.post_delay_s ?? 0),
              audio_offset_s: Number(track.audio_offset_s ?? 0),
              light_speed: Number(track.light_speed ?? 1),
            })
          }
        }
      }
    } else {
      nextForm[field.key] = val
    }

    syncPlaylistNames(field.options ?? [], nextPlaylistRows)
  }

  formData.value = nextForm
  scheduleRows.value = nextScheduleRows
  playlistRows.value = nextPlaylistRows
}

function validateFormAndRows(schedRows: ScheduleRow[], plRows: PlaylistTrackRow[]): void {
  for (let i = 0; i < schedRows.length; i++) {
    const row = schedRows[i]
    const rowNum = i + 1

    if (!row.day) {
      throw new Error(`Schedule row ${rowNum}: Day is required.`)
    }
    if (
      !row.time ||
      typeof row.time.hour !== 'number' ||
      typeof row.time.minute !== 'number' ||
      typeof row.time.second !== 'number'
    ) {
      throw new Error(`Schedule row ${rowNum} (${row.day}): Time is required.`)
    }
    if (!row.target) {
      throw new Error(`Schedule row ${rowNum} (${row.day}): Action/target is required.`)
    }
  }

  for (let i = 0; i < plRows.length; i++) {
    const row = plRows[i]
    const rowNum = i + 1

    if (!row.playlist.trim()) {
      throw new Error(`Track row ${rowNum}: Playlist is required.`)
    }
    if (!row.title.trim()) {
      throw new Error(`Track row ${rowNum}: Title is required.`)
    }
    if (!row.audio.trim()) {
      throw new Error(`Track row ${rowNum}: Audio file is required.`)
    }
    if (!row.sequence.trim()) {
      throw new Error(`Track row ${rowNum}: Sequence file is required.`)
    }
    if (
      !Number.isFinite(Number(row.button_hold_s)) ||
      !Number.isFinite(Number(row.post_delay_s)) ||
      !Number.isFinite(Number(row.audio_offset_s)) ||
      !Number.isFinite(Number(row.light_speed))
    ) {
      throw new Error(`Track row ${rowNum}: Timing and speed values must be valid numbers.`)
    }
  }

  for (const field of props.schema) {
    if (field.type === 'schedule_map' || field.type === 'playlist_map') continue
    const val = formData.value[field.key]
    if (val === undefined || val === null || val === '') {
      throw new Error(`${field.label} is required.`)
    }
  }
}

function compileToJsonString(): string {
  if (rawMode.value) {
    JSON.parse(rawJson.value)
    return rawJson.value
  }

  validateFormAndRows(scheduleRows.value, playlistRows.value)

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const compiled: Record<string, any> = JSON.parse(JSON.stringify(originalObj.value || {}))

  for (const field of props.schema) {
    if (field.type === 'schedule_map') {
      const matrix: Record<string, Record<string, string>> = {}
      for (const row of scheduleRows.value) {
        const hhmmss = fromTimeValue(row.time)
        if (!/^(?:[01]\d|2[0-3])[0-5]\d[0-5]\d$/.test(hhmmss)) {
          throw new Error(`Invalid HHMMSS timestamp "${hhmmss}" on ${row.day}.`)
        }
        matrix[row.day] ??= {}
        matrix[row.day][hhmmss] = row.target
      }
      setAtPath(compiled, field.path, matrix)
    } else if (field.type === 'playlist_map') {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const playlistsObj: Record<string, any[]> = {}
      for (const plName of playlistNames.value) {
        const trimmed = plName.trim()
        if (trimmed && !deletedPlaylistNames.value.has(trimmed)) {
          playlistsObj[trimmed] ??= []
        }
      }
      for (const row of playlistRows.value) {
        const trimmed = row.playlist.trim()
        if (!trimmed || deletedPlaylistNames.value.has(trimmed)) continue
        playlistsObj[trimmed] ??= []
        playlistsObj[trimmed].push({
          title: row.title,
          audio: ensureAudioPrefix(row.audio),
          sequence: ensureSequencePrefix(row.sequence),
          button_hold_s: Number(row.button_hold_s),
          post_delay_s: Number(row.post_delay_s),
          audio_offset_s: Number(row.audio_offset_s),
          light_speed: Number(row.light_speed),
        })
      }
      setAtPath(compiled, field.path, playlistsObj)
    } else {
      let val = formData.value[field.key]
      if (field.type === 'number') val = Number(val)
      if (field.type === 'boolean') val = Boolean(val)
      setAtPath(compiled, field.path, val)
    }
  }

  return JSON.stringify(compiled, null, 2)
}

async function fetchAndHydrate() {
  isLoading.value = true
  errorMsg.value = ''
  try {
    const res = await fetch(props.endpoint)
    if (!res.ok) throw new Error(`Failed to fetch ${props.endpoint} (${res.status})`)
    const data = await res.json()
    const content = String(data.content ?? '')
    rawJson.value = content

    if (!props.schema.length) {
      rawMode.value = true
      bindRawTextareaEvents()
      return
    }

    try {
      populateFromJson(content)
      rawMode.value = false
    } catch {
      rawMode.value = true
      bindRawTextareaEvents()
    }
  } catch (err: unknown) {
    errorMsg.value = err instanceof Error ? err.message : 'Error loading configuration.'
    toast.add({ title: 'Load Error', description: errorMsg.value, color: 'error' })
  } finally {
    isLoading.value = false
  }
}

async function handleSubmit() {
  errorMsg.value = ''
  isSaving.value = true
  try {
    const payloadJson = compileToJsonString()
    const res = await fetch(props.endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: payloadJson }),
    })
    if (!res.ok) {
      const errBody = await res.json().catch(() => ({}))
      throw new Error(errBody.error || `Save failed (${res.status})`)
    }
    rawJson.value = payloadJson
    if (!rawMode.value) populateFromJson(payloadJson)
    toast.add({ title: 'Saved', description: 'Configuration saved.', color: 'success' })
    emit('saved')
  } catch (err: unknown) {
    errorMsg.value = err instanceof Error ? err.message : 'Failed to save configuration.'
    toast.add({ title: 'Save Error', description: errorMsg.value, color: 'error' })
  } finally {
    isSaving.value = false
  }
}

function addScheduleRow(field: FieldSchema) {
  scheduleRows.value = [
    ...scheduleRows.value,
    {
      id: rowCounter++,
      day: field.dayOptions?.[0] ?? 'all',
      time: new Time(1, 0, 0),
      target: field.targetOptions?.[0] ?? 'ON',
    },
  ]
}

function updateScheduleRow(id: number, patch: Partial<ScheduleRow>) {
  scheduleRows.value = scheduleRows.value.map((r) => (r.id === id ? { ...r, ...patch } : r))
}

function removeScheduleRow(id: number) {
  scheduleRows.value = scheduleRows.value.filter((r) => r.id !== id)
}

function addPlaylistRow(field: FieldSchema, playlistName?: string) {
  const targetPlaylist = playlistName ?? playlistNames.value[0] ?? field.options?.[0] ?? 'default'

  if (!playlistNames.value.includes(targetPlaylist)) {
    playlistNames.value = [...playlistNames.value, targetPlaylist]
  }

  playlistRows.value = [
    ...playlistRows.value,
    {
      id: rowCounter++,
      playlist: targetPlaylist,
      title: field.audioOptions?.[0] ?? '',
      audio: field.audioOptions?.[0] ?? '',
      sequence: field.sequenceOptions?.[0] ?? '',
      button_hold_s: 0,
      post_delay_s: 0,
      audio_offset_s: 0,
      light_speed: 1,
    },
  ]
}

function updatePlaylistRow(id: number, patch: Partial<PlaylistTrackRow>) {
  playlistRows.value = playlistRows.value.map((r) => (r.id === id ? { ...r, ...patch } : r))
}

function removePlaylistRow(id: number) {
  playlistRows.value = playlistRows.value.filter((r) => r.id !== id)
}

function switchToRaw() {
  try {
    rawJson.value = compileToJsonString()
    errorMsg.value = ''
  } catch {
    // Keep existing rawJson if form has an invalid entry
  }
  rawMode.value = true
  bindRawTextareaEvents()
}

function switchToForm() {
  try {
    populateFromJson(rawJson.value)
    errorMsg.value = ''
    rawMode.value = false
  } catch (err: unknown) {
    errorMsg.value =
      err instanceof Error ? err.message : 'Fix JSON syntax before switching to Form.'
  }
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const textareaRef = ref<any>(null)
const lineNumbersRef = useTemplateRef<HTMLDivElement>('lineNumbersRef')

function getTextareaElement(): HTMLTextAreaElement | null {
  const comp = textareaRef.value
  if (!comp) return null
  if (comp instanceof HTMLTextAreaElement) return comp
  if (comp.$el instanceof HTMLTextAreaElement) return comp.$el
  return comp.$el?.querySelector?.('textarea') ?? null
}

function handleTabKey(e: KeyboardEvent) {
  if (e.key !== 'Tab') return
  e.preventDefault()
  e.stopPropagation()

  const el = getTextareaElement()
  if (!el) return

  const start = el.selectionStart ?? 0
  const end = el.selectionEnd ?? 0

  rawJson.value = rawJson.value.substring(0, start) + '  ' + rawJson.value.substring(end)

  nextTick(() => {
    el.focus()
    el.setSelectionRange(start + 2, start + 2)
  })
}

function handleRawScroll(e: Event) {
  const target = e.target as HTMLTextAreaElement
  if (lineNumbersRef.value) {
    lineNumbersRef.value.scrollTop = target.scrollTop
  }
}

function bindRawTextareaEvents() {
  nextTick(() => {
    const el = getTextareaElement()
    if (!el) return
    el.removeEventListener('keydown', handleTabKey)
    el.addEventListener('keydown', handleTabKey)
    el.removeEventListener('scroll', handleRawScroll)
    el.addEventListener('scroll', handleRawScroll)
  })
}

watch(
  () => [props.activeTab, props.endpoint] as const,
  ([tab]) => {
    if (tab === props.tabKey) {
      fetchAndHydrate()
      bindRawTextareaEvents()
    }
  },
  { immediate: true },
)

watch(rawMode, (isRaw) => {
  if (!isRaw) return
  nextTick(() => {
    const el =
      textareaRef.value?.$el?.querySelector('textarea') ||
      textareaRef.value?.$el ||
      textareaRef.value
    if (el && lineNumbersRef.value) {
      el.onscroll = () => {
        if (lineNumbersRef.value) lineNumbersRef.value.scrollTop = el.scrollTop
      }
    }
  })
})
</script>

<template>
  <form class="space-y-4" @submit.prevent="handleSubmit">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex gap-2">
        <UButton
          type="button"
          size="xs"
          :disabled="!schema.length"
          :variant="!rawMode ? 'solid' : 'outline'"
          @click="switchToForm"
        >
          Form
        </UButton>
        <UButton
          type="button"
          size="xs"
          :variant="rawMode ? 'solid' : 'outline'"
          @click="switchToRaw"
        >
          Raw JSON
        </UButton>
      </div>

      <UButton
        type="submit"
        size="sm"
        :loading="isSaving"
        :disabled="disabled || isSaving || isLoading"
      >
        Save
      </UButton>
    </div>

    <p v-if="errorMsg" class="text-xs text-red-400">{{ errorMsg }}</p>
    <p v-if="isLoading" class="text-xs text-neutral-400">Loading configuration...</p>

    <template v-else>
      <!-- Raw JSON Mode -->
      <div
        v-if="rawMode"
        class="h-[60vh] w-full flex bg-neutral-950 border border-neutral-800 rounded-lg overflow-hidden font-mono text-sm"
      >
        <div
          ref="lineNumbersRef"
          class="w-12 shrink-0 py-3 select-none text-right pr-3 bg-neutral-900 text-neutral-600 border-r border-neutral-800 overflow-hidden text-xs"
        >
          <div v-for="n in rawJson ? rawJson.split('\n').length : 1" :key="n">{{ n }}</div>
        </div>
        <UTextarea
          ref="textareaRef"
          v-model="rawJson"
          :disabled="disabled"
          class="grow h-full"
          :ui="{
            root: 'w-full h-full flex flex-col',
            base: 'h-full resize-none font-mono text-xs p-3 bg-transparent text-neutral-100 border-0 focus:ring-0',
          }"
        />
      </div>

      <!-- Schema-Driven Form Mode -->
      <div v-else class="space-y-4">
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          <template v-for="field in schema" :key="field.key">
            <div
              v-if="field.type !== 'schedule_map' && field.type !== 'playlist_map'"
              class="p-3 rounded-lg border border-neutral-800 bg-neutral-900/60 space-y-1.5"
            >
              <label class="block text-xs text-neutral-400">{{ field.label }}</label>

              <USelect
                v-if="field.type === 'boolean'"
                v-model="formData[field.key]"
                :items="booleanItems"
                value-key="value"
                :disabled="disabled"
                class="w-full"
              />
              <USelect
                v-else-if="field.type === 'select'"
                v-model="formData[field.key]"
                :items="field.options ?? []"
                :disabled="disabled"
                class="w-full"
              />
              <UInput
                v-else-if="field.type === 'number'"
                v-model.number="formData[field.key]"
                type="number"
                step="any"
                :disabled="disabled"
                class="w-full"
              />

              <UInput v-else v-model="formData[field.key]" :disabled="disabled" class="w-full" />
            </div>
          </template>
        </div>

        <template v-for="field in schema" :key="`map-${field.key}`">
          <div
            v-if="field.type === 'playlist_map'"
            class="p-3 rounded-lg border border-neutral-800 bg-neutral-900/40 space-y-4"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="text-sm font-medium">{{ field.label }}</span>

              <div class="flex items-center gap-2">
                <UInput
                  v-model="newPlaylistName"
                  size="xs"
                  placeholder="New playlist name"
                  :disabled="disabled"
                  @keydown.enter.prevent="createPlaylist(field)"
                />
                <UButton
                  type="button"
                  size="xs"
                  :disabled="disabled || !newPlaylistName.trim()"
                  @click="createPlaylist(field)"
                >
                  + New Playlist
                </UButton>
              </div>
            </div>

            <UCollapsible
              v-for="plName in playlistNames"
              :key="plName"
              :default-open="true"
              class="rounded-lg border border-neutral-800 bg-neutral-950/50 p-3 space-y-3"
            >
              <template #default="{ open }">
                <div class="flex items-center justify-between gap-2">
                  <UButton
                    type="button"
                    color="neutral"
                    variant="ghost"
                    :trailing-icon="open ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'"
                    class="font-medium justify-start px-1"
                  >
                    {{ plName }}
                  </UButton>

                  <div class="flex items-center gap-2" @click.stop>
                    <UButton
                      type="button"
                      size="xs"
                      variant="soft"
                      :disabled="disabled"
                      @click.stop="addPlaylistRow(field, plName)"
                    >
                      + Add Track
                    </UButton>

                    <UButton
                      type="button"
                      size="xs"
                      color="error"
                      variant="ghost"
                      :disabled="disabled"
                      @click.stop="deletePlaylist(plName)"
                    >
                      Delete
                    </UButton>
                  </div>
                </div>
              </template>

              <template #content>
                <div class="space-y-3 pt-2">
                  <div
                    v-for="row in playlistRows.filter((r) => r.playlist === plName)"
                    :key="row.id"
                    class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 p-3 rounded border border-neutral-800/80 bg-neutral-950"
                  >
                    <div class="space-y-1">
                      <label class="block text-xs text-neutral-400">Title</label>
                      <UInput
                        :model-value="row.title"
                        :disabled="disabled"
                        class="w-full"
                        @update:model-value="
                          (val) => updatePlaylistRow(row.id, { title: String(val ?? '') })
                        "
                      />
                    </div>

                    <div class="space-y-1">
                      <label class="block text-xs text-neutral-400">Audio File</label>
                      <USelect
                        v-if="field.audioOptions?.length"
                        :model-value="stripAudioPrefix(row.audio)"
                        :items="(field.audioOptions ?? []).map(stripAudioPrefix)"
                        :disabled="disabled"
                        class="w-full"
                        @update:model-value="
                          (val) =>
                            updatePlaylistRow(row.id, {
                              audio: ensureAudioPrefix(String(val ?? '')),
                            })
                        "
                      />
                      <UInput
                        v-else
                        :model-value="stripAudioPrefix(row.audio)"
                        :disabled="disabled"
                        class="w-full"
                        @update:model-value="
                          (val) =>
                            updatePlaylistRow(row.id, {
                              audio: ensureAudioPrefix(String(val ?? '')),
                            })
                        "
                      />
                    </div>

                    <div class="space-y-1">
                      <label class="block text-xs text-neutral-400">Sequence File</label>
                      <USelect
                        v-if="field.sequenceOptions?.length"
                        :model-value="stripSequencePrefix(row.sequence)"
                        :items="(field.sequenceOptions ?? []).map(stripSequencePrefix)"
                        :disabled="disabled"
                        class="w-full"
                        @update:model-value="
                          (val) =>
                            updatePlaylistRow(row.id, {
                              sequence: ensureSequencePrefix(String(val ?? '')),
                            })
                        "
                      />
                      <UInput
                        v-else
                        :model-value="stripSequencePrefix(row.sequence)"
                        :disabled="disabled"
                        class="w-full"
                        @update:model-value="
                          (val) =>
                            updatePlaylistRow(row.id, {
                              sequence: ensureSequencePrefix(String(val ?? '')),
                            })
                        "
                      />
                    </div>

                    <div class="space-y-1">
                      <label class="block text-xs text-neutral-400">Button Hold (s)</label>
                      <UInput
                        :model-value="row.button_hold_s"
                        type="number"
                        step="any"
                        :disabled="disabled"
                        class="w-full"
                        @update:model-value="
                          (val) => updatePlaylistRow(row.id, { button_hold_s: Number(val) })
                        "
                      />
                    </div>

                    <div class="space-y-1">
                      <label class="block text-xs text-neutral-400">Post Delay (s)</label>
                      <UInput
                        :model-value="row.post_delay_s"
                        type="number"
                        step="any"
                        :disabled="disabled"
                        class="w-full"
                        @update:model-value="
                          (val) => updatePlaylistRow(row.id, { post_delay_s: Number(val) })
                        "
                      />
                    </div>

                    <div class="space-y-1">
                      <label class="block text-xs text-neutral-400">Audio Offset (s)</label>
                      <UInput
                        :model-value="row.audio_offset_s"
                        type="number"
                        step="any"
                        :disabled="disabled"
                        class="w-full"
                        @update:model-value="
                          (val) => updatePlaylistRow(row.id, { audio_offset_s: Number(val) })
                        "
                      />
                    </div>

                    <div class="space-y-1">
                      <label class="block text-xs text-neutral-400">Light Speed (Multiplier)</label>
                      <div class="flex items-center gap-2">
                        <UInput
                          :model-value="row.light_speed"
                          type="number"
                          step="any"
                          :disabled="disabled"
                          class="grow"
                          @update:model-value="
                            (val) => updatePlaylistRow(row.id, { light_speed: Number(val) })
                          "
                        />
                        <UButton
                          type="button"
                          color="error"
                          variant="ghost"
                          size="xs"
                          :disabled="disabled"
                          @click="removePlaylistRow(row.id)"
                        >
                          Remove
                        </UButton>
                      </div>
                    </div>
                  </div>
                </div>
              </template>
            </UCollapsible>
          </div>
        </template>

        <template v-for="field in schema" :key="`map-${field.key}`">
          <div
            v-if="field.type === 'schedule_map'"
            class="p-3 rounded-lg border border-neutral-800 bg-neutral-900/40 space-y-2"
          >
            <div class="flex items-center justify-between">
              <span class="text-sm font-medium">{{ field.label }}</span>
              <UButton type="button" size="xs" :disabled="disabled" @click="addScheduleRow(field)">
                + Add Event
              </UButton>
            </div>

            <div
              v-for="row in scheduleRows"
              :key="row.id"
              class="flex flex-wrap items-center gap-2 py-1.5 border-b border-neutral-800/70 last:border-b-0"
            >
              <USelect
                :model-value="row.day"
                :items="field.dayOptions ?? []"
                :disabled="disabled"
                class="w-32"
                @update:model-value="(val) => updateScheduleRow(row.id, { day: String(val ?? '') })"
              />
              <UInputTime v-model="row.time" granularity="second" :disabled="disabled" />
              <USelect
                :model-value="row.target"
                :items="field.targetOptions ?? []"
                :disabled="disabled"
                class="w-40"
                @update:model-value="
                  (val) => updateScheduleRow(row.id, { target: String(val ?? '') })
                "
              />
              <UButton
                type="button"
                color="error"
                variant="ghost"
                size="xs"
                :disabled="disabled"
                @click="removeScheduleRow(row.id)"
              >
                Remove
              </UButton>
            </div>
          </div>
        </template>
      </div>
    </template>
  </form>
</template>
