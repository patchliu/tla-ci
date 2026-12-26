<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, entryPoints, message, type Dashboard, type Run, type Action, type Suite } from './model'
const props = defineProps<{ data: Dashboard; action: Action; run?: Run }>()
const emit = defineEmits<{ close: []; saved: [id?: string] }>()
const dialog = ref<HTMLDialogElement>(),
  busy = ref(false),
  error = ref('')
const ir = ref(''),
  ta = ref(''),
  at = ref(props.data.daily || '02:30')
const initial =
  props.action === 'daily'
    ? props.data.daily_suites || props.data.defaults
    : props.run?.test
      ? props.run.inputs.map((s) => s.name)
      : props.data.defaults
const available = new Set(props.data.catalog.map((s) => s.name))
const removed = initial.filter((name) => !available.has(name))
const selected = ref(initial.filter((name) => available.has(name)))
const query = ref('')
const visible = computed(() => {
  const text = query.value.trim().toLowerCase()
  return props.data.catalog.filter((s) =>
    [s.name, s.label, s.description, s.type || 'pytest', ...entryPoints(s)].join(' ').toLowerCase().includes(text),
  )
})
const title = { daily: '每日回归', build: '新建任务', replay: '选择回归套件', environment: '执行环境' }
onMounted(() => dialog.value?.showModal())
function toggle(s: Suite) {
  const old = selected.value
  if (old.includes(s.name)) selected.value = old.filter((name) => name !== s.name)
  else
    selected.value = [
      ...old.filter((name) => !s.group || props.data.catalog.find((c) => c.name === name)?.group !== s.group),
      s.name,
    ]
}
async function save(mode: 'ci' | 'build' | 'off') {
  if (busy.value) return
  busy.value = true
  try {
    const suites = selected.value
    if (props.action === 'daily') {
      await api('schedule', { daily: mode === 'off' ? null : at.value, suites })
      emit('saved')
    } else {
      const run = props.run
      const body = run
        ? { build_id: run.build_id || run.id, suites }
        : {
            ir_pr: ir.value ? Number(ir.value.replace(/^!/, '')) : undefined,
            ta_pr: ta.value ? Number(ta.value.replace(/^#/, '')) : undefined,
            test: mode === 'ci',
            suites: mode === 'ci' ? suites : undefined,
          }
      emit('saved', (await api<{ id: string }>('run', body)).id)
    }
  } catch (e) {
    error.value = message(e)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <dialog
    ref="dialog"
    :id="action === 'build' ? 'newTask' : action === 'daily' ? 'timer' : action"
    @close="emit('close')"
  >
    <h2>{{ title[action] }}</h2>
    <template v-if="action === 'environment'">
      <ol class="flow">
        <li>
          <strong>构建机 · {{ data.builder }}</strong
          >托管网页和 SQLite，按队列构建，保存安装包、用例和日志。
        </li>
        <li>
          <strong>{{ { local: '本机执行', ssh: 'SSH 直连', bridge: '中转执行' }[data.mode] }} · {{ data.relay ? '已连接' : '未连接' }}</strong
          >执行服务传递制品并回传结果。执行服务离线时仍可出包，新回归会等待。
        </li>
        <li>
          <strong>设备机 · {{ data.runner }}</strong
          >安装并校验指定包，在 NPU 上依次执行选中的测试套件。领取任务前检查设备连接。
        </li>
      </ol>
      <p>团队成员通过内网网页登录即可，无需服务器账号。</p>
      <div class="tools"><button @click="dialog?.close()">关闭</button></div>
    </template>
    <form
      v-else
      :id="action === 'build' ? 'buildForm' : undefined"
      @submit.prevent="save(($event.submitter as HTMLButtonElement)?.value === 'build' ? 'build' : 'ci')"
    >
      <template v-if="action === 'build'">
        <p>留空使用主线，可单独填写或配套构建两个 PR。</p>
        <label
          >NPU-IR
          <input
            v-model="ir"
            name="ir_pr"
            :placeholder="'PR 编号，默认 ' + data.branches.ir"
            inputmode="numeric"
            pattern="!?[1-9][0-9]{0,8}"
        /></label>
        <label
          >TA
          <input
            v-model="ta"
            name="ta_pr"
            :placeholder="'PR 编号，默认 ' + data.branches.ta"
            inputmode="numeric"
            pattern="#?[1-9][0-9]{0,8}"
        /></label>
        <small>只提交可信 PR，构建和测试将执行对应代码。</small>
      </template>
      <template v-if="action === 'daily'">
        <p>按北京时间执行主线出包和回归。过了设定时间会补跑今天的任务。</p>
        <label>每天　<input v-model="at" type="time" required /></label>
      </template>
      <p v-if="run">复用已有包 · NPU-IR {{ run.ir?.slice(0, 8) }} / TA {{ run.ta?.slice(0, 8) }}</p>
      <fieldset class="choices" :id="action + 'Suites'">
        <legend>回归套件<small>已选 {{ selected.length }} / {{ data.catalog.length }}</small></legend>
        <p v-if="removed.length" class="note">已移除 {{ removed.join('、') }}，请确认本次选择。</p>
        <input v-if="data.catalog.length > 5" v-model="query" type="search" class="suiteSearch"
          placeholder="搜索套件、文件或测试函数" aria-label="搜索回归套件" @keydown.enter.prevent />
        <div class="suiteList">
          <div v-for="s in visible" :key="s.name">
            <label>
              <input type="checkbox" :value="s.name" :checked="selected.includes(s.name)" @change="toggle(s)" />
              <span>{{ s.label || s.name }}</span>
              <small>{{ s.type || 'pytest' }}</small>
            </label>
            <div class="suiteInfo">
              <small v-if="s.description">{{ s.description }}</small>
              <details>
                <summary>{{ s.name }} · 查看执行范围</summary>
                <code v-for="item in entryPoints(s)" :key="item">{{ item }}</code>
              </details>
            </div>
          </div>
          <small v-if="!visible.length">没有匹配的套件，已选项保留。</small>
        </div>
      </fieldset>
      <p v-if="error" class="message" role="alert">{{ error }}</p>
      <div class="tools">
        <button type="button" @click="dialog?.close()">取消</button>
        <button v-if="action === 'build'" type="submit" value="build" :disabled="busy">仅出包</button>
        <button v-if="action === 'daily'" type="button" id="off" :disabled="busy" @click="save('off')">
          关闭定时
        </button>
        <button
          type="submit"
          value="ci"
          class="primary"
          :id="action === 'daily' ? 'on' : 'runReplay'"
          :disabled="busy || !selected.length"
        >
          {{ action === 'daily' ? '保存并开启' : action === 'build' ? '出包并回归' : '开始回归' }}
        </button>
      </div>
    </form>
  </dialog>
</template>
