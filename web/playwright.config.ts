import { defineConfig } from '@playwright/test'

const port = 4193
const baseURL = 'http://127.0.0.1:' + port
export default defineConfig({
  testDir: 'tests',
  use: { baseURL, channel: process.env.PW_CHANNEL || undefined },
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1 --port ' + port + ' --strictPort',
    url: baseURL,
  },
})
