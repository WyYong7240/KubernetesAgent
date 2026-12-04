<script setup>
defineProps({ name: String, size: { type: Number, default: 18 } });
const paths = {
  plus: "M12 5v14M5 12h14",
  "arrow-up": "M12 20V4m-6 6 6-6 6 6",
  "chevron-down": "m5 9 7 7 7-7",
  user: "M20 21v-2a6 6 0 0 0-6-6h-4a6 6 0 0 0-6 6v2M16 6a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  settings:
    "M4 7h9m4 0h3M4 17h3m4 0h9M17 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM11 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  history: "M3 4v5h5M3 9a9 9 0 1 1 0 7M12 7v5l3 2",
  device: "M3 3h18v14H3V3Zm5 18h8m-4-4v4",
  download: "M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
  trash: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
  sparkles:
    "m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5L12 3ZM20 2v4m-2-2h4",
  cluster:
    "M12 2 21 7v10l-9 5-9-5V7l9-5Zm0 0v7m9-2-6 4M3 7l6 4m3 11v-7m-9 2 6-4m12 4-6-4m-3-4 3 2v2l-3 2-3-2v-2l3-2Z",
  inbox: "M4 4h16v16H4V4Zm0 10h5l1.5 3h3l1.5-3h5M8 8h8M8 11h5",
  chat: "M21 11a8 8 0 0 1-8 8H7l-4 3V5a2 2 0 0 1 2-2h8a8 8 0 0 1 8 8ZM7 8h10M7 12h6",
  "arrow-up-right": "M7 17 17 7M7 7h10v10",
  "chevron-right": "m9 5 7 7-7 7",
  "chevron-left": "m15 5-7 7 7 7",
  layers: "m12 3 10 5-10 5L2 8l10-5Zm-10 9 10 5 10-5M2 16l10 5 10-5",
  shield: "M12 3 3 6v6c0 5 9 9 9 9s9-4 9-9V6l-9-3Zm-4 9 3 3 5-6",
  refresh:
    "M20 7v5h-5M4 17v-5h5M5 7a8 8 0 0 1 13-2l2 3M4 16l2 3a8 8 0 0 0 13-2",
  search: "M21 21l-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z",
  play: "m8 4 12 8-12 8V4Z",
  close: "m6 6 12 12M6 18 18 6",
  clock: "M12 8v5l3 2M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z",
  activity: "M2 12h4l3-8 6 16 3-8h4",
  copy: "M8 8h13v13H8V8ZM16 4V2H2v14h2",
  check: "m5 12 4 4L19 6",
  alert: "m12 3 10 18H2L12 3Zm0 5v6m0 3v.1",
  box: "m12 2 9 5v10l-9 5-9-5V7l9-5ZM3 7l9 5 9-5m-9 5v10m-5-17 10 5",
  file: "M14 2H4v20h16V8l-6-6Zm0 0v6h6M8 12h8M8 16h6",
  filter: "M3 6h18M6 12h12M9 18h6",
};
</script>
<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.6"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path :d="paths[name] || paths.box" />
  </svg>
</template>
