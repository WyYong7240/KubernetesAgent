// Opt-in browser presentation check with explicit HTTP fixtures, no live writes.
// Build k8sAgentUI first. Requires playwright on NODE_PATH and installed Chrome.
const { chromium } = require('playwright');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const id = '12345678-1234-4234-8234-123456789abc';
const stamp = '2026-10-23T09:00:00Z';
const order = { id, status: 'PLAN_READY', automation_mode: 'auto_triage', priority: 100,
  attempt_count: 0, auto_retry_count: 0, analysis_generation: 2, lease_generation: 1,
  created_at: stamp, updated_at: stamp, allowed_actions: ['reanalyze', 'cancel'],
  source: 'browser-fixture', root_cause_summary: '浏览器验收：Deployment 修复计划',
  scope: { cluster: 'ui-test', namespace: 'social-network', workload: { kind: 'Deployment', name: 'api' } },
  root_cause_events: [{ source: 'browser-fixture', payload: { source: 'browser-fixture',
    root_cause: { summary: '浏览器验收：Deployment 修复计划' },
    scope: { cluster: 'ui-test', namespace: 'social-network', workload: { kind: 'Deployment', name: 'api' } } } }], audit_events: [], context: null,
  analysis_request: { status: 'CONFIRMED', run_id: id, agent_session_id: id,
    context_version: 1, input_hash: 'a'.repeat(64), imported_at: stamp,
    result: { output_version: 1, diagnosis: { summary: '浏览器测试替身：扩容候选通过静态策略，尚未执行。', simulated: false },
      command_drafts: [], evidence_refs: ['ev-1'] } },
  command_plans: [
    { id: 'old-plan', version: 1, accepted: false, intent: 'change', current: false, plan_hash: 'b'.repeat(64),
      payload: { risk_level: 'medium', reasons: ['target_uid_mismatch'], candidate: {
        display_command: 'kubectl scale deployment/api --replicas 3 -n social-network', rationale: '历史目标已变化' } } },
    { id: 'new-plan', version: 2, accepted: true, intent: 'change', current: true, plan_hash: 'c'.repeat(64),
      payload: { risk_level: 'medium', reasons: [], execution_enabled: false,
        candidate: { display_command: 'kubectl scale deployment/api --replicas 4 -n social-network', rationale: '根据容量证据增加副本',
          expected_change: '副本数 3 → 4', failure_action: 'restore_replicas',
          preconditions: [{ uid: 'uid-current', resource_version: '123', replicas: 3 }],
          verification: [{ metric: 'deployment_available_replicas', operator: '>=', threshold: 4, window_seconds: 300 }] } } },
  ],
};

(async () => {
  const server = http.createServer((req, res) => {
    const relative = new URL(req.url, 'http://localhost').pathname;
    const file = path.join(root, 'k8sAgentUI/dist', relative === '/' ? 'index.html' : relative);
    const mime = file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html';
    res.setHeader('Content-Type', mime);
    try { res.end(fs.readFileSync(file)); } catch { res.writeHead(404).end(); }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ channel: 'chrome', headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    await page.route('**/api/**', async route => {
      const url = route.request().url();
      const response = url.endsWith('/auth/me') ? {user_id:'ui-test',roles:['viewer','operator','admin'],mode:'development',csrf_token:''}
        : url.includes('/search') ? { items: [order], total: 1, page: 1, page_size: 12 }
        : url.endsWith('/session') ? { messages: [], runs: [], command_plans: order.command_plans } : order;
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(response) });
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/#/orders/${id}?tab=analysis`);
    await page.getByText('计划 v2 · 变更候选', { exact: true }).waitFor();
    assert(await page.getByText('静态通过', { exact: true }).isVisible());
    assert(await page.getByText('策略拒绝', { exact: true }).isVisible());
    await page.locator('article.context-summary').first().scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(root, 'docs/images/pr6-plans.png') });
    await page.locator('article.context-summary details summary').first().click();
    assert((await page.locator('article.context-summary').first().innerText()).includes('uid-current'));
    await page.locator('article.context-summary details summary').first().click();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('article.context-summary').first().scrollIntoViewIfNeeded();
    const width = await page.evaluate(() => [document.documentElement.scrollWidth, innerWidth]);
    assert(width[0] <= width[1] + 1, `mobile overflow: ${width}`);
    await page.screenshot({ path: path.join(root, 'docs/images/pr6-plans-mobile.png') });
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ result: 'ok', desktop: true, mobile: true, policy_states: true, page_errors: errors }));
  } finally {
    if (browser) await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
