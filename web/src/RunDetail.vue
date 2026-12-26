<script setup lang="ts">
import { ref, shallowRef, computed, watch } from 'vue'
import {
  api,
  entryPoints,
  branch,
  duration,
  formal,
  message,
  names,
  readableLog,
  stages,
  stamp,
  status,
  total,
  trigger,
  type Details,
  type Run,
} from './model'
const props = defineProps<{ run: Run; runs: Run[] }>()
defineEmits<{ select: [id: string]; replay: [] }>()
const data = shallowRef<Details>(),
  err = ref(''),
  page = ref(0),
  filter = ref('全部'),
  search = ref('')
let loading = false
const finished = (r: Run) => !['queued', 'running'].includes(r.status)
async function refresh() {
  if (loading || (data.value && finished(data.value.run))) return
  loading = true
  try {
    const next = await api<Details>(props.run.id + '/detail')
    if (!data.value && next.cases.some((x) => ['failed', 'error'].includes(x.result))) filter.value = '失败'
    data.value = next
    err.value = ''
  } catch (e) {
    err.value = message(e)
  } finally {
    loading = false
  }
}
watch(() => props.run, refresh, { immediate: true })
const days = computed(() =>
  Array.from({ length: 14 }, (_, i) => {
    const day = stamp(Date.now() / 1000 - (13 - i) * 86400).slice(0, 10)
    return { day, r: props.runs.find((r) => formal(r) && stamp(r.started).startsWith(day)) }
  }),
)
const cases = computed(() => data.value?.cases || [])
const bad = computed(() => cases.value.filter((x) => x.result === 'error' || x.result === 'failed'))
const breakdown = computed(() => {
  const map = new Map<string, number>()
  for (const c of bad.value) {
    const key = c.category || '待定位'
    map.set(key, (map.get(key) || 0) + 1)
  }
  return Array.from(map)
})
const filters = computed<Record<string, Details['cases']>>(() => ({
  失败: bad.value,
  优先排查: bad.value.filter((c) => !c.related),
  待复测: bad.value.filter((c) => c.related),
  新增: cases.value.filter((c) => c.change === '新增失败'),
  恢复: cases.value.filter((c) => c.change === '已恢复'),
  跳过: cases.value.filter((c) => c.result === 'skipped'),
  全部: cases.value,
}))
watch([filter, search], () => (page.value = 0))
const found = computed(() => {
  const term = search.value.trim().toLowerCase()
  return term
    ? filters.value[filter.value].filter((c) => JSON.stringify(c).toLowerCase().includes(term))
    : filters.value[filter.value]
})
const metrics = computed(() =>
  Object.entries(props.run.suites).flatMap(([name, g]) =>
    Object.entries(g.metrics || {}).map(([node, m]) => {
      const r = props.run
      const prior = props.runs.find(
        (o) =>
          o.id !== r.id &&
          formal(o) &&
          o.complete &&
          o.ended &&
          o.ended <= r.steps.tests &&
          o.chip === r.chip &&
          o.device === r.device &&
          o.suites[name]?.metrics?.[node]?.exclusive &&
          o.suites[name].metrics![node].method === m.method,
      )
      const before = prior?.suites[name].metrics?.[node]
      const pct = before ? (m.device_us / before.device_us - 1) * 100 : null
      const change = !m.exclusive
        ? '仅供参考'
        : pct === null
          ? '—'
          : (pct > 0 ? '+' : '') + pct.toFixed(1) + '%'
      const spec = node
        .split('::')
        .pop()!
        .replace('test_dsa[', 'DSA H')
        .replace('test_mla[', 'MLA ')
        .replace(']', '')
      return { spec, m, change, prior }
    }),
  ),
)
const summary = computed(() => ({
  已收集: total(props.run),
  通过: props.run.counts.passed || 0,
  '失败 / 异常': bad.value.length,
  跳过: props.run.counts.skipped || 0,
  新增失败: props.run.baseline ? filters.value.新增.length : '—',
  已恢复: props.run.baseline ? filters.value.恢复.length : '—',
}))
const now = computed(() => props.run.ended || Date.now() / 1000)
const steps = computed(() =>
  Object.entries(stages).map(([id, name], i) => {
    const r = props.run
    const start = r.steps[id],
      end = r.steps[Object.keys(stages)[i + 1]] || now.value
    const state = !start
      ? ''
      : id !== r.stage
        ? 'done'
        : r.status === 'running'
          ? 'now'
          : r.status === 'error' || r.status === 'failed'
            ? 'stop'
            : 'done'
    return { name, state, elapsed: start ? duration(end - start) : '' }
  }),
)
const external = computed(() =>
  Object.entries(props.run).filter(([key]) => key.startsWith('suite-') && key !== 'suite-adaptation'),
)
const firstTimeout = computed(() => bad.value.find((c) => c.category === 'AI Core 超时'))
</script>
<template>
  <label class="picker"
    >运行记录　
    <select :value="run.id" @change="$emit('select', ($event.target as HTMLSelectElement).value)">
      <option v-for="r in runs" :key="r.id" :value="r.id">
        {{ stamp(r.started) }} · {{ trigger[r.trigger] }} · {{ status(r) }}
      </option>
    </select>
  </label>
  <section id="trend">
    <div class="title">
      <h2>近 14 天</h2>
      <small>每天最近一次正式回归</small>
    </div>
    <div class="days">
      <button
        v-for="{ day, r } in days"
        :key="day"
        class="day"
        :class="{ active: r?.id === run.id }"
        :disabled="!r"
        :title="
          r
            ? stamp(r.started) +
              ' · ' +
              status(r) +
              ' · ' +
              (r.problem?.category || '通过 ' + (r.counts.passed || 0))
            : '未运行'
        "
        @click="r && $emit('select', r.id)"
      >
        <i :class="r?.status" />{{ day.slice(5) }}
      </button>
    </div>
  </section>
  <p v-if="err" role="alert" class="alert">{{ err }}</p>
  <section id="detail">
    <div class="headline">
      <h2>
        {{ stamp(run.started) }} <span class="tag" :class="run.status">{{ status(run) }}</span>
      </h2>
      <span
        >{{ trigger[run.trigger] }} {{ run.actor }} · {{ stages[run.stage] || status(run) }} ·
        {{ duration(now - run.started) }}</span
      >
    </div>
    <div v-if="run.case_path || run.experimental || run.trigger === 'probe'" class="issue">
      <span v-if="run.case_path">单文件复测 · {{ run.case_path }} · </span>
      <span v-if="run.trigger === 'probe'">兼容性实验。</span>
      <span v-else-if="run.experimental">实验包复测。</span>不计入主线基线。
    </div>
    <div class="meta">
      <span
        >NPU-IR {{ branch(run, 'ir') }} <code :title="run.ir">{{ run.ir?.slice(0, 12) }}</code></span
      >
      <span
        >TA {{ branch(run, 'ta') }} <code :title="run.ta">{{ run.ta?.slice(0, 12) }}</code></span
      >
      <span v-if="run.source">来源 {{ run.source }}</span
      ><span v-if="run.obs" :title="run.obs">OBS {{ run.obs.slice(0, 12) }}</span>
      <span v-if="run.chip">{{ run.chip }} · NPU {{ run.device }}</span>
      <span v-for="[name, sha] in external" :key="name" :title="String(sha)"
        >{{ name.slice(6) }} {{ String(sha).slice(0, 12) }}</span
      >
    </div>
    <p v-if="run.test !== false" class="note">{{ run.inputs.map((s) => s.label || s.name).join('、') }}</p>
    <div class="actions" v-if="run.artifact">
      <a :href="'/api/' + run.id + '/wheel'" :title="run.artifact.sha256">下载</a>
      <button
        v-if="!(run.trigger === 'probe' && run.stage === 'verify' && run.status === 'error')"
        class="retest"
        @click="$emit('replay')"
      >
        回归
      </button>
    </div>
    <div class="steps">
      <div v-for="s in steps" :key="s.name" :class="s.state">
        {{ s.name }}<small>{{ s.elapsed }}</small>
      </div>
    </div>
    <details v-if="run.test !== false" class="suiteScope">
      <summary>本次执行范围 · {{ run.inputs.length }} 个套件</summary>
      <div v-for="s in run.inputs" :key="s.name">
        <strong>{{ s.name }} · {{ s.type || 'pytest' }}</strong>
        <code v-for="item in entryPoints(s)" :key="item">{{ item }}</code>
      </div>
    </details>
    <div v-if="run.problem" class="issue">
      <h3>自动诊断 · {{ run.problem.category }}</h3>
      <code>{{ run.problem.evidence }}</code>
      <p>{{ run.problem.hint }}</p>
    </div>
    <template v-if="Object.keys(run.suites).length && data">
      <div class="metrics">
        <div v-for="(count, key) in summary" :key="key">
          <small>{{ key }}</small
          ><b>{{ count }}</b>
        </div>
      </div>
      <progress v-if="total(run)" :max="total(run)" :value="cases.length" />
      <p class="note">
        <a v-if="run.baseline" :href="'#' + run.baseline">对比基线 {{ run.baseline }}</a
        ><template v-else>暂无完整回归可供对比</template>{{ run.complete ? '' : ' · 统计未完成' }}
      </p>
      <p v-for="(g, name) in run.suites" :key="name" class="note">
        {{ name }} · 通过 {{ g.passed || 0 }} / {{ g.collected ?? '收集中' }}
        <span v-if="g.enabled?.length"> · 已纳入 {{ g.enabled.length }} 个默认排除文件</span>
        <span v-if="g.current">
          · {{ g.current }} {{ g.case_started ? duration(now - g.case_started) : '' }}</span
        >
      </p>
    </template>
    <div v-if="metrics.length" class="perfBox">
      <h3>性能中位数 · µs</h3>
      <table class="perf">
        <thead>
          <tr>
            <th>规格</th>
            <th>设备耗时</th>
            <th>端到端</th>
            <th>设备耗时变化</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="{ spec, m, change, prior } in metrics" :key="spec">
            <td>{{ spec }}</td>
            <td>{{ m.device_us.toFixed(1) }}</td>
            <td>{{ m.wall_us.toFixed(1) }}</td>
            <td :title="prior?.id">{{ change }}</td>
          </tr>
        </tbody>
      </table>
      <small>耗时越低越好。仅与相同设备和规格的有效主线结果比较，无法确认独占时仅供参考。</small>
    </div>
    <div v-if="bad.length" class="issue">
      <h3>失败归类</h3>
      <span v-for="[key, count] in breakdown" :key="key">{{ key }} × {{ count }}　</span>
      <p v-if="firstTimeout">
        首次 507014 · {{ firstTimeout.id }}。疑似连带超时计入失败总数，排除在新增与恢复对比之外。
      </p>
    </div>
    <p v-if="run.wheel" class="note">
      {{ run.wheel }} · 编译器 SHA256 <code>{{ run.compiler }}</code>
    </p>
  </section>
  <section v-if="cases.length" id="cases">
    <div class="tools">
      <div class="tabs">
        <button
          v-for="(rows, k) in filters"
          :key="k"
          :class="{ selected: filter === k }"
          @click="filter = String(k)"
        >
          {{ k }} {{ rows.length }}
        </button>
      </div>
      <input v-model="search" type="search" placeholder="搜索用例、套件、错误信息" />
    </div>
    <div id="results" :key="page + '-' + filter + '-' + search">
      <details v-for="c in found.slice(page * 100, page * 100 + 100)" :key="c.id">
        <summary class="row">
          <span
            ><span class="tag" :class="c.result">{{ names[c.result] }}</span></span
          >
          <span class="mono"
            >{{ c.id }}<small>{{ c.change }} {{ c.listed ? '默认排除' : '' }}</small></span
          >
          <span>{{ c.category }}</span
          ><small>{{ (c.seconds || 0).toFixed(2) }} s</small>
        </summary>
        <p>{{ c.hint }}</p>
        <pre>{{ c.detail || c.id }}</pre>
      </details>
      <div class="empty" v-if="!found.length">没有符合条件的用例</div>
    </div>
    <div id="pager" v-if="found.length > 100">
      <button :disabled="!page" @click="page--">上一页</button>{{ page + 1 }} /
      {{ Math.ceil(found.length / 100) }} · {{ found.length }} 条<button
        :disabled="(page + 1) * 100 >= found.length"
        @click="page++"
      >
        下一页
      </button>
    </div>
  </section>
  <details id="logs">
    <summary>运行日志</summary>
    <a :href="'/api/' + run.id + '/log'" target="_blank" rel="noopener">查看完整日志 ↗</a>
    <pre>{{ readableLog(data?.tail || '') }}</pre>
  </details>
</template>
