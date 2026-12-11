/* 聊天主界面 Markdown 流式渲染契约测试。
   node --test tests/chat-markdown-stream.test.mjs */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { createRequire } from 'node:module';
import { Script, createContext } from 'node:vm';

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (name) => readFileSync(join(frontend, name), 'utf8');
const require = createRequire(import.meta.url);
const marked = require('../vendor/marked.min.js');

const indexHtml = read('index.html');
const appJs = read('app.js');
const appCss = read('app.css');
const highlightJs = read('vendor/highlight.min.js');
const highlightCss = read('vendor/highlight-github-dark.min.css');

const sendBody = appJs.slice(
  appJs.indexOf('async function runChatStream'),
  appJs.indexOf('function collectMessages()')
);

test('主聊天加载本地 highlight.js 与主题，且排在 app.js 之前', () => {
  assert.match(indexHtml, /vendor\/highlight\.min\.js\?v=1/);
  assert.match(indexHtml, /vendor\/highlight-github-dark\.min\.css\?v=1/);
  const appScript = indexHtml.search(/app\.js\?v=\d+/);
  assert.ok(indexHtml.indexOf('vendor/highlight.min.js') < appScript);
  assert.ok(indexHtml.indexOf('vendor/marked.min.js') < appScript);
  assert.match(highlightJs, /highlightAuto/);
  assert.match(highlightCss, /\.hljs-keyword/);
});

test('marked 代码块语言类与 highlight.js 实际高亮可用', () => {
  const markdownHtml = marked.parse('```python\nprint("x")\n```');
  assert.match(markdownHtml, /class="language-python"/);

  const ctx = { console };
  createContext(ctx);
  new Script(highlightJs).runInContext(ctx);
  const highlighted = ctx.hljs.highlight('print("x")', { language: 'python' }).value;
  assert.match(highlighted, /hljs-built_in/);
  assert.match(highlighted, /hljs-string/);
  assert.match(highlighted, /print/);
});

test('Markdown 渲染保持 marked + DOMPurify 清洗链路', () => {
  const renderer = appJs.slice(
    appJs.indexOf('function sanitizeHtml(html)'),
    appJs.indexOf('function normalizeCodeLang')
  );
  assert.match(renderer, /marked\.parse\(String\(text\)\)/);
  assert.match(renderer, /sanitizeHtml\(html\)/);
  assert.match(appJs, /USE_PROFILES: \{ html: true \}/);
});

test('代码块自动识别语言、高亮并创建一键复制按钮', () => {
  const decorate = appJs.slice(
    appJs.indexOf('function decorateCodeBlocks(root)'),
    appJs.indexOf('function renderWebResults')
  );
  assert.ok(decorate.includes("find(c => /^language-/.test(c))"));
  assert.match(decorate, /hljs\.highlight/);
  assert.match(decorate, /hljs\.highlightAuto/);
  assert.match(decorate, /classList\.add\('hljs'\)/);
  assert.match(decorate, /\.code-lang/);
  assert.match(decorate, /copyTextToClipboard/);
  assert.match(decorate, /button\.className = 'code-copy'/);
  assert.match(decorate, /setAttribute\('aria-label', '复制代码'\)/);
});

test('SSE content 实时重绘 Markdown，并显示流式光标', () => {
  assert.match(sendBody, /bubble\.innerHTML = renderMarkdown\(fullAnswer\)/);
  assert.match(sendBody, /setStreamingCursor\(true\)/);
  assert.match(sendBody, /classList\.toggle\('is-streaming'/);
  assert.match(appCss, /\.bubble\.is-streaming::after/);
  assert.match(appCss, /@keyframes chat-caret-blink/);
});

test('done 收口后立即移除打字机光标并补齐代码块装饰', () => {
  const done = sendBody.slice(
    sendBody.indexOf("evt.type === 'done'"),
    sendBody.indexOf('const consumeSseEvents')
  );
  assert.match(done, /flushTyping\(\)/);
  assert.match(done, /bubble\.classList\.remove\('is-streaming'\)/);
  assert.match(done, /decorateCodeBlocks\(bubble\)/);
  assert.ok(
    done.indexOf("bubble.classList.remove('is-streaming')") < done.indexOf('decorateCodeBlocks(bubble)'),
    'done 事件必须先移除光标，再装饰代码块'
  );
  assert.match(sendBody, /setStreamingCursor\(false\)/);
});
