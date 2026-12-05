<script setup lang="ts">
import JSONEditor, { FieldSchema } from '@/components/JSONEditor.vue'
import type { FormError } from '@nuxt/ui'
import { useToast } from '@nuxt/ui/runtime/composables/useToast.js'
import { useSeoMeta } from '@unhead/vue'
import { reactive, ref, onMounted, useTemplateRef, onUnmounted, computed } from 'vue'

const state = reactive<{
  audio: File | null
  lights: File | null
  playlist: string[]
}>({
  audio: null,
  lights: null,
  playlist: [],
})

const editing = ref(false)
const isUploading = ref(false)

const playlists = ref<string[]>([])
const form = useTemplateRef('form')

const isBackendConnected = ref<boolean>(true)
const system_state = ref<string>('')

const audioFiles = ref<string[]>([])
const sequenceFiles = ref<string[]>([])

const playlistSchema = computed<FieldSchema[]>(() => [
  {
    key: 'playlists',
    label: 'Playlist Tracks',
    path: 'playlists',
    type: 'playlist_map',
    options: playlists.value,
    audioOptions: audioFiles.value,
    sequenceOptions: sequenceFiles.value,
  },
])

// Reset form helper
const resetForm = () => {
  state.audio = null
  state.lights = null
  state.playlist = []
}

let pollInterval: ReturnType<typeof setInterval> | null = null

// Poll backend telemetry quietly
const fetchTelemetry = async () => {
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
    // Quietly catch network drops to avoid flooding the console
    isBackendConnected.value = false
  }
}

type Schema = typeof state

const validate = (state: Partial<Schema>): FormError[] => {
  const errors = []
  if (!state.audio) {
    errors.push({ name: 'audio', message: 'Audio File Required' })
  }
  if (!state.lights) {
    errors.push({ name: 'lights', message: 'FSEQ File Required' })
  }
  if (!state.playlist || (Array.isArray(state.playlist) && state.playlist.length === 0)) {
    errors.push({ name: 'playlist', message: 'Playlist Selection Required' })
  }
  return errors
}

const toast = useToast()

// Fetch raw JSON configuration from server
const loadPlaylistConfig = async () => {
  try {
    const res = await fetch('/api/config/playlist')
    if (!res.ok) return
    const data = await res.json()

    const parsed = JSON.parse(data.content)
    if (parsed?.playlists && typeof parsed.playlists === 'object') {
      playlists.value = Object.keys(parsed.playlists)

      const audios = new Set<string>()
      const sequences = new Set<string>()
      for (const entries of Object.values(parsed.playlists)) {
        if (!Array.isArray(entries)) continue
        for (const track of entries) {
          if (typeof track?.audio === 'string' && track.audio) audios.add(track.audio)
          if (typeof track?.sequence === 'string' && track.sequence) sequences.add(track.sequence)
        }
      }
      audioFiles.value = Array.from(audios)
      sequenceFiles.value = Array.from(sequences)
    }
  } catch {
    // Quiet handling when dev server is offline
    toast.add({ title: 'Error', description: 'Failed to fetch playlist.json', color: 'error' })
  }
}

// Form Submit Handler with Loading State
const onSubmit = async () => {
  isUploading.value = true
  editing.value = false

  if (system_state.value !== 'OFF') {
    toast.add({
      title: 'Error',
      description: 'Cannot upload files while show is running.',
      color: 'error',
    })
    return
  }

  const formData = new FormData()
  const validAudioExtensions = ['.wav', '.mp3', '.ogg', '.flac']
  const validLightsExtensions = ['.fseq']
  const audioExt = state.audio?.name.slice(state.audio.name.lastIndexOf('.')).toLowerCase() || ''
  const lightsExt = state.lights?.name.slice(state.lights.name.lastIndexOf('.')).toLowerCase() || ''

  const selectedPLs = Array.isArray(state.playlist) ? state.playlist : [state.playlist]

  if (state.audio) formData.append('audio', state.audio)
  if (state.lights) formData.append('lights', state.lights)
  formData.append('playlists', JSON.stringify(selectedPLs))

  try {
    if (!validAudioExtensions.includes(audioExt)) {
      throw new Error('[Audio] Please upload a valid audio file (.wav, .mp3, .ogg, or .flac)')
    }

    if (!validLightsExtensions.includes(lightsExt)) {
      throw new Error('[Lights] Please upload a valid .fseq file')
    }
    if (state.audio && state.audio.size > 150 * 1024 * 1024) {
      throw new Error('[Audio] Max file size is 150 MB')
    }
    if (state.lights && state.lights.size > 5 * 1024 * 1024) {
      throw new Error('[Lights] Max file size is 5 MB')
    }

    const res = await fetch('/api/playlist/upload', {
      method: 'POST',
      body: formData,
    })

    if (!res.ok) {
      const errData = await res.json()
      throw new Error(errData.error || 'Upload failed')
    }

    toast.add({
      title: 'Success',
      description: 'Files uploaded and added to playlists!',
      color: 'success',
    })
    resetForm()
    await loadPlaylistConfig()
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
  } catch (err: any) {
    toast.add({
      title: 'Upload Error',
      description: err.message || 'An error occurred while uploading files',
      color: 'error',
    })
  } finally {
    isUploading.value = false
  }
}

