<script setup>
import { ref, watch, onUnmounted } from 'vue';
import { controlRequest } from '../api';
import { can } from '../auth';
import { statusLabel } from '../workOrders';
const props = defineProps({ orderId: String });
const emit = defineEmits(['changed']);
const rollout = ref(null), advice = ref(null), error = ref(''), busy = ref(false);
const revisions = ref(null);
const orderIds = ref(''), batchSize = ref(1), concurrency = ref(1), reason = ref('');
let timer, generation = 0, pending = null;
const labels = {RUNNING:'分批进行中', PAUSED:'已人工暂停', BLOCKED:'成员异常，后续批次已阻止', COMPLETE:'全部健康通过'};
const evidenceReasons = {resource_history_missing:'缺少容器历史指标', resource_history_stale_or_short:'观测已过期或窗口不足30分钟',
  resource_history_incomplete:'采样缺失或不连续', resource_history_pod_coverage_incomplete:'未覆盖全部目标 Pod',
  ambiguous_container_series:'容器指标来源不唯一', target_pod_membership_incomplete:'目标 Pod 归属或列表不完整',
  resource_configuration_missing:'缺少容器资源配置', unsupported_resource_quantity:'资源配置单位无法可靠解析',
  resource_usage_outside_advice_bounds:'使用量超出建议范围', deployment_snapshot_required:'需要 Deployment 快照',
  resource_history_clock_invalid:'观测时间缺少可靠时区', resource_history_invalid:'观测数据格式无效'};
