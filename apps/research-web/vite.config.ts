import { defineConfig, type Plugin, type ViteDevServer } from "vite";
import { existsSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath, URL } from "node:url";

// A second checkout can run beside the first: RESEARCH_WEB_PORT=4410 RESEARCH_API_PORT=8011.
const port = Number(process.env.RESEARCH_WEB_PORT || 4400);
const proxy = {
  "/api": `http://127.0.0.1:${process.env.RESEARCH_API_PORT || 8001}`,
};

// Print the chart's address once the server listens. "/" is the data catalog.
function chartAddress(): Plugin {
  const announce = (server: { httpServer: ViteDevServer["httpServer"] }) => {
    const http = server.httpServer;
    http?.once("listening", () => {
      const address = http.address();
      const bound =
        typeof address === "object" && address ? address.port : port;
      const at = `http://127.0.0.1:${bound}`;
      console.log(
        `\n  Signal chart: ${at}/signals/\n  Panel chart:  ${at}/panel/\n  Inventory:    ${at}/inventory/\n`,
      );
    });
  };
  return {
    name: "chart-address",
    configureServer: announce,
    // Implementing this hook turns off Vite's own missing-build check, so repeat it.
    configurePreviewServer(server) {
      const { root, build } = server.config;
      if (!existsSync(resolve(root, build.outDir))) {
        throw new Error(
          `The directory "${build.outDir}" does not exist. Did you build your project?`,
        );
      }
      announce(server);
    },
  };
}

export default defineConfig({
  plugins: [chartAddress()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  build: {
    rollupOptions: {
      input: {
        catalog: fileURLToPath(new URL("./index.html", import.meta.url)),
        signals: fileURLToPath(
          new URL("./signals/index.html", import.meta.url),
        ),
        panel: fileURLToPath(new URL("./panel/index.html", import.meta.url)),
        inventory: fileURLToPath(
          new URL("./inventory/index.html", import.meta.url),
        ),
      },
    },
  },
  server: { port, strictPort: true, proxy },
  preview: { port, strictPort: true, proxy },
});
