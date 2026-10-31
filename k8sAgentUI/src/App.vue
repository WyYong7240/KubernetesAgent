<script setup>
import { ref, onMounted, onUnmounted } from "vue";
import AgentWorkspace from "./components/AgentWorkspace.vue";
import WorkOrders from "./components/WorkOrders.vue";
import OperationCatalog from "./components/OperationCatalog.vue";
import ApprovalPanel from "./components/ApprovalPanel.vue";
import AppIcon from "./components/AppIcon.vue";
import LoginPanel from './components/LoginPanel.vue';
import { auth, refreshIdentity, logout } from './auth';
const logoutError = ref('');
async function signOut() { try { await logout(); } catch(e) { logoutError.value = e.message; } }

function currentView() { return location.hash.startsWith('#/approvals/') ? 'approvals' : location.hash.startsWith('#/operations') ? 'operations' : location.hash.startsWith('#/chat') ? 'chat' : 'orders'; }
const approvalOrderId = ref(location.hash.split('/')[2] || '');
const view = ref(currentView());
const orderHash = ref(
  location.hash.startsWith("#/orders") ? location.hash : "#/orders",
);
function syncView() {
  view.value = currentView();
  approvalOrderId.value = location.hash.split('/')[2] || '';
}
onMounted(() => {
  refreshIdentity();
  window.addEventListener("hashchange", syncView);
  window.addEventListener("popstate", syncView);
});
onUnmounted(() => {
  window.removeEventListener("hashchange", syncView);
  window.removeEventListener("popstate", syncView);
});
</script>

<template>
  <LoginPanel v-if="!auth.user" />
  <div v-else class="console-shell" :key="auth.user.user_id">
    <aside class="console-nav no-print">
      <a class="brand" href="#/orders" aria-label="K8s Copilot 首页">
        <span class="brand-mark"><AppIcon name="cluster" :size="25" /></span>
        <span>K8s Copilot<small>OPERATIONS CONSOLE</small></span>
      </a>
      <div class="nav-caption">工作空间</div>
      <nav aria-label="主导航">
        <a
          :href="orderHash"
          :class="['nav-link', { selected: view === 'orders' }]"
          :aria-current="view === 'orders' ? 'page' : undefined"
          ><AppIcon name="inbox" />故障工单<span
            class="nav-dot"
            v-if="view === 'orders'"
          ></span
        ></a>
        <a
          href="#/chat"
          :class="['nav-link', { selected: view === 'chat' }]"
          :aria-current="view === 'chat' ? 'page' : undefined"
          ><AppIcon name="chat" />Agent 对话<AppIcon
            name="arrow-up-right"
            :size="15"
        /></a>
      </nav>
      <a href="#/operations" :class="['nav-link', {selected:view === 'operations'}]" :aria-current="view === 'operations' ? 'page' : undefined"><AppIcon name="shield" />修复动作</a>
      <div class="nav-bottom">
        <div class="nav-note">
          <AppIcon name="layers" /><strong>从告警到行动</strong>
          <p>追踪每一次故障，<br />让每一步处理有迹可循。</p>
        </div>
        <div class="environment">
          <span class="env-dot"></span>{{auth.user.mode === 'development' ? '本地开发身份' : '本地账号'}}<span class="env-tag"
            >{{auth.user.mode === 'development' ? 'DEV' : 'LOCAL'}}</span
          >
        </div>
      </div>
    </aside>
    <div class="console-main">
      <header class="console-topbar no-print">
        <div>
          <span>工作空间</span
          ><AppIcon name="chevron-right" :size="14" /><strong>{{
            view === "orders" ? "故障工单" : view === 'approvals' ? '方案审批' : view === 'operations' ? '修复动作' : "Agent 对话"
          }}</strong>
        </div>
        <span class="topbar-label"><AppIcon name="shield" :size="14" />{{ auth.user.user_id }}
          <button v-if="auth.user.mode !== 'development'" @click="signOut">退出登录</button>
          <span v-if="logoutError" role="alert">{{logoutError}}</span>
        </span>
      </header>
      <WorkOrders
        v-if="view !== 'approvals'"
        v-show="view === 'orders'"
        :active="view === 'orders'"
        @select="(id) => (orderHash = id ? `#/orders/${id}` : '#/orders')"
      />
      <div v-if="view !== 'approvals'" v-show="view === 'chat'" class="chat-pane"><AgentWorkspace :active="view === 'chat'" /></div>
      <div v-if="view === 'approvals'" style="padding:24px;overflow:auto"><ApprovalPanel :order-id="approvalOrderId" /></div>
      <OperationCatalog v-if="view === 'operations'" />
    </div>
  </div>
