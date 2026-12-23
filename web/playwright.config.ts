import { defineConfig } from '@playwright/test'
import path from 'node:path'
import { randomUUID } from 'node:crypto'

const external = process.env.BASE_URL || process.env.PLAYWRIGHT_BASE_URL
const baseURL = external || 'http://127.0.0.1:18765'
const target = new URL(baseURL)
if (!['localhost', '127.0.0.1'].includes(target.hostname) || target.protocol !== 'http:') {
  throw new Error('Run this suite against an isolated local ReviewPilot instance.')
}

export default defineConfig({
  testDir: './e2e',
  forbidOnly: true,
  workers: 1,
  retries: 0,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  reporter: 'list',
  // Never submit review decisions to the developer's own history when running tests by default.
  webServer: external
    ? undefined
    : {
        command:
          process.platform === 'win32'
            ? '.venv\\Scripts\\python.exe -m uvicorn pr_agent.reviewpilot.api:app --host 127.0.0.1 --port 18765 --no-proxy-headers'
            : '.venv/bin/python -m uvicorn pr_agent.reviewpilot.api:app --host 127.0.0.1 --port 18765 --no-proxy-headers',
        cwd: path.resolve('..'),
        env: {
          REVIEWPILOT_HOME: path.resolve('../../.reviewpilot/m4', 'pw-' + randomUUID().slice(0, 10)),
          LITELLM_LOCAL_MODEL_COST_MAP: 'True',
          PYTHONUTF8: '1',
          TIKTOKEN_CACHE_DIR: process.env.TIKTOKEN_CACHE_DIR || path.resolve('../../.tools/tiktoken'),
        },
        url: baseURL + '/api/v1/jobs',
        reuseExistingServer: false,
        timeout: 90_000,
      },
  use: {
    baseURL,
    browserName: 'chromium',
    channel: 'chrome',
    viewport: { width: 1560, height: 1020 },
    locale: 'zh-CN',
    permissions: ['clipboard-read', 'clipboard-write'],
    screenshot: 'only-on-failure',
    actionTimeout: 10_000,
  },
})
