<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { Check, ChevronDown } from 'lucide-vue-next'

const props = defineProps<{
  modelValue: string
  options: string[]
  fullWidth?: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

const open = ref(false)
const triggerRef = ref<HTMLElement | null>(null)
const menuStyle = ref<Record<string, string>>({})

function toggle() {
  if (open.value) {
    open.value = false
    return
  }
  const rect = triggerRef.value?.getBoundingClientRect()
  if (rect) {
    const gap = 4
    const margin = 12
    const estimatedH = Math.min(optionsCountHeight(), 320)
    const spaceBelow = window.innerHeight - rect.bottom - margin
    const spaceAbove = rect.top - margin
    const openUp = spaceBelow < Math.min(estimatedH, 220) && spaceAbove > spaceBelow
    const maxHeight = Math.max(120, Math.min(320, openUp ? spaceAbove - gap : spaceBelow - gap))
    const menuWidth = Math.max(rect.width, 152)
    const left = Math.max(margin, Math.min(rect.left, window.innerWidth - menuWidth - margin))
    menuStyle.value = {
      left: `${left}px`,
      minWidth: `${menuWidth}px`,
      maxHeight: `${maxHeight}px`,
      overflowY: 'auto',
      ...(openUp
        ? { bottom: `${window.innerHeight - rect.top + gap}px` }
        : { top: `${rect.bottom + gap}px` }),
    }
  }
  open.value = true
}

function optionsCountHeight() {
  return props.options.length * 36 + 12
}

function select(val: string) {
  emit('update:modelValue', val)
  open.value = false
}

function onDocClick(e: MouseEvent) {
  const target = e.target as Node
  if (triggerRef.value?.contains(target)) return
  open.value = false
}

function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') open.value = false
}

onMounted(() => {
  document.addEventListener('click', onDocClick)
  document.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocClick)
  document.removeEventListener('keydown', onKey)
})
</script>

<template>
  <div class="inline-block" :class="fullWidth ? 'w-full' : ''">
    <button
      ref="triggerRef"
      type="button"
      class="flex items-center justify-between gap-2 h-9 px-3 rounded-[12px] border border-[#f0dfd1] bg-white text-[13px] text-[#28030f] hover:border-[#e2cab6] cursor-pointer"
      :class="fullWidth ? 'w-full' : 'min-w-[120px]'"
      aria-haspopup="listbox"
      @click.stop="toggle"
    >
      <span class="truncate">{{ modelValue }}</span>
      <ChevronDown class="w-3.5 h-3.5 shrink-0 text-[#755760]" />
    </button>

    <Teleport to="body">
      <div
        v-if="open"
        role="listbox"
        class="fixed z-[120] bg-white border border-[#f0dfd1] rounded-[12px] p-1.5"
        style="box-shadow: 0 12px 36px rgb(40 3 15 / 0.1)"
        :style="menuStyle"
        @click.stop
      >
        <button
          v-for="opt in options"
          :key="opt"
          type="button"
          class="w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-[8px] text-[13px] text-left cursor-pointer border-none"
          :class="opt === modelValue ? 'bg-[#f6ece4] font-semibold text-[#28030f]' : 'bg-transparent text-[#28030f] hover:bg-[#f9f4f1]'"
          @click="select(opt)"
        >
          <span>{{ opt }}</span>
          <Check v-if="opt === modelValue" class="w-3.5 h-3.5 shrink-0" />
        </button>
      </div>
    </Teleport>
  </div>
</template>
