<script setup lang="ts">
import { ref, computed, watch, nextTick } from 'vue'
import { api, duration, names, message, readableLog, stages, total, type Run, type Dashboard } from './model'
const props = defineProps<{ run: Run; data: Dashboard; now: number; expanded: boolean }>()
const active = computed(() => props.run.status === 'running')
const group = computed(() => props.run.suites[props.run.suite || ''])
const log = ref(''),
  panel = ref<HTMLPreElement>(),
  follow = ref(true)
const completed = computed(() => Object.values(props.run.counts).reduce((a, b) => a + b, 0))
const transfer = computed(() => {
  const s = props.data.machines.runner,
    r = props.run
  if (r.stage === 'transfer' && r.artifact && s?.job === r.id && s.transferred && props.now - s.at < 60)
    return ' · ' + Math.min(100, Math.round((s.transferred / r.artifact.size) * 100)) + '%'
  return ''
})
watch(
  [() => props.expanded, () => props.run.status, () => props.data.tails[props.run.id]],
  async () => {
    if (!props.expanded) return
    try {
      const raw = active.value
        ? props.data.tails[props.run.id]
        : (await api<{ tail: string }>(props.run.id + '/tail')).tail
      log.value = readableLog(raw || '')
      await nextTick()
      if (panel.value && follow.value) panel.value.scrollTop = panel.value.scrollHeight
    } catch (e) {
      log.value = message(e)
    }
  },
  { immediate: true },
)
</script>
<template>
  <tr class="live">
    <td colspan="7">
      <div v-if="active" class="liveStatus">
        <strong>{{ stages[run.stage] || run.stage }}{{ transfer }}</strong>
        <span v-if="run.suite"
          >{{ run.suite }} · {{ completed }} / {{ total(run) || '收集中' }} · 通过
          {{ run.counts.passed || 0 }} · 失败 {{ (run.counts.failed || 0) + (run.counts.error || 0) }}</span
        >
        <code v-if="group?.current"
          >{{ group.current }} · {{ duration(now - (group.case_started || now)) }}</code
        >
        <code v-else-if="group?.last">{{ names[group.last.result] }} · {{ group.last.node }}</code>
        <small v-else>{{ duration(now - (run.steps[run.stage] || run.started)) }}</small>
      </div>
      <div v-if="expanded">
        <div class="tools">
          <small>{{ active ? '实时日志 · 每 5 秒刷新' : '日志末尾' }}</small>
          <label v-if="active"><input type="checkbox" v-model="follow" /> 跟随最新</label>
          <a :href="'/api/' + run.id + '/log'" target="_blank" rel="noopener">完整日志 ↗</a>
        </div>
        <pre ref="panel">{{ log || '等待日志输出…' }}</pre>
      </div>
    </td>
  </tr>
</template>
