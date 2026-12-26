<script setup lang="ts">
import { onMounted, ref, computed, onUnmounted } from 'vue'
import { api, message, stamp, type Account, type Limits } from './model'
defineProps<{ user: Account }>()
interface User extends Account {
  active: boolean
  last_login?: number
}
interface EventRow {
  id: number
  actor: string
  action: string
  client: string
  target: string
  kind: string
  at: number
  status: number
}
type State = { users: User[]; caps: Limits; limits: Limits; events: EventRow[]; more: boolean }
const nav = { users: '账号', history: '访问与操作', limits: '并发设置' }
const labels = { add: '添加账号', enable: '启用', disable: '停用', reset: '重置密码', delete: '删除' }
type Op = keyof typeof labels
const tab = ref<keyof typeof nav>('users'),
  state = ref<State>()
const limits = ref<Limits>({ build: 3, ci: 1 }),
  capacity = { build: '出包', ci: '回归' }
const kind = ref(''),
  actor = ref(''),
  before = ref([0]),
  filter = ref('')
const notice = ref(''),
  error = ref(''),
  busy = ref(false),
  problem = ref('')
const dialog = ref<HTMLDialogElement>(),
  op = ref<Op>('add'),
  target = ref<User>()
const name = ref(''),
  secret = ref(''),
  role = ref('member')
