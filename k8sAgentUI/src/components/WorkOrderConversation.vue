<script setup>
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from 'vue';
import { marked } from 'marked';
import DOMPurify from 'dompurify';
import { controlRequest } from '../api';
import { statusLabel, formatTime } from '../workOrders';
import { can } from '../auth';
import WorkflowControls from './WorkflowControls.vue';
import ValidationPanel from './ValidationPanel.vue';
import ApprovalPanel from './ApprovalPanel.vue';
import ExecutionPanel from './ExecutionPanel.vue';
const props = defineProps({orderId:String, active:Boolean});
const order = ref(null), session = ref(null), error = ref(''), sending = ref(false), text = ref('');
const pending = ref(null), older = ref([]), loadingOlder = ref(false), pane = ref(null);
let timer, generation = 0, loading = false;
const messages = computed(() => [...older.value, ...(session.value?.messages || [])].filter((v,i,all) => all.findIndex(x=>x.sequence === v.sequence) === i).sort((a,b)=>a.sequence-b.sequence));
const activeTurn = computed(() => ['PENDING','SUBMITTED'].includes(order.value?.analysis_request?.status));
const canSend = computed(() => can('operator') && ['DIAGNOSED','PLAN_READY','SANDBOX_PASSED','DRY_RUN_PASSED','PENDING_APPROVAL'].includes(order.value?.status) && !activeTurn.value && !sending.value);
const render = value => DOMPurify.sanitize(marked.parse(value || ''));
async function load() {
  if (!props.orderId || loading) return;
  loading = true; const id = props.orderId, current = generation;
  try {
    const detail = await controlRequest(`/work-orders/${id}`);
    if (id !== props.orderId || current !== generation) return;
    order.value = detail;
    if (pending.value && detail.analysis_request?.run_id === pending.value.request_id) {
      pending.value = null;
      text.value = '';
    }
    if (detail.context) {
      const view = await controlRequest(`/work-orders/${id}/session`);
      if (id !== props.orderId || current !== generation) return;
      session.value = view;
    }
    error.value = '';
  } catch(e) { if (id === props.orderId && current === generation) error.value = e.message; }
  finally { loading = false; }
}
async function loadOlder() {
  loadingOlder.value = true; const id = props.orderId;
  try {const first = messages.value[0]?.sequence;
    const page = await controlRequest(`/work-orders/${id}/session?before_sequence=${first}`);
    if (id === props.orderId) older.value = [...page.messages, ...older.value];
  } catch(e) {error.value = e.message;} finally {loadingOlder.value = false;}
}
async function send(kind='auto', initial=false) {
  const message = initial ? '基于已采集上下文分析故障，并生成首版自愈草案。' : text.value.trim();
  if (!can('operator') || !message || sending.value) return;
  if (pending.value && (pending.value.message !== message || pending.value.kind !== kind)) {error.value='上次请求尚未确认，请先重试原消息或刷新确认后再继续。';return;}
  if (!pending.value) pending.value = {request_id:crypto.randomUUID(), message, kind};
  const id = props.orderId;
  sending.value = true; error.value='';
  try {
    const accepted = await controlRequest(`/work-orders/${id}/${initial ? 'analyze' : 'session/messages'}`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(pending.value)});
    if (id !== props.orderId) return;
    text.value = ''; pending.value = null;
    await load();
    error.value = accepted.task_type === 'discussion' ? '已提交讨论任务，不修改现有草案。' : '已提交分析与草案生成任务。';
    await nextTick(); pane.value?.scrollTo({top:pane.value.scrollHeight,behavior:'smooth'});
  } catch(e) { if(id === props.orderId) error.value=e.message; } finally { sending.value=false; }
}
watch(() => props.orderId, async () => {generation++; order.value=null;session.value=null;older.value=[];text.value='';pending.value=null;error.value=''; if(!loading) await load();}, {immediate:true});
onMounted(() => {timer=setInterval(()=>{if(props.active && !document.hidden) load();},3000);});
onUnmounted(()=>{generation++;clearInterval(timer);});
</script>
<template><section class="order-conversation">
  <header><div><h2>工单处理会话 <small>{{orderId?.slice(0,8).toUpperCase()}}</small></h2><p>{{statusLabel(order?.status)}} · {{session?.agent_session_id || '上下文采集后准备会话'}}</p></div><a :href="`#/orders/${orderId}?tab=analysis`">返回工单 ↗</a></header>
  <WorkflowControls v-if="order" :order="order" @changed="load" />
  <p v-if="error" class="notice" role="status">{{error}}</p>
  <div class="message-pane" ref="pane">
    <button v-if="messages[0]?.sequence > 1" @click="loadOlder" :disabled="loadingOlder">加载更早消息</button>
    <p v-if="!order?.context" class="empty">请先在工单中启动上下文采集，采集完成后可进入分析。</p>
    <div v-else-if="!messages.length" class="empty"><h3>上下文已就绪</h3><p>已绑定上下文 v{{order.context.version}}，开始分析时自动注入。Agent 将给出首版自愈草案。</p></div>
    <article v-for="m in messages" :key="m.sequence" :class="['message',m.role]"><div class="message-meta">{{({user:'你',assistant:'KubernetesAgent',system:'上下文',tool:'工具'})[m.role] || m.role}} · {{formatTime(m.created_at)}} <small v-if="m.run_id">Run {{m.run_id.slice(0,8)}}</small></div><div class="markdown" v-html="render(m.content)"></div></article>
    <div class="run-state" v-if="activeTurn">Agent 任务{{order.analysis_request.status === 'PENDING' ? '待提交／排队中' : '执行中'}}，可以离开页面后再返回。</div>
    <div v-if="session?.runs?.length" class="runs"><details><summary>最近运行记录（{{session.runs.length}}）</summary><p v-for="r in session.runs" :key="r.run_id">{{r.run_id.slice(0,8)}} · {{r.status}} · {{r.error_code || '上下文 v'+r.context_version}}</p></details></div>
    <div v-if="session?.command_plans?.length" class="plans"><h3>自愈草案与静态审查</h3><article v-for="plan in session.command_plans" :key="plan.id" class="plan"><strong>v{{plan.version}} · {{plan.current ? '当前分析' : '历史'}} · {{plan.accepted ? '静态通过' : '静态拒绝'}}</strong><pre>{{plan.payload.display_command || plan.payload.candidate?.display_command || JSON.stringify(plan.payload, null, 2)}}</pre><details><summary>候选详情与拒绝原因</summary><pre>{{JSON.stringify(plan.payload,null,2)}}</pre></details></article></div>
    <ValidationPanel v-if="order" :order="order" :plans="order.command_plans || []" @changed="load" />
    <ApprovalPanel v-if="order" :order="order" @changed="load" />
    <ExecutionPanel v-if="order" :order="order" @changed="load" />
  </div>
  <footer v-if="can('operator')"><button v-if="order?.status === 'CONTEXT_READY' && !activeTurn" @click="send('plan',true)" :disabled="sending">开始分析并生成首版草案</button>
    <p>讨论与新版草案保留在本工单会话中。生成草案不会自动提交后续校验。</p>
    <textarea v-model="text" :disabled="!canSend" :readonly="!!pending" rows="3" maxlength="8000" placeholder="继续分析，或输入“请再生成一版自愈草案”…" @keydown.enter="e => {if(!e.shiftKey && !e.isComposing && e.keyCode !== 229){e.preventDefault();if(canSend) send();}}" />
    <div class="send-actions"><span>Enter 发送 · Shift+Enter 换行</span><button @click="send('auto')" :disabled="!canSend || !text.trim()">{{pending ? '重试原消息' : '发送'}}</button><button @click="send('plan')" :disabled="!canSend || !text.trim() || !!pending">按当前要求生成新版草案</button></div>
  </footer>
