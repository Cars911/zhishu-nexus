/*
 * 习题解析专区 (exercise-solution zone) viewer.
 *
 * 如何使用：
 *   1. 把你的习题 .md 文件放进 frontend/exercises/ 目录。
 *   2. 在 exercises/index.json 中为每个文件添加一条记录（见文件底部示例格式）。
 *   3. 后端会以静态文件方式把这些文件服务在 /exercises/... 路径下。
 *   4. 宿主页面调用 window.Exercises.mount(el) 即可渲染，调用 unmount() 卸载。
 */

(function () {
  'use strict';

  // 已注册的事件监听，便于 unmount 时统一移除
  var cleanupHandlers = [];

  function addListener(target, type, handler, options) {
    target.addEventListener(type, handler, options);
    cleanupHandlers.push(function () {
      target.removeEventListener(type, handler, options);
    });
  }

  function clearAllListeners() {
    cleanupHandlers.forEach(function (fn) {
      try { fn(); } catch (e) { /* ignore */ }
    });
    cleanupHandlers = [];
  }

  // 转义文本用于属性 / 安全插入
  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function parseIndexData(data) {
    if (Array.isArray(data)) return data;
    if (data && Array.isArray(data.exercises)) return data.exercises;
    return null;
  }

  // ---- 渲染：列表 ----
  function renderList(el, exercises) {
    el.innerHTML = '';

    var wrap = document.createElement('div');
    wrap.className = 'ex-root';

    var header = document.createElement('div');
    header.className = 'ex-header';
    header.innerHTML =
      '<div class="ex-title">习题解析专区</div>' +
      '<div class="ex-subtitle">选择一份资料开始学习</div>';
    wrap.appendChild(header);

    var grid = document.createElement('div');
    grid.className = 'ex-grid';

    exercises.forEach(function (item) {
      var card = document.createElement('button');
      card.type = 'button';
      card.className = 'ex-card';
      card.setAttribute('data-id', item.id || '');
      card.innerHTML =
        '<div class="ex-card-title">' + escapeHtml(item.title) + '</div>' +
        '<div class="ex-card-pub">' + escapeHtml(item.publisher) + '</div>' +
        '<div class="ex-card-cta">查看解析 &rsaquo;</div>';
      addListener(card, 'click', function () {
        openCopyright(el, item);
      });
      grid.appendChild(card);
    });

    wrap.appendChild(grid);
    el.appendChild(wrap);
  }

  // ---- 渲染：版权声明弹层 ----
  function openCopyright(el, item) {
    closeOverlay(); // 防御重复打开

    var overlay = document.createElement('div');
    overlay.className = 'ex-overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');

    var card = document.createElement('div');
    card.className = 'ex-modal';

    card.innerHTML =
      '<div class="ex-modal-badge">版权声明</div>' +
      '<h2 class="ex-modal-title">' + escapeHtml(item.title) + '</h2>' +
      '<div class="ex-modal-pub">发布方：' + escapeHtml(item.publisher) + '</div>' +
      '<div class="ex-modal-notice">' + escapeHtml(item.copyright) + '</div>' +
      '<button type="button" class="ex-agree-btn">我已阅读并同意，查看正文</button>' +
      '<button type="button" class="ex-cancel-btn">取消</button>';

    overlay.appendChild(card);
    document.body.appendChild(overlay);

    function onAgree() {
      closeOverlay();
      openContent(el, item);
    }
    function onCancel() {
      closeOverlay();
    }
    function onBackdrop(e) {
      if (e.target === overlay) onCancel();
    }
    function onKey(e) {
      if (e.key === 'Escape') onCancel();
    }

    addListener(card.querySelector('.ex-agree-btn'), 'click', onAgree);
    addListener(card.querySelector('.ex-cancel-btn'), 'click', onCancel);
    addListener(overlay, 'click', onBackdrop);
    addListener(document, 'keydown', onKey);

    // 记录到全局以便关闭
    window.__exOverlay = { overlay: overlay, keyHandler: onKey };
  }

  function closeOverlay() {
    if (window.__exOverlay) {
      var o = window.__exOverlay;
      if (o.overlay && o.overlay.parentNode) {
        o.overlay.parentNode.removeChild(o.overlay);
      }
      if (o.keyHandler) {
        document.removeEventListener('keydown', o.keyHandler);
      }
    }
    window.__exOverlay = null;
  }

  // ---- 渲染：正文 ----
  function openContent(el, item) {
    el.innerHTML = '';

    var wrap = document.createElement('div');
    wrap.className = 'ex-root ex-content-root';

    var bar = document.createElement('div');
    bar.className = 'ex-content-bar';
    bar.innerHTML =
      '<button type="button" class="ex-back-btn">&lsaquo; 返回列表</button>' +
      '<div class="ex-content-head">' +
      '<div class="ex-content-title">' + escapeHtml(item.title) + '</div>' +
      '<div class="ex-content-pub">' + escapeHtml(item.publisher) + '</div>' +
      '</div>';
    addListener(bar.querySelector('.ex-back-btn'), 'click', function () {
      window.Exercises.mount(el);
    });
    wrap.appendChild(bar);

    var panel = document.createElement('div');
    panel.className = 'ex-panel';
    panel.innerHTML = '<div class="ex-loading">正在加载正文…</div>';
    wrap.appendChild(panel);

    el.appendChild(wrap);

    var file = item.file || (item.id + '.md');
    fetch('exercises/' + file)
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.text();
      })
      .then(function (text) {
        var html = marked.parse(text || '');
        panel.innerHTML = DOMPurify.sanitize(html);
        panel.classList.add('ex-panel-ready');
      })
      .catch(function (err) {
        panel.innerHTML =
          '<div class="ex-error">' +
          '<div class="ex-error-title">正文加载失败</div>' +
          '<div class="ex-error-detail">无法加载文件：exercises/' + escapeHtml(file) + '</div>' +
          '<div class="ex-error-hint">请确认该 .md 文件已放入 frontend/exercises/ 目录，' +
          '且 index.json 中记录的 file 字段正确。(' + escapeHtml(err.message) + ')</div>' +
          '</div>';
      });
  }

  // ---- 空数据 / 错误提示 ----
  function renderEmpty(el) {
    el.innerHTML = '';
    var wrap = document.createElement('div');
    wrap.className = 'ex-root';
    wrap.innerHTML =
      '<div class="ex-header">' +
      '<div class="ex-title">习题解析专区</div>' +
      '</div>' +
      '<div class="ex-empty">' +
      '<div class="ex-empty-title">尚未发现习题资料</div>' +
      '<div class="ex-empty-text">请把你的习题文件放进：</div>' +
      '<pre class="ex-code">frontend/exercises/</pre>' +
      '<div class="ex-empty-text">并创建 <code>index.json</code>，格式如下：</div>' +
      '<pre class="ex-code">[\n' +
      '  {\n' +
      '    "id": "math-001",\n' +
      '    "title": "高一数学：函数专题",\n' +
      '    "publisher": "XX教研工作室",\n' +
      '    "copyright": "本资料仅用于个人学习交流……",\n' +
      '    "file": "sample-math.md"\n' +
      '  }\n' +
      ']</pre>' +
      '<div class="ex-empty-text">每个 file 对应一个同目录下的 .md 文件（如 sample-math.md）。</div>' +
      '</div>';
    el.appendChild(wrap);
  }

  function renderError(el, message) {
    el.innerHTML = '';
    var wrap = document.createElement('div');
    wrap.className = 'ex-root';
    wrap.innerHTML =
      '<div class="ex-header">' +
      '<div class="ex-title">习题解析专区</div>' +
      '</div>' +
      '<div class="ex-empty">' +
      '<div class="ex-empty-title">加载失败</div>' +
      '<pre class="ex-code">' + escapeHtml(message) + '</pre>' +
      '<div class="ex-empty-text">请确认 backend 已把 frontend/exercises/ 作为静态目录服务，' +
      '且 index.json 存在、格式正确。</div>' +
      '</div>';
    el.appendChild(wrap);
  }

  // ---- 公开 API ----
  window.Exercises = {
    mount: function (el) {
      if (!el || typeof el.appendChild !== 'function') {
        console.error('[Exercises] mount 需要一个 DOM 元素');
        return;
      }
      closeOverlay();
      clearAllListeners();

      fetch('exercises/index.json')
        .then(function (res) {
          if (!res.ok) throw new Error('index.json 请求失败 (HTTP ' + res.status + ')');
          return res.json();
        })
        .then(function (data) {
          var list = parseIndexData(data);
          if (!list || list.length === 0) {
            renderEmpty(el);
          } else {
            renderList(el, list);
          }
        })
        .catch(function (err) {
          // index.json 缺失 / 空 / 解析失败 → 友好提示
          renderError(el, err.message);
        });
    },

    unmount: function () {
      closeOverlay();
      clearAllListeners();
    }
  };
})();
