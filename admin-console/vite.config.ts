import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// 本机 8001 是明文后端；8000 是 TLS，不能直接作为 Vite 的 http 代理目标。
const BACKEND = process.env.VITE_BACKEND_TARGET || 'http://127.0.0.1:8001'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5174,
      allowedHosts: ['0k.auxx.cn', 'localhost', '127.0.0.1'],
     strictPort: true,
    host: '127.0.0.1',
    // 后端统一登录页带 COOP=same-origin；5174 页面也必须带同样的 COOP，
    // 否则弹窗与 opener 的 COOP 不匹配，网关会拿不到 window.opener。
    headers: {
      'Cross-Origin-Opener-Policy': 'same-origin',
    },
    // 代理所有 /v1、/health、/pair、/docs 到本机明文后端 8001
        proxy: {
      '/v1': BACKEND,
      '/health': BACKEND,
      '/pair': BACKEND,
      '/docs': BACKEND,
      '/openapi.json': BACKEND,
      // 统一登录网关页面与 client.js 也走同源代理，避免 TLS 证书和 Secure Cookie 问题
      '/login-gateway': BACKEND,
    },
  },
})