const explainEvidence = value => evidenceReasons[value] || '观测或配置不完整，需重新采集核对';
async function load() {
  const selected = props.orderId, g = generation;
  if (!selected) return;
  try {
    const [batch, resources, history] = await Promise.all([
      controlRequest(`/work-orders/${selected}/rollout`),
      controlRequest(`/work-orders/${selected}/resource-advice`),
      controlRequest(`/work-orders/${selected}/verified-revisions`),
    ]);
    if (selected === props.orderId && g === generation) { rollout.value = batch.rollout; advice.value = resources; revisions.value = history; }
  } catch (e) { if (g === generation) error.value = e.message; }
}
async function create() {
  if (busy.value || !reason.value.trim()) return;
  const selected = props.orderId;
  const ids = [selected, ...orderIds.value.split(/[\s,，]+/).filter(Boolean)];
  const body = {order_ids:[...new Set(ids)], batch_size:batchSize.value, max_concurrent:concurrency.value, reason:reason.value.trim()};
  // Preserve the exact request after a transport failure; input changes create a new request.
  if (!pending || pending.input !== JSON.stringify(body)) pending = {input:JSON.stringify(body), body:{request_id:crypto.randomUUID(), ...body}};
  busy.value = true; error.value = '';
  try {
    await controlRequest(`/work-orders/${selected}/rollout`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(pending.body)});
    if (selected === props.orderId) { pending = null; await load(); emit('changed'); }
  } catch (e) { if (selected === props.orderId) error.value = e.message; }
  finally { busy.value = false; }
}
async function control(action) {
  if (busy.value || !reason.value.trim()) return;
  const selected = props.orderId;
  busy.value = true; error.value = '';
  try {
    await controlRequest(`/work-orders/${selected}/rollout/control`, {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action, revision:rollout.value.revision, reason:reason.value.trim()})});
    if (selected === props.orderId) { await load(); emit('changed'); }
  } catch (e) { if (selected === props.orderId) error.value = e.message; }
  finally { busy.value = false; }
}
watch(() => props.orderId, () => {
  generation++; clearInterval(timer); rollout.value = null; advice.value = null; revisions.value = null; error.value = ''; reason.value = ''; orderIds.value = ''; pending = null;
  load(); timer = setInterval(load, 10000);
}, {immediate:true});
onUnmounted(() => { generation++; clearInterval(timer); });
</script>
<template>
  <section class="rollout-panel" aria-label="服务分批与资源建议">
    <header><strong>服务分批与资源建议</strong><button @click="load" :disabled="busy">刷新</button></header>
    <p v-if="error" role="alert">{{error}}</p>
    <p>按服务分批；上一批全部健康通过才推进下一批。每张工单仍需单独审批和启动；自动控制仅在人工批准后继续。暂停阻止新启动，已提交执行继续对账和处置。</p>
    <template v-if="rollout">
      <strong>{{labels[rollout.status] || rollout.status}}</strong>
      <p>每批 {{rollout.batch_size}} 项 · 最大并发 {{rollout.max_concurrent}} · 版本 {{rollout.revision}}</p>
      <ol><li v-for="item in rollout.items" :key="item.order_id">
        第 {{item.batch + 1}} 批 · <a :href="`#/orders/${item.order_id}`">{{rollout.targets[item.position].name}}</a>
        · {{item.healthy ? '健康通过' : item.failed ? '异常，已阻止后续批次' : item.order_status === 'PENDING_APPROVAL' ? '待启动（需有效审批）' : statusLabel(item.order_status)}}
      </li></ol>
      <label v-if="can('operator')">操作原因<input v-model="reason" maxlength="1000" /></label>
      <button v-if="can('operator') && rollout.status === 'RUNNING'" @click="control('pause')" :disabled="busy || !reason.trim()">暂停新启动</button>
      <button v-if="can('operator') && rollout.status === 'PAUSED'" @click="control('resume')" :disabled="busy || !reason.trim()">恢复分批</button>
    </template>
    <details v-else-if="can('operator')">
      <summary>建立服务分批计划</summary>
      <p>当前工单为第一项，按下方输入顺序加入其他工单。所有成员须已获有效批准且尚未执行，目标服务须不同。</p>
      <label>其他工单 ID（逗号或换行分隔）<textarea v-model="orderIds" rows="3" /></label>
      <label>每批项数<input v-model.number="batchSize" type="number" min="1" max="10" /></label>
      <label>最大并发<input v-model.number="concurrency" type="number" min="1" :max="batchSize" /></label>
      <label>建立原因<input v-model="reason" maxlength="1000" /></label>
      <button @click="create" :disabled="busy || !reason.trim()">建立分批计划</button>
    </details>
    <section v-if="advice" aria-label="资源建议">
      <h4>CPU / 内存建议（人工审阅）</h4>
      <p v-if="advice.status === 'insufficient_evidence'">证据不足，无法给出完整数值建议：{{advice.reason ? explainEvidence(advice.reason) : '部分容器缺少有效观测'}}。可在允许刷新上下文的阶段重新采集。</p>
      <p>来源：上下文版本 {{advice.context?.version || '无'}} · {{advice.version}}</p>
      <p>{{advice.method}}</p>
      <article v-for="item in advice.items" :key="item.container">
        <strong>{{item.container}}</strong><p v-if="item.reason">证据不足：{{explainEvidence(item.reason)}}</p>
        <table v-if="item.proposed"><thead><tr><th>字段</th><th>当前</th><th>建议</th></tr></thead><tbody>
          <template v-for="group in ['requests','limits']" :key="group"><tr v-for="resource in ['cpu','memory']" :key="resource">
            <td>{{group}}.{{resource}}</td><td>{{item.current?.[group]?.[resource] || '未设置'}}</td><td>{{item.proposed[group][resource]}}</td>
          </tr></template>
        </tbody></table>
        <details v-if="item.evidence"><summary>观测依据</summary><pre>{{JSON.stringify(item.evidence,null,2)}}</pre></details>
      </article>
      <p v-for="notice in advice.limitations" :key="notice">{{notice}}</p>
    </section>
    <section v-if="revisions" aria-label="已验证版本">
      <h4>已验证 Revision 镜像回退</h4>
      <p>{{revisions.notice || '尚无本系统持续健康验证通过的固定 digest 镜像版本，暂不能生成回退计划。'}}</p>
      <p v-if="!revisions.items.length">暂无可选历史版本。先完成健康基线验证，再对后续版本进行回退验收。</p>
      <article v-for="version in revisions.items" :key="version.verification_id">
        <strong>Revision {{version.revision}}</strong><p>验证时间 {{version.verified_at}} · 验证记录 {{version.verification_id}}</p>
        <pre>{{JSON.stringify(version.images,null,2)}}</pre>
      </article>
      <p>回退只恢复镜像；其他模板字段需兼容。计划仍需经过静态校验、dry-run 和人工审批，执行后重新观察至少300秒业务健康。</p>
    </section>
  </section>
</template>
<style scoped>
.rollout-panel{margin:12px 0;padding:16px;border:1px solid #cbded6;border-radius:10px;font-size:13px;overflow-wrap:anywhere}header{display:flex;justify-content:space-between}p,li{line-height:1.6}label{display:block}button,input,textarea{padding:8px;margin:6px;border:1px solid #aec8ba;border-radius:5px}textarea{display:block;width:90%}button:disabled{opacity:.5}table{border-collapse:collapse;width:100%;margin:8px 0}th,td{text-align:left;border-bottom:1px solid #dae5df;padding:6px}pre{max-height:220px;overflow:auto;white-space:pre-wrap}[role=alert]{color:#aa3030}
</style>