const needsPassword = computed(() => ['add', 'reset'].includes(op.value))
const jobId = (s: string) => s.match(/^(\d{8}-\d{6}-[0-9a-f]{4})/)?.[1]
let generation = 0
async function load() {
  const req = ++generation
  try {
    const data = await api<State>('admin?before=' + before.value.at(-1) + '&' + filter.value)
    if (req !== generation) return
    state.value = data
    limits.value = { ...data.limits }
    error.value = ''
  } catch (e) {
    error.value = message(e)
  }
}
function changePage(next: boolean) {
  const last = state.value?.events.at(-1)
  if (next && last) before.value.push(last.id)
  else if (!next && before.value.length > 1) before.value.pop()
  load()
}
function locationHash(key: string) {
  location.hash = key
}
function show() {
  const hash = location.hash.slice(1)
  tab.value = hash === 'history' || hash === 'limits' ? hash : 'users'
  notice.value = ''
  before.value = [0]
  load()
}
onMounted(() => {
  window.addEventListener('hashchange', show)
  show()
})
onUnmounted(() => window.removeEventListener('hashchange', show))
function search(clear = false) {
  if (clear) {
    kind.value = ''
    actor.value = ''
  }
  before.value = [0]
  filter.value = new URLSearchParams({ actor: actor.value.trim(), kind: kind.value }).toString()
  load()
}
function edit(action: Op, user?: User) {
  op.value = action
  target.value = user
  name.value = ''
  secret.value = ''
  role.value = 'member'
  problem.value = ''
  dialog.value?.showModal()
}
async function save() {
  busy.value = true
  try {
    await api('admin/users', {
      op: op.value,
      id: target.value?.id,
      ...(op.value === 'add' ? { name: name.value.trim(), admin: role.value === 'admin' } : {}),
      ...(needsPassword.value ? { password: secret.value } : {}),
    })
    dialog.value?.close()
    notice.value = labels[op.value] + '成功'
    await load()
  } catch (e) {
    problem.value = message(e)
  } finally {
    busy.value = false
  }
}
async function changeLimits() {
  busy.value = true
  try {
    await api('admin/limits', limits.value)
    notice.value = '并发设置已保存'
    await load()
  } catch (e) {
    error.value = message(e)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <main class="adminPage wrap">
    <div class="intro">
      <h1>管理中心</h1>
      <div class="tabs">
        <button
          v-for="(label, key) in nav"
          :key="key"
          :data-tab="key"
          :class="{ selected: tab === key }"
          @click="locationHash(key)"
        >
          {{ label }}
        </button>
      </div>
    </div>
    <p id="notice" :class="{ message: error }" role="status">{{ error || notice }}</p>
    <template v-if="state">
      <section v-if="tab === 'users'">
        <div class="title">
          <h2>
            账号列表 <small>{{ state.users.length }}</small>
          </h2>
          <button class="primary" id="add" @click="edit('add')">＋ 添加账号</button>
        </div>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th>用户名</th>
                <th>角色</th>
                <th>状态</th>
                <th>上次登录</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody id="accounts">
              <tr v-for="u in state.users" :key="u.id">
                <td>{{ u.name }}</td>
                <td>{{ u.admin ? '管理员' : '普通用户' }}</td>
                <td>{{ !u.active ? '已停用' : u.temporary ? '待改密' : '正常' }}</td>
                <td>{{ u.last_login ? stamp(u.last_login) : '—' }}</td>
                <td>
                  <small v-if="u.id === user.id">当前账号</small
                  ><template v-else>
                    <button data-op="reset" @click="edit('reset', u)">重置密码</button>
                    <button v-if="u.active" data-op="disable" @click="edit('disable', u)">停用</button>
                    <button v-else data-op="enable" @click="edit('enable', u)">启用</button>
                    <button data-op="delete" @click="edit('delete', u)">删除</button>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="note">仅为可信成员创建账号。普通用户可以发起出包和回归，代码会在 构建机和设备机 上执行。</p>
      </section>
      <section v-if="tab === 'limits'">
        <h2>并发设置</h2>
        <p class="note">设为 0 会暂停领取新任务。降低上限不会中断正在运行的任务。</p>
        <form id="capacity" @submit.prevent="changeLimits">
          <label v-for="(label, key) in capacity" :key="key"
            >{{ label
            }}<select :id="key" v-model.number="limits[key]">
              <option v-for="i in state.caps[key] + 1" :key="i" :value="i - 1">
                {{ i === 1 ? '暂停' : i - 1 + ' 个任务' }}
              </option>
            </select></label
          ><button class="primary" :disabled="busy">保存设置</button>
        </form>
      </section>
      <section v-if="tab === 'history'">
        <form class="bar" id="filters" @submit.prevent="search()">
          <select id="kind" v-model="kind" aria-label="记录类型">
            <option value="">全部记录</option>
            <option>访问</option>
            <option>操作</option>
          </select>
          <input v-model="actor" maxlength="40" aria-label="用户名" placeholder="按用户名筛选" /><button
            class="primary"
          >
            查询</button
          ><button type="button" @click="search(true)">清空筛选</button>
        </form>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>账号</th>
                <th>来源</th>
                <th>类型</th>
                <th>事件</th>
                <th>对象或变更</th>
                <th>结果</th>
              </tr>
            </thead>
            <tbody id="events">
              <tr v-for="r in state.events" :key="r.id">
                <td>{{ stamp(r.at) }}</td>
                <td>{{ r.actor }}</td>
                <td>{{ r.client }}</td>
                <td>{{ r.kind }}</td>
                <td>{{ r.action }}</td>
                <td class="subject">
                  <a v-if="jobId(r.target)" :href="'/#' + jobId(r.target)">{{ r.target }}</a
                  ><template v-else>{{ r.target || '—' }}</template>
                </td>
                <td>
                  <span class="tag" :class="r.status < 400 ? 'passed' : 'error'">{{
                    r.status < 400 ? '成功' : '失败 ' + r.status
                  }}</span>
                </td>
              </tr>
              <tr v-if="!state.events.length">
                <td colspan="7">没有匹配的记录</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="tools">
          <small>同一账号对相同数据的轮询每 5 分钟记一次。</small>
          <div>
            <button
              :disabled="before.length === 1"
              @click="changePage(false)"
            >
              上一页
            </button>
            <button
              :disabled="!state.more"
              @click="changePage(true)"
            >
              下一页
            </button>
          </div>
        </div>
      </section>
    </template>
    <dialog ref="dialog" @close="secret = ''">
      <form @submit.prevent="save">
        <h2>{{ labels[op] }}{{ target ? ' · ' + target.name : '' }}</h2>
        <p>
          {{
            needsPassword
              ? '用户下次登录时必须更改临时密码。'
              : op === 'delete'
                ? '删除后所有登录立即失效，保留任务与记录。此操作无法撤销。'
                : op === 'disable'
                  ? '账号将立即退出，重新启用前无法登录。'
                  : '启用后可用原密码登录。'
          }}
        </p>
        <template v-if="op === 'add'">
          <label>用户名<input id="name" v-model="name" autocomplete="off" maxlength="40" required /></label>
          <label
            >角色<select v-model="role">
              <option value="member">普通用户</option>
              <option value="admin">管理员</option>
            </select></label
          >
        </template>
        <label v-if="needsPassword"
          >临时密码<input
            id="secret"
            v-model="secret"
            type="password"
            autocomplete="new-password"
            required
            minlength="6"
            maxlength="256"
            placeholder="至少 6 个字符"
        /></label>
        <p v-if="problem" class="message">{{ problem }}</p>
        <div class="tools">
          <button type="button" @click="dialog?.close()">取消</button>
          <button id="save" class="primary" :class="{ danger: op === 'delete' }" :disabled="busy">
            {{ labels[op] }}
          </button>
        </div>
      </form>
    </dialog>
  </main>
</template>
