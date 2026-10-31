<script setup>
import { ref, watch, onUnmounted } from 'vue';
import { controlRequest } from '../api';
import { formatTime } from '../workOrders';
const props=defineProps({order:Object,orderId:String});
const emit=defineEmits(['changed']);
const data=ref(null),error=ref(''),reason=ref(''),busy=ref(false),pending=ref(null);
const labels={QUEUED:'等待执行',PRECHECK:'复核执行条件',SUBMITTING:'正在提交变更',APPLIED:'变更已应用，等待健康验证',UNKNOWN:'执行结果未知，等待对账',ESCALATED:'证据不足，已转人工',REJECTED:'执行已拒绝',CANCELED:'提交前已取消'};
const id=()=>props.orderId||props.order?.id;
let timer,generation=0,loading=false;
async function load(){
  if(!id()||loading)return;
  const selected=id(),g=generation;loading=true;
  try{const result=await controlRequest(`/work-orders/${selected}/executions`);if(selected===id()&&g===generation)data.value=result;}
  catch(e){if(selected===id()&&g===generation)error.value=e.message;}
  finally{loading=false;}
}
async function start(candidate){
  if(busy.value||!reason.value.trim()){error.value='请填写执行原因';return;}
  const selected=id();
  if(!pending.value)pending.value={approval:candidate.approval_id,body:{request_id:crypto.randomUUID(),control_revision:data.value.control_revision,approval_binding_hash:candidate.approval_binding_hash,reason:reason.value.trim()}};
  busy.value=true;error.value='';
  try{await controlRequest(`/work-orders/${selected}/approvals/${pending.value.approval}/execute`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(pending.value.body)});if(selected===id()){pending.value=null;reason.value='';}}
  catch(e){if(selected===id()){error.value=e.message;if(e.status&&e.status<500)pending.value=null;}}
  finally{busy.value=false;await load();emit('changed');}
}
watch(()=>`${id()}:${props.order?.control_revision}`,()=>{generation++;data.value=null;pending.value=null;error.value='';reason.value='';clearInterval(timer);load();timer=setInterval(load,5000);},{immediate:true});
onUnmounted(()=>{generation++;clearInterval(timer);});
</script>
<template>
  <section class="execution-panel" aria-label="受控执行">
    <header><strong>受控执行</strong><button @click="load" :disabled="busy">刷新</button></header>
    <p>仅对显式启用的隔离测试目标执行已审批动作。API 成功后进入健康验证，尚不表示故障已修复。</p>
    <p v-if="error" role="alert">{{error}}</p>
    <p v-if="data?.stop_reason">{{data.stop_reason}}</p>
    <label v-if="data?.start_candidates.length">执行原因<input v-model="reason" maxlength="1000" :disabled="busy" /></label>
    <button v-for="candidate in data?.start_candidates" :key="candidate.approval_id" @click="start(candidate)" :disabled="busy">执行已审批方案</button>
    <article v-for="run in data?.items" :key="run.id">
      <strong>{{labels[run.status]||run.status}}</strong><p>{{run.target}} · {{formatTime(run.created_at)}}</p>
      <p v-if="run.error_code">停止原因：{{run.error_code}}</p>
      <p v-if="['UNKNOWN','ESCALATED'].includes(run.status)">不要重复提交。目标执行互斥保留，需核对实际状态和审计证据。</p>
      <ol><li v-for="(event,index) in run.events" :key="index">{{formatTime(event.created_at)}} · {{labels[event.action]||event.action}}<details><summary>执行证据</summary><pre>{{JSON.stringify(event.payload,null,2)}}</pre></details></li></ol>
    </article>
  </section>
</template>
<style scoped>
.execution-panel{margin:12px 0;padding:16px;border:1px solid #cbded6;border-radius:10px;font-size:13px;overflow-wrap:anywhere}header{display:flex;justify-content:space-between}article{padding:12px;margin-top:12px;border:1px solid #dae5df;border-radius:8px}p,li{line-height:1.6}button,input{padding:8px;margin:6px;border:1px solid #aec8ba;border-radius:5px}button:disabled{opacity:.5}pre{max-height:350px;overflow:auto;white-space:pre-wrap}[role=alert]{color:#aa3030}
</style>
