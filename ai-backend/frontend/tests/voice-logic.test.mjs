/* voice.js 纯逻辑单测：分段、水印判定、能力探测。
   浏览器行为（录音、播放、按钮状态）由 voice-harness 的 Playwright 联调覆盖。 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Script, createContext } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');

function loadVoice(navPatch = {}) {
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    Blob: class Blob {},
    URL: { createObjectURL: () => 'blob:stub' },
    navigator: { userAgent: '', mediaDevices: undefined, ...navPatch },
    location: { hostname: '127.0.0.1' },
    isSecureContext: true,
  };
  sandbox.window = sandbox;
  sandbox.fetch = async () => { throw new Error('not stubbed'); };
  createContext(sandbox);
  new Script(readFileSync(join(frontend, 'voice.js'), 'utf8')).runInContext(sandbox);
  return sandbox;
}

test('voice.js 暴露双向语音接口', () => {
  const sandbox = loadVoice();
  assert.equal(typeof sandbox.NexusVoice.speak, 'function');
  assert.equal(typeof sandbox.NexusVoice.stop, 'function');
  assert.equal(typeof sandbox.NexusVoice.extractSpeakable, 'function');
  assert.equal(typeof sandbox.NexusVoice.micSupported, 'function');
});

test('splitText 把长文切成不超过 300 字的片段且不丢内容', () => {
  const { NexusVoice } = loadVoice();
  const sentence = '这是一句用来测试语音分段的中文。';
  const text = sentence.repeat(80);
  const parts = NexusVoice.__test.splitText(text);
  assert.ok(parts.length > 1);
  for (const part of parts) {
    assert.ok(part.length <= NexusVoice.__test.TTS_CHUNK_CHARS, `片段超长：${part.length}`);
    assert.ok(part.trim().length > 0);
  }
  const joined = parts.join('');
  assert.equal(joined.replace(/\s+/g, ''), text.replace(/\s+/g, ''));
});

test('splitText 保留标点边界，空文本返回空数组', () => {
  const { NexusVoice } = loadVoice();
  assert.equal(NexusVoice.__test.splitText('   ').length, 0);
  const parts = NexusVoice.__test.splitText('第一句。第二句！第三句？');
  assert.ok(parts.length >= 1);
  assert.ok(parts.join('').includes('第二句'));
});

test('微信 UA 与安全环境判定', () => {
  const wechat = loadVoice({ userAgent: 'Mozilla/5.0 MicroMessenger/8.0.40' });
  assert.equal(wechat.NexusVoice.isWeChat(), true);

  const chrome = loadVoice({ userAgent: 'Mozilla/5.0 Chrome/120' });
  assert.equal(chrome.NexusVoice.isWeChat(), false);
  assert.equal(chrome.NexusVoice.isSecureEnv(), true);

  const insecure = loadVoice();
  insecure.isSecureContext = false;
  insecure.location.hostname = 'example.com';
  assert.equal(insecure.NexusVoice.isSecureEnv(), false);
});

test('没有 mediaDevices / MediaRecorder 时判定为不支持录音', () => {
  const sandbox = loadVoice();
  assert.equal(sandbox.NexusVoice.micSupported(), false);

  sandbox.navigator.mediaDevices = { getUserMedia: () => {} };
  sandbox.MediaRecorder = function MediaRecorder() {};
  assert.equal(sandbox.NexusVoice.micSupported(), true);
});
