import { defineConfig, loadEnv } from "vite";
import vue from "@vitejs/plugin-vue";

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  return {
    plugins: [vue()],
    server: {
      host: "127.0.0.1",
      proxy: {
        "/api/v1": {
          target: env.CONTROL_API_TARGET || "http://127.0.0.1:38889",
          changeOrigin: true,
        },
        "/api/chat": {
          target: env.CHAT_API_TARGET || "http://127.0.0.1:38888",
          changeOrigin: true,
        },
      },
    },
  };
});
