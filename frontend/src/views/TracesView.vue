<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { apiFetch, type TraceItem } from '../api'
import DoctorShell from '../components/DoctorShell.vue'

const traces = ref<TraceItem[]>([])

onMounted(async () => {
  const data = await apiFetch<{ items: TraceItem[] }>('/api/traces?limit=20')
  traces.value = data.items
})
</script>

<template>
  <DoctorShell>
    <h1 class="text-[26px] sm:text-[28px] font-normal tracking-[-0.03em] m-0 mb-5">执行轨迹</h1>

    <div v-if="traces.length === 0" class="card-mm p-8 text-[#755760]">
      暂无运行轨迹。在患者端完成一次预问诊对话后，此处将展示每步耗时与状态。
    </div>

    <div v-for="tr in traces" :key="tr.id" class="card-mm py-3 px-4 mb-4 overflow-x-auto">
      <div class="flex flex-wrap items-center justify-between gap-2 pb-2.5 mb-1 border-b border-[#f0dfd1]">
        <span class="mono text-[12.5px] font-medium">{{ tr.request_id }}</span>
        <div class="flex items-center gap-2">
          <span class="pill-mm pill-sand">{{ tr.model_used || 'rule-only' }}</span>
          <span class="pill-mm" :class="tr.triage_level === 'RED' ? 'pill-crit' : 'pill-ok'">{{ tr.status }}</span>
          <span class="tabular text-[12.5px] text-[#755760]">{{ tr.total_ms }} ms</span>
        </div>
      </div>
      <table class="data-table">
        <thead><tr><th>步骤</th><th>节点</th><th>状态</th><th>耗时</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="(s, idx) in tr.steps" :key="idx">
            <td class="mono text-[12px] text-[#755760]">{{ s.step }}</td>
            <td class="mono text-[13px]">{{ s.node }}</td>
            <td><span class="pill-mm pill-sand">{{ s.status }}</span></td>
            <td class="tabular text-[12.5px] text-[#755760]">{{ s.elapsed_ms }} ms</td>
            <td class="text-[#755760]">{{ s.summary }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </DoctorShell>
</template>
