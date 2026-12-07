import test from 'node:test';
import assert from 'node:assert/strict';
import {
  XiaoXiBridge,
  isLoopbackEndpoint,
  normalizeEndpoint,
  mapTransitionToInteract,
} from '../src/xiaoxi-bridge.mjs';

test('loopback endpoint validation strictly rejects external hosts and non-http schemes', () => {
  assert.equal(isLoopbackEndpoint('http://127.0.0.1:3018'), true);
  assert.equal(isLoopbackEndpoint('http://localhost:3018'), true);
  assert.equal(isLoopbackEndpoint('https://127.0.0.1:3018'), false);
  assert.equal(isLoopbackEndpoint('http://192.168.1.2:3018'), false);
  assert.equal(isLoopbackEndpoint('https://example.com'), false);
  assert.equal(normalizeEndpoint('https://evil.example/foo'), 'http://127.0.0.1:3018');
  assert.equal(normalizeEndpoint('http://127.0.0.1:3018///'), 'http://127.0.0.1:3018');
});

test('companion transitions map accurately to XiaoXi wallpaper interact payloads', () => {
  assert.deepEqual(mapTransitionToInteract('touch.head.release', {}), { kind: 'pat' });
  assert.deepEqual(mapTransitionToInteract('emotion.comforted', {}), { kind: 'pat' });
  assert.deepEqual(
    mapTransitionToInteract('touch.cheek.release', { pinchCount: 2 }, { side: 'right' }),
    { kind: 'pinch', count: 2, side: 'right' },
  );
  assert.deepEqual(mapTransitionToInteract('emotion.cry', { pinchCount: 4 }, { side: 'left' }), {
    kind: 'pinch',
    count: 4,
    side: 'left',
  });
  assert.deepEqual(mapTransitionToInteract('emotion.hug', {}), { kind: 'hug' });
  assert.deepEqual(mapTransitionToInteract('meal.start', {}), { kind: 'feed' });
  assert.deepEqual(mapTransitionToInteract('study.start', { studyCycleMs: 15 * 60000 }), {
    kind: 'study_start',
    minutes: 15,
  });
  assert.deepEqual(mapTransitionToInteract('study.attention', {}), { kind: 'study_tired' });
  assert.deepEqual(mapTransitionToInteract('study.rest', {}), { kind: 'study_end' });
  assert.equal(mapTransitionToInteract('touch.cancel', {}), null);
  assert.equal(mapTransitionToInteract('emotion.settle', {}), null);
});

test('XiaoXiBridge polls with token header, deduplicates events, emits fresh whisper once, and sends interactions', async () => {
  const calls = [];
  const events = [];
  const whispers = [];
  const acks = [];
  const statuses = [];
  let pollTurn = 0;

  const mockFetch = async (url, init) => {
    calls.push({ url, method: init.method, headers: init.headers, body: init.body });
    if (url.endsWith('/api/wallpaper/state')) {
      pollTurn++;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          vitals: { energy: 90, affection: 100, valence: 0.7 },
          emotion: { primaryKind: 'happy', primaryLabel: '开心', visual: { code: 'HAPPY', pinchMood: 0 } },
          events:
            pollTurn === 1
              ? [
                  { id: 'e1', kind: 'a', note: 'first' },
                  { id: 'e2', kind: 'b', note: 'second' },
                  { id: 'e3', kind: 'c', note: 'third' },
                ]
              : [
                  { id: 'e2', kind: 'b', note: 'second' },
                  { id: 'e3', kind: 'c', note: 'third' },
                  { id: 'e4', kind: 'd', note: 'fourth' },
                ],
          latestWhisper:
            pollTurn === 1
              ? { id: 'e3', tag: '初始', text: '旧消息不弹' }
              : { id: 'e4', tag: '新动态', text: '新心声弹一次' },
        }),
      };
    }
    if (url.endsWith('/api/wallpaper/interact')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, kind: 'feed', message: '干饭补能 +5 精力！' }),
      };
    }
    throw new Error('unexpected url');
  };

  const bridge = new XiaoXiBridge({
    endpoint: 'http://127.0.0.1:3018',
    token: 'secret-local-token-123456',
    fetchImpl: mockFetch,
    onEvent: (ev) => events.push(ev.id),
    onWhisper: (w) => whispers.push(w.id),
    onAck: (p, d) => acks.push(`${p.kind}:${d.message}`),
    onStatus: (s) => statuses.push(s.connected),
  });

  await bridge.poll();
  bridge.stopTimer();
  assert.equal(bridge.connected, true);
  assert.deepEqual(events, ['e2', 'e3']); // primed with latest 2 only
  assert.deepEqual(whispers, []); // initial whisper does not pop on boot
  assert.equal(calls[0].headers['X-XiaoXi-Wallpaper-Token'], 'secret-local-token-123456');

  await bridge.poll();
  bridge.stopTimer();
  assert.deepEqual(events, ['e2', 'e3', 'e4']); // only new event added
  assert.deepEqual(whispers, ['e4']); // fresh whisper fired once

  await bridge.poll();
  bridge.stopTimer();
  assert.deepEqual(whispers, ['e4']); // not duplicated

  await bridge.sendInteract({ kind: 'feed' });
  bridge.stopTimer();
  assert.deepEqual(acks, ['feed:干饭补能 +5 精力！']);
  assert.deepEqual(statuses, [true]);
});

test('XiaoXiBridge degrades silently to offline mode when dashboard is unreachable', async () => {
  const statuses = [];
  const bridge = new XiaoXiBridge({
    endpoint: 'http://127.0.0.1:3018',
    token: 'secret-local-token-123456',
    fetchImpl: async () => {
      throw new Error('ECONNREFUSED');
    },
    onStatus: (s) => statuses.push(s),
  });
  const res = await bridge.poll();
  bridge.stopTimer();
  assert.equal(res, null);
  assert.equal(bridge.connected, false);
  assert.equal(bridge.lastError, 'ECONNREFUSED');
});
