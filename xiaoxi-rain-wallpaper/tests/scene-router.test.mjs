import test from 'node:test';
import assert from 'node:assert/strict';
import { chooseAutoScene, resolveTargetScene, isLoopbackEndpoint } from '../src/scene-router.mjs';

const NOW = 1796045000;

test('loopback endpoint validator only accepts http loopback', () => {
  assert.equal(isLoopbackEndpoint('http://127.0.0.1:3018'), true);
  assert.equal(isLoopbackEndpoint('http://localhost:3018'), true);
  assert.equal(isLoopbackEndpoint('https://evil.com'), false);
});

test('chooseAutoScene maps sleeping/groggy -> sleeping', () => {
  assert.equal(
    chooseAutoScene({ ok: true, vitals: { isAsleep: true }, emotion: { primaryKind: 'calm', intensity: 0 } }, NOW),
    'sleeping',
  );
  assert.equal(
    chooseAutoScene({ ok: true, vitals: { isAsleep: false }, emotion: { primaryKind: 'groggy', intensity: 0.45 } }, NOW),
    'sleeping',
  );
});

test('chooseAutoScene maps craving or recent meal -> eating', () => {
  assert.equal(
    chooseAutoScene({ ok: true, vitals: { isAsleep: false }, emotion: { primaryKind: 'craving', intensity: 0.4 } }, NOW),
    'eating',
  );
  assert.equal(
    chooseAutoScene(
      {
        ok: true,
        vitals: { isAsleep: false },
        emotion: { primaryKind: 'happy', intensity: 0.5 },
        events: [{ id: '1', ts: NOW - 120, kind: 'meal_boost' }],
      },
      NOW,
    ),
    'eating',
  );
});

test('chooseAutoScene maps shy/touched/missingMaster -> peeking', () => {
  assert.equal(
    chooseAutoScene({ ok: true, vitals: { isAsleep: false }, emotion: { primaryKind: 'shy', intensity: 0.5 } }, NOW),
    'peeking',
  );
  assert.equal(
    chooseAutoScene({ ok: true, vitals: { isAsleep: false }, emotion: { primaryKind: 'calm', intensity: 0, missingMaster: 0.72 } }, NOW),
    'peeking',
  );
});

test('chooseAutoScene maps active browsing/happy -> coding and upset/calm -> staring', () => {
  assert.equal(
    chooseAutoScene(
      {
        ok: true,
        vitals: { isAsleep: false },
        bot: { qqPhase: 'idle' },
        emotion: { primaryKind: 'calm', intensity: 0 },
        events: [{ id: '2', ts: NOW - 60, kind: 'group_lurk' }],
      },
      NOW,
    ),
    'coding',
  );
  assert.equal(
    chooseAutoScene({ ok: true, vitals: { isAsleep: false }, emotion: { primaryKind: 'upset', intensity: 0.55 } }, NOW),
    'staring',
  );
  assert.equal(chooseAutoScene(null, NOW), 'staring');
});

test('resolveTargetScene respects interaction override, manual lock, and full mode precedence', () => {
  const live = { ok: true, vitals: { isAsleep: true }, emotion: { primaryKind: 'calm', intensity: 0 } };
  assert.deepEqual(
    resolveTargetScene({ playMode: 'smart', manualScene: 'auto', liveState: live, nowMs: NOW * 1000 }),
    { scene: 'sleeping', reason: 'auto' },
  );
  assert.deepEqual(
    resolveTargetScene({
      playMode: 'full',
      manualScene: 'auto',
      override: { scene: 'eating', until: NOW * 1000 + 5000, reason: 'feed' },
      liveState: live,
      nowMs: NOW * 1000,
    }),
    { scene: 'eating', reason: 'feed' },
  );
  assert.deepEqual(
    resolveTargetScene({ playMode: 'smart', manualScene: 'coding', liveState: live, nowMs: NOW * 1000 }),
    { scene: 'coding', reason: 'manual' },
  );
  assert.deepEqual(
    resolveTargetScene({ playMode: 'full', manualScene: 'auto', liveState: live, nowMs: NOW * 1000 }),
    { scene: 'full', reason: 'full' },
  );
});
