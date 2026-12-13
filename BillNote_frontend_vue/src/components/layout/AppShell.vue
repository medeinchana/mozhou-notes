<script setup lang="ts">
import { currentTheme } from '@/design/themes'
import RailNav from './RailNav.vue'
import TopBar from './TopBar.vue'
import StudioHeader from './StudioHeader.vue'
</script>

<template>
  <div v-if="currentTheme === 'shinchan'" class="app-shell flex h-screen overflow-hidden text-ink">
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
