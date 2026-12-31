// V2.1 review model in the dashboard, against the isolated fixture of reviews_fixture.py (never the real .factory).
// Usage: python dashboard/e2e/reviews_fixture.py <dir> --serve 8770   (then, from dashboard/e2e:)
//        PLAYWRIGHT_CORE=<path to playwright-core> CHROME=<browser exe> BASE=http://127.0.0.1:8770 SHOTS=<dir> node reviews.e2e.mjs
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';
import assert from 'node:assert/strict';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE || 'playwright-core');
const BASE = process.env.BASE || 'http://127.0.0.1:8770';
const SHOTS = process.env.SHOTS || 'e2e-shots';
mkdirSync(SHOTS, { recursive: true });

const results = [];
async function step(name, fn) {
  try { await fn(); results.push(['PASS', name]); console.log('PASS', name); }
  catch (e) { results.push(['FAIL', name, e.message]); console.log('FAIL', name, '\n  ', e.message.split('\n')[0]); }
}
const browser = await chromium.launch({ executablePath: process.env.CHROME, headless: true });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));
const shot = (name) => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true, animations: 'disabled' });
const open = async (title) => {
  await page.goto(BASE + '/#/tasks'); await page.waitForLoadState('networkidle');
  await page.locator('.taskRow', { hasText: title }).click();
  await page.getByRole('heading', { name: title }).waitFor();
};
const reviewStep = (label) => page.locator('.reviewStep', { hasText: label });
const PLAN = 'Review 1 of 2 · Plan', FINAL = 'Review 2 of 2 · Final approval';

await step('two-review workflow: two human review points with the autonomous stretch between them', async () => {
  await page.goto(BASE + '/'); await page.evaluate(() => localStorage.setItem('factory-theme', 'light'));
  await open('Fixture A plan review');
  assert.equal(await page.locator('.reviewTrack .reviewStep').count(), 2);
  await reviewStep(PLAN).getByText('waiting for you').waitFor();
  await page.locator('.reviewAuto', { hasText: 'Autonomous' }).getByText(/implementation, migration, tests/).waitFor();
  await reviewStep(FINAL).getByText(/not eligible yet: \d+ gates not passed/).waitFor();
  await page.locator('.stageRow', { hasText: 'Contract approval' }).getByText(PLAN).waitFor();
  await shot('reviews-plan-waiting');
});

await step('plan approval: the consolidated report is shown, then the decision is bound to it', async () => {
  const card = page.locator('.checkpoint');
  await card.getByText(PLAN).first().waitFor();
  await card.getByRole('button', { name: 'Present checkpoint for review' }).click();
  const report = card.locator('details.reviewReport');
  await report.locator('summary', { hasText: 'Impact report and consolidated plan' }).waitFor();
  for (const text of ['Review 1 of 2: plan', 'Impact report', 'Database prerequisites', 'add_column tasks.due_at']) await report.getByText(text).first().waitFor();
  await shot('reviews-plan-presented');
  await card.getByLabel(/Note \(required/).fill('Fixture: plan approved in the dashboard E2E (isolated state, not an operator decision)');
  await card.getByRole('button', { name: 'Approve' }).click();
  await reviewStep(PLAN).getByText('approved').waitFor({ timeout: 10000 });
  assert.equal(await page.locator('.checkpoint').count(), 0, 'no further approval is requested after the plan review');
});

await step('migration status: prerequisites and the plan-bound migration with its introspected schema', async () => {
  await open('Fixture B final review');
  await page.locator('.stageRow', { hasText: 'Database prerequisites (engine)' }).locator('.badge', { hasText: 'completed' }).waitFor();
  const mig = page.locator('.stageRow', { hasText: 'Local test migration (engine, plan-bound)' });
  await mig.locator('.badge', { hasText: 'completed' }).waitFor();
  await mig.click();
  const drawer = page.getByRole('dialog');
  for (const text of ['Schema (introspected from the database): add_column tasks.due_at', 'schema matches the approved scope', 'Applied: db/migrations/0002_due_at.sql'])
    await drawer.getByText(text, { exact: false }).first().waitFor();
  await shot('reviews-migration-drawer');
  await page.keyboard.press('Escape');
});

await step('exceptional blocker: shown as needing the operator, with no approval offered', async () => {
  await open('Fixture C scope blocker');
  const alert = page.getByRole('alert').filter({ hasText: 'exceptional blocker' });
  await alert.getByText(/migration scope violation, not in the approved plan: create_table audit_log/).first().waitFor();
  assert.equal(await page.locator('.checkpoint').count(), 0, 'a blocked task offers no checkpoint');
  await page.locator('.stageRow', { hasText: 'Local test migration' }).locator('.badge', { hasText: 'failed' }).waitFor();
  await reviewStep(FINAL).getByText(/not eligible yet: \d+ gates? not passed/).waitFor();
  await shot('reviews-blocker');
});

await step('final approval eligibility: offered only once every gate passed, then completes the task', async () => {
  await open('Fixture B final review');
  await reviewStep(PLAN).getByText('approved').waitFor();
  await reviewStep(FINAL).getByText('waiting for you').waitFor();
  const card = page.locator('.checkpoint');
  await card.getByText(FINAL).first().waitFor();
  await card.getByRole('button', { name: 'Present checkpoint for review' }).click();
  const report = card.locator('details.reviewReport');
  await report.locator('summary', { hasText: 'Final report' }).waitFor();
  for (const text of ['Review 2 of 2: final', 'Changed files', 'db/migrations/0002_due_at.sql']) await report.getByText(text).first().waitFor();
  await shot('reviews-final-presented');
  await card.getByLabel(/Note \(required/).fill('Fixture: final approval in the dashboard E2E (isolated state, not an operator decision)');
  await card.getByRole('button', { name: 'Approve' }).click();
  await page.locator('.headRight .badge', { hasText: 'completed' }).waitFor({ timeout: 10000 });
  await reviewStep(FINAL).getByText('approved').waitFor();
});

await step('no uncaught page errors', async () => assert.deepEqual(errors, [], errors.join(' | ')));
await browser.close();
const failed = results.filter((r) => r[0] === 'FAIL');
console.log(`\n${results.length - failed.length}/${results.length} passed`);
process.exit(failed.length ? 1 : 0);
