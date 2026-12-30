import { expect, test } from '@playwright/test';

test('opens a rate routine and explains the exact selected step', async ({ page }) => {
  await page.addInitScript(() => sessionStorage.setItem('sesvive-access', 'browser-test-token'));
  await page.route('**/api/catalog?**', route => route.fulfill({
    json: [{ id: 4, code: 'sample_book', name: 'Sample ratebook', data: { BookEdition: '2' } }],
  }));
  await page.route('**/api/ratebooks/4', route => route.fulfill({
    json: { id: 4, code: 'sample_book', name: 'Sample ratebook', data: { BookEdition: '2' } },
  }));
  await page.route('**/api/ratebooks/4/routines?**', route => route.fulfill({
    json: [{ id: 12, code: 'base_factor', name: 'Base factor' }],
  }));
  await page.route('**/api/rate-routines/12/steps?**', route => route.fulfill({
    json: [{ id: 52, ordinal: 1, name: 'Lookup factor', data: { operands: [{ TableCode: 'base_table' }] } }],
  }));
  await page.route('**/api/agent/execute', async route => {
    expect(route.request().postDataJSON().routine_step_id).toBe(52);
    await route.fulfill({ json: { id: 7, status: 'completed' } });
  });
  await page.route('**/api/agent/executions/7', route => route.fulfill({
    json: { id: 7, status: 'completed', result: {
      answer: 'Looks up the base factor.',
      source_citations: [{ source_id: 42, path: 'sample.xml', excerpt: 'Indexed evidence' }],
    } },
  }));
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'AI Workspace' })).toBeVisible();
  await page.getByRole('navigation').getByRole('link', { name: 'Ratebooks', exact: true }).click();
  await page.getByRole('button', { name: /Sample ratebook/ }).click();
  await expect(page.getByRole('heading', { name: 'Sample ratebook' })).toBeVisible();
  await page.getByRole('button', { name: 'Rate Routines', exact: true }).click();
  await page.getByRole('button', { name: 'Base factor', exact: true }).click();
  await page.getByText('Step 1 · Lookup factor').locator('..').getByRole('button', { name: 'Explain with AI' }).click();
  await expect(page.getByText('Looks up the base factor.')).toBeVisible();
  await expect(page.getByText('sample.xml · Source 42')).toBeVisible();
});

test('an API authorization error is visible after connecting', async ({ page }) => {
  await page.route('**/api/agent/execute', route => route.fulfill({
    status: 401,
    json: { detail: 'A configured access token is required' },
  }));
  await page.goto('/');
  await page.getByRole('button', { name: 'Connect API' }).click();
  await page.getByLabel('Workspace access token').fill('bad-token');
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await page.getByLabel('Your question').fill('Explain rating.');
  await page.getByRole('button', { name: 'Ask AI' }).click();
  await expect(page.getByRole('alert')).toContainText('A configured access token is required');
});

test('the agent displays streamed execution progress and linked evidence', async ({ page }) => {
  await page.addInitScript(() => sessionStorage.setItem('sesvive-access', 'browser-test-token'));
  await page.route('**/api/agent/execute', route => route.fulfill({
    status: 202,
    json: { id: 7, kind: 'agent', status: 'queued', done: 0 },
  }));
  await page.route('**/api/agent/executions/7/events', route => route.fulfill({
    contentType: 'text/event-stream',
    body: 'data: {"id":7,"status":"completed","done":3,"total":3}\n\n',
  }));
  await page.route('**/api/agent/executions/7', route => route.fulfill({
    json: { id: 7, kind: 'agent', status: 'completed', done: 3, total: 3, result: {
      answer: 'The source describes the rate routine. [42]',
      source_citations: [{ source_id: 42, path: 'sample.xml', location: { line: 12 }, excerpt: 'Indexed evidence' }],
    } },
  }));
  await page.goto('/agent');
  await page.getByLabel('Your question').fill('Show the rate routine.');
  await page.getByRole('button', { name: 'Ask AI' }).click();

  await expect(page.getByText('The source describes the rate routine. [42]', { exact: true })).toBeVisible();
  await page.getByText('sample.xml', { exact: false }).click();
  await expect(page.getByText('Indexed evidence', { exact: true })).toBeVisible();
});
