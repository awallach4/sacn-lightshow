<template>
  <UPage>
    <div class="console-root">
      <!-- Top Display: Tombstones -->
      <main class="console-body mt-12">
        <ChannelGrid />
        <section class="top-bar">
          <div class="status-indicator">LIVE:</div>
          <div class="command-preview" :class="{ 'syntax-error': commandError }">
            <span>{{ commandText }}</span>
            <span v-if="isCommandCompleted && !commandError"> ◆</span>
            <span v-else class="cmd-cursor"> _</span>
          </div>
        </section>
        <ConsoleKeypad />
      </main>
    </div>
  </UPage>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, nextTick } from 'vue'
import { useCommandParser } from '@/utils/useCommandParser'
import { useSeoMeta } from '@unhead/vue'

const { commandText, handleKeyPress, isCommandCompleted, commandError, loadPatchConfig } =
  useCommandParser()

// Physical Keyboard Shortcuts for Bench Testing
const onKeyDown = (e: KeyboardEvent) => {
  const isCmdOrCtrl = e.ctrlKey || e.metaKey

  if (isCmdOrCtrl) {
    const key = e.key.toLowerCase()

    if (key === 'm' || e.code === 'KeyM') {
      e.preventDefault()
      e.stopPropagation()
      handleKeyPress('SELECTMANUAL')
    } else if (key === 'l' || e.code === 'KeyL') {
      e.preventDefault()
      e.stopPropagation()
      handleKeyPress('SELECTLAST')
    } else if (key === 'z' || e.code === 'KeyZ') {
      e.preventDefault()
      e.stopPropagation()
      handleKeyPress('UNDO')
    }

    return
  }

  if (e.altKey) {
    if (e.key === '5') {
      e.preventDefault()
      e.stopPropagation()
      handleKeyPress('CHECK')
    } else if (e.key === 'a') {
      e.preventDefault()
      e.stopPropagation()
      handleKeyPress('ADDRESS')
    }

    return
  }

  if (e.key >= '0' && e.key <= '9') {
    handleKeyPress(e.key)
  } else if (e.key === 'Enter') {
    handleKeyPress('ENTER')
  } else if (e.key === 'Backspace' || e.key === 'Escape') {
    if (e.shiftKey) {
      handleKeyPress('HARD_CLEAR')
    } else {
      handleKeyPress('CLEAR')
    }
  } else if (e.key === 't' || e.key === 'T') {
    handleKeyPress(' THRU ')
  } else if (e.key === 'a' || e.key === 'A') {
    handleKeyPress(' AT ')
  } else if (e.key === 'f' || e.key === 'F') {
    handleKeyPress('FULL')
  } else if (e.key === 'o' || e.key === 'O') {
    handleKeyPress('OUT')
  } else if (e.key === 'h' || e.key === 'H') {
    handleKeyPress('REMDIM')
  } else if (e.key === '=' || e.key === '+') {
    handleKeyPress('+')
  } else if (e.key === '-' || e.key === '_') {
    handleKeyPress('-')
  } else if (e.key === '/') {
    e.preventDefault()
    e.stopPropagation()
    handleKeyPress('/')
  } else if (e.key === '.') {
    handleKeyPress('.')
  } else if (e.key === 'n' || e.key === 'N') {
    handleKeyPress('SNEAK')
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    e.stopPropagation()
    handleKeyPress('LAST')
  } else if (e.key === 'ArrowDown') {
    e.preventDefault()
    e.stopPropagation()
    handleKeyPress('NEXT')
  }
}

onMounted(async () => {
  window.addEventListener('keydown', onKeyDown)
  await nextTick()
  if (document.activeElement instanceof HTMLElement) {
    document.activeElement.blur()
  }
  loadPatchConfig()
})
onUnmounted(() => window.removeEventListener('keydown', onKeyDown))

useSeoMeta({
  title: 'Console',
  description: 'Manually control channels with this keypad console.',
})
</script>

<style scoped>
.console-root {
  display: flex;
  flex-direction: column;
  padding: 16px;
  width: 100%;
  max-width: 1200px; /* Generous max width for large monitors */
  margin: 0 auto;
  box-sizing: border-box;
}

.top-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  background: #18181b;
  border: 1px solid #27272a;
  border-radius: 6px;
  padding: 10px 16px;
  font-family: monospace;
  width: 100%;
  box-sizing: border-box;
}

.status-indicator {
  color: #eab308;
  font-weight: 700;
  font-size: 1rem;
}

.command-preview {
  color: #eab308;
  font-size: 1rem;
  font-weight: 700;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* Stacked Single-Column Console Stack */
.console-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  width: 100%;
  align-items: center;
}

.display-section {
  width: 100%; /* Full width display monitor */
}

.control-section {
  display: flex;
  justify-content: center;
  width: 100%;
}

.command-preview.syntax-error {
  color: #ff0000 !important;
}

@keyframes cursor-blink {
  to {
    visibility: hidden;
  }
}

.cmd-cursor {
  animation: cursor-blink 1s steps(2, start) infinite;
}

/* Mobile Viewport Adaptation (< 640px) */
@media (max-width: 640px) {
  html,
  body {
    touch-action: manipulation;
    overflow: hidden;
    position: fixed;
    width: 100%;
    height: 100%;
  }

  .console-root {
    height: 90dvh;
    padding: 8px;
  }

  .console-body {
    height: 100%;
    justify-content: flex-start;
    gap: 16px;
  }
}
</style>
