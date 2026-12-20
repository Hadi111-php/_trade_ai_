import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// مرورگر فقط /api نسبی را صدا می‌زند؛ پروکسی سمت سرور به بک‌اند می‌رود (بدون localhost در کد مرورگر).
export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    allowedHosts: true,
    proxy: { '/api': { target: process.env.API_TARGET || 'http://127.0.0.1:8000', changeOrigin: true } },
  },
  preview: { host: '0.0.0.0', port: 5173, allowedHosts: true,
    proxy: { '/api': { target: process.env.API_TARGET || 'http://127.0.0.1:8000', changeOrigin: true } } },
});