</section></template>
<style scoped>
.order-conversation{display:flex;flex-direction:column;height:100%;min-width:0;min-height:0;overflow:hidden;padding:20px;box-sizing:border-box;gap:8px}.order-conversation header,.order-conversation footer{flex-shrink:0}.order-conversation header{display:flex;justify-content:space-between;gap:10px;align-items:center}h2{margin:0;font-size:18px}header p,footer p{font-size:12px;color:#6b7c74;margin:7px 0;overflow-wrap:anywhere}small{font-size:11px;color:#7b8e85}a{color:#187052;font-size:12px;white-space:nowrap}.message-pane{flex:1;overflow:auto;min-height:0;padding:8px 2px}.message{margin-bottom:16px;padding:16px;background:white;border:1px solid #e2e9e4;border-radius:10px;overflow-wrap:anywhere}.message.user{background:#eaf5ee;margin-left:8%}.message.system{background:#f1f4f2;font-size:12px}.message-meta{font-size:11px;color:#718478;margin-bottom:8px}.markdown{font-size:14px;line-height:1.7}.markdown :deep(pre),pre{overflow:auto;max-width:100%;background:#f1f4f3;padding:10px;border-radius:6px;font-size:12px}.markdown :deep(table){display:block;overflow:auto;max-width:100%}.markdown :deep(img){max-width:100%}.notice,.run-state{padding:10px;background:#edf4ee;color:#37624a;font-size:12px;overflow-wrap:anywhere}.empty{padding:30px;text-align:center;color:#6d8174;font-size:13px}button{border:1px solid #bed2c5;border-radius:6px;padding:8px 12px;background:white;color:#176143;cursor:pointer}button:disabled{opacity:.5;cursor:default}textarea{display:block;box-sizing:border-box;width:100%;padding:12px;border:1px solid #c9d8ce;border-radius:8px;resize:vertical;max-height:180px;font:inherit;font-size:13px}.send-actions{display:flex;gap:8px;align-items:center;margin-top:8px;flex-wrap:wrap}.send-actions span{font-size:11px;color:#849489;margin-right:auto}.plan{padding:12px;background:#f3f7f4;border-radius:8px;margin-bottom:8px;font-size:12px}.plans h3{font-size:14px}.runs{font-size:11px;color:#738779;padding:10px}@media(max-width:600px){.order-conversation{padding:12px}header{flex-wrap:wrap}.send-actions span{width:100%}}
</style>
