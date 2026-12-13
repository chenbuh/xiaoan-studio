import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'node:path'

export default defineConfig({
  plugins: [vue()],
  esbuild: {
    drop: ['console', 'debugger'],
  },
  build: {
    sourcemap: false,
    minify: 'esbuild',
    outDir: resolve(__dirname, '../assets/prompt-studio'),
    emptyOutDir: true,
    rollupOptions: {
      output: {
        entryFileNames: 'assets/index-[hash].js',
        chunkFileNames: 'assets/[name]-[hash].js',
        assetFileNames: 'assets/[name]-[hash][extname]',
        manualChunks(id) {
          if (id.includes('node_modules')) {
            // highlight.js 体积最大且只在出现代码块时才需要，单独成块以便按需加载
            if (id.includes('highlight.js')) {
              return 'vendor-highlight'
            }
            if (id.includes('markdown-it') || id.includes('dompurify')) {
              return 'vendor-markdown'
            }
            if (id.includes('jszip') || id.includes('idb')) {
              return 'vendor-storage'
            }
            if (id.includes('/vue') || id.includes('@vue/') || id.includes('@iconify')) {
              return 'vendor-vue'
            }
          }
          return undefined
        },
      },
    },
  },
})
