<script setup>
import { ref, computed, nextTick, onMounted, watch } from "vue";
import { marked } from "marked";
import DOMPurify from "dompurify";
import hljs from "highlight.js/lib/common";
import "highlight.js/styles/github-dark.css";
import { chatApiBase } from "../api";
import { auth, authenticatedFetch } from '../auth';
import AppIcon from "./AppIcon.vue";
import ChatHistory from "./ChatHistory.vue";

const storageOwner = encodeURIComponent(auth.user?.user_id || 'anonymous');
const HISTORY_KEY = `k8s_agent_chat_history:${storageOwner}`;
const USERS_KEY = `k8s_agent_users:${storageOwner}`;
const PRESETS_KEY = `k8s_agent_presets:${storageOwner}`;
const greeting = {
  role: "ai",
  content: "你好！我是你的 Kubernetes 运维智能体。有什么可以帮你的？",
};
const chatHistory = ref({});
const currentThreadId = ref("");
const inputText = ref("");
const isLoading = ref(false);
const isConnected = ref(null);
const messagesContainer = ref(null);
const textareaRef = ref(null);
const settingsDialog = ref(null);
const historyDialog = ref(null);
const presetQuestions = ref([
  "帮我检查 default 命名空间下所有报错的 Pod",
  "查看 kube-system 组件的健康状态",
  "分析 Pod 反复重启时，应该检查哪些信息？",
  "获取当前集群的 Node 节点资源利用率",
]);
const newPreset = ref("");
const userList = ref(["Admin"]);
const currentUser = ref("Admin");
const newUserName = ref("");
const storageNotice = ref("");
const copyNotice = ref("");
const currentMessages = computed(
  () => chatHistory.value[currentThreadId.value] || [],
);
const isFreshChat = computed(
  () => !currentMessages.value.some((message) => message.role === "user"),
);
const getChatTitle = (messages) =>
  messages.find((message) => message.role === "user")?.content.trim() ||
  "新的对话";
const historyEntries = computed(() =>
  Object.entries(chatHistory.value)
    .reverse()
    .map(([id, messages]) => ({
      id,
      title: getChatTitle(messages),
      count: messages.filter((message) => message.role === "user").length,
    })),
);
const statusText = computed(() =>
  isLoading.value
    ? "正在分析"
    : isConnected.value === null
      ? "尚未连接"
      : isConnected.value
        ? "最近请求成功"
        : "连接失败",
);

function readStorage(key) {
  try {
    return JSON.parse(localStorage.getItem(key) || "null");
  } catch {
    storageNotice.value = "部分本地记录无法读取；本次对话仍可继续。";
    return null;
  }
}
function saveStorage(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    storageNotice.value = "浏览器未能保存记录；请及时导出需要保留的对话。";
  }
}
function importLegacyHistory() {
  if (!window.confirm('确认此浏览器中的旧会话属于你，并将其导入当前登录账号？原记录会保留；服务端旧历史需另外完成归属迁移。')) return;
  const legacy = readStorage('k8s_agent_chat_history');
  if (!legacy || typeof legacy !== 'object' || Array.isArray(legacy)) {
    storageNotice.value = '没有可导入的旧会话。'; return;
  }
  let count = 0;
  for (const [id, messages] of Object.entries(legacy)) {
    if (!Object.hasOwn(chatHistory.value, id) && Array.isArray(messages)) {
      chatHistory.value = { ...chatHistory.value, [id]: messages.filter(m => m && ['ai', 'user'].includes(m.role) && typeof m.content === 'string') };
      count++;
    }
  }
  storageNotice.value = `已导入 ${count} 个旧会话；未覆盖现有记录。`;
}
onMounted(() => {
  const history = readStorage(HISTORY_KEY);
  if (history && typeof history === "object" && !Array.isArray(history)) {
    chatHistory.value = Object.fromEntries(
      Object.entries(history)
        .filter(([, messages]) => Array.isArray(messages))
        .map(([id, messages]) => [
          id,
          messages.filter(
            (message) =>
              message &&
              ["ai", "user"].includes(message.role) &&
              typeof message.content === "string",
          ),
        ]),
    );
  }
  const keys = Object.keys(chatHistory.value);
  if (keys.length) currentThreadId.value = keys[keys.length - 1];
  else startNewChat();
  const users = readStorage(USERS_KEY);
  if (Array.isArray(users?.list)) {
    userList.value = [
      ...new Set([
        "Admin",
        ...users.list.filter((user) => typeof user === "string" && user.trim()),
      ]),
    ];
    currentUser.value = userList.value.includes(users.current)
      ? users.current
      : "Admin";
  }
  const presets = readStorage(PRESETS_KEY);
  if (Array.isArray(presets))
    presetQuestions.value = presets.filter(
      (question) => typeof question === "string" && question.trim(),
    );
  scrollToBottom();
});
watch(chatHistory, (value) => saveStorage(HISTORY_KEY, value), { deep: true });
watch(
  [userList, currentUser],
  () =>
    saveStorage(USERS_KEY, {
      list: userList.value,
      current: currentUser.value,
    }),
  { deep: true },
);
watch(presetQuestions, (value) => saveStorage(PRESETS_KEY, value), {
  deep: true,
});

