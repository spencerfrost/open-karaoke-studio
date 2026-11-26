import path from "path";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import { VitePWA } from "vite-plugin-pwa";

export default defineConfig(({ mode }) => {
  // Load env variables based on the current mode (development, production, etc.)
  const env = loadEnv(mode, process.cwd(), "");
  const backendUrl = env.VITE_BACKEND_URL || "http://localhost:5123";

  return {
    plugins: [
      react(),
      tailwindcss(),
      VitePWA({
        // No service worker: it served cached copies of the app, so a deploy
        // reached open phones and the stage only after an "Update now" reload.
        // Without one, nginx's no-store index.html and hashed bundles mean any
        // reload gets the current version, and a page already open (the stage
        // mid-song) is never forced to reload. This ships a worker that removes
        // itself and its caches from devices that installed the old one. The
        // manifest stays, for Add to Home Screen.
        selfDestroying: true,
        registerType: "prompt",
        includeAssets: [
          "favicon.ico",
          "apple-touch-icon.png",
          "android-chrome-192x192.png",
          "android-chrome-512x512.png",
        ],
        manifest: {
          name: "Open Karaoke Studio",
          short_name: "OKS",
          description:
            "Your open-source AI powered karaoke studio! Create instrumentals and manage your karaoke library.",
          theme_color: "#fd9a02",
          background_color: "#fd9a02",
          display: "standalone",
          scope: "/",
          start_url: "/",
          orientation: "portrait",
          icons: [
            {
              src: "android-chrome-192x192.png",
              sizes: "192x192",
              type: "image/png",
              purpose: "maskable any",
            },
            {
              src: "android-chrome-512x512.png",
              sizes: "512x512",
              type: "image/png",
              purpose: "maskable any",
            },
          ],
          categories: ["music", "entertainment", "multimedia"],
          lang: "en",
        },
      }),
    ],
    resolve: {
      alias: {
        "@": path.resolve(__dirname, "./src"),
      },
    },
    server: {
      host: true,
      port: 5193,
      proxy: {
        "/api": {
          target: backendUrl,
          changeOrigin: true,
          secure: false,
        },
        "/ws": {
          target: backendUrl, // FastAPI WebSocket endpoints (same as API)
          changeOrigin: true,
          secure: false,
          ws: true, // Enable WebSocket proxying
        },
      },
      allowedHosts: true,
      watch: {
        usePolling: true,
        interval: 1500,
        ignored: [
          path.resolve(__dirname, "../karaoke_library/**"),
        ],
      },
    },
  };
});
      