const onError = async () => {
  toast.add({
    title: 'Validation Error',
    description: 'Please select an audio file, an .fseq file, and at least one playlist.',
    color: 'error',
  })
}

onMounted(() => {
  fetchTelemetry()
  loadPlaylistConfig()
  pollInterval = setInterval(fetchTelemetry, 1000)
})

onUnmounted(() => {
  if (pollInterval) clearInterval(pollInterval)
})

useSeoMeta({
  title: 'Playlist Editor',
  description: 'Upload music and sequence files and customize playlists.',
})
</script>

<template>
  <UPage>
    <UPageHero title="Playlist Editor" :ui="{ title: 'mx-0! text-left' }" />

    <UForm
      ref="form"
      :validate="validate"
      :state="state"
      class="space-y-4 max-w-lg mx-auto"
      :disabled="system_state !== 'OFF' || isBackendConnected === false"
      @submit="onSubmit"
      @error="onError"
    >
      <UFormField name="audio">
        <UFileUpload
          v-model="state.audio"
          accept="audio/wav,audio/mp3,audio/ogg,audio/flac"
          label="Drop Music File Here"
          description="WAV, MP3, OGG, or FLAC"
          icon="i-lucide-music"
          size="md"
          layout="list"
        />
      </UFormField>

      <UFormField name="lights">
        <UFileUpload
          v-model="state.lights"
          accept=".fseq"
          label="Drop Sequence File Here"
          description="xLights FSEQ File"
          icon="i-lucide-spotlight"
          size="md"
          layout="list"
        />
      </UFormField>

      <UFormField name="playlist">
        <USelect
          v-model="state.playlist"
          :items="playlists"
          multiple
          placeholder="Select Playlist"
          class="w-full"
        />
      </UFormField>

      <div class="my-4 flex flex-row gap-4">
        <!-- Submit Button with Loading State -->
        <UButton
          type="submit"
          class="text-neutral-900"
          :loading="isUploading"
          :disabled="isUploading || system_state !== 'OFF' || isBackendConnected === false"
        >
          Submit
        </UButton>

        <UButton
          color="error"
          class="text-neutral-900"
          :disabled="isUploading || system_state !== 'OFF' || isBackendConnected === false"
          @click="(form?.clear(), resetForm())"
        >
          Clear
        </UButton>
      </div>
    </UForm>

    <UCollapsible v-model:open="editing" class="max-w-5xl mx-auto mb-16 space-y-3">
      <UButton
        type="button"
        color="neutral"
        variant="subtle"
        trailing-icon="i-lucide-chevron-down"
        :disabled="system_state !== 'OFF' || isBackendConnected === false || isUploading === true"
      >
        {{ editing ? 'Hide playlist.json Editor' : 'Edit playlist.json' }}
      </UButton>

      <template #content>
        <div class="p-4 rounded-lg border border-neutral-800 bg-neutral-900/40">
          <JSONEditor
            endpoint="/api/config/playlist"
            :schema="playlistSchema"
            :active-tab="editing ? 'playlist' : ''"
            tab-key="playlist"
            :disabled="
              system_state !== 'OFF' || isBackendConnected === false || isUploading === true
            "
            @saved="loadPlaylistConfig"
          />
        </div>
      </template>
    </UCollapsible>
  </UPage>
</template>
