<script setup lang="ts">
import { computed, ref, shallowRef, onMounted, onUnmounted } from 'vue'
import {
  api,
  branch,
  diff,
  formal,
  message,
  stamp,
  status,
  total,
  type Account,
  type Dashboard,
  type Run,
  type Action,
} from './model'
import TaskDialog from './TaskDialog.vue'
import Machines from './Machines.vue'
import LiveRow from './LiveRow.vue'
import RunDetail from './RunDetail.vue'
defineProps<{ user: Account }>()
const data = shallowRef<Dashboard>(),
  error = ref(''),
  action = ref<Action>(),
  replay = shallowRef<Run>()
const expanded = ref(new Set<string>()),
  now = ref(Date.now() / 1000)
function logs(id: string) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}
const query = ref(''),
  date = ref(''),
  onlyMain = ref(false),
  state = ref('')
const selected = ref(location.hash.slice(1))
const current = computed(() => data.value?.runs.find((r) => r.id === selected.value))
const used = (q: string) => data.value?.runs.filter((r) => r.queue === q && r.status === 'running').length
const waiting = computed(() => data.value?.runs.filter((r) => r.status === 'queued').length || 0)
const label = (r: Run) =>
  r.case_path
    ? '单文件'
    : r.experimental || r.trigger === 'probe'
      ? '实验'
      : r.trigger === 'check'
        ? '预检'
        : r.build_id
          ? '复测'
          : ''
const repos = ['ir', 'ta'] as const
const visible = computed(() => {
  if (!data.value) return []
  const byId = new Map(data.value.runs.map((r) => [r.id, r]))
  const find = query.value.trim().toLowerCase()
  return data.value.runs
    .filter(
      (r) =>
        (!onlyMain.value || formal(r)) &&
        (!date.value || stamp(r.started).startsWith(date.value)) &&
        (!state.value ||
          r.status === state.value ||
          (state.value === 'problem' && ['failed', 'error'].includes(r.status))) &&
        (!find ||
          [
            r.id,
            r.actor,
            r.ir,
            r.ta,
            branch(r, 'ir'),
            branch(r, 'ta'),
            ...r.inputs.map((s) => s.label || s.name),
          ]
            .join(' ')
            .toLowerCase()
            .includes(find)),
    )
    .map((r) => {
      const old = byId.get(r.baseline || '')
      return {
        r,
        delta: diff(r, old),
        base: old ? stamp(old.started) + ' · ' + (old.counts.passed || 0) + ' / ' + total(old) : '',
      }
    })
})
let timer: number,
  pending = false
