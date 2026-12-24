<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useAppStore } from '../stores/app'
import DoctorShell from '../components/DoctorShell.vue'

const store = useAppStore()
const activeDept = ref('')
const current = computed(() => store.skills.find(s => s.department === activeDept.value) || store.skills[0])

onMounted(async () => {
  await store.loadSkills()
  if (store.skills.length) activeDept.value = store.skills[0].department
})
</script>

<template>
  <DoctorShell>
    <h1 class="text-[26px] sm:text-[28px] font-normal tracking-[-0.03em] m-0 mb-5">科室规范（SKILL.md）</h1>

    <div class="card-mm overflow-hidden grid grid-cols-1 md:grid-cols-[204px_minmax(0,1fr)]">
      <div class="bg-[#f9f4f1] border-b md:border-b-0 md:border-r border-[#f0dfd1] p-3 flex md:flex-col gap-1 overflow-x-auto">
        <button
          v-for="s in store.skills"
          :key="s.department"
          class="px-3 py-2 rounded-[12px] text-[13.5px] border-none cursor-pointer text-left whitespace-nowrap shrink-0"
          :class="current?.department === s.department ? 'bg-[#28030f] text-[#f9f4f1] font-medium' : 'bg-transparent text-[#755760] hover:bg-[#f6ece4]'"
          @click="activeDept = s.department"
        >
          {{ s.department }}
        </button>
      </div>

      <div v-if="current" class="p-5 sm:p-7">
        <div class="flex flex-wrap items-baseline justify-between gap-2 mb-4">
          <strong class="text-[19px]">{{ current.department }}</strong>
          <span class="mono text-[12px] text-[#755760]">{{ current.file }}</span>
        </div>
        <div class="flex flex-wrap gap-1.5 mb-4">
          <span v-for="slot in current.required_slots" :key="slot" class="pill-mm pill-sand">{{ slot }}</span>
        </div>
        <pre class="bg-[#f9f4f1] rounded-[18px] p-5 text-[13.5px] leading-[1.7] whitespace-pre-wrap font-sans m-0">{{ current.body }}</pre>
      </div>
    </div>
  </DoctorShell>
</template>
