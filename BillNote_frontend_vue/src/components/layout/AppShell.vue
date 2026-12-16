<script setup lang="ts">
import { computed } from 'vue'
import RailNav from '@/components/layout/RailNav.vue'
import StudioHeader from '@/components/layout/StudioHeader.vue'
import TopBar from '@/components/layout/TopBar.vue'
import { currentTheme } from '@/design/themes'

const useClassicRailLayout = computed(() => currentTheme.value === 'shinchan')
</script>

<template>
  <div
    v-if="useClassicRailLayout"
    class="app-shell flex h-screen overflow-hidden text-ink"
  >
    <RailNav />
    <div class="app-content flex min-w-0 flex-1 flex-col">
      <TopBar />
      <main class="app-main min-h-0 flex-1 overflow-hidden">
        <slot />
      </main>
    </div>
  </div>

  <div v-else class="atelier-shell flex overflow-hidden text-ink">
    <StudioHeader />
    <main class="app-main atelier-main min-h-0 min-w-0 flex-1 overflow-hidden">
      <slot />
    </main>
  </div>
</template>