async function refresh() {
  if (pending) return
  pending = true
  try {
    data.value = await api<Dashboard>('runs')
    now.value = Date.now() / 1000
    error.value = ''
  } catch (e) {
    error.value = message(e)
  } finally {
    pending = false
  }
}
function change() {
  selected.value = location.hash.slice(1)
  window.scrollTo(0, 0)
}
function select(id = '') {
  location.hash = id
}
function open(which: Action, run?: Run) {
  replay.value = run
  action.value = which
}
function reset() {
  onlyMain.value = false
  date.value = ''
  state.value = ''
  query.value = ''
}
async function saved(id?: string) {
  action.value = undefined
  if (id) reset()
  await refresh()
  if (id && selected.value) select(id)
}
onMounted(() => {
  refresh()
  timer = window.setInterval(refresh, 5000)
  window.addEventListener('hashchange', change)
})
onUnmounted(() => {
  clearInterval(timer)
  window.removeEventListener('hashchange', change)
})
</script>
<template>
  <main class="wrap">
    <div v-if="error" role="alert" class="alert">{{ error }}</div>
    <template v-if="data">
      <div class="intro">
        <div>
          <h1>{{ selected ? '回归详情' : '回归概览' }}</h1>
          <div class="usage">
            <span
              >出包 <b>{{ used('build') }} / {{ data.limits.build }}</b></span
            >
            <span
              >回归 <b>{{ used('ci') }} / {{ data.limits.ci }}</b></span
            >
            <span v-if="waiting">排队 {{ waiting }}</span>
            <button class="link" @click="open('environment')">
              <i class="dot" :class="{ offline: !data.relay }"></i>执行服务{{ data.relay ? '在线' : '离线' }} ·
              执行环境 ›
            </button>
          </div>
        </div>
        <div class="controls">
          <div id="views" role="group" aria-label="切换视图">
            <button id="simple" :aria-pressed="!selected" @click="select()">精简</button>
            <button
              id="expanded"
              :aria-pressed="!!selected"
              :disabled="!data.runs.length"
              @click="select(current?.id || data.runs[0]?.id)"
            >
              详情
            </button>
          </div>
          <button v-if="user.admin" id="schedule" @click="open('daily')">
            {{ data.daily ? '每天 ' + data.daily : '定时设置' }} ▾
          </button>
          <button id="start" @click="open('build')">＋ 新建任务</button>
        </div>
      </div>
      <Machines :data="data" :now="now" />
      <template v-if="!selected">
        <section id="summary">
          <div class="filterbar">
            <input
              v-model="query"
              type="search"
              aria-label="搜索任务"
              placeholder="搜索 PR、提交、套件或用户"
            />
            <input v-model="date" aria-label="日期" type="date" />
            <select v-model="state" aria-label="状态">
              <option value="">全部状态</option>
              <option value="problem">失败或异常</option>
              <option value="passed">通过</option>
              <option value="built">已出包</option>
              <option value="running">执行中</option>
              <option value="queued">排队中</option>
            </select>
            <button v-if="query || date || state" class="link" @click="reset">重置</button>
            <label id="scope"><input type="checkbox" v-model="onlyMain" id="official" /> 仅正式回归</label>
          </div>
          <div class="scroll">
            <table aria-label="回归概览">
              <thead>
                <tr>
                  <th>日期</th>
                  <th>NPU-IR</th>
                  <th>TA</th>
                  <th>结果</th>
                  <th class="number">通过 / 总数</th>
                  <th class="number">通过数变化</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody id="runs">
                <template v-for="{ r, delta, base } in visible" :key="r.id"
                  ><tr>
                    <td>
                      <time :title="r.actor || r.id"
                        >{{ stamp(r.started).slice(0, 10) }}
                        <small>{{ stamp(r.started).slice(11, 16) }}</small></time
                      ><small v-if="label(r)" class="kind">{{ label(r) }}</small>
                    </td>
                    <td v-for="repo in repos" :key="repo">
                      <small>{{ branch(r, repo) }}</small>
                      <code :title="r[repo]">{{ r[repo]?.slice(0, 8) || '—' }}</code>
                    </td>
                    <td>
                      <span class="tag" :class="r.status" :title="r.problem?.category">{{ status(r) }}</span>
                      <small class="selection" v-if="r.test !== false">{{
                        r.inputs.map((s) => s.label || s.name).join('、')
                      }}</small>
                    </td>
                    <td class="number">{{ total(r) ? (r.counts.passed || 0) + ' / ' + total(r) : '—' }}</td>
                    <td
                      class="number"
                      :title="base"
                      :class="delta && delta > 0 ? 'gain' : delta && delta < 0 ? 'loss' : ''"
                    >
                      {{ delta === null ? '—' : delta === 0 ? '持平' : delta > 0 ? '+' + delta : delta }}
                    </td>
                    <td class="actions">
                      <template v-if="r.artifact">
                        <a :href="'/api/' + r.id + '/wheel'" :title="'SHA256 ' + r.artifact.sha256">下载</a>
                        <button
                          class="retest"
                          :data-run="r.id"
                          v-if="!(r.stage === 'verify' && r.status === 'error' && r.trigger === 'probe')"
                          @click="open('replay', r)"
                        >
                          回归
                        </button>
                      </template>
                      <button
                        v-if="r.status !== 'queued'"
                        class="link logLink"
                        :aria-expanded="expanded.has(r.id)"
                        @click="logs(r.id)"
                      >
                        {{ expanded.has(r.id) ? '收起' : '日志' }}
                      </button>
                      <a :href="'#' + r.id">详情 ›</a>
                    </td>
                  </tr>
                  <LiveRow
                    v-if="r.status === 'running' || expanded.has(r.id)"
                    :expanded="expanded.has(r.id)"
                    :run="r"
                    :data="data"
                    :now="now"
                  />
                </template>
                <tr v-if="!visible.length">
                  <td colspan="7" class="empty">暂无匹配记录</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
        <div class="tools">
          <small>通过数变化与相同套件组合的上次完整主线回归相比。</small
          ><small>共 {{ visible.length }} 条</small>
        </div>
      </template>
      <RunDetail
        v-else-if="current"
        :key="current.id"
        :run="current"
        :runs="data.runs"
        @replay="open('replay', current)"
        @select="select"
      />
      <section v-else>未找到任务。<a href="/">返回概览</a></section>
      <TaskDialog
        v-if="action"
        :action="action"
        :run="replay"
        :data="data"
        @close="action = undefined"
        @saved="saved"
      />
    </template>
  </main>
</template>
