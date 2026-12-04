<script setup>
import { auth, can } from "../auth";
import WorkflowControls from "./WorkflowControls.vue";
import ValidationPanel from "./ValidationPanel.vue";
import ApprovalPanel from "./ApprovalPanel.vue";
import ExecutionPanel from "./ExecutionPanel.vue";
import RolloutPanel from "./RolloutPanel.vue";
import WorkflowSettings from "./WorkflowSettings.vue";
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from "vue";
import AppIcon from "./AppIcon.vue";
import { controlRequest } from "../api";
import {
  statuses,
  modes,
  actions,
  auditLabels,
  statusLabel,
  statusTone,
  formatTime,
  shortId,
} from "../workOrders";

const props = defineProps({ active: Boolean });
const emit = defineEmits(["select"]);
const items = ref([]);
const total = ref(0);
const page = ref(1);
const pageSize = 12;
const statusFilter = ref("");
const sourceFilter = ref("");
const appliedSource = ref("");
const loading = ref(true);
const refreshing = ref(false);
const listError = ref("");
const detailError = ref("");
const detailLoading = ref(false);
const detail = ref(null);
const selectedId = ref("");
function tabFromHash() {
  const match = location.hash.match(/[?&]tab=(overview|context|analysis|events|audit)/);
  return match ? match[1] : "overview";
}
const tab = ref(tabFromHash());
const autoRefresh = ref(true);
const lastRefresh = ref(null);
const notice = ref("");
const sessionView = ref(null);
const sessionLoading = ref(false);
const sessionError = ref("");
const noticeError = ref(false);
const modal = ref(null);
const reason = ref("");
const actor = computed(() => auth.user?.user_id || "");
const submitting = ref(false);
const actionError = ref("");
const actionUncertain = ref(false);
const dialog = ref(null);
let previousFocus;
let listController;
let detailController;
let timer;
let disposed = false;

const pages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));
const event = computed(() => detail.value?.root_cause_events?.[0]);
const payload = computed(() => event.value?.payload || {});
const scope = computed(() => payload.value.scope || {});
const audits = computed(() =>
  [...(detail.value?.audit_events || [])].reverse(),
);
const humanActions = computed(() => detail.value?.allowed_actions || []);
const rootCause = computed(() => payload.value.root_cause || {});
const context = computed(() => detail.value?.context || null);
const handover = computed(() => detail.value?.analysis_request || null);
const diagnosis = computed(() => handover.value?.result || null);
const contextPayload = computed(() => context.value?.payload || {});
const contextPods = computed(
  () => contextPayload.value.pods || { count: 0, items: [] },
);
const contextEvents = computed(
  () => contextPayload.value.events || { count: 0, items: [] },
);
const contextLogs = computed(() => contextPayload.value.logs || []);
const contextMetrics = computed(
  () => contextPayload.value.metrics || { queries: [] },
);
const contextEvidence = computed(() => context.value?.evidence || []);
const contextErrors = computed(() => context.value?.errors || []);
const missingSources = computed(() => contextPayload.value.missing || []);
const tabIcons = {
  overview: "layers",
  context: "activity",
  analysis: "chat",
  events: "file",
  audit: "clock",
};
function handoverLabel(status) {
  return (
    {
      PENDING: "待提交",
      SUBMITTED: "分析中",
      CONFIRMED: "已导入",
      FAILED: "失败",
      CANCELED: "已取消",
    }[status] || status
  );
}
function completenessLabel(value) {
  return value === "complete" ? "证据完整" : "部分证据";
}
function evidenceLabel(status) {
  return (
    { ok: "成功", empty: "无数据", error: "失败", skipped: "跳过" }[status] ||
    status
  );
}

function updateHash(id) {
  if (!props.active) return;
  const hash = id ? `#/orders/${id}` : "#/orders";
  if (location.hash !== hash) history.pushState(null, "", hash);
}

function selectOrder(id, fromHash = false) {
  if (selectedId.value === id) return;
  selectedId.value = id;
  emit("select", id);
  tab.value = tabFromHash();
  detail.value = null;
  detailError.value = "";
  sessionView.value = null;
  sessionError.value = "";
  if (!fromHash) updateHash(id);
  if (id) loadDetail();
  else {
    detailController?.abort();
    detailLoading.value = false;
  }
}

function syncHash() {
  if (!props.active) return;
  const match = location.hash.split("?")[0].match(/^#\/orders\/([^/]+)$/);
  if (match) {
    if (
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
        match[1].split("?")[0],
      )
    )
      selectOrder(match[1], true);
    else {
      selectOrder("", true);
      detailError.value = "工单地址无效，请从列表选择工单。";
    }
  } else if (location.hash === "#/orders") selectOrder("", true);
}

