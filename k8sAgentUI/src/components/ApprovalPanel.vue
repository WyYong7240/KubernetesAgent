<script setup>
import { ref, watch, onUnmounted } from 'vue';
import { controlRequest } from '../api';
import { formatTime } from '../workOrders';
const props = defineProps({ order: Object, orderId: String });
const emit = defineEmits(['changed']);
const data = ref(null), error = ref(''), busy = ref(false), reason = ref(''), compensation = ref(false), pending = ref(null);
const labels = {PENDING:'等待审批',APPROVED:'审批已通过，执行以执行面板资格为准',CONSUMED:'已用于执行记录，不可再次执行',REJECTED:'已拒绝',WITHDRAWN:'已撤回',REVOKED:'批准已撤销',EXPIRED:'已过期',INVALIDATED:'资格已失效'};
const actions = {approve:'同意',reject:'拒绝',withdraw:'撤回申请',revoke:'撤销批准'};
const reasons = {report_expired:'报告或审批已过期',binding_changed:'方案、报告或能力已变化',target_drift:'目标 UID 或版本已变化',policy_changed:'审批策略已变化',identity_changed:'审批人身份或权限已变化',control_changed:'控制模式已变化',target_observation_unavailable:'暂时无法读取目标，请稍后重试',review_changed:'审阅版本已变化，请重新审阅',distinct_approver_required:'当前策略要求另一名审批人',history_inconsistent:'审批历史不一致，已停止授权'};
let timer, generation = 0, loading = false;
const id = () => props.orderId || props.order?.id;
async function load() {
  if (!id() || loading) return;
  const selected = id(), current = generation; loading = true;
  try { const result = await controlRequest(`/work-orders/${selected}/approvals`); if (selected === id() && current === generation) data.value = result; }
  catch(e) { if (selected === id() && current === generation) error.value = e.message; }
  finally { loading = false; }
}
async function send(path, fields) {
  if (busy.value || !reason.value.trim()) { error.value = '请填写操作原因。'; return; }
  const selected = id();
  if (pending.value && pending.value.path !== path) {error.value='请先重试上次未确认的请求。';return;}
  if (!pending.value) pending.value = {path,body:{request_id:crypto.randomUUID(),control_revision:data.value.control_revision,reason:reason.value.trim(),...fields}};
  busy.value = true; error.value = '';
  try {
    await controlRequest(`/work-orders/${selected}/${pending.value.path}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(pending.value.body)});
    if (selected === id()) {pending.value=null;reason.value='';compensation.value=false;}
  } catch(e) {
    if (selected === id()) {error.value=reasons[e.message] || e.message; if (e.status && e.status < 500) pending.value=null;}
  } finally {busy.value=false;await load();emit('changed');}
}
function apply(candidate) {
  send(`validations/${candidate.validation_id}/approvals`,{plan_version:candidate.plan_version,plan_hash:candidate.plan_hash,
    sandbox_report_id:candidate.sandbox_report_id,dry_run_report_id:candidate.dry_run_report_id,
    compensation:compensation.value && candidate.allow_compensation ? (candidate.compensation_kind || 'restore_pre_execution_replicas'):'none'});
}
function decide(item,action) {
  const b=item.binding.validation_binding;
  send(`approvals/${item.id}/${action}`,{approval_binding_hash:item.binding_hash,plan_version:b.plan_version,plan_hash:b.plan_hash});
}
watch(() => `${id()}:${props.order?.control_revision}`,()=>{generation++;data.value=null;pending.value=null;error.value='';reason.value='';compensation.value=false;clearInterval(timer);load();timer=setInterval(load,5000);},{immediate:true});
onUnmounted(()=>{generation++;clearInterval(timer);});
</script>
<template>
  <section class="approval-panel" aria-label="方案审批">
    <header><strong>方案审批</strong><button type="button" @click="load" :disabled="busy">刷新</button><a :href="`#/approvals/${id()}`">审批链接</a></header>
    <p>审批只授权所展示的封存方案与报告。实际执行需满足独立执行范围与启动条件。</p>
    <p v-if="error" role="alert">{{error}}</p>
    <label v-if="data?.request_candidates?.length || data?.items?.some(v=>v.allowed_actions.length)">操作原因<input v-model="reason" maxlength="1000" :disabled="busy" placeholder="说明申请或决定原因" /></label>
    <article v-for="candidate in data?.request_candidates" :key="candidate.validation_id">
      <strong>校验通过，可申请审批 · 方案 v{{candidate.plan_version}}</strong>
      <p>{{candidate.binding.cluster}} / {{candidate.binding.command_spec.namespace}} / {{candidate.binding.command_spec.resource_name}} · 有效至 {{formatTime(candidate.expires_at)}}</p>
      <details><summary>查看封存目标、差异与校验绑定</summary><pre>{{JSON.stringify(candidate.binding,null,2)}}</pre></details>
      <label v-if="candidate.allow_compensation"><input type="checkbox" v-model="compensation" />明确授权一次恢复执行前{{candidate.compensation_kind === 'restore_pre_execution_resources' ? '容器 CPU/内存' : '副本数'}}（期限不超过本审批）</label>
      <button :disabled="busy" @click="apply(candidate)">申请审批</button>
    </article>
    <article v-for="item in data?.items" :key="item.id">
      <strong>{{labels[item.effective_state] || item.effective_state}}</strong>
      <p>申请人 {{item.requester.id}} · {{formatTime(item.created_at)}} · 有效至 {{formatTime(item.expires_at)}}</p>
      <p v-for="code in item.invalid_reasons" :key="code" role="status">{{reasons[code] || code}}</p>
      <dl><dt>目标</dt><dd>{{item.binding.validation_binding.cluster}} / {{item.binding.validation_binding.command_spec.namespace}} / {{item.binding.validation_binding.command_spec.resource_name}}</dd>
      <dt>动作 / 风险</dt><dd>{{item.binding.validation_binding.operation_binding.operation_id}} / {{item.binding.risk_level}}</dd>
      <dt>UID / resourceVersion</dt><dd>{{item.binding.validation_binding.snapshot.target.uid}} / {{item.binding.validation_binding.snapshot.target.resource_version}}</dd>
      <dt>方案</dt><dd>v{{item.binding.validation_binding.plan_version}} · {{item.binding.validation_binding.plan_hash}}</dd>
      <dt>事实采集时间</dt><dd>{{formatTime(item.binding.validation_binding.snapshot.policy_facts.collected_at)}}</dd>
      <dt>补偿授权</dt><dd>{{item.binding.compensation.kind === 'none' ? '无（不得自动反向写入）':item.binding.compensation.kind === 'restore_pre_execution_resources' ? '最多一次恢复执行前容器 CPU/内存，受本审批期限限制' : '最多一次恢复执行前副本数，受本审批期限限制'}}</dd></dl>
      <details><summary>审阅差异、报告摘要、健康判据及完整授权</summary><pre>{{JSON.stringify(item.binding,null,2)}}</pre></details>
      <details><summary>查看原始校验报告（历史能力说明以产生时间为准）</summary><pre>{{JSON.stringify(item.reports,null,2)}}</pre></details>
      <p v-if="item.last_observation">最近目标观察：{{formatTime(item.last_observation.started_at)}}，执行前仍须重新核验。</p>
      <ol><li v-for="(event,index) in item.events" :key="index">{{formatTime(event.created_at)}} · {{event.actor_id}} · {{labels[event.action] || event.action}} · {{event.reason}}</li></ol>
      <button v-for="action in item.allowed_actions" :key="action" :disabled="busy" @click="decide(item,action)">{{actions[action]}}</button>
    </article>
    <p v-if="data && !data.items.length && !data.request_candidates.length">尚无审批。需先完成有效的沙箱和集群 dry-run。</p>
  </section>
</template>
<style scoped>
.approval-panel{margin:12px 0;padding:16px;border:1px solid #cbded6;border-radius:10px;background:#f8fbfa;color:#314b44;font-size:13px;overflow-wrap:anywhere}header{display:flex;align-items:center;gap:12px}header strong{margin-right:auto}article{margin-top:14px;padding:14px;background:white;border:1px solid #dae5df;border-radius:8px}p{line-height:1.6}label{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}input:not([type=checkbox]){flex:1;min-width:180px;padding:8px;border:1px solid #becfc6;border-radius:5px}button{margin:8px 8px 0 0;padding:7px 12px;border:1px solid #aec8ba;border-radius:5px;background:white;color:#175b43;cursor:pointer}button:disabled{opacity:.5}dl{display:grid;grid-template-columns:125px 1fr;gap:8px}dd{margin:0}pre{max-height:360px;overflow:auto;font-size:12px;white-space:pre-wrap}summary{cursor:pointer;color:#1b654c}[role=alert]{color:#aa3030}ol{padding-left:20px;line-height:1.8}
</style>
