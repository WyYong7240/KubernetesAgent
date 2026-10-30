<script setup>
import { ref, computed, watch, onUnmounted } from 'vue';
import { controlRequest } from '../api';
import { can } from '../auth';
import { formatTime } from '../workOrders';
const props = defineProps({ order: Object, plans: { type: Array, default: () => [] } });
const emit = defineEmits(['changed']);
const items = ref([]), busy = ref(false), error = ref(''), reason = ref('验证选定候选方案');
const pending = ref(null);
let generation = 0;
const labels = { QUEUED:'等待校验 Worker', RUNNING:'校验中', WAITING_DRY_RUN:'沙箱通过，等待集群 dry-run', BLOCKED:'能力不可用或启动条件改变', FAILED:'本阶段校验失败', PASSED:'校验通过（未执行修复）', WITHDRAWN:'已撤回', EXPIRED:'报告或输入已过期' };
const active = computed(() => items.value.find(v => !['WITHDRAWN','EXPIRED'].includes(v.status)));
const candidates = computed(() => props.plans.filter(p => p.current && p.accepted && p.intent === 'change'));
async function load() {
  if (!props.order?.id) return;
  const id = props.order.id, current = generation;
  try {
    const data = await controlRequest(`/work-orders/${id}/validations`);
    if (current === generation && props.order?.id === id) items.value = data.items;
  } catch(e) { if (current === generation) error.value = e.message; }
}
async function act(path, fields) {
  if (busy.value || !can('operator')) return;
  if (!reason.value.trim()) {error.value='请填写操作原因。';return;}
  const id = props.order.id;
  const fullPath = `/work-orders/${id}/${path}`;
  if (pending.value && pending.value.path !== fullPath) {error.value='上次请求尚未确认，请先重试原操作。';return;}
  if (!pending.value) pending.value = {path:fullPath, body:{request_id:crypto.randomUUID(), control_revision:props.order.control_revision, reason:reason.value.trim(), ...fields}};
  busy.value = true; error.value = '';
  try {
    await controlRequest(pending.value.path, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(pending.value.body)});
    if (props.order?.id === id) { pending.value=null; await load(); emit('changed'); }
  } catch(e) { if (props.order?.id === id) {error.value=e.message; if (e.status && e.status < 500) pending.value=null; } }
  finally {busy.value=false;}
}
watch(() => props.order?.id, () => {generation++;items.value=[];pending.value=null;error.value='';load();}, {immediate:true});
watch(() => `${props.order?.status}:${props.order?.control_revision}:${props.order?.updated_at}`, load);
const timer = setInterval(() => {if (!document.hidden) load();}, 3000);
onUnmounted(() => {generation++;clearInterval(timer);});
</script>
<template>
  <section class="validation-panel">
    <h3>候选方案验证</h3>
    <p>依次进行沙箱与集群 dry-run。外部服务尚未接入时会记录阻塞原因；本阶段不审批、不执行修复。</p>
    <p v-if="error" role="alert">{{error}}</p>
    <template v-if="can('operator')">
      <label>操作原因<input v-model="reason" maxlength="1000" :disabled="busy || !!pending" /></label>
      <button v-if="pending" @click="act(pending.path.split(`/work-orders/${order.id}/`)[1], {})" :disabled="busy">重试上次操作</button>
      <div v-if="!active && order?.status === 'PLAN_READY'" class="candidates">
        <p v-if="candidates.length > 1">这些候选是独立备选方案，请选择一个提交。</p>
        <button v-for="p in candidates" :key="p.id" :disabled="busy || !!pending" @click="act(`plans/${p.id}/validate`, {plan_version:p.version, plan_hash:p.plan_hash})">选择 v{{p.version}} 并启动沙箱</button>
      </div>
    </template>
    <article v-for="v in items" :key="v.id">
      <strong>v{{v.binding.plan_version}} · {{labels[v.status] || v.status}}</strong>
      <p v-if="v.binding.operation_binding">动作 {{v.binding.operation_binding.operation_id}} · {{v.binding.operation_binding.operation_version}} · 策略 {{v.binding.operation_binding.policy_version}} · {{v.binding.operation_binding.recovery === 'manual_escalation' ? '失败转人工' : '有条件补偿契约（本阶段不执行）'}}</p>
      <p>{{v.stage === 'sandbox' ? '沙箱阶段' : '集群 dry-run 阶段'}} · {{v.error_code || '等待或查看阶段报告'}} · 有效期至 {{formatTime(v.expires_at)}}{{v.expired ? '（已过期）' : ''}}</p>
      <div v-if="can('operator') && active?.id === v.id" class="buttons">
        <button v-if="v.can_retry && !v.expired" :disabled="busy || !!pending" @click="act(`validations/${v.id}/start`, {})">{{v.status === 'WAITING_DRY_RUN' ? '启动集群 dry-run' : '重试获取同一任务结果'}}</button>
        <button :disabled="busy || !!pending" @click="act(`validations/${v.id}/withdraw`, {})">撤回验证，解除方案绑定</button>
      </div>
      <p v-if="['FAILED','BLOCKED'].includes(v.status) && !v.can_retry">本次结果已封存，请撤回后重新提交验证；若输入已过期，先刷新上下文并生成新方案。</p>
      <details><summary>版本绑定与报告（{{v.reports.length}}）</summary><pre>{{JSON.stringify(v, null, 2)}}</pre></details>
    </article>
    <p v-if="!items.length">尚未提交校验。静态通过只表示候选方案已通过接收检查。</p>
  </section>
</template>
<style scoped>
.validation-panel{padding:14px;border:1px solid #cdded3;border-radius:8px;background:#f6faf7;font-size:12px;overflow-wrap:anywhere}.validation-panel h3{font-size:14px;margin:0 0 10px}.validation-panel p{line-height:1.6;color:#536b5d}.validation-panel article{border-top:1px solid #dce6df;padding:12px 0}.validation-panel pre{overflow:auto;max-height:360px;max-width:100%;background:#edf2ef;padding:10px}.buttons,.candidates{display:flex;gap:8px;flex-wrap:wrap}.candidates p{width:100%}label{display:grid;gap:6px;margin-bottom:10px}input{min-width:0;padding:8px;border:1px solid #c9d8ce;border-radius:5px}button{padding:8px 10px;background:white;color:#176143;border:1px solid #bed2c5;border-radius:6px;cursor:pointer}button:disabled{opacity:.5;cursor:default}[role=alert]{color:#a63737}
</style>
