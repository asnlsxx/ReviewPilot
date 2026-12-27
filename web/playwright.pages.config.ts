import { defineConfig } from '@playwright/test'

const online = process.env.PAGES_ONLINE === '1'
export default defineConfig({
  testDir: './pages-tests',
  outputDir: 'test-results/pages',
  workers: 1,
  retries: 0,
  forbidOnly: true,
  reporter: 'list',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL: online ? 'https://asnlsxx.github.io/ReviewPilot/' : 'http://127.0.0.1:18965/ReviewPilot/',
    browserName: 'chromium',
    channel: 'chrome',
    permissions: ['clipboard-read','clipboard-write'],
    locale: 'zh-CN',
    actionTimeout: 15_000,
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'desktop', use: { viewport: { width: 1560, height: 970 }, deviceScaleFactor: 1.5 } },
    { name: 'notebook', use: { viewport: { width: 1280, height: 750 } } }],
})
