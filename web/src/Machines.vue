<script setup lang="ts">
import { computed } from 'vue'
import type { Dashboard, Machine } from './model'
const props = defineProps<{ data: Dashboard; now: number }>()
const cards = computed(() => [
  { id: 'builder', title: '构建机 · CPU', sample: props.data.machines.builder, usage: props.data.machines.builder?.cpu },
  {
    id: 'runner',
    title: '设备 · NPU ' + (props.data.machines.runner?.device ?? '—'),
    sample: props.data.machines.runner,
    usage: props.data.machines.runner?.utilization,
  },
])
const age = (s?: Machine) => (s ? Math.max(0, Math.floor(props.now - s.at)) : 0)
const gb = (mb: number) => (mb / 1024).toFixed(1)
function note(id: string, s?: Machine) {
  if (id === 'runner' && !props.data.relay) return '执行服务离线'
  if (!s) return '等待采样'
  if (age(s) > (id === 'builder' ? 45 : 100)) return '数据已过期'
  if (s.online === false) return '设备未连接'
  if (s.unavailable) return '暂无利用率'
  return ''
}
</script>
<template>
  <div class="machines">
    <div v-for="c in cards" :key="c.id" class="machine">
      <strong>{{ c.title }}</strong>
      <span v-if="note(c.id, c.sample)" class="muted">{{ note(c.id, c.sample) }}</span>
      <template v-else-if="c.sample">
        <span v-if="c.sample.health && c.sample.health !== 'OK'" class="tag error">{{
          c.sample.health
        }}</span>
        <span
          >{{ c.id === 'builder' ? 'CPU' : '利用率' }} <b>{{ c.usage == null ? '—' : c.usage + '%' }}</b></span
        >
        <meter v-if="c.usage != null" :value="c.usage" min="0" max="100" low="75" high="90" optimum="0" />
        <span v-if="c.sample.total"
          >{{ c.id === 'builder' ? '内存' : 'HBM' }} {{ gb(c.sample.used || 0) }} /
          {{ gb(c.sample.total) }} GB</span
        >
      </template>
      <small v-if="c.sample"
        >{{ age(c.sample) > 120 ? Math.floor(age(c.sample) / 60) + ' 分钟' : age(c.sample) + ' 秒' }}前</small
      >
    </div>
  </div>
</template>
