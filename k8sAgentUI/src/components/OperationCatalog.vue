<script setup>
import { ref, computed, onMounted, watch } from 'vue';
import { controlRequest } from '../api';
import { can } from '../auth';
const data = ref(null), draft = ref(null), error = ref(''), busy = ref(false), preview = ref(null);
const text = computed(() => JSON.stringify(draft.value, null, 2));
const unchanged = computed(() => preview.value?.source === text.value);
watch(text, () => { preview.value = null; });
async function load() {
  busy.value = true; error.value = '';
  try { data.value = await controlRequest('/operations'); draft.value = data.value.policy_draft; preview.value = null; }
  catch(e) { error.value = e.message; }
  finally { busy.value = false; }
}
async function validate() {
  busy.value = true; error.value = ''; preview.value = null;
  const source = text.value;
  try {
    const result = await controlRequest('/operation-policy/preview', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({policy_text:source})});
    if (source === text.value) preview.value = { ...result, source };
  } catch(e) { error.value = e.message; }
  finally { busy.value = false; }
}
function exportDraft() {
  if (!unchanged.value) return;
  const url = URL.createObjectURL(new Blob([JSON.stringify(preview.value.policy, null, 2)+'\n'], {type:'application/json'}));
  const a = document.createElement('a'); a.href = url; a.download = 'operation-policy.json'; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function setArray(field, event) { draft.value[field] = event.target.value.split(',').map(s => s.trim()).filter(Boolean); }
onMounted(load);
</script>
<template>
  <main class="operation-catalog">
    <header><div><h1>修复动作</h1><p>查看已注册能力，准备部署策略。{{data?.execution_enabled ? '受控执行已配置，仍需逐项校验和人工审批。' : '当前实际执行关闭。'}}</p></div><button @click="load" :disabled="busy">重新加载</button></header>
    <p v-if="error" role="alert">{{error}}</p>
    <template v-if="data">
      <p>策略 {{data.policy_version}} · 注册表 {{data.registry_version}}</p>
      <p>当前用户可验证范围：{{data.validation_scope.cluster || '未配置允许集群'}} / {{data.validation_scope.namespaces.join(', ') || '无允许 namespace'}}</p>
      <div class="cards">
        <article v-for="op in data.items" :key="op.operation_id">
          <h2>{{op.title}} <small>{{op.version}}</small></h2>
          <code>{{op.operation_id}}</code>
          <p>{{op.enabled ? '策略已启用' : '策略已禁用'}} · 最低风险 {{op.risk_floor}} · {{op.validation_available_in_scope ? '存在允许的验证范围' : '当前无可验证范围'}}</p>
          <p>恢复方式：{{['conditional_compensation','conditional_resource_compensation'].includes(op.recovery) ? '有条件补偿，需明确授权与实时检查' : '失败升级人工，不支持通用撤销'}}</p>
          <p>最低健康观察窗口：{{op.min_verification_window_seconds}} 秒</p>
          <p v-if="op.subcommand === 'scale'">副本上限 {{op.limits.max_replicas}}，单次增加上限 {{op.limits.max_increment}}</p>
          <p v-if="op.subcommand === 'resources'">单容器 requests 上限 {{op.limits.max_requests_cpu}}m / {{op.limits.max_requests_memory}}Mi，limits 上限 {{op.limits.max_limits_cpu}}m / {{op.limits.max_limits_memory}}Mi；需完整快照与有界补偿。</p>
          <p v-if="op.subcommand === 'rollback'">只接受本系统持续健康验证通过、同一目标 UID、其他模板兼容的固定 digest 镜像。回退失败升级人工。</p>
          <details><summary>允许差异与所需事实</summary><pre>{{JSON.stringify({allowed_paths:op.allowed_paths, required_facts:op.required_facts}, null, 2)}}</pre></details>
        </article>
      </div>
      <section v-if="can('admin') && draft">
        <h2>部署策略草稿</h2>
        <p>编辑后先校验再导出。导出文件需由部署流程审查并配置 OPERATION_POLICY_FILE 后重启相关服务；本页不会更改运行策略。策略变更会使旧验证绑定失效。</p>
        <fieldset :disabled="busy">
          <label>策略版本<input v-model="draft.policy_version" maxlength="128" /></label>
          <label>集群标识（逗号分隔）<input :value="draft.cluster_ids.join(', ')" @input="setArray('cluster_ids', $event)" /></label>
          <label>Namespace（逗号分隔，空值拒绝全部）<input :value="draft.namespaces.join(', ')" @input="setArray('namespaces', $event)" /></label>
          <label class="toggle"><input type="checkbox" v-model="draft.scale_up.enabled" />启用 Deployment 扩容验证</label>
          <label>最大副本数<input type="number" min="1" max="50" v-model.number="draft.scale_up.max_replicas" /></label>
          <label>单次最大增加副本<input type="number" min="1" max="5" v-model.number="draft.scale_up.max_increment" /></label>
          <label class="toggle"><input type="checkbox" v-model="draft.restart.enabled" />启用 Deployment 重启验证</label>
          <label class="toggle"><input type="checkbox" v-model="draft.resources.enabled" />启用容器 CPU/内存调整验证</label>
          <label>requests CPU 上限（m）<input type="number" min="10" max="250" v-model.number="draft.resources.max_requests_cpu" /></label>
          <label>requests 内存上限（Mi）<input type="number" min="16" max="128" v-model.number="draft.resources.max_requests_memory" /></label>
          <label>limits CPU 上限（m）<input type="number" min="10" max="500" v-model.number="draft.resources.max_limits_cpu" /></label>
          <label>limits 内存上限（Mi）<input type="number" min="16" max="256" v-model.number="draft.resources.max_limits_memory" /></label>
          <label class="toggle"><input type="checkbox" v-model="draft.rollback.enabled" />启用已验证 Revision 镜像回退验证</label>
        </fieldset>
        <div class="actions"><button @click="validate" :disabled="busy">校验草稿</button><button @click="exportDraft" :disabled="busy || !unchanged">导出已校验 JSON</button></div>
        <p v-if="unchanged" role="status">格式校验通过，未应用。与当前部署限制相交后的验证范围：{{preview.validation_scope.cluster || '无集群'}} / {{preview.validation_scope.namespaces.join(', ') || '无 namespace'}}。</p>
        <details><summary>策略 JSON 草稿</summary><pre>{{text}}</pre></details>
      </section>
      <section><h2>如何增加新动作</h2><p>先实现参数契约、前置检查、允许差异、沙箱与 dry-run、健康判据和恢复方式，通过测试后注册并发布代码；随后才能在策略中启用。新增动作不会自动获得实际执行权限。</p></section>
    </template>
  </main>
</template>
<style scoped>
.operation-catalog{padding:28px;overflow:auto;height:100%;color:#203b30}header{display:flex;justify-content:space-between;gap:16px;align-items:center}h1{font-size:23px}h2{font-size:17px}p{line-height:1.7;color:#536b60}small{font-size:12px;color:#65776e}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:16px}article,section{background:white;border:1px solid #d7e2db;border-radius:10px;padding:20px;margin:16px 0}fieldset{border:0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:15px}label{display:grid;gap:8px;font-size:13px}.toggle{display:flex;align-items:center}input{padding:9px;border:1px solid #c8d7ce;border-radius:6px;min-width:0}.actions{display:flex;gap:12px;margin:18px 0}button{padding:9px 14px;border:1px solid #bcd2c4;background:#f4faf6;border-radius:6px;color:#215e40;cursor:pointer}button:disabled{opacity:.5;cursor:default}pre{overflow:auto;max-height:360px;max-width:100%;font-size:12px}code{overflow-wrap:anywhere}[role=alert]{color:#a22f31}@media(max-width:600px){.operation-catalog{padding:16px}header{align-items:flex-start}}
</style>
