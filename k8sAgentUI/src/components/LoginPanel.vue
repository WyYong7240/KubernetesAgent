<script setup>
import { ref } from 'vue';
import { auth, login, refreshIdentity } from '../auth';
const username = ref('local-owner'), password = ref(''), busy = ref(false), error = ref('');
async function submit() {
  busy.value = true; error.value = '';
  try { await login(username.value, password.value); }
  catch (e) { error.value = e.message; }
  finally { password.value = ''; busy.value = false; }
}
</script>
<template>
  <main class="login-page">
    <form class="login-card" @submit.prevent="submit">
      <div class="login-mark">K8s Copilot</div><h1>登录工作空间</h1>
      <p>使用此部署的本地账号，继续查看工单与 Agent 对话。</p>
      <label>账号<input v-model="username" autocomplete="username" required maxlength="128" /></label>
      <label>密码<input v-model="password" type="password" autocomplete="current-password" required maxlength="256" /></label>
      <p v-if="error || auth.error" role="alert">{{ error || auth.error }}</p>
      <button :disabled="busy || !auth.ready">{{ busy ? '登录中…' : '登录' }}</button>
      <button v-if="auth.error" type="button" class="retry" @click="refreshIdentity">重新连接</button>
    </form>
  </main>
</template>
<style scoped>
.login-page{min-height:100dvh;display:grid;place-items:center;background:#eef3f1;padding:24px}.login-card{width:min(100%,400px);display:grid;gap:18px;padding:34px;border:1px solid #d5e2db;border-radius:18px;background:white;box-shadow:0 16px 55px #183e3012}.login-mark{color:#167055;font-weight:700}h1{font-size:24px;margin:0}p{font-size:13px;color:#65746c;line-height:1.7;margin:0}label{display:grid;gap:8px;font-size:13px}input{width:100%;box-sizing:border-box;padding:11px;border:1px solid #c7d7cd;border-radius:7px}button{padding:12px;border:0;border-radius:7px;background:#17694f;color:white;cursor:pointer}button:disabled{opacity:.6}.retry{background:#eef4f0;color:#17694f}[role=alert]{color:#ac3434}
</style>
