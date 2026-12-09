// Builds the recorder into recorder/dist (the folder participants load in Chrome).
// Run from the repo root: npm run build:recorder
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { viteStaticCopy } from "vite-plugin-static-copy";

const here = (path) => fileURLToPath(new URL(path, import.meta.url));

export default defineConfig({
    root: here("."),
    publicDir: false,
    build: {
        target: "es2020",
        outDir: here("dist"),
        emptyOutDir: true,
        rollupOptions: {
            // Each entry must stay self-contained: the content script can't load shared chunks
            input: {
                content: here("src/content.js"),
                popup: here("src/popup.js"),
                background: here("src/background.js")
            },
            output: {
                entryFileNames: "[name].js"
            }
        }
    },
    plugins: [
        viteStaticCopy({
            targets: [
                { src: "manifest.json", dest: "." },
                { src: "popup.html", dest: "." },
                { src: "INSTALL.txt", dest: "." },
                { src: "../src/UI/icon*.png", dest: "icons" }
            ]
        })
    ]
});
