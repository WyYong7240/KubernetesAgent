<script setup>
import { ref, watch, onUnmounted } from 'vue';
import { controlRequest } from '../api';
import { formatTime } from '../workOrders';
const props=defineProps({order:Object,orderId:String});
const emit=defineEmits(['changed']);
const data=ref(null),error=ref(''),reason=ref(''),busy=ref(false),pending=ref(null);
const recoveryReview=ref(null),recoveryReason=ref(''),evidenceReference=ref('');
const labels={QUEUED:'等待执行',PRECHECK:'复核执行条件',SUBMITTING:'正在提交变更',APPLIED:'变更已应用，等待健康验证',UNKNOWN:'执行结果未知，等待对账',ESCALATED:'证据不足，已转人工',REJECTED:'执行已拒绝',CANCELED:'提交前已取消'};
function runLabel(run){
  if(run.status==='APPLIED' && run.verification){
    if(run.verification.status==='COMPLETE'){
      if(props.order?.status==='RESOLVED' && run.verification.result?.business_health==='healthy')return '健康验证通过，故障已恢复';
      if(props.order?.status==='ROLLED_BACK')return '补偿已完成，业务健康见验证结果';
      return '健康验证已结束，结果见下方';
    }
    if(run.verification.status==='ESCALATED')return '健康验证未通过，已转人工';
    if(run.verification.status==='ROLLBACK_OBSERVING')return '补偿已应用，等待健康验证';
  }
  return labels[run.status]||run.status;
}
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
watch(()=>`${id()}:${props.order?.control_revision}`,()=>{generation++;data.value=null;pending.value=null;recoveryReview.value=null;recoveryReason.value='';evidenceReference.value='';error.value='';reason.value='';clearInterval(timer);load();timer=setInterval(load,5000);},{immediate:true});
onUnmounted(()=>{generation++;clearInterval(timer);});
async function review(run){
  busy.value=true;error.value='';const selected=id();
  try{const observed=await controlRequest(`/work-orders/${selected}/executions/${run.id}/recovery-observation`);if(selected===id())recoveryReview.value={run:run.id,observed,revision:data.value.control_revision};}
  catch(e){error.value=e.message;}finally{busy.value=false;}
}
async function release(run){
  if(!recoveryReason.value.trim()||!evidenceReference.value.trim()||recoveryReview.value?.run!==run.id)return;
  busy.value=true;error.value='';const selected=id(),reviewed=recoveryReview.value;
  try{await controlRequest(`/work-orders/${selected}/executions/${run.id}/release`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({request_id:crypto.randomUUID(),control_revision:reviewed.revision,expected_uid:reviewed.observed.uid,expected_resource_version:reviewed.observed.resource_version,reason:recoveryReason.value.trim(),evidence_reference:evidenceReference.value.trim()})});recoveryReview.value=null;await load();emit('changed');}
  catch(e){error.value=e.message;}finally{busy.value=false;}
}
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
      <strong>{{runLabel(run)}}</strong><p>{{run.target}} · {{formatTime(run.created_at)}}</p>
      <p v-if="run.error_code">停止原因：{{run.error_code}}</p>
      <section v-if="run.verification" aria-label="健康验证">
        <strong>健康验证：{{run.verification.status}}</strong>
        <p>观察开始 {{formatTime(run.verification.started_at)}} · 截止 {{formatTime(run.verification.deadline)}} · 补偿次数 {{run.verification.compensation_attempts}}</p>
        <pre>{{JSON.stringify(run.verification.result,null,2)}}</pre>
        <details><summary>执行前健康基线</summary><pre>{{JSON.stringify(run.verification.baseline,null,2)}}</pre></details>
        <details v-if="run.verification.compensation_attempts"><summary>补偿证据（业务健康单独判定）</summary><pre>{{JSON.stringify(run.verification.recovery,null,2)}}</pre></details>
      </section>
      <section v-if="run.active && ['ESCALATED','ROLLED_BACK','RESOLVED'].includes(props.order?.status)" aria-label="人工恢复">
        <p>人工核对实际变更和审计后可释放目标互斥；释放不会将故障标记为已恢复。需要可信 operator 身份。</p>
        <button @click="review(run)" :disabled="busy">读取当前目标供核对</button>
        <template v-if="recoveryReview?.run===run.id">
          <pre>{{JSON.stringify(recoveryReview.observed,null,2)}}</pre>
          <label>处置说明<input v-model="recoveryReason" maxlength="1000" /></label>
          <label>审计或处置证据引用<input v-model="evidenceReference" maxlength="500" /></label>
          <button @click="release(run)" :disabled="busy || !recoveryReason.trim() || !evidenceReference.trim()">记录人工处置并释放互斥</button>
        </template>
      </section>
      <p v-if="['UNKNOWN','ESCALATED'].includes(run.status)">不要重复提交。目标执行互斥保留，需核对实际状态和审计证据。</p>
      <ol><li v-for="(event,index) in run.events" :key="index">{{formatTime(event.created_at)}} · {{labels[event.action]||event.action}}<details><summary>执行证据</summary><pre>{{JSON.stringify(event.payload,null,2)}}</pre></details></li></ol>
    </article>
  </section>
</template>
<style scoped>
.execution-panel{margin:12px 0;padding:16px;border:1px solid #cbded6;border-radius:10px;font-size:13px;overflow-wrap:anywhere}header{display:flex;justify-content:space-between}article{padding:12px;margin-top:12px;border:1px solid #dae5df;border-radius:8px}p,li{line-height:1.6}button,input{padding:8px;margin:6px;border:1px solid #aec8ba;border-radius:5px}button:disabled{opacity:.5}pre{max-height:350px;overflow:auto;white-space:pre-wrap}[role=alert]{color:#aa3030}
</style>
