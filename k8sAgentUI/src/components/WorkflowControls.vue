<script setup>
import { ref, watch } from 'vue';
import { controlRequest } from '../api';
const props = defineProps({ order: Object });
const emit = defineEmits(['changed']);
const expanded = ref(false), busy = ref(false), error = ref('');
const mode = ref('manual_only'), control = ref('manual');
const actor = ref(localStorage.getItem('k8s_work_order_actor') || ''), reason = ref('');
watch(() => `${props.order?.id}:${props.order?.control_revision}`, () => {
  mode.value = props.order?.automation_mode || 'manual_only'; control.value = props.order?.control_mode || 'manual';
  expanded.value = false; error.value = '';
}, { immediate: true });
async function save() {
  if (!actor.value.trim() || !reason.value.trim()) { error.value = '请填写操作者和变更原因。'; return; }
  busy.value = true; error.value = '';
  try {
    await controlRequest(`/work-orders/${props.order.id}/control`, { method: 'POST', headers: {'Content-Type':'application/json', 'X-Actor-Id':actor.value.trim()},
      body: JSON.stringify({automation_mode:mode.value, control_mode:control.value, control_revision:props.order.control_revision, reason:reason.value.trim()}) });
    localStorage.setItem('k8s_work_order_actor', actor.value.trim()); expanded.value = false; reason.value = ''; emit('changed');
  } catch (e) { error.value = e.message; emit('changed'); } finally { busy.value = false; }
}
</script>
<template>
  <div class="workflow-control" v-if="order">
    <div class="control-summary"><strong>{{ order.control_mode === 'manual' ? '人工控制' : '自动处理' }}</strong>
      <span>{{ order.automation_mode === 'manual_only' ? '每个阶段由人工启动' : '自动上限：分析与草案' }}</span>
      <span>配置来源：{{ ({event:'事件指定',system_default:'系统默认',source_policy:'来源策略',human:'人工修改'})[order.mode_source] || order.mode_source }}</span>
      <button type="button" @click="expanded = !expanded" :disabled="['RESOLVED','CANCELED','ROLLED_BACK','EXECUTING','VERIFYING','CANCEL_REQUESTED'].includes(order.status)">模式与接管</button>
    </div>
    <form v-if="expanded" @submit.prevent="save" class="control-form">
      <label>自动化策略<select v-model="mode" @change="mode === 'manual_only' && (control = 'manual')"><option value="manual_only">人工逐阶段处理</option><option value="auto_triage">自动采集、分析与草案</option></select></label>
      <label>当前控制权<select v-model="control"><option value="manual">人工接管</option><option value="automatic" :disabled="mode === 'manual_only'">按自动策略继续</option></select></label>
      <label>操作者<input v-model="actor" required maxlength="128" /></label>
      <label>原因<input v-model="reason" required maxlength="1000" /></label>
      <p>接管后不再自动启动下一阶段，已启动任务可完成。后续校验能力将在 PR8 接入。</p>
      <button :disabled="busy">{{busy ? '保存中…' : '保存模式'}}</button>
    </form><p v-if="error" role="alert">{{error}}</p>
  </div>
</template>
<style scoped>
.workflow-control{flex-shrink:0;max-height:40vh;overflow:auto;padding:12px 16px;background:#f2f7f5;border:1px solid #dbe6df;border-radius:10px;margin:10px 0;color:#3f5650;font-size:12px}.control-summary{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.control-summary strong{color:#126c50}.control-summary button{margin-left:auto}.control-form{display:flex;gap:12px;flex-wrap:wrap;padding-top:12px}.control-form label{display:grid;gap:5px;flex:1;min-width:140px}.control-form p{width:100%;margin:0}input,select{padding:8px;border:1px solid #ccd8d1;border-radius:5px;min-width:0;background:white}button{padding:7px 12px;border:1px solid #bbd2c7;border-radius:5px;background:white;color:#146344;cursor:pointer}button:disabled{opacity:.5;cursor:default}[role=alert]{color:#ac3838}
</style>
