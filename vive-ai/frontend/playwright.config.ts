import { defineConfig } from '@playwright/test';

const port = process.env['SESVIVE_TEST_PORT'] ?? '4200';
const baseURL = 'http://127.0.0.1:' + port;

export default defineConfig({
  testDir: './tests',
  use: { baseURL, channel: process.env['SESVIVE_BROWSER'] ?? 'msedge' },
  webServer: { command: 'npm run start -- --port ' + port, url: baseURL, reuseExistingServer: true, timeout: 120_000 },
});
