<script setup>
import AppIcon from "./AppIcon.vue";
defineProps({ entries: Array, currentId: String, busy: Boolean });
defineEmits(["create", "select", "remove"]);
</script>

<template>
  <div class="session-list">
    <div class="session-list-heading">
      <span>我的对话</span><span>{{ entries.length }}</span>
    </div>
    <button class="session-create" :disabled="busy" @click="$emit('create')">
      <AppIcon name="plus" :size="17" />开启新对话
    </button>
    <div class="session-list-caption">最近会话</div>
    <div class="session-items">
      <div
        v-for="entry in entries"
        :key="entry.id"
        class="session-item"
        :class="{ selected: currentId === entry.id }"
      >
        <button
          class="session-select"
          :disabled="busy"
          :aria-current="currentId === entry.id ? 'true' : undefined"
          :title="entry.title"
          @click="$emit('select', entry.id)"
        >
          <AppIcon name="chat" :size="15" /><span
            >{{ entry.title
            }}<small>{{
              entry.count ? `${entry.count} 条提问` : "等待你的第一个问题"
            }}</small></span
          >
        </button>
        <button
          class="session-delete"
          :disabled="busy"
          :aria-label="`删除对话：${entry.title}`"
          @click="$emit('remove', entry.id)"
        >
          <AppIcon name="trash" :size="14" />
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.session-list {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}
.session-list-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 8px 20px;
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
}
.session-list-heading > span:last-child {
  font: 10px var(--mono);
  color: var(--muted);
  border: 1px solid var(--line);
  border-radius: 5px;
  padding: 2px 5px;
}
.session-create {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 9px;
  padding: 11px 8px;
  border: 1px solid #c6ddd6;
  border-radius: 8px;
  background: #eaf5f0;
  color: #176b59;
  font-size: 12px;
  font-weight: 600;
}
.session-create:hover:not(:disabled) {
  background: #dceee6;
}
.session-list-caption {
  margin: 28px 8px 12px;
  font-size: 10px;
  color: var(--muted);
  letter-spacing: 1px;
}
.session-items {
  flex: 1;
  overflow-y: auto;
  margin-inline: -4px;
  padding-inline: 4px;
}
.session-item {
  display: flex;
  align-items: center;
  border: 1px solid transparent;
  border-radius: 8px;
  margin-bottom: 5px;
}
.session-item:hover {
  background: #edf1f3;
}
.session-item.selected {
  background: #fff;
  border-color: #dfe7e4;
  box-shadow: 0 2px 5px #23334704;
}
.session-select {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 12px 8px;
  border: 0;
  background: transparent;
  color: #596878;
  text-align: left;
}
.session-select > svg {
  margin-top: 1px;
  color: #8b98a6;
}
.selected .session-select {
  color: #236858;
}
.selected .session-select > svg {
  color: #268971;
}
.session-select > span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  line-height: 1.6;
}
.session-select small {
  display: block;
  margin-top: 5px;
  font-size: 9px;
  color: #8995a3;
  font-weight: 400;
}
.session-delete {
  display: grid;
  place-items: center;
  flex-shrink: 0;
  padding: 6px;
  margin-right: 3px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: #8492a0;
  opacity: 0;
}
.session-item:hover .session-delete,
.session-item:focus-within .session-delete {
  opacity: 1;
}
.session-delete:hover:not(:disabled) {
  background: #f8e7e5;
  color: #b34c45;
}
@media (hover: none) {
  .session-delete {
    opacity: 1;
  }
}
</style>