function resetInput() {
  inputText.value = "";
  if (textareaRef.value) textareaRef.value.style.height = "auto";
}
async function scrollToBottom() {
  await nextTick();
  if (messagesContainer.value)
    messagesContainer.value.scrollTop = messagesContainer.value.scrollHeight;
}
function startNewChat() {
  if (isLoading.value) return;
  const id = `chat_${crypto.randomUUID()}`;
  chatHistory.value[id] = [{ ...greeting }];
  currentThreadId.value = id;
  resetInput();
  historyDialog.value?.close();
  scrollToBottom();
}
function switchChat(id) {
  if (isLoading.value) return;
  if (currentThreadId.value !== id) {
    currentThreadId.value = id;
    resetInput();
  }
  historyDialog.value?.close();
  scrollToBottom();
}
function deleteChat(id) {
  if (isLoading.value) return;
  delete chatHistory.value[id];
  const keys = Object.keys(chatHistory.value);
  if (!keys.length) startNewChat();
  else if (currentThreadId.value === id) {
    currentThreadId.value = keys[keys.length - 1];
    resetInput();
    scrollToBottom();
  }
}
function autoResize() {
  const element = textareaRef.value;
  if (!element) return;
  element.style.height = "auto";
  element.style.height = `${Math.min(element.scrollHeight, 180)}px`;
}
function onComposerKeydown(event) {
  if (
    event.key === "Enter" &&
    !event.shiftKey &&
    !event.isComposing &&
    event.keyCode !== 229
  ) {
    event.preventDefault();
    sendMessage();
  }
}
async function usePreset(question) {
  inputText.value = question;
  settingsDialog.value?.close();
  await nextTick();
  autoResize();
  textareaRef.value?.focus();
}
function addPreset() {
  const text = newPreset.value.trim();
  if (text && !presetQuestions.value.includes(text))
    presetQuestions.value.push(text);
  newPreset.value = "";
}
function deletePreset(question) {
  presetQuestions.value = presetQuestions.value.filter(
    (preset) => preset !== question,
  );
}
function addCustomUser() {
  const name = newUserName.value.trim();
  if (!name || isLoading.value) return;
  if (!userList.value.includes(name)) userList.value.push(name);
  currentUser.value = name;
  newUserName.value = "";
}
function deleteUser(name) {
  userList.value = userList.value.filter((user) => user !== name);
  if (currentUser.value === name) currentUser.value = "Admin";
}
function renderMarkdown(text) {
  const renderer = new marked.Renderer();
  renderer.code = ({ text: code, lang }) => {
    const hint = (lang || "").split(/\s/)[0];
    const language = hljs.getLanguage(hint) ? hint : "plaintext";
    return `<pre><code class="hljs language-${language}">${hljs.highlight(code, { language }).value}</code></pre>`;
  };
  return DOMPurify.sanitize(
    marked.parse(text || "", { renderer, breaks: true, gfm: true }),
  );
}
async function copyMessage(index, content) {
  try {
    await navigator.clipboard.writeText(content);
    copyNotice.value = `已复制第 ${index + 1} 条消息`;
  } catch {
    copyNotice.value = "未能复制，请选择正文后手动复制。";
  }
}
function exportName() {
  const safe = (text) => text.replace(/[\\/:*?"<>|\s]/g, "_").slice(0, 60);
  const date = new Date();
  const stamp = [
    date.getFullYear(),
    date.getMonth() + 1,
    date.getDate(),
    date.getHours(),
    date.getMinutes(),
    date.getSeconds(),
  ]
    .map((part) => String(part).padStart(2, "0"))
    .join("-");
  return `${safe(getChatTitle(currentMessages.value))}_${safe(currentUser.value)}_${stamp}`;
}
function exportToMarkdown() {
  if (isFreshChat.value) return;
  let content = `# K8s 运维排障报告 - ${getChatTitle(currentMessages.value)}\n\n- **会话 ID:** \`${currentThreadId.value}\`\n- **操作人员:** ${currentUser.value}\n- **导出时间:** ${new Date().toLocaleString()}\n\n---\n\n`;
  content += currentMessages.value
    .map(
      (message) =>
        `### ${message.role === "user" ? message.name || "User" : "K8s Agent"}\n\n${message.content}\n\n---`,
    )
    .join("\n\n");
  const url = URL.createObjectURL(
    new Blob([content], { type: "text/markdown;charset=utf-8;" }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = `${exportName()}.md`;
  link.click();
  URL.revokeObjectURL(url);
}
function exportToPDF() {
  const originalTitle = document.title;
  document.title = exportName();
  window.print();
  document.title = originalTitle;
}
async function sendMessage() {
  const text = inputText.value.trim();
  if (!text || isLoading.value) return;
  const threadId = currentThreadId.value;
  chatHistory.value[threadId].push({
    role: "user",
    name: currentUser.value,
    content: text,
  });
  resetInput();
  isLoading.value = true;
  scrollToBottom();
  try {
    const response = await authenticatedFetch(`${chatApiBase}/api/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, thread_id: threadId }),
    });
    if (!response.ok) throw new Error(`Chat HTTP ${response.status}`);
    const data = await response.json();
    if (typeof data.reply !== "string") throw new Error("Invalid Chat reply");
    isConnected.value = true;
    chatHistory.value[threadId].push({ role: "ai", content: data.reply });
  } catch {
    isConnected.value = false;
    chatHistory.value[threadId].push({
      role: "ai",
      error: true,
      content:
        "暂时无法获取 Agent 的回复。请检查聊天服务连接后重试；刚才的消息已保留。",
    });
  } finally {
    isLoading.value = false;
    if (currentThreadId.value === threadId) scrollToBottom();
  }
}
</script>

<template>
  <div class="agent-chat">
    <aside class="chat-sessions no-print" aria-label="会话列表">
      <ChatHistory
        :entries="historyEntries"
        :current-id="currentThreadId"
        :busy="isLoading"
        @create="startNewChat"
        @select="switchChat"
        @remove="deleteChat"
      />
      <div class="chat-local-note">
        <AppIcon name="device" :size="16" /><span>对话记录保存在此浏览器</span>
      </div>
    </aside>
    <main class="chat-workspace">
      <header class="chat-toolbar no-print">
        <div class="chat-heading">
          <span class="chat-eyebrow">KUBERNETES COPILOT</span>
          <h1>
            Agent 对话<span
              class="chat-status"
              :class="{
                online: isConnected === true,
                offline: isConnected === false,
                pending: isLoading,
              }"
              ><i></i>{{ statusText }}</span
            >
          </h1>
        </div>
        <div class="chat-toolbar-actions">
          <button
            class="chat-icon-button chat-mobile-history"
            aria-label="打开会话列表"
            title="会话列表"
            @click="historyDialog.showModal()"
          >
            <AppIcon name="history" />
          </button>
          <div class="chat-desktop-exports">
            <button
              class="chat-tool-button"
              :disabled="isFreshChat || isLoading"
              @click="exportToMarkdown"
              title="导出 Markdown"
            >
              <AppIcon name="download" :size="15" />Markdown</button
            ><button
              class="chat-tool-button"
              :disabled="isFreshChat || isLoading"
              @click="exportToPDF"
              title="打印或保存 PDF"
            >
              <AppIcon name="file" :size="15" />PDF
            </button>
          </div>
          <button
            class="chat-icon-button"
            aria-label="打开对话设置"
            title="预设问题与操作人设置"
            @click="settingsDialog.showModal()"
          >
            <AppIcon name="settings" />
          </button>
        </div>
      </header>
      <p
        v-if="storageNotice"
        class="chat-storage-notice no-print"
        role="status"
      >
        {{ storageNotice }}
      </p>
      <div
        ref="messagesContainer"
        class="chat-scroll"
        :class="{ 'is-fresh': isFreshChat }"
        id="print-area"
      >
        <section
          v-if="isFreshChat"
          class="chat-welcome no-print"
          aria-label="开始对话"
        >
          <div class="chat-welcome-symbol">
            <AppIcon name="cluster" :size="36" /><span class="chat-symbol-spark"
              ><AppIcon name="sparkles" :size="13"
            /></span>
          </div>
          <span class="chat-welcome-kicker">一起理清集群里的每一个问题</span>
          <h2>从一个问题，<br class="chat-mobile-break" />找到排障的方向。</h2>
          <p>
            描述异常现象，或带上日志与资源信息。<br />让 Agent
            帮你梳理线索、解释原因、讨论下一步。
          </p>
          <div v-if="presetQuestions.length" class="chat-suggestions">
            <button
              v-for="(question, index) in presetQuestions.slice(0, 4)"
              :key="question"
              class="chat-suggestion"
              @click="usePreset(question)"
            >
              <span class="chat-suggestion-icon"
                ><AppIcon
                  :name="['search', 'activity', 'layers', 'cluster'][index]"
                  :size="18" /></span
              ><span>{{ question }}</span
              ><AppIcon name="arrow-up-right" :size="15" />
            </button>
          </div>
          <span v-if="presetQuestions.length" class="chat-suggestion-note"
            >选择一个问题，编辑后即可发送</span
          >
        </section>
        <div
          v-else
          class="chat-messages"
          role="log"
          aria-label="对话消息"
          aria-live="polite"
          aria-relevant="additions"
        >
          <div class="chat-conversation-label">
            <span></span>与 K8s Agent 的对话<span></span>
          </div>
          <article
            v-for="(message, index) in currentMessages"
            :key="`${currentThreadId}-${index}`"
            class="chat-message"
            :class="[message.role, { 'has-error': message.error }]"
          >
            <div class="chat-avatar">
              <AppIcon
                :name="message.role === 'user' ? 'user' : 'cluster'"
                :size="19"
              />
            </div>
            <div class="chat-message-main">
              <div class="chat-message-meta">
                <strong>{{
                  message.role === "user" ? message.name || "User" : "K8s Agent"
                }}</strong
                ><span>{{
                  message.role === "user"
                    ? "你"
                    : message.error
                      ? "连接异常"
                      : "运维助手"
                }}</span>
              </div>
              <div
                v-if="message.role === 'ai'"
                class="chat-markdown"
                v-html="renderMarkdown(message.content)"
              ></div>
              <div v-else class="chat-user-text">{{ message.content }}</div>
              <button
                v-if="message.role === 'ai'"
                class="chat-copy no-print"
                :aria-label="`复制第 ${index + 1} 条消息`"
                @click="copyMessage(index, message.content)"
              >
                <AppIcon name="copy" :size="13" />复制
              </button>
            </div>
          </article>
          <div
            v-if="isLoading"
            class="chat-message ai chat-thinking no-print"
            role="status"
          >
            <div class="chat-avatar"><AppIcon name="cluster" :size="19" /></div>
            <div class="chat-message-main">
              <div class="chat-message-meta">
                <strong>K8s Agent</strong><span>正在分析</span>
              </div>
              <div class="chat-typing">
                <i></i><i></i><i></i><span>正在整理思路，请稍候…</span>
              </div>
            </div>
          </div>
        </div>
      </div>
      <footer class="chat-composer-area no-print">
        <div class="chat-composer">
          <label class="chat-sr-only" for="chat-message-input">输入消息</label
          ><textarea
            id="chat-message-input"
            v-model="inputText"
            ref="textareaRef"
            rows="2"
            placeholder="描述你的问题，或粘贴日志片段…"
            :disabled="isLoading"
            @keydown="onComposerKeydown"
            @input="autoResize"
          ></textarea>
          <div class="chat-composer-bottom">
            <button
              class="chat-operator"
              @click="settingsDialog.showModal()"
              title="修改消息显示名；审计身份以登录账号为准"
            >
              <AppIcon name="user" :size="14" /><span>{{ currentUser }}</span
              ><AppIcon name="chevron-down" :size="12" /></button
            ><span class="chat-keyboard-hint"
              >Enter 发送<span> · Shift + Enter 换行</span></span
            ><button
              class="chat-send"
              aria-label="发送消息"
              :disabled="isLoading || !inputText.trim()"
              @click="sendMessage"
            >
              <AppIcon name="arrow-up" :size="20" />
            </button>
          </div>
        </div>
        <div class="chat-footer-note">
          <AppIcon name="sparkles" :size="12" />让每一次提问，都离答案更近一步。
        </div>
        <div class="chat-copy-notice" role="status">{{ copyNotice }}</div>
      </footer>
    </main>
    <dialog
      ref="historyDialog"
      class="chat-dialog chat-history-dialog no-print"
      aria-labelledby="chat-history-title"
      @click="
        (event) => {
          if (event.target === historyDialog) historyDialog.close();
        }
      "
    >
      <div class="chat-dialog-header">
        <h2 id="chat-history-title">会话列表</h2>
        <button
          class="chat-icon-button"
          aria-label="关闭会话列表"
          @click="historyDialog.close()"
        >
          <AppIcon name="close" />
        </button>
      </div>
      <ChatHistory
        :entries="historyEntries"
        :current-id="currentThreadId"
        :busy="isLoading"
        @create="startNewChat"
        @select="switchChat"
        @remove="deleteChat"
      />
    </dialog>
    <dialog
      ref="settingsDialog"
      class="chat-dialog no-print"
      aria-labelledby="chat-settings-title"
      @click="
        (event) => {
          if (event.target === settingsDialog) settingsDialog.close();
        }
      "
    >
      <div class="chat-dialog-header">
        <div>
          <span class="chat-eyebrow">PREFERENCES</span>
          <h2 id="chat-settings-title">对话设置</h2>
        </div>
        <button
          class="chat-icon-button"
          aria-label="关闭对话设置"
          @click="settingsDialog.close()"
        >
          <AppIcon name="close" />
        </button>
      </div>
      <div class="chat-dialog-body">
        <section class="chat-settings-section">
          <h3>
            <AppIcon name="sparkles" :size="17" />预设问题<span>{{
              presetQuestions.length
            }}</span>
          </h3>
          <p>保存常用问题，选择后填入输入框。</p>
          <div class="chat-preset-list">
            <div
              v-for="question in presetQuestions"
              :key="question"
              class="chat-preset-row"
            >
              <button
                class="chat-preset-text"
                :disabled="isLoading"
                @click="usePreset(question)"
              >
                {{ question }}</button
              ><button
                class="chat-icon-button"
                :aria-label="`删除预设：${question}`"
                @click="deletePreset(question)"
              >
                <AppIcon name="close" :size="14" />
              </button>
            </div>
            <p v-if="!presetQuestions.length" class="chat-settings-empty">
              还没有预设问题，添加一个试试。
            </p>
          </div>
          <form class="chat-setting-form" @submit.prevent="addPreset">
            <input
              aria-label="新预设问题"
              v-model="newPreset"
              placeholder="添加常用问题…"
              maxlength="1000"
            /><button
              class="chat-icon-button"
              aria-label="添加预设问题"
              :disabled="!newPreset.trim()"
            >
              <AppIcon name="plus" :size="17" />
            </button>
          </form>
        </section>
        <section class="chat-settings-section">
          <h3><AppIcon name="user" :size="17" />消息显示名</h3>
          <p>用于标记消息与导出报告，不代表登录身份。</p>
          <div class="chat-user-list">
            <div v-for="user in userList" :key="user" class="chat-user-option">
              <label
                ><input
                  type="radio"
                  name="chat-operator"
                  v-model="currentUser"
                  :value="user"
                  :disabled="isLoading"
                /><span>{{ user }}</span></label
              ><button
                v-if="user !== 'Admin'"
                class="chat-icon-button"
                :aria-label="`删除操作人：${user}`"
                :disabled="isLoading"
                @click="deleteUser(user)"
              >
                <AppIcon name="close" :size="14" />
              </button>
            </div>
          </div>
          <form class="chat-setting-form" @submit.prevent="addCustomUser">
            <input
              aria-label="新操作人"
              v-model="newUserName"
              placeholder="添加显示名…"
              maxlength="80"
              :disabled="isLoading"
            /><button
              class="chat-icon-button"
              aria-label="添加操作人"
              :disabled="isLoading || !newUserName.trim()"
            >
              <AppIcon name="plus" :size="17" />
            </button>
          </form>
        </section>
        <section class="chat-settings-section">
          <h3>旧会话迁移</h3>
          <p>旧版浏览器历史保持原样，确认归属后可导入当前账号。</p>
          <button class="chat-tool-button" @click="importLegacyHistory" :disabled="isLoading">导入此浏览器的旧会话</button>
        </section>
        <section class="chat-settings-section">
          <h3><AppIcon name="download" :size="17" />导出当前对话</h3>
          <div class="chat-export-options">
            <button
              class="chat-tool-button"
              :disabled="isFreshChat || isLoading"
              @click="exportToMarkdown"
            >
              Markdown 文档</button
            ><button
              class="chat-tool-button"
              :disabled="isFreshChat || isLoading"
              @click="exportToPDF"
            >
              打印 / 保存 PDF
            </button>
          </div>
        </section>
        <div class="chat-session-id">
          会话 ID <code>{{ currentThreadId }}</code>
        </div>
      </div>
    </dialog>
  </div>
</template>

<style scoped src="../chat.css"></style>