</template>

<style scoped>
.topbar-label button {border:1px solid #d6e3db;background:#f4f8f6;color:#29644c;border-radius:6px;padding:6px 10px;font:inherit;cursor:pointer;}
.console-shell {
  display: flex;
  height: 100dvh;
  min-width: 320px;
  background: var(--canvas);
}
.console-nav {
  width: 216px;
  flex-shrink: 0;
  background: #111d30;
  color: #a3b0c2;
  display: flex;
  flex-direction: column;
  padding: 30px 16px 14px;
}
.brand {
  display: flex;
  gap: 11px;
  align-items: center;
  color: #f8fafc;
  text-decoration: none;
  font-size: 18px;
  font-weight: 650;
  letter-spacing: -0.4px;
  padding: 0 6px 43px;
}
.brand-mark {
  width: 39px;
  height: 43px;
  display: grid;
  place-items: center;
  color: #8ce0cb;
  background: #203a45;
  border: 1px solid #35545b;
  border-radius: 12px;
}
.brand small {
  display: block;
  font-size: 8px;
  letter-spacing: 1.7px;
  color: #8494aa;
  margin-top: 5px;
  font-weight: 500;
}
.nav-caption {
  font-size: 10px;
  letter-spacing: 1.6px;
  margin: 0 15px 13px;
  color: #718198;
}
.nav-link {
  display: flex;
  align-items: center;
  gap: 12px;
  color: #aab6c8;
  text-decoration: none;
  font-size: 13px;
  padding: 13px 15px;
  border-radius: 8px;
  margin-bottom: 7px;
  transition:
    background 0.15s,
    color 0.15s;
}
.nav-link:hover {
  background: #1b2c40;
  color: white;
}
.nav-link.selected {
  background: #233c43;
  color: #a0edda;
}
.nav-link > svg:last-child:not(:first-child) {
  margin-left: auto;
  color: #63788c;
}
.nav-dot {
  margin-left: auto;
  width: 5px;
  height: 5px;
  background: #7cddc2;
  border-radius: 50%;
}
.nav-bottom {
  margin-top: auto;
}
.nav-note {
  margin: 32px 8px 25px;
  padding: 18px 12px;
  border-top: 1px solid #2a374b;
}
.nav-note > svg {
  color: #7c9aab;
  margin-bottom: 13px;
}
.nav-note strong {
  display: block;
  font-size: 12px;
  font-weight: 500;
  color: #bccada;
}
.nav-note p {
  font-size: 11px;
  line-height: 1.9;
  color: #74859c;
  margin-top: 8px;
}
.environment {
  display: flex;
  align-items: center;
  gap: 8px;
  border-top: 1px solid #26354a;
  padding: 18px 9px 5px;
  font-size: 10px;
}
.env-dot {
  width: 6px;
  height: 6px;
  background: #77c9ad;
  border-radius: 50%;
}
.env-tag {
  margin-left: auto;
  font: 9px var(--mono);
  padding: 3px 5px;
  border: 1px solid #3a485d;
  border-radius: 4px;
}
.console-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.console-topbar {
  height: 61px;
  flex-shrink: 0;
  border-bottom: 1px solid var(--line);
  background: #fff;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 32px;
  font-size: 11px;
  color: var(--muted);
}
.console-topbar > div {
  display: flex;
  gap: 14px;
  align-items: center;
}
.console-topbar strong {
  font-weight: 500;
  color: var(--ink);
}
.topbar-label {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 10px;
}
.chat-pane {
  flex: 1;
  min-height: 0;
}
@media (max-width: 1150px) {
  .console-nav {
    width: 182px;
    padding-inline: 10px;
  }
  .brand {
    font-size: 16px;
    gap: 8px;
  }
  .brand small {
    font-size: 7px;
    letter-spacing: 1.2px;
  }
}
@media (max-width: 760px) {
  .console-nav {
    width: 64px;
    padding: 19px 8px;
  }
  .brand {
    padding: 0 3px 30px;
  }
  .brand > span:last-child,
  .nav-caption,
  .nav-note,
  .environment,
  .nav-link .nav-dot {
    display: none;
  }
  .nav-link {
    font-size: 0;
    gap: 0;
    padding: 13px;
  }
  .nav-link > svg:last-child:not(:first-child) {
    display: none;
  }
  .console-topbar {
    padding: 0 18px;
    height: 52px;
  }
  .topbar-label {
    display: none;
  }
}
@media print {
  .console-nav,
  .console-topbar {
    display: none;
  }
  .console-shell,
  .console-main,
  .chat-pane {
    display: block;
    height: auto;
  }
}
</style>
