import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const backendTarget =
    env.VITE_BACKEND_PROXY_TARGET || "http://127.0.0.1:5000";
  const authTarget =
    env.VITE_AUTH_PROXY_TARGET || "http://127.0.0.1:4000";

  return {
    plugins: [react()],

    server: {
      port: 5173,
      proxy: {
        // Flask backend
        "/api": {
          target: backendTarget,
          changeOrigin: true,
        },

        // Separate Node.js OpenAuth service
        "/auth": {
          target: authTarget,
          changeOrigin: true,
        },
      },
    },

    build: {
      outDir: "dist",
      emptyOutDir: true,

      rollupOptions: {
        output: {
          manualChunks(id) {
            if (
              id.includes("node_modules/react/") ||
              id.includes("node_modules/react-dom/")
            ) {
              return "react-vendor";
            }

            if (id.includes("node_modules/lucide-react/")) {
              return "icons";
            }
          },
        },
      },
    },
  };
});