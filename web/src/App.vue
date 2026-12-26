<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, message, type Account } from './model'
import AccountPage from './AccountPage.vue'
import AdminPage from './AdminPage.vue'
import DashboardPage from './DashboardPage.vue'

const user = ref<Account | null>()
const error = ref('')
const path = location.pathname
onMounted(async () => {
  try {
    user.value = (await api<{ user: Account | null }>('me')).user
  } catch (e) {
    error.value = message(e)
  }
})
async function logout() {
  try {
    await api('logout', {})
    location.replace('/')
  } catch (e) {
    error.value = message(e)
  }
}
</script>
<template>
  <p v-if="error" class="alert" role="alert">{{ error }}</p>
  <div v-if="user === undefined" class="loading">正在连接回归中心…</div>
  <AccountPage v-else-if="!user || user.temporary || path === '/account'" :user="user" @logout="logout" />
  <template v-else>
    <header>
      <div class="wrap bar">
        <a href="/" class="brand"><span class="logo">T</span>TLA <span>/</span> 回归中心</a>
        <div class="bar memberBar">
          <a v-if="path === '/admin'" href="/">返回回归中心</a>
          <a v-else-if="user.admin" id="admin" href="/admin">管理</a>
          <a id="account" href="/account" title="修改密码">{{ user.name }}</a>
          <button id="signout" @click="logout">退出</button>
        </div>
      </div>
    </header>
    <AdminPage v-if="path === '/admin' && user.admin" :user="user" />
    <DashboardPage v-else :user="user" />
  </template>
</template>
