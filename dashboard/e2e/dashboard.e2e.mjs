// End-to-end test of the dashboard against an API serving ISOLATED factory state (never the real .factory).
// Usage: PLAYWRIGHT_CORE=<path to playwright-core> CHROME=<browser exe> BASE=http://127.0.0.1:8765 SHOTS=<dir> node dashboard.e2e.mjs
// Uses an already-installed playwright-core and a system browser: nothing is downloaded.
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';
import assert from 'node:assert/strict';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE || 'playwright-core');
const BASE = process.env.BASE || 'http://127.0.0.1:8765';
const SHOTS = process.env.SHOTS || 'e2e-shots';
const FIXTURE = 'Dashboard E2E fixture';
mkdirSync(SHOTS, { recursive: true });

const results = [];
async function step(name, fn) {
  try { await fn(); results.push(['PASS', name]); console.log('PASS', name); }
  catch (e) { results.push(['FAIL', name, e.message]); console.log('FAIL', name, '\n  ', e.message.split('\n')[0]); }
}

const browser = await chromium.launch({ executablePath: process.env.CHROME, headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));
const go = async (hash) => { await page.goto(BASE + '/#/' + hash); await page.waitForLoadState('networkidle'); };
const shot = (name) => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true, animations: 'disabled' });
const SECTIONS = ['overview', 'tasks', 'workflows', 'agents', 'knowledge', 'github', 'analytics', 'settings'];

await step('overview loads with real counts and runtime connection status', async () => {
  await page.goto(BASE + '/');
  await page.evaluate(() => localStorage.setItem('factory-theme', 'light'));
  await go('overview');
  await page.getByRole('heading', { name: 'Overview', level: 1 }).waitFor();
  await page.getByText('no live connection').first().waitFor();
  await page.getByText('Pending approvals').waitFor();
  assert.match(await page.locator('.stat', { hasText: 'Pending approvals' }).innerText(), /\b1\b/);
});

await step('every section renders in light mode', async () => {
  for (const s of SECTIONS) {
    await go(s);
    await page.locator('.page').first().waitFor();
    await page.waitForFunction(() => !document.body.innerText.includes('Loading…'), null, { timeout: 10000 });
    assert.equal(await page.locator('.error').count(), 0, s + ' shows an error');
    await shot('light-' + s);
  }
});

