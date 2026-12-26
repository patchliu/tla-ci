<script setup lang="ts">
import { ref } from 'vue'
import { api, message, type Account } from './model'
const props = defineProps<{ user: Account | null }>()
defineEmits<{ logout: [] }>()
const current = ref(props.user)
const name = ref(current.value?.name || ''),
  old = ref(''),
  password = ref(''),
  repeat = ref('')
const busy = ref(false),
  error = ref('')
async function submit() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (!current.value) {
      await api('login', { name: name.value.trim(), password: old.value })
      const data = await api<{ user: Account | null }>('me')
      if (!data.user) throw Error('登录未生效，请允许浏览器使用 Cookie。')
      current.value = data.user
      if (current.value.temporary) return
    } else {
      if (password.value !== repeat.value) throw Error('两次输入的新密码不同')
      await api('password', { old: old.value, new: password.value })
    }
    location.replace(
      location.pathname === '/admin' && current.value.admin ? '/admin' + location.hash : '/' + location.hash,
    )
  } catch (e) {
    error.value = message(e)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div class="authPage">
    <main class="authBox">
      <div class="brand"><span class="logo">T</span>TLA <span>/</span> 回归中心</div>
      <section>
        <h1>{{ current ? (current.temporary ? '设置新密码' : '修改密码') : '登录' }}</h1>
        <p class="note">
          {{
            !current
              ? '请使用管理员分配的账号。'
              : current.temporary
                ? '首次登录或重置后，请先更改临时密码。'
                : '保存后，其他登录和脚本会话将失效。'
          }}
        </p>
        <form id="credentials" @submit.prevent="submit">
          <label
            >用户名<input
              id="username"
              v-model="name"
              name="username"
              :readonly="!!current"
              autocomplete="username"
              required
              maxlength="40"
          /></label>
          <label
            >{{ current ? (current.temporary ? '临时密码' : '当前密码') : '密码'
            }}<input
              id="old"
              v-model="old"
              name="password"
              type="password"
              required
              maxlength="256"
              autocomplete="current-password"
          /></label>
          <template v-if="current">
            <label
              >新密码<input
                id="newPassword"
                v-model="password"
                type="password"
                autocomplete="new-password"
                minlength="6"
                maxlength="256"
                required
                placeholder="至少 6 个字符"
            /></label>
            <label
              >确认新密码<input
                id="repeat"
                v-model="repeat"
                type="password"
                autocomplete="new-password"
                maxlength="256"
                required
            /></label>
          </template>
          <button id="submit" class="primary" :disabled="busy">{{ current ? '保存新密码' : '登录' }}</button>
        </form>
        <p v-if="error" class="message" role="alert">{{ error }}</p>
        <div v-if="current" class="tools">
          <a v-if="!current.temporary" href="/">返回回归中心</a
          ><button @click="$emit('logout')">退出登录</button>
        </div>
      </section>
    </main>
  </div>
</template>
