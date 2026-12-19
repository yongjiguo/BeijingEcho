import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 构建产物输出到 dist/，由 FastAPI 静态挂载（/assets）与 / 路由消费。
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
