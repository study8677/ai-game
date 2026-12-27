import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), ['BACKEND_', 'FRONTEND_', 'VITE_'])
  const host = env.BACKEND_HOST && env.BACKEND_HOST !== '0.0.0.0' ? env.BACKEND_HOST : '127.0.0.1'
  const target = env.VITE_API_PROXY_TARGET || `http://${host}:${env.BACKEND_PORT || 8000}`
  return {
    plugins: [vue()],
    server: {
      host: '127.0.0.1',
      port: Number(env.FRONTEND_PORT || 5173),
      strictPort: true,
      ws: mode !== 'test',
      proxy: { '/api': target, '/health': target }
    },
    test: {
      environment: 'happy-dom',
      environmentOptions: {
        happyDOM: { settings: { disableJavaScriptEvaluation: true, disableIframePageLoading: true } }
      }
    }
  }
})
