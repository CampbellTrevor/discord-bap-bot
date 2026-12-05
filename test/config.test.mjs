import test from 'node:test';
import assert from 'node:assert/strict';
import { loadConfig } from '../src/config.mjs';

const roles = [
  {},
  { BOT_ROLE: 'portal', WORKER_SECRET: 'x'.repeat(32) },
  { BOT_ROLE: 'worker', WORKER_SECRET: 'x'.repeat(32), WORKER_URL: 'https://portal.example',
    DISCORD_TOKEN: 'test-token', DISCORD_CLIENT_ID: '123456789012345678' },
];

test('idle disconnect is disabled by default and explicitly with zero in every role', () => {
  for (const env of roles) {
    assert.equal(loadConfig(env).idleDisconnectMs, 0);
    assert.equal(loadConfig({ ...env, IDLE_DISCONNECT_MS: '0' }).idleDisconnectMs, 0);
    assert.equal(loadConfig({ ...env, IDLE_DISCONNECT_MS: '' }).idleDisconnectMs, 0);
  }
});

test('positive idle disconnect timeouts remain opt-in within their existing bounds', () => {
  for (const value of [10000, 300000, 3600000]) {
    assert.equal(loadConfig({ IDLE_DISCONNECT_MS: String(value) }).idleDisconnectMs, value);
  }
});

test('idle disconnect rejects invalid values without loosening positive timeout bounds', () => {
  for (const value of ['-1', '1', '9999', '10000.5', '3600001', 'NaN', 'Infinity', 'disabled']) {
    assert.throws(() => loadConfig({ IDLE_DISCONNECT_MS: value }), /IDLE_DISCONNECT_MS/);
  }
});