async function loadList(quiet = false) {
  listController?.abort();
  const controller = new AbortController();
  listController = controller;
  if (!quiet) loading.value = true;
  refreshing.value = true;
  const query = new URLSearchParams({
    page: String(page.value),
    page_size: String(pageSize),
  });
  if (statusFilter.value) query.set("status", statusFilter.value);
  if (appliedSource.value) query.set("source", appliedSource.value);
  try {
    const result = await controlRequest(`/work-orders/search?${query}`, {
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
    });
    if (disposed || controller !== listController) return;
    items.value = result.items;
    total.value = result.total;
    listError.value = "";
    lastRefresh.value = new Date().toISOString();
    if (page.value > pages.value) {
      page.value = pages.value;
      return loadList(quiet);
    }
  } catch (error) {
    if (error.name !== "AbortError" && controller === listController)
      listError.value = error.message;
  } finally {
    if (controller === listController) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

async function loadDetail(quiet = false) {
  if (!selectedId.value) return;
  detailController?.abort();
  const controller = new AbortController();
  detailController = controller;
  const id = selectedId.value;
  if (!quiet) detailLoading.value = true;
  try {
    const result = await controlRequest(`/work-orders/${id}`, {
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
    });
    if (disposed || controller !== detailController || selectedId.value !== id)
      return;
    detail.value = result;
    detailError.value = "";
    if (tab.value === "analysis") loadSession();
  } catch (error) {
    if (error.name !== "AbortError" && controller === detailController) {
      detailError.value = error.message;
      if (error.status === 404) detail.value = null;
    }
  } finally {
    if (controller === detailController) detailLoading.value = false;
  }
}

async function refresh(quiet = false) {
  if (submitting.value) return;
  await Promise.all([loadList(quiet), loadDetail(quiet)]);
}
function filterChanged() {
  page.value = 1;
  loadList();
}
function applySource() {
  appliedSource.value = sourceFilter.value.trim().toLowerCase();
  filterChanged();
}
function clearFilters() {
  sourceFilter.value = "";
  appliedSource.value = "";
  statusFilter.value = "";
  filterChanged();
}
function goPage(value) {
  page.value = value;
  loadList();
}

async function openAction(action) {
  previousFocus = document.activeElement;
  modal.value = {
    action,
    id: detail.value.id,
    title: rootCause.value.summary || `工单 ${shortId(detail.value.id)}`,
  };
  reason.value = "";
  actionError.value = "";
  actionUncertain.value = false;
  await nextTick();
  dialog.value?.showModal();
  dialog.value?.querySelector("textarea")?.focus();
}
function closeAction() {
  if (submitting.value) return;
  dialog.value?.close();
  modal.value = null;
  previousFocus?.focus();
}
async function submitAction() {
  if (
    submitting.value ||
    actionUncertain.value ||
    !reason.value.trim() ||
    !actor.value.trim() ||
    !modal.value
  )
    return;
  submitting.value = true;
  actionError.value = "";
  const pending = { ...modal.value };
  // Invalidate earlier GETs so a late polling response cannot replace action results.
  listController?.abort();
  detailController?.abort();
  try {
    await controlRequest(`/work-orders/${pending.id}/${pending.action}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(pending.action === "analyze" ? {request_id:crypto.randomUUID(), message:"基于已采集上下文分析故障，并生成首版自愈草案。",kind:"plan"} : { reason: reason.value.trim() }),
    });
    notice.value = `${actions[pending.action]}已提交，处理记录已更新。`;
    noticeError.value = false;
    submitting.value = false;
    closeAction();
    await refresh(true);
  } catch (error) {
    actionUncertain.value = !error.status || error.status >= 500;
    actionError.value = actionUncertain.value
      ? "连接中断，操作结果尚未确认。请先关闭窗口并刷新工单，确认状态后再操作。"
      : error.message;
    // A conflict never retries the mutation; refresh the displayed business state.
    if (error.status === 409)
      await Promise.all([loadList(true), loadDetail(true)]);
  } finally {
    submitting.value = false;
  }
}
function selectTab(value) {
  tab.value = value;
  const orderId = selectedId.value;
  const base = orderId ? `#/orders/${orderId}` : "#/orders";
  history.replaceState(null, "", `${base}?tab=${value}`);
  if (value === "analysis") loadSession();
}

async function loadSession(force = false) {
  const id = detail.value?.id;
  const bound = handover.value?.agent_session_id;
  if (!id || !bound) return;
  if (sessionView.value && !force) return;
  sessionLoading.value = true;
  sessionError.value = "";
  try {
    const view = await controlRequest(`/work-orders/${id}/session`);
    if (selectedId.value === id) sessionView.value = view;
  } catch (error) {
    if (selectedId.value === id) sessionError.value = error.message;
  } finally {
    sessionLoading.value = false;
  }
}

async function copyId() {
  try {
    await navigator.clipboard.writeText(selectedId.value);
    notice.value = "工单 ID 已复制。";
    noticeError.value = false;
  } catch {
    notice.value = "复制失败，可在工单信息中选择并复制完整 ID。";
    noticeError.value = true;
  }
}

watch(statusFilter, filterChanged);
watch(tab, (value) => {
  if (value === "analysis") loadSession();
});
watch(
  () => handover.value?.status,
  (value, previous) => {
    if (value && value !== previous) loadSession(true);
  },
);
watch(
  () => props.active,
  (active) => {
    if (active) {
      syncHash();
      refresh(true);
    }
  },
);
onMounted(() => {
  syncHash();
  loadList();
  window.addEventListener("hashchange", syncHash);
  window.addEventListener("popstate", syncHash);
  timer = setInterval(() => {
    if (
      props.active &&
      autoRefresh.value &&
      !document.hidden &&
      !modal.value &&
      !refreshing.value &&
      !detailLoading.value
    )
      refresh(true);
  }, 5000);
});
onUnmounted(() => {
  disposed = true;
  clearInterval(timer);
  listController?.abort();
  detailController?.abort();
  window.removeEventListener("hashchange", syncHash);
  window.removeEventListener("popstate", syncHash);
});
</script>

<template>
  <main class="workbench" :class="{ 'has-selection': selectedId }">
    <WorkflowSettings v-if="can('admin')" />
    <header class="page-heading">
      <div>
        <div class="eyebrow">INCIDENT MANAGEMENT</div>
        <h1>故障工单<span class="heading-dot">.</span></h1>
        <p>从根因事件开始，追踪每一次处理与决策。</p>
      </div>
      <div class="heading-controls">
        <label class="poll-control"
          ><input type="checkbox" v-model="autoRefresh" /><span
            class="toggle-track"
          ></span
          >自动刷新</label
        ><button
          class="btn btn-white"
          @click="refresh()"
          :disabled="refreshing || submitting"
        >
          <AppIcon
            name="refresh"
            :size="15"
            :class="{ spinning: refreshing }"
          />刷新
        </button>
      </div>
    </header>

    <div class="capability-bar">
      <span
        ><i class="cap-dot ready"></i>事件接入<span class="cap-value"
          >已可用</span
        ></span
      ><span
        ><i class="cap-dot ready"></i>上下文采集<span class="cap-value"
          >已接入</span
        ></span
      ><span
        ><i class="cap-dot ready"></i>独立 Agent 诊断<span class="cap-value"
          >已接入 · 模拟</span
        ></span
      ><span class="cap-info">支持上下文采集、模型诊断与受控修复计划</span>
    </div>

    <div
      v-if="notice"
      :class="['notice', { error: noticeError }]"
      role="status"
    >
      <AppIcon :name="noticeError ? 'alert' : 'check'" :size="16" />{{ notice
      }}<button class="icon-btn" aria-label="关闭提示" @click="notice = ''">
        <AppIcon name="close" :size="14" />
      </button>
    </div>

    <div class="workbench-grid">
      <section class="orders-panel" aria-label="工单列表">
        <div class="panel-title">
          <div>
            <AppIcon name="inbox" :size="17" />
            <h2>全部工单</h2>
            <span class="count-chip">{{ total }}</span>
          </div>
          <span class="sort-label">按创建时间倒序</span>
        </div>
        <div class="filters">
          <div class="filter-select">
            <AppIcon name="filter" :size="15" /><select
              v-model="statusFilter"
              aria-label="工单状态"
            >
              <option value="">全部状态</option>
              <option v-for="(value, key) in statuses" :key="key" :value="key">
                {{ value[0] }}
              </option>
            </select>
          </div>
          <form class="source-search" @submit.prevent="applySource">
            <AppIcon name="search" :size="15" /><input
              v-model="sourceFilter"
              aria-label="事件来源"
              placeholder="来源，如 dagger"
              maxlength="64"
            /><button type="submit" class="icon-btn" aria-label="按来源筛选">
              <AppIcon name="chevron-right" :size="15" />
            </button>
          </form>
        </div>
        <div v-if="statusFilter || appliedSource" class="filter-description">
          当前筛选：{{
            statusFilter ? statusLabel(statusFilter) : "全部状态"
          }}
          · {{ appliedSource || "全部来源"
          }}<button class="text-btn" @click="clearFilters">清除</button>
        </div>
        <div v-if="listError" class="inline-error" role="alert">
          <AppIcon name="alert" :size="16" /><span
            >{{ listError
            }}<small v-if="items.length">列表保留上次读取的数据。</small></span
          ><button class="text-btn" @click="loadList()">重试</button>
        </div>
        <div class="order-list" :aria-busy="loading">
          <div
            v-if="loading && !items.length"
            class="skeleton-list"
            aria-label="正在加载工单"
          >
            <div v-for="n in 4" :key="n" class="skeleton-row">
              <i></i><i></i><i></i>
            </div>
          </div>
          <div v-else-if="!items.length && !listError" class="empty-list">
            <span class="empty-icon"><AppIcon name="inbox" :size="27" /></span>
            <h3>
              {{
                statusFilter || appliedSource
                  ? "没有符合条件的工单"
                  : "还没有故障工单"
              }}
            </h3>
            <p>
              {{
                statusFilter || appliedSource
                  ? "调整筛选条件，查看其他处理记录。"
                  : "DAGGER 发送根因事件后，工单会出现在这里。"
              }}
            </p>
            <button
              v-if="statusFilter || appliedSource"
              class="btn btn-white"
              @click="clearFilters"
            >
              清除筛选
            </button>
          </div>
          <button
            v-for="item in items"
            :key="item.id"
            class="order-row"
            :class="{ active: selectedId === item.id }"
            @click="selectOrder(item.id)"
            :aria-pressed="selectedId === item.id"
          >
            <div class="order-row-top">
              <span class="order-number">WO-{{ shortId(item.id) }}</span
              ><span :class="['status-badge', statusTone(item.status)]"
                ><i></i>{{ statusLabel(item.status) }}</span
              >
            </div>
            <h3>{{ item.root_cause_summary || "未提供根因摘要" }}</h3>
            <div class="order-target">
              <AppIcon name="box" :size="13" /><span
                >{{
                  item.scope?.namespace || item.scope?.cluster || "未指定范围"
                }}<template v-if="item.scope?.workload">
                  / {{ item.scope.workload.name }}</template
                ></span
              >
            </div>
            <div class="order-row-bottom">
              <span class="source-tag">{{ item.source || "未知来源" }}</span
              ><span v-if="item.is_demo" class="demo-tag">演示</span
              ><span class="order-date">{{ formatTime(item.created_at) }}</span
              ><AppIcon name="chevron-right" :size="13" />
            </div>
          </button>
        </div>
        <footer class="list-footer">
          <span>{{
            total
              ? `${(page - 1) * pageSize + 1}–${Math.min(page * pageSize, total)} / ${total}`
              : "0 条工单"
          }}</span>
          <div>
            <button
              class="icon-btn"
              @click="goPage(page - 1)"
              :disabled="page <= 1 || loading"
              aria-label="上一页"
            >
              <AppIcon name="chevron-left" :size="15" /></button
            ><span>{{ page }} / {{ pages }}</span
            ><button
              class="icon-btn"
              @click="goPage(page + 1)"
              :disabled="page >= pages || loading"
              aria-label="下一页"
            >
              <AppIcon name="chevron-right" :size="15" />
            </button>
          </div>
        </footer>
      </section>

      <section
        class="detail-panel"
        aria-label="工单详情"
        :aria-busy="detailLoading"
      >
        <button
          v-if="selectedId"
          class="mobile-back text-btn"
          @click="selectOrder('')"
        >
          <AppIcon name="chevron-left" :size="14" />返回工单列表
        </button>
        <div v-if="detailError" class="inline-error" role="alert">
          <AppIcon name="alert" :size="16" /><span
            >{{ detailError
            }}<small v-if="detail"
              >详情保留上次读取的数据，操作已暂停。</small
            ></span
          ><button v-if="selectedId" class="text-btn" @click="loadDetail()">
            重试
          </button>
        </div>
        <div v-if="detailLoading && !detail" class="detail-loading">
          <span class="spinner"></span>
          <p>正在读取工单…</p>
        </div>
        <template v-else-if="detail">
          <header class="detail-heading">
            <div class="detail-id">
              <span class="eyebrow">WORK ORDER</span>
              <div>
                <span>WO-{{ shortId(detail.id) }}</span
                ><button
                  class="icon-btn"
                  aria-label="复制工单 ID"
                  @click="copyId"
                >
                  <AppIcon name="copy" :size="13" /></button
                ><span v-if="detail.is_demo" class="demo-tag">框架演示</span>
              </div>
            </div>
            <span :class="['status-badge', statusTone(detail.status)]"
              ><i></i>{{ statusLabel(detail.status) }}</span
            >
          </header>
          <div class="detail-intro">
            <h2 :title="rootCause.summary">{{ rootCause.summary || "未提供根因摘要" }}</h2>
            <p>
              <span>{{ event?.source || "未知来源" }}</span
              ><span class="separator">/</span
              >{{ formatTime(detail.created_at) }} 创建
            </p>
          </div>
          <div class="detail-actions">
            <div class="mode-label">
              <AppIcon name="shield" :size="14" />{{
                modes[detail.automation_mode] || detail.automation_mode
              }}
            </div>
            <div>
              <button
                v-for="action in humanActions"
                :key="action"
                :class="[
                  'btn',
                  action === 'cancel' ? 'btn-cancel' : 'btn-primary',
                ]"
                :disabled="submitting || !!detailError"
                @click="openAction(action)"
              >
                <AppIcon
                  :name="
                    action === 'trigger'
                      ? 'play'
                      : action === 'retry' || action === 'reanalyze'
                        ? 'refresh'
                        : 'close'
                  "
                  :size="13"
                />{{ actions[action] }}</button
              ><span v-if="!humanActions.length" class="no-action"
                >当前状态无可用操作</span
              >
            </div>
          </div>
          <WorkflowControls :order="detail" @changed="refresh(true)" />
          <a v-if="context" :href="`#/chat/work-orders/${detail.id}`" class="conversation-link">进入工单处理会话 ↗</a>
          <div class="detail-tabs" role="tablist" aria-label="工单详情分类">
            <button
              v-for="entry in [
                ['overview', '概览'],
                ['context', '故障上下文'],
                ['analysis', '分析结果'],
                ['events', '根因事件'],
                ['audit', '审计时间线'],
              ]"
              :key="entry[0]"
              :id="`tab-${entry[0]}`"
              role="tab"
              :aria-selected="tab === entry[0]"
              aria-controls="detail-content"
              :class="{ selected: tab === entry[0] }"
              @click="selectTab(entry[0])"
            >
              <AppIcon
                :name="tabIcons[entry[0]]"
                :size="14"
              />{{ entry[1]
              }}<span v-if="entry[0] === 'audit'">{{ audits.length }}</span
              ><span v-if="entry[0] === 'context' && context">{{
                context.version
              }}</span>
            </button>
          </div>
          <div
            id="detail-content"
            class="detail-content"
            role="tabpanel"
            :aria-labelledby="`tab-${tab}`"
            tabindex="0"
          >
            <template v-if="tab === 'overview'">
              <div v-if="detail.is_demo" class="demo-notice">
                <AppIcon name="alert" :size="16" />
                <p>
                  这是 Worker
                  框架演示工单。任务完成不代表已完成真实采集、诊断或故障修复。
                </p>
              </div>
              <div
                v-if="detail.status === 'QUEUED' && !detail.is_demo"
                class="queue-notice"
              >
                <AppIcon name="clock" :size="16" />
                <p>
                  工单已排队。上下文 Worker 将按配置的 namespace
                  白名单执行只读采集，采集完成前不会调用诊断 Agent。
                </p>
              </div>
              <h3 class="section-heading">目标范围<span>TARGET SCOPE</span></h3>
              <div class="scope-card">
                <div class="scope-icon">
                  <AppIcon name="cluster" :size="25" />
                </div>
                <div>
                  <span>CLUSTER</span
                  ><strong>{{ scope.cluster || "未指定集群" }}</strong>
                </div>
                <span class="scope-divider"></span>
                <div>
                  <span>NAMESPACE</span
                  ><strong>{{ scope.namespace || "集群级范围" }}</strong>
                </div>
              </div>
              <div class="metadata-grid">
                <div>
                  <label>目标工作负载</label
                  ><strong>{{
                    scope.workload
                      ? `${scope.workload.kind} / ${scope.workload.name}`
                      : "未指定"
                  }}</strong>
                </div>
                <div>
                  <label>根因置信度</label
                  ><strong
                    >{{
                      rootCause.confidence != null
                        ? `${Math.round(rootCause.confidence * 100)}%`
                        : "未提供"
                    }}<small v-if="rootCause.confidence != null"
                      >事件来源报告</small
                    ></strong
                  >
                </div>
                <div>
                  <label>人工重试</label
                  ><strong>{{ detail.attempt_count }}<small>次</small></strong>
                </div>
                <div>
                  <label>本轮自动重试</label
                  ><strong
                    >{{ detail.auto_retry_count }}<small>次</small></strong
                  >
                </div>
              </div>
              <div v-if="detail.last_error_code" class="error-code">
                <AppIcon name="alert" :size="15" />
                <div>
                  <label>最近处理错误</label
                  ><code>{{ detail.last_error_code }}</code>
                </div>
              </div>
              <h3 v-if="context" class="section-heading">
                故障上下文<span>FAULT CONTEXT</span>
              </h3>
              <div v-if="context" class="context-summary">
                <div class="context-summary-head">
                  <span :class="['context-badge', context.completeness]">{{
                    completenessLabel(context.completeness)
                  }}</span>
                  <span class="context-meta">版本 v{{ context.version }}</span>
                  <span class="context-meta">{{
                    formatTime(context.collected_at)
                  }}</span>
                  <span class="context-meta mono"
                    >{{ context.context_hash.slice(0, 12) }}…</span
                  >
                </div>
                <p>
                  {{ contextPods.count }} 个 Pod · {{ contextEvents.count }} 条事件 ·
                  {{ contextLogs.length }} 份日志 ·
                  {{ (contextMetrics.queries || []).length }} 组指标
                </p>
                <p v-if="contextErrors.length" class="context-missing">
                  采集告警：{{ contextErrors.length }} 项，详见“故障上下文”页。
                </p>
                <p v-if="missingSources.length" class="context-missing">
                  缺失来源：{{ missingSources.join("、") }}
                </p>
              </div>
              <h3 class="section-heading">
                分析会话<span>AGENT SESSION</span>
              </h3>
              <div
                class="session-placeholder"
                :class="{ ready: Boolean(handover) }"
              >
                <span class="session-icon"
                  ><AppIcon :name="handover ? 'activity' : 'chat'" :size="22"
                /></span>
                <div v-if="handover">
                  <h4>
                    {{
                      handover.status === "CONFIRMED"
                        ? "分析结果已导入"
                        : handover.status === "SUBMITTED"
                          ? "分析进行中"
                          : handover.status === "FAILED"
                            ? "分析失败"
                            : "分析交接已排队"
                    }}
                  </h4>
                  <p>
                    Session
                    {{ handover.agent_session_id
                      ? shortId(handover.agent_session_id)
                      : "待创建" }}
                    · Run {{ shortId(handover.run_id) }} ·
                    {{ handoverLabel(handover.status) }}
                    <span v-if="handover.imported_at"
                      >· 导入于 {{ formatTime(handover.imported_at) }}</span
                    >
                  </p>
                </div>
                <div v-else>
                  <h4>尚未创建分析会话</h4>
                  <p>独立 Agent 服务接入后，每张工单将拥有专属 Session。</p>
                </div>
                <span class="planned-tag">{{
                  handover ? handoverLabel(handover.status) : "待接入"
                }}</span>
              </div>
              <details class="processing-details">
                <summary>
                  <AppIcon
                    name="activity"
                    :size="15"
                  />处理记录与工单信息<AppIcon
                    name="chevron-right"
                    :size="14"
                  />
                </summary>
                <dl>
                  <div>
                    <dt>工单 ID</dt>
                    <dd>{{ detail.id }}</dd>
                  </div>
                  <div>
                    <dt>Worker</dt>
                    <dd>{{ detail.lease_owner || "当前未被领取" }}</dd>
                  </div>
                  <div>
                    <dt>领取代次</dt>
                    <dd>{{ detail.lease_generation }}</dd>
                  </div>
                  <div>
                    <dt>租约到期</dt>
                    <dd>{{ formatTime(detail.lease_expires_at) }}</dd>
                  </div>
                  <div>
                    <dt>处理期限</dt>
                    <dd>{{ formatTime(detail.processing_deadline_at) }}</dd>
                  </div>
                  <div>
                    <dt>下次调度</dt>
                    <dd>{{ formatTime(detail.next_run_at) }}</dd>
                  </div>
                  <div>
                    <dt>最后更新</dt>
                    <dd>{{ formatTime(detail.updated_at) }}</dd>
                  </div>
                </dl>
              </details>
            </template>
            <template v-else-if="tab === 'analysis'">
              <ExecutionPanel :order="detail" @changed="refresh(true)" />
              <RolloutPanel :order-id="detail.id" @changed="refresh(true)" />
              <div v-if="!diagnosis" class="tab-description">
                <h3>分析结果</h3>
                <p v-if="!handover">
                  尚未创建分析交接。工单进入 CONTEXT_READY 后由 Dispatcher
                  提交给独立 Agent 服务。
                </p>
                <p v-else-if="handover.status === 'PENDING'">
                  交接意图已持久化，等待 Dispatcher 提交。
                </p>
                <p v-else-if="handover.status === 'SUBMITTED'">
                  Agent 服务已接收 Run，后台分析进行中；关闭页面不影响执行。
                </p>
                <p v-else>
                  本次分析未导入结果（{{
                    handover.last_error_code || handoverLabel(handover.status)
                  }}）。
                </p>
              </div>
              <template v-else>
                <div class="tab-description">
                  <h3>诊断与草案</h3>
                  <p>
                    来自独立 Agent 服务；Run 成功表示分析完成；候选的静态策略结果见下方计划记录。
                  </p>
                </div>
                <div class="context-summary">
                  <div class="context-summary-head">
                    <span
                      class="context-badge"
                      :class="{ partial: diagnosis.diagnosis?.simulated }"
                      >{{
                        diagnosis.diagnosis?.simulated
                          ? "模拟引擎输出"
                          : "模型输出"
                      }}</span
                    >
                    <span class="context-meta">v{{ diagnosis.output_version }}</span>
                    <span class="context-meta">{{
                      diagnosis.diagnosis?.engine || "unknown"
                    }}</span>
                    <span v-if="handover.imported_at" class="context-meta">{{
                      formatTime(handover.imported_at)
                    }}</span>
                  </div>
                  <p>{{ diagnosis.diagnosis?.summary }}</p>
                  <p
                    v-if="diagnosis.diagnosis?.disclaimer"
                    class="context-missing"
                  >
                    {{ diagnosis.diagnosis.disclaimer }}
                  </p>
                </div>
                <div class="context-meta-grid">
                  <div>
                    <label>Session</label
                    ><strong class="mono">{{
                      handover.agent_session_id || "未绑定"
                    }}</strong>
                  </div>
                  <div>
                    <label>Run</label
                    ><strong class="mono">{{ handover.run_id }}</strong>
                  </div>
                  <div>
                    <label>上下文版本</label
                    ><strong>v{{ handover.context_version }}</strong>
                  </div>
                  <div>
                    <label>输入哈希</label
                    ><strong class="mono"
                      >{{ handover.input_hash.slice(0, 24) }}…</strong
                    >
                  </div>
                  <div>
                    <label>Pod / 事件</label
                    ><strong
                      >{{
                        diagnosis.diagnosis?.observations?.pods ?? "-"
                      }}
                      /
                      {{
                        diagnosis.diagnosis?.observations?.events ?? "-"
                      }}</strong
                    >
                  </div>
                  <div>
                    <label>缺失来源</label
                    ><strong>{{
                      (diagnosis.diagnosis?.missing_information || []).join(
                        "、",
                      ) || "无"
                    }}</strong>
                  </div>
                </div>
                <h3 class="section-heading">
                  证据引用<span>EVIDENCE REFS</span>
                </h3>
                <div class="ref-chips">
                  <span
                    v-for="ref in diagnosis.evidence_refs"
                    :key="ref"
                    class="ref-chip mono"
                    >{{ ref }}</span
                  >
                  <span v-if="!diagnosis.evidence_refs?.length" class="context-note"
                    >无证据引用</span
                  >
                </div>
                <h3 class="section-heading">
                  命令草案<span>COMMAND DRAFTS</span>
                </h3>
                <p
                  v-if="!diagnosis.command_drafts?.length"
                  class="context-note"
                >
                  本次结果没有旧版只读草案；版本化候选及策略结果见下方。
                </p>
                <table v-else class="evidence-table">
                  <thead>
                    <tr>
                      <th>命令</th>
                      <th>目标</th>
                      <th>风险</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="(draft, index) in diagnosis.command_drafts"
                      :key="index"
                    >
                      <td class="mono">
                        {{ draft.display_command || draft.command || "-" }}
                      </td>
                      <td>{{ draft.target || "-" }}</td>
                      <td>{{ draft.risk_level || "-" }}</td>
                    </tr>
                  </tbody>
                </table>
                <details class="context-detail">
                  <summary>原始诊断 JSON</summary>
                  <pre>{{ JSON.stringify(diagnosis, null, 2) }}</pre>
                </details>
                <h3 class="section-heading">策略计划<span>COMMAND PLANS</span></h3>
                <ValidationPanel :order="detail" :plans="detail.command_plans || []" @changed="refresh(true)" />
                <ApprovalPanel :order="detail" @changed="refresh(true)" />
                <p class="context-note">候选为独立备选方案。实际执行还须通过沙箱、dry-run、精确审批和独立执行范围检查。</p>
                <p v-if="!detail.command_plans?.length" class="context-note">尚无版本化计划；历史 PR5 结果仅有只读草案。</p>
                <article v-for="plan in [...(detail.command_plans || [])].reverse()" :key="plan.id" class="context-summary">
                  <div class="context-summary-head">
                    <strong>计划 v{{ plan.version }} · {{ plan.intent === 'change' ? '变更候选' : '查询候选' }}</strong>
                    <span class="context-badge" :class="{ partial: !plan.accepted }">{{ plan.accepted ? '静态通过' : '策略拒绝' }}</span>
                    <span class="context-meta">{{ plan.current ? '当前分析' : '历史版本' }} · {{ plan.payload.risk_level }}</span>
                  </div>
                  <pre>{{ plan.payload.candidate?.display_command }}</pre>
                  <p>{{ plan.payload.candidate?.rationale }}</p>
                  <p v-if="plan.payload.reasons?.length" class="context-missing">拒绝原因：{{ plan.payload.reasons.join('、') }}</p>
                  <p v-if="plan.payload.candidate?.expected_change">预期差异：{{ plan.payload.candidate.expected_change }}</p>
                  <p v-if="plan.payload.candidate?.failure_action">失败处置：{{ plan.payload.candidate.failure_action === 'restore_replicas' ? '按快照恢复副本数（后续受控补偿）' : '重启不可逆，升级人工' }}</p>
                  <details class="context-detail">
                    <summary>前置条件、验证规则及计划绑定</summary>
                    <pre>{{ JSON.stringify({ hash: plan.plan_hash, ...plan.payload }, null, 2) }}</pre>
                  </details>
                </article>
                <h3 class="section-heading">
                  会话历史<span>SESSION</span>
                </h3>
                <div class="session-history">
                  <div class="session-history-head">
                    <span class="context-meta mono">{{
                      handover.agent_session_id
                    }}</span>
                    <button
                      type="button"
                      :disabled="sessionLoading"
                      @click="loadSession(true)"
                    >
                      {{ sessionLoading ? "加载中…" : "刷新会话" }}
                    </button>
                  </div>
                  <p v-if="sessionError" class="context-missing">
                    {{ sessionError }}
                  </p>
                  <p v-else-if="!sessionView" class="context-note">
                    点击“刷新会话”从 Agent 服务读取该 Session 的消息与
                    Run 历史。
                  </p>
                  <template v-else>
                    <table class="evidence-table">
                      <thead>
                        <tr>
                          <th>Run</th>
                          <th>状态</th>
                          <th>上下文版本</th>
                          <th>结果版本</th>
                          <th>结束时间</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="run in sessionView.runs" :key="run.run_id">
                          <td class="mono">{{ shortId(run.run_id) }}</td>
                          <td>{{ run.status }}</td>
                          <td>v{{ run.context_version }}</td>
                          <td>{{ run.result_version ?? "-" }}</td>
                          <td>{{ formatTime(run.finished_at) }}</td>
                        </tr>
                      </tbody>
                    </table>
                    <article
                      v-for="message in sessionView.messages"
                      :key="message.sequence"
                      class="session-message"
                    >
                      <header>
                        <span class="source-tag">{{ message.role }}</span
                        ><time>{{ formatTime(message.created_at) }}</time>
                      </header>
                      <p>{{ message.content }}</p>
                    </article>
                    <p
                      v-if="!sessionView.messages.length"
                      class="context-note"
                    >
                      该会话还没有消息。
                    </p>
                  </template>
                </div>
              </template>
            </template>
            <template v-else-if="tab === 'events'">
              <div class="tab-description">
                <h3>根因事件</h3>
                <p>保留事件来源与证据，以下为入库时已脱敏的事件快照。</p>
              </div>
              <article
                v-for="entry in detail.root_cause_events"
                :key="entry.id"
                class="event-card"
              >
                <div>
                  <span class="source-tag">{{ entry.source }}</span
                  ><time>{{ formatTime(entry.received_at) }}</time>
                </div>
                <h4>
                  {{ entry.payload?.root_cause?.summary || "未提供根因" }}
                </h4>
                <dl>
                  <div>
                    <dt>外部事件 ID</dt>
                    <dd>{{ entry.external_event_id }}</dd>
                  </div>
                  <div>
                    <dt>事件发生时间</dt>
                    <dd>{{ formatTime(entry.payload?.occurred_at) }}</dd>
                  </div>
                  <div>
                    <dt>协议版本</dt>
                    <dd>{{ entry.schema_version }}</dd>
                  </div>
                </dl>
                <details>
                  <summary>查看脱敏 JSON</summary>
                  <pre>{{ JSON.stringify(entry.payload, null, 2) }}</pre>
                </details>
              </article>
              <p v-if="!detail.root_cause_events.length" class="muted">
                暂无关联事件。
              </p>
            </template>
            <template v-else-if="tab === 'context'">
              <div v-if="!context" class="tab-description">
                <h3>故障上下文</h3>
                <p>
                  尚未采集。工单进入 PROCESSING 后，Worker 会按配置的 namespace
                  白名单采集目标对象、Pod、事件、日志与指标，并写入不可变快照。
                </p>
              </div>
              <template v-else>
                <div class="tab-description">
                  <h3>上下文 v{{ context.version }}</h3>
                  <p>
                    {{ context.cluster }} / {{ context.namespace }} ·
                    {{ context.workload.kind }}/{{ context.workload.name }} ·
                    采集于 {{ formatTime(context.collected_at) }}
                  </p>
                </div>
                <div class="context-meta-grid">
                  <div>
                    <label>完整性</label
                    ><strong>{{ completenessLabel(context.completeness) }}</strong>
                  </div>
                  <div>
                    <label>采集器版本</label
                    ><strong class="mono">{{ context.collector_version }}</strong>
                  </div>
                  <div>
                    <label>对象 UID</label
                    ><strong class="mono">{{
                      context.workload.uid || "未取得"
                    }}</strong>
                  </div>
                  <div>
                    <label>ResourceVersion</label
                    ><strong class="mono">{{
                      context.workload.resource_version || "未取得"
                    }}</strong>
                  </div>
                  <div>
                    <label>上下文哈希</label
                    ><strong class="mono"
                      >{{ context.context_hash.slice(0, 24) }}…</strong
                    >
                  </div>
                  <div>
                    <label>提交状态</label
                    ><strong>{{ handover ? handover.status : "无交接" }}</strong>
                  </div>
                </div>
                <div v-if="contextErrors.length" class="context-alert">
                  <AppIcon name="alert" :size="15" />
                  <div>
                    <label>采集错误</label>
                    <ul>
                      <li v-for="(item, index) in contextErrors" :key="index">
                        <code>{{ item.code }}</code> · {{ item.source }} /
                        {{ item.operation
                        }}<span>{{
                          item.retryable ? "可重试" : "不可重试"
                        }}</span>
                      </li>
                    </ul>
                  </div>
                </div>
                <h3 class="section-heading">证据来源<span>EVIDENCE</span></h3>
                <table class="evidence-table">
                  <thead>
                    <tr>
                      <th>来源</th>
                      <th>操作</th>
                      <th>状态</th>
                      <th>耗时</th>
                      <th>大小</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="item in contextEvidence" :key="item.id">
                      <td>{{ item.source }}</td>
                      <td class="mono">{{ item.operation }}</td>
                      <td>
                        <span :class="['evidence-status', item.status]">{{
                          evidenceLabel(item.status)
                        }}</span
                        ><small v-if="item.error_code">
                          {{ item.error_code }}</small
                        >
                      </td>
                      <td>{{ item.duration_ms }} ms</td>
                      <td>{{ item.bytes }} B</td>
                    </tr>
                  </tbody>
                </table>
                <details class="context-detail" open>
                  <summary>目标对象与 Pod</summary>
                  <pre>{{ JSON.stringify(contextPayload.target || {}, null, 2) }}</pre>
                  <p class="context-note">Pod {{ contextPods.count }} 个</p>
                  <pre v-if="contextPods.raw_text">{{ contextPods.raw_text }}</pre>
                </details>
                <details class="context-detail">
                  <summary>Kubernetes 事件（{{ contextEvents.count }}）</summary>
                  <pre v-if="contextEvents.raw_text">{{
                    contextEvents.raw_text
                  }}</pre>
                  <p v-else class="context-note">
                    采集时未返回事件；缺失数据不视为健康信号。
                  </p>
                </details>
                <details
                  v-if="contextLogs.length"
                  class="context-detail"
                >
                  <summary>容器日志（{{ contextLogs.length }} 份）</summary>
                  <article v-for="item in contextLogs" :key="item.pod">
                    <h4 class="mono">{{ item.pod }}</h4>
                    <pre>{{ item.text }}</pre>
                  </article>
                </details>
                <details
                  v-if="contextMetrics.queries?.length"
                  class="context-detail"
                >
                  <summary>
                    指标（{{ (contextMetrics.queries || []).length }} 组，已按
                    namespace 聚合）
                  </summary>
                  <p v-if="contextMetrics.window" class="context-note">
                    窗口 {{ formatTime(contextMetrics.window.start) }} →
                    {{ formatTime(contextMetrics.window.end) }}，步长
                    {{ contextMetrics.window.step_seconds }}s
                  </p>
                  <table class="evidence-table">
                    <thead>
                      <tr>
                        <th>指标组</th>
                        <th>状态</th>
                        <th>序列</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="item in contextMetrics.queries" :key="item.name">
                        <td class="mono">{{ item.name }}</td>
                        <td>{{ evidenceLabel(item.status) }}</td>
                        <td>{{ (item.series || []).length }}</td>
                      </tr>
                    </tbody>
                  </table>
                </details>
                <details class="context-detail">
                  <summary>原始上下文 JSON</summary>
                  <pre>{{ JSON.stringify(context.payload, null, 2) }}</pre>
                </details>
              </template>
            </template>
            <template v-else>
              <div class="tab-description">
                <h3>每一步，都有记录</h3>
                <p>按发生时间倒序展示，所有时间以浏览器本地时区显示。</p>
              </div>
              <ol class="audit-timeline">
                <li
                  v-for="entry in audits"
                  :key="entry.id"
                  :class="{ human: entry.actor_type === 'human' }"
                >
                  <span class="timeline-point"
                    ><AppIcon
                      :name="
                        entry.actor_type === 'human' ? 'shield' : 'activity'
                      "
                      :size="12"
                  /></span>
                  <div class="timeline-heading">
                    <h4>
                      {{ auditLabels[entry.event_type] || entry.event_type }}
                    </h4>
                    <time>{{ formatTime(entry.created_at) }}</time>
                  </div>
                  <p class="audit-actor">
                    {{ entry.actor_type === "human" ? "人工操作" : "系统记录"
                    }}<span>·</span>{{ entry.actor_id || entry.actor_type }}
                  </p>
                  <div v-if="entry.to_status" class="audit-transition">
                    <span v-if="entry.from_status"
                      >{{ statusLabel(entry.from_status)
                      }}<span class="transition-arrow">→</span></span
                    ><span>{{ statusLabel(entry.to_status) }}</span>
                  </div>
                  <blockquote v-if="entry.details?.reason" class="audit-reason">
                    {{ entry.details.reason }}
                  </blockquote>
                  <details
                    v-if="Object.keys(entry.details || {}).length"
                    class="audit-data"
                  >
                    <summary>审计明细</summary>
                    <pre>{{ JSON.stringify(entry.details, null, 2) }}</pre>
                  </details>
                </li>
              </ol>
            </template>
          </div>
        </template>
        <div v-else-if="!detailError && !detailLoading" class="detail-empty">
          <div class="empty-orbit">
            <span class="orbit-small"></span
            ><span class="empty-center"
              ><AppIcon name="inbox" :size="34" /></span
            ><span class="orbit-dot"></span>
          </div>
          <span class="eyebrow">EVERY INCIDENT HAS A STORY</span>
          <h2>让每一次处理，清晰可见。</h2>
          <p>从左侧选择一张工单，查看根因、<br />处理进度与完整审计记录。</p>
          <div class="empty-flow">
            <span>根因事件</span
            ><AppIcon name="chevron-right" :size="12" /><span>处理记录</span
            ><AppIcon name="chevron-right" :size="12" /><span>人工决策</span>
          </div>
        </div>
      </section>
    </div>
    <footer class="workbench-footer">
      <span
        ><span
          class="fresh-dot"
          :class="{ stale: listError || detailError || !autoRefresh }"
        ></span
        >{{
          listError || detailError
            ? "连接异常，数据可能已过期"
            : autoRefresh
              ? "每 5 秒自动刷新"
              : "自动刷新已暂停"
        }}</span
      ><span>上次同步 {{ formatTime(lastRefresh) }}</span>
    </footer>

    <dialog
      ref="dialog"
      class="action-dialog"
      aria-labelledby="action-title"
      @cancel.prevent="closeAction"
    >
      <form v-if="modal" @submit.prevent="submitAction">
        <header>
          <span
            :class="['dialog-symbol', { danger: modal.action === 'cancel' }]"
            ><AppIcon
              :name="modal.action === 'cancel' ? 'close' : 'play'"
              :size="22" /></span
          ><button
            type="button"
            class="icon-btn"
            aria-label="关闭操作窗口"
            @click="closeAction"
            :disabled="submitting"
          >
            <AppIcon name="close" :size="18" />
          </button>
        </header>
        <h2 id="action-title">{{ actions[modal.action] }}</h2>
        <p class="dialog-description">
          {{
            modal.action === "cancel"
              ? "取消请求将由后端按当前处理阶段校验，并保留审计记录。"
              : modal.action === "reanalyze"
                ? "将使用已选上下文创建新的分析 Run；旧诊断保留为历史，不再作为当前结果。"
                : "本次操作将工单加入上下文处理队列，并记录操作原因。"
          }}
        </p>
        <div class="dialog-order">
          <span>WO-{{ shortId(modal.id) }}</span>
          <p>{{ modal.title }}</p>
        </div>
        <label for="operation-reason">操作原因 <span>*</span></label
        ><textarea
          id="operation-reason"
          v-model="reason"
          required
          maxlength="1000"
          rows="3"
          placeholder="说明此次操作的判断依据…"
          :disabled="submitting"
        ></textarea
        ><label for="operation-actor">当前登录账号</label
        ><input
          id="operation-actor"
          :value="actor" readonly
          required
          maxlength="128"
          :disabled="submitting"
        />
        <p class="dev-identity">
          <AppIcon
            name="shield"
            :size="13"
          />操作将以当前登录账号写入审计记录。
        </p>
        <div v-if="actionError" class="inline-error" role="alert">
          {{ actionError }}
        </div>
        <footer>
          <button
            type="button"
            class="btn btn-white"
            @click="closeAction"
            :disabled="submitting"
          >
            返回</button
          ><button
            type="submit"
            :class="[
              'btn',
              modal.action === 'cancel' ? 'btn-danger' : 'btn-primary',
            ]"
            :disabled="
              submitting || actionUncertain || !reason.trim() || !actor.trim()
            "
          >
            {{ submitting ? "正在提交…" : `确认${actions[modal.action]}` }}
          </button>
        </footer>
      </form>
    </dialog>
  </main>
</template>
