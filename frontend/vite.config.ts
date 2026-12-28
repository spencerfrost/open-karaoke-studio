import path from "path";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig, loadEnv, type HtmlTagDescriptor, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { VitePWA } from "vite-plugin-pwa";

/**
 * The link-preview tags that need the site's own address: og:image must be a full URL for
 * LinkedIn and most other scrapers. Without VITE_PUBLIC_URL the image is given as a path,
 * which some sites resolve and some don't, and og:url is left out.
 */
function publicUrlTags(publicUrl: string): Plugin {
  const base = publicUrl.replace(/\/+$/, "");
  const meta = (property: string, content: string): HtmlTagDescriptor => ({
    tag: "meta",
    attrs: { property, content },
    injectTo: "head",
  });
  return {
    name: "public-url-tags",
    transformIndexHtml: () => [
      meta("og:image", `${base}/og-image.png`),
      meta("og:image:width", "1200"),
      meta("og:image:height", "630"),
      meta("og:image:alt", "Open Karaoke Studio: any song, turned into karaoke by AI"),
      ...(base ? [meta("og:url", `${base}/`)] : []),
    ],
  };
}

export default defineConfig(({ mode }) => {
  // Load env variables based on the current mode (development, production, etc.)
  const env = loadEnv(mode, process.cwd(), "");
  const backendUrl = env.VITE_BACKEND_URL || "http://localhost:5123";

  return {
    plugins: [
      react(),
      tailwindcss(),
      publicUrlTags(env.VITE_PUBLIC_URL ?? ""),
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
          xfwd: true, // Rate limits are per guest, not one for everyone behind this server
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
      