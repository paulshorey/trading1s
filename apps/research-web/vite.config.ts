import { defineConfig } from "vite";
import { fileURLToPath, URL } from "node:url";

// A second checkout can run beside the first: RESEARCH_WEB_PORT=4410 RESEARCH_API_PORT=8011.
const port = Number(process.env.RESEARCH_WEB_PORT ?? 4400);
const proxy = {
  "/api": `http://127.0.0.1:${process.env.RESEARCH_API_PORT ?? 8001}`,
};

export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  build: {
    rollupOptions: {
      input: {
        catalog: fileURLToPath(new URL("./index.html", import.meta.url)),
        signals: fileURLToPath(
          new URL("./signals/index.html", import.meta.url),
        ),
      },
    },
  },
  server: { port, strictPort: true, proxy },
  preview: { port, strictPort: true, proxy },
});