await step('submitting a natural-language request queues it in the inbox', async () => {
  await go('tasks');
  await page.getByLabel('Describe the change in plain language').fill('Show the order total on the checkout page');
  await page.locator('select').first().selectOption('new-feature');
  await page.getByRole('button', { name: 'Queue request' }).click();
  await page.getByText(/Queued as request #\d+/).waitFor();
  await page.locator('.tbl td', { hasText: 'Show the order total on the checkout page' }).waitFor();
});

await step('task opens by title (no run id typed) and pause/resume go through the engine', async () => {
  await go('tasks');
  await page.locator('.taskRow', { hasText: FIXTURE }).click();
  await page.getByRole('heading', { name: new RegExp(FIXTURE) }).waitFor();
  await page.getByRole('button', { name: 'Pause' }).click();
  await page.locator('.headRight .badge', { hasText: 'paused' }).waitFor();
  await page.getByRole('button', { name: 'Resume' }).click();
  await page.getByRole('button', { name: 'Pause' }).waitFor();
});

await step('workflow graph shows stages and the stage drawer shows evidence and policy', async () => {
  await page.getByRole('tab', { name: 'Workflow' }).click();
  await page.locator('svg .gnode').first().waitFor();
  assert.equal(await page.locator('svg .gnode').count(), 2);
  await page.locator('svg .gnode', { hasText: 'review' }).first().click();
  await page.getByRole('dialog').getByText('Synthetic fixture evidence').waitFor();
  await page.getByRole('dialog').getByRole('heading', { name: 'Policy' }).waitFor();
  await shot('light-workflow-drawer');
  await page.keyboard.press('Escape');
});

await step('quality panel distinguishes passed, not configured and acceptance status', async () => {
  await page.getByRole('tab', { name: 'Quality' }).click();
  await page.getByText('Playwright').waitFor();
  await page.locator('.check', { hasText: 'Playwright' }).getByText('not configured').waitFor();
  await page.getByText('The checkpoint can be presented and decided from the dashboard').waitFor();
});

await step('agents page shows invocations and guard log annotations without rewriting entries', async () => {
  await go('agents');
  await page.getByText('Agent invocations').waitFor();
  await page.getByText('Annotation').first().waitFor();
  await page.getByText('Fixture: synthetic entry for the dashboard E2E test').waitFor();
});

await step('a state change without the session token is refused (403)', async () => {
  const status = await page.evaluate(async () => (await fetch('/api/requests', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"text":"x"}' })).status);
  assert.equal(status, 403);
});

await step('checkpoint must be presented first, then the decision is bound to it', async () => {
  await go('tasks');
  await page.locator('.taskRow', { hasText: FIXTURE }).click();
  await page.getByRole('button', { name: 'Present checkpoint for review' }).click();
  await page.getByText(/Completed stages covered/).waitFor();
  await shot('light-checkpoint');
  await page.getByLabel(/Note \(required/).fill('E2E harness test on a synthetic fixture in isolated state; not an operator decision');
  await page.getByRole('button', { name: 'Approve' }).click();
  await page.locator('.headRight .badge', { hasText: 'completed' }).waitFor({ timeout: 10000 });
});

await step('memory review keeps show-then-decide with a required note', async () => {
  await go('knowledge');
  await page.getByRole('button', { name: 'Review' }).first().click();
  await page.getByText('formatting to dollars happens only in the frontend').waitFor();
  await page.getByPlaceholder('Note (required)').fill('E2E harness: synthetic memory proposal');
  await page.getByRole('button', { name: 'Approve' }).click();
  await page.getByText('Approved memory (1)').waitFor();
  await page.getByRole('button', { name: 'fixture-notes.md' }).click();
  await page.getByText('Totals are integer cents.').first().waitFor();
});

await step('analytics shows measured values, marks unavailable data and applies filters', async () => {
  await go('analytics');
  await page.getByText('Task success rate').waitFor();
  await page.locator('.stat', { hasText: 'Cost' }).getByText('not available').waitFor();
  await page.locator('label', { hasText: 'Task type' }).locator('select').selectOption({ index: 1 });
  await page.waitForLoadState('networkidle');
  await page.getByText(/computed from engine records for \d+ task/).waitFor();
});

await step('every section renders in dark mode', async () => {
  await go('overview');
  await page.getByRole('radio', { name: 'dark' }).click();
  assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'dark');
  for (const s of [...SECTIONS, 'tasks/' + (await page.evaluate(async () => (await (await fetch('/api/tasks')).json()).find((t) => t.title.startsWith('Dashboard E2E')).id)) + '/workflow']) {
    await go(s);
    await page.waitForFunction(() => !document.body.innerText.includes('Loading…'), null, { timeout: 10000 });
    await shot('dark-' + s.split('/')[0] + (s.includes('/') ? '-detail' : ''));
  }
});

await step('responsive layout on a phone-sized viewport', async () => {
  await page.setViewportSize({ width: 390, height: 844 });
  await go('overview');
  await page.getByRole('button', { name: 'Menu' }).click();
  await page.locator('.nav.open').waitFor();
  await shot('mobile-menu');
  await page.locator('.nav a', { hasText: 'Tasks' }).click();
  await page.getByRole('heading', { name: 'Tasks', level: 1 }).waitFor();
  await shot('mobile-tasks');
});

await step('no uncaught page errors', async () => assert.deepEqual(errors, [], errors.join(' | ')));

await browser.close();
const failed = results.filter((r) => r[0] === 'FAIL');
console.log(`\n${results.length - failed.length}/${results.length} passed`);
process.exit(failed.length ? 1 : 0);
