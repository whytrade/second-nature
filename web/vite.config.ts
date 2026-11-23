import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// API target is overridable for local work: SN_API=http://127.0.0.1:9000 npm run dev
const api = process.env.SN_API || 'http://127.0.0.1:8000'

// xfwd: the proxy tells the API who really asked (X-Forwarded-For). Without it
// every visitor would reach the API from 127.0.0.1 and look like this machine's
// own person once the dev server listens on the network (`LAN=1 make dev`,
// which passes `--host ::`: IPv6 and IPv4 both, as a .local name may resolve
// to either). The machine's own network name (http://<name>.local:5173) is
// steadier on a home network than its address, which the router may change.
const allowedHosts = ['.local']
const proxy = { '/api': { target: api, changeOrigin: false, xfwd: true } }
// Only this folder (web/) is ever served: never the repo's data/ or workspace/.
const fs = { strict: true, allow: ['.'] }

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    allowedHosts,
    proxy,
    fs,
  },
  preview: {
    port: 4173,
    allowedHosts,
    proxy,
  },
})
