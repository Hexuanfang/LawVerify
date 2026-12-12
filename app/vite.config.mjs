import { defineConfig } from 'vite';

export default defineConfig({
  base: './',
  oxc: { jsx: { runtime: 'automatic' } },
  build: { target: ['safari16', 'chrome110'] },
  server: {
    proxy: {
      '^/api/account/(?:login|register|sms/send|phone/login|phone/register|profile|logout)$': {
        target: process.env.LAWVERIFY_ACCOUNT_URL || 'http://127.0.0.1:8788',
        changeOrigin: true,
        configure(proxy) {
          // 账号调试请求由本机开发服务器代发。
          proxy.on('proxyReq', proxyRequest => proxyRequest.removeHeader('origin'));
        },
      },
    },
  },
});
