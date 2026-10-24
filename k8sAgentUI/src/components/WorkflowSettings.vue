<script setup>
import { ref } from 'vue';
import { controlRequest } from '../api';
const open = ref(false), policy = ref(null), error = ref(''), busy = ref(false), sources = ref('');
const actor = ref(localStorage.getItem('k8s_work_order_actor') || ''), reason = ref('');
async function load() { open.value = !open.value; if (!open.value) return; error.value = ''; try { policy.value = await controlRequest('/workflow-policy'); sources.value = JSON.stringify(policy.value.sources, null, 2); } catch(e) { error.value = e.message; } }
async function save() { busy.value = true; error.value = ''; try {
  const data = {...policy.value, sources:JSON.parse(sources.value), reason:reason.value.trim()};
  if (!actor.value.trim() || !data.reason) throw Error('请填写操作者和原因');
  policy.value = await controlRequest('/workflow-policy', {method:'POST',headers:{'Content-Type':'application/json','X-Actor-Id':actor.value.trim()},body:JSON.stringify(data)});
  reason.value = ''; open.value = false;
} catch(e) { error.value = e.message; } finally { busy.value = false; } }
</script>
<template><section class="workflow-settings"><button @click="load">{{open ? '收起处理策略设置' : '处理策略设置'}}</button>
<form v-if="open && policy" @submit.prevent="save"><h3>新工单默认处理策略</h3><p>显式事件参数优先，其次来源配置，最后系统默认；仅影响新工单。</p>
<label>系统默认<select v-model="policy.default_mode"><option value="manual_only">人工逐阶段</option><option value="auto_triage">自动至草案</option></select></label>
<label>按来源配置（JSON，例如 {"dagger":"auto_triage"}）<textarea v-model="sources" rows="4" spellcheck="false" /></label>
<label>操作者<input required v-model="actor" maxlength="128" /></label><label>变更原因<input required v-model="reason" maxlength="1000" /></label><button :disabled="busy">保存策略</button></form>
<p v-if="error" role="alert">{{error}}</p></section></template>
<style scoped>.workflow-settings{margin:0 0 14px;font-size:12px}button{padding:8px 12px;background:white;border:1px solid #d9e2dd;border-radius:6px;color:#185b43;cursor:pointer}form{padding:16px;background:#f3f7f5;border-radius:8px;max-width:650px;display:grid;gap:10px}label{display:grid;gap:5px}input,textarea,select{padding:8px;border:1px solid #cbd9d1;border-radius:5px;background:white;min-width:0}[role=alert]{color:#ab3636}</style>
