/* 极客百宝箱 v2 · 按需加载 chunk
   自包含 IIFE，依赖核心 app.js 的 api / parseJsonResponse / safeUrl /
   showToast / showView / read；加载时不执行任何 DOM 操作，
   初始化由 ensureGeekWidget() 调用 window.geekWidgetInit() 完成。 */
        // ===== 极客百宝箱 v2 =====
        // 原生 JS + IIFE 隔离，仅向全局暴露一个初始化入口。
        // 只请求自有的 /v1/tools/*（api() 自动带 Bearer），上游地址与凭据留在后端。
        (function () {
            'use strict';

            const PREFIX = 'geek-widget-v2:';
            const DATA_PREFIX = PREFIX + 'data:';
            const CITY_KEY = PREFIX + 'city';
            const TTL = 10 * 60 * 1000;        // 前端本地缓存 10 分钟
            const DEBOUNCE_MS = 1000;          // 按钮防抖 1 秒
            const TIMEOUT_MS = 8000;
            const CITIES = ['北京', '上海', '广州', '深圳', '杭州'];
            const BOARD_KEY = PREFIX + 'board';
            const BOARDS = ['weibo', 'zhihu', 'bilibili', 'douyin', 'ithome', '36kr', 'juejin', 'v2ex'];
            const inflight = Object.create(null);

            function byId(id) { return document.getElementById(id); }
            function make(tag, cls, text) {
                const node = document.createElement(tag);
                if (cls) node.className = cls;
                if (text !== undefined && text !== null) node.textContent = String(text);
                return node;
            }
            function pick(obj, keys) {
                if (!obj || typeof obj !== 'object') return '';
                for (const key of keys) {
                    const val = obj[key];
                    if (typeof val === 'string' && val.trim()) return val.trim();
                    if (typeof val === 'number') return String(val);
                }
                return '';
            }
            function toArray(data) {
                if (Array.isArray(data)) return data;
                if (!data || typeof data !== 'object') return [];
                for (const key of ['list', 'items', 'results', 'data', 'hotboard']) {
                    if (Array.isArray(data[key])) return data[key];
                }
                return [];
            }
            function safeUrl(url) {
                const value = String(url || '');
                return /^https?:\/\//i.test(value) ? value : '';
            }
            function hasCjk(text) { return /[\u4e00-\u9fff]/.test(String(text || '')); }

            // 原生 Web Speech API：零依赖、零上游地址，手机与桌面都能朗读
            function speakWord(word, lang) {
                if (!('speechSynthesis' in window) || !word) {
                    if (typeof showToast === 'function') showToast('当前浏览器不支持语音朗读', 'warning');
                    return;
                }
                try {
                    window.speechSynthesis.cancel();
                    const utter = new SpeechSynthesisUtterance(String(word));
                    utter.lang = lang || 'en-US';
                    utter.rate = 0.9;
                    window.speechSynthesis.speak(utter);
                } catch (e) {
                    if (typeof showToast === 'function') showToast('朗读失败', 'warning');
                }
            }
            function audioButtons(word) {
                const bar = make('div', 'geek-widget-audio');
                [['美音', 'en-US'], ['英音', 'en-GB']].forEach(pair => {
                    const btn = make('button', 'geek-widget-btn');
                    btn.type = 'button';
                    btn.innerHTML = (window.NexusIcon ? NexusIcon('play', 'geek-widget-action-icon') : '') +
                        '<span>' + pair[0] + '</span>';
                    btn.setAttribute('data-geek-audio', '1');
                    btn.addEventListener('click', () => speakWord(word, pair[1]));
                    bar.appendChild(btn);
                });
                return bar;
            }

            // 复用项目已有的 /v1/tools/translate（DeepSeek），译文同样进本地缓存
            async function loadTranslation(text, node) {
                const key = 'translation:' + text;
                const cached = cacheGet(key);
                if (cached) { node.textContent = cached; return; }
                try {
                    const resp = await api('/v1/tools/translate', {
                        method: 'POST',
                        body: JSON.stringify({ text: text, target_lang: 'zh' }),
                        signal: AbortSignal.timeout(12000)
                    });
                    const json = await parseJsonResponse(resp);
                    if (!resp.ok || !json.ok || !json.translated) throw new Error('译文不可用');
                    node.textContent = json.translated;
                    cacheSet(key, json.translated);
                } catch (e) {
                    node.textContent = '译文暂不可用，稍后重试';
                    node.classList.add('is-error');
                }
            }

            // 同域代理下载：手机与桌面都走 blob，避免跨域 download 被忽略
            async function downloadWallpaper() {
                try {
                    const resp = await api('/v1/tools/wallpaper/download', {
                        signal: AbortSignal.timeout(30000)
                    });
                    if (!resp.ok) throw new Error('下载失败');
                    const blob = await resp.blob();
                    const objectUrl = URL.createObjectURL(blob);
                    const link = make('a');
                    link.href = objectUrl;
                    link.download = 'bing-wallpaper.jpg';
                    document.body.appendChild(link);
                    link.click();
                    link.remove();
                    setTimeout(() => URL.revokeObjectURL(objectUrl), 30000);
                    if (typeof showToast === 'function') showToast('壁纸已开始下载', 'info', 1800);
                } catch (e) {
                    if (typeof showToast === 'function') {
                        showToast('下载失败，请点「打开原图」后长按保存', 'warning', 3200);
                    }
                }
            }

            // ---------- localStorage：10 分钟过期，异常（隐私模式/配额）一律降级 ----------
            function cacheGet(key, ttlMs) {
                try {
                    const raw = localStorage.getItem(DATA_PREFIX + key);
                    if (!raw) return null;
                    const obj = JSON.parse(raw);
                    if (!obj || typeof obj.ts !== 'number' || Date.now() - obj.ts > (ttlMs || TTL)) {
                        localStorage.removeItem(DATA_PREFIX + key);
                        return null;
                    }
                    return obj.data;
                } catch (e) { return null; }
            }
            function cacheSet(key, data) {
                try {
                    localStorage.setItem(DATA_PREFIX + key, JSON.stringify({ ts: Date.now(), data: data }));
                } catch (e) { /* 缓存不可用时退化为每次请求 */ }
            }
            function currentCity() {
                try { return localStorage.getItem(CITY_KEY) || CITIES[0]; } catch (e) { return CITIES[0]; }
            }
            function setCity(city) {
                try { localStorage.setItem(CITY_KEY, city); } catch (e) { /* ignore */ }
            }
            function currentBoard() {
                try { return localStorage.getItem(BOARD_KEY) || BOARDS[0]; } catch (e) { return BOARDS[0]; }
            }
            function setBoard(board) {
                try { localStorage.setItem(BOARD_KEY, board); } catch (e) { /* ignore */ }
            }

            // ---------- 三态：loading / success / error ----------
            function slotEl(key) { return document.querySelector('[data-slot="' + key + '"]'); }
            function bodyEl(key) {
                const slot = slotEl(key);
                return slot ? slot.querySelector('.geek-widget-body') : null;
            }
            function setState(key, state) {
                const slot = slotEl(key);
                if (slot) slot.dataset.state = state;
            }
            function setBusy(key, busy) {
                const slot = slotEl(key);
                if (!slot) return;
                slot.querySelectorAll('.geek-widget-btn:not([data-geek-audio])')
                    .forEach(btn => { btn.disabled = !!busy; });
            }
            function setErrorMsg(key, msg) {
                const slot = slotEl(key);
                if (!slot) return;
                const node = slot.querySelector('.geek-widget-error-msg');
                if (node) node.textContent = msg || '加载失败，请稍后重试';
            }

            // 日期与星期纯前端计算，接口失败也始终可见
            function renderLocalDate() {
                const now = new Date();
                const dateNode = byId('geekWidgetDate');
                const weekNode = byId('geekWidgetWeekday');
                if (dateNode) dateNode.textContent = (now.getMonth() + 1) + '月' + now.getDate() + '日';
                if (weekNode) {
                    const week = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'];
                    weekNode.textContent = week[now.getDay()] + ' · ' + now.getFullYear();
                }
            }

            // 天气图标：内联 SVG（无第三方图标库），按天气关键词映射
            function weatherIcon(label) {
                const text = String(label || '');
                const cloud = '<path d="M13 33h21a7 7 0 0 0 1-13.9A11 11 0 0 0 14 16a8.5 8.5 0 0 0-1 17z"/>';
                const sun = '<circle cx="24" cy="20" r="7"/><path d="M24 6v4M24 30v4M8 20h4M36 20h4M12 8l3 3M33 29l3 3M36 8l-3 3M15 29l-3 3"/>';
                let body;
                if (/雷/.test(text)) body = cloud + '<path d="M25 30l-5 8h4l-2 6 7-9h-4z"/>';
                else if (/雪/.test(text)) body = cloud + '<path d="M16 39h.01M24 42h.01M32 39h.01M20 45h.01M28 45h.01"/>';
                else if (/雨|暴/.test(text)) body = cloud + '<path d="M16 37l-2 6M24 37l-2 6M32 37l-2 6"/>';
                else if (/雾|霾|沙|尘/.test(text)) body = cloud + '<path d="M12 39h24M16 44h16"/>';
                else if (/多云|晴间/.test(text)) body = sun + cloud;
                else if (/阴|云/.test(text)) body = cloud;
                else body = sun;
                return '<svg viewBox="0 0 48 52" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + '</svg>';
            }

            // ---------- 各模块渲染（统一用 DOM API + textContent，杜绝 XSS） ----------
            function renderHoliday(box, data) {
                const days = (data && Array.isArray(data.days)) ? data.days : [];
                const day = days[0] || {};
                const lunar = pick(day, ['lunar_month_name']) + pick(day, ['lunar_day_name']);
                const line = [pick(day, ['ganzhi_year']), lunar ? '农历' + lunar : ''].filter(Boolean).join(' · ') || '农历信息暂缺';
                box.appendChild(make('div', 'geek-widget-lunar', line));
                const events = ['legal_holiday_name', 'solar_festival', 'lunar_festival', 'solar_term']
                    .map(key => pick(day, [key])).filter(Boolean);
                const isRest = !!day.is_rest_day;
                const status = events[0] || (isRest ? '休息日' : (day.is_workday ? '工作日' : '今日'));
                box.appendChild(make('span', 'geek-widget-badge' + (isRest ? ' is-rest' : ''), status));
            }
            function renderSaying(box, data) {
                const text = pick(data, ['content', 'saying', 'hitokoto', 'text', 'quote']);
                if (!text) throw new Error('语录字段缺失');
                box.appendChild(make('p', 'geek-widget-quote-text', '「' + text + '」'));
                const meta = [pick(data, ['source']), pick(data, ['author'])].filter(Boolean).join(' · ');
                box.appendChild(make('div', 'geek-widget-quote-meta', meta || '—'));
                if (hasCjk(text)) return;
                const trans = make('div', 'geek-widget-quote-trans', '译文中…');
                box.appendChild(trans);
                loadTranslation(text, trans);   // 旁路异步，不阻塞其余模块
            }
            function renderWeather(box, data) {
                const city = pick(data, ['city', 'location', 'area']) || currentCity();
                const temp = pick(data, ['temperature', 'temp', 'tem', 'degree', 'temp_c']);
                const desc = pick(data, ['weather', 'condition', 'description']);
                if (!temp && !desc) throw new Error('天气字段缺失');
                const wrap = make('div', 'geek-widget-weather');
                const icon = make('span', 'geek-widget-wx-icon');
                icon.innerHTML = weatherIcon(desc);   // 仅含常量 SVG，不含外部输入
                wrap.appendChild(icon);
                const info = make('div');
                info.appendChild(make('div', 'geek-widget-temp', temp ? (/[°℃]/.test(temp) ? temp : temp + '°') : '--'));
                const humidity = pick(data, ['humidity']);
                const meta = [city, desc, humidity ? '湿度 ' + humidity : '', pick(data, ['wind_direction'])]
                    .filter(Boolean).join(' · ');
                info.appendChild(make('div', 'geek-widget-wx-meta', meta));
                wrap.appendChild(info);
                box.appendChild(wrap);
            }
            function renderHotboard(box, data) {
                const items = toArray(data);
                if (!items.length) throw new Error('热榜字段缺失');
                box.appendChild(hotList(items, 5, 'geek-widget-hotlist'));
            }
            function renderWord(box, data) {
                const srcWords = (data && data.source && Array.isArray(data.source.words)) ? data.source.words : [];
                const src = srcWords[0] || {};
                const entry = (data && data.detail && data.detail.entry) || {};
                const word = pick(data, ['word']) || pick(src, ['word']);
                if (!word) throw new Error('单词字段缺失');
                box.appendChild(make('div', 'geek-widget-word', word));
                const phonetics = entry.phonetics || {};
                const phon = pick(phonetics.uk || {}, ['text']) || pick(phonetics.us || {}, ['text']) || pick(src, ['phonetic']);
                if (phon) box.appendChild(make('div', 'geek-widget-phonetic', '/' + phon.replace(/^\/|\/$/g, '') + '/'));
                const defs = Array.isArray(entry.definitions) ? entry.definitions : [];
                const meaning = defs.map(item => pick(item, ['meaning', 'definition'])).filter(Boolean)[0]
                    || pick(src, ['definition']);
                if (meaning) box.appendChild(make('div', 'geek-widget-def', meaning));
                if (Array.isArray(entry.exam_tags) && entry.exam_tags.length) {
                    box.appendChild(make('div', 'geek-widget-tags', entry.exam_tags.slice(0, 3).join(' · ')));
                }
                if ('speechSynthesis' in window) box.appendChild(audioButtons(word));
            }
            function renderWallpaper(box, data) {
                const thumb = safeUrl(pick(data, ['image_url_1080', 'image_url', 'url']));
                const full = safeUrl(pick(data, ['image_url_4k', 'image_url', 'url'])) || thumb;
                const title = pick(data, ['title', 'headline', 'subtitle']);
                if (!thumb) throw new Error('壁纸地址缺失');
                const wrap = make('div', 'geek-widget-thumb-wrap');
                const fallback = make('div', 'geek-widget-img-fallback');
                fallback.innerHTML = (window.NexusIcon ? NexusIcon('image', 'geek-widget-fallback-icon') : '') +
                    '<span>壁纸加载失败，点击重试</span>';
                const img = make('img', 'geek-widget-thumb');
                img.alt = title || '必应每日壁纸';
                img.loading = 'lazy';
                img.decoding = 'async';
                img.addEventListener('error', () => { img.hidden = true; fallback.hidden = false; });
                img.addEventListener('load', () => { fallback.hidden = true; });
                img.src = thumb;
                wrap.appendChild(img);
                wrap.appendChild(fallback);
                wrap.addEventListener('click', () => openLightbox(full, title, pick(data, ['copyright'])));
                box.appendChild(wrap);
                box.appendChild(make('div', 'geek-widget-img-caption', title || '点击查看大图'));
            }

            // ---------- 大图预览层（点击缩略图 / 下载） ----------
            function openLightbox(url, title, copyright) {
                if (!url) return;
                let box = byId('geekWidgetLightbox');
                if (!box) {
                    box = make('div', 'geek-widget-lightbox');
                    box.id = 'geekWidgetLightbox';
                    box.hidden = true;
                    const inner = make('div', 'geek-widget-lightbox-inner');
                    const img = make('img');
                    img.alt = '必应每日壁纸大图';
                    inner.appendChild(img);
                    const bar = make('div', 'geek-widget-lightbox-bar');
                    bar.appendChild(make('span'));
                    const tools = make('div');
                    const dl = make('button', 'geek-widget-btn', '下载壁纸');
                    dl.type = 'button';
                    dl.setAttribute('data-geek-download', '1');
                    const open = make('a', 'geek-widget-btn', '打开原图');
                    open.target = '_blank';
                    open.rel = 'noopener noreferrer';
                    open.setAttribute('data-geek-open', '1');
                    const close = make('button', 'geek-widget-btn', '关闭');
                    close.type = 'button';
                    close.setAttribute('data-geek-close', '1');
                    tools.appendChild(dl);
                    tools.appendChild(open);
                    tools.appendChild(close);
                    bar.appendChild(tools);
                    const isMobile = typeof navigator !== 'undefined' &&
                        /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent || '');
                    inner.appendChild(make('div', 'geek-widget-lightbox-hint', isMobile
                        ? '手机端：若未自动下载，请点「打开原图」后长按图片保存到相册'
                        : '点击「下载壁纸」保存到本地；也可打开原图查看 4K 大图'));
                    inner.appendChild(bar);
                    box.appendChild(inner);
                    document.body.appendChild(box);
                    box.addEventListener('click', event => {
                        if (event.target === box ||
                            (event.target.closest && event.target.closest('[data-geek-close]'))) {
                            box.hidden = true;
                        }
                    });
                    document.addEventListener('keydown', event => {
                        if (event.key === 'Escape') box.hidden = true;
                    });
                }
                box.querySelector('img').src = url;
                box.querySelector('.geek-widget-lightbox-bar span').textContent =
                    [title, copyright].filter(Boolean).join(' · ') || '必应每日壁纸';
                box.querySelector('[data-geek-open]').href = url;
                box.hidden = false;
            }

            // ---------- 独立分区页：把「剩余功能」全部呈现 ----------
            function renderEpic(box, data) {
                const items = toArray(data).slice(0, 8);
                if (!items.length) throw new Error('本周暂无免费游戏');
                const grid = make('div', 'geek-widget-extra-grid');
                items.forEach(item => {
                    const card = make('div', 'geek-widget-epic-card');
                    const cover = safeUrl(pick(item, ['cover', 'image']));
                    if (cover) {
                        const img = make('img', 'geek-widget-epic-img');
                        img.loading = 'lazy';
                        img.decoding = 'async';
                        img.alt = pick(item, ['title']) || '游戏封面';
                        img.addEventListener('error', () => { img.hidden = true; });
                        img.src = cover;
                        card.appendChild(img);
                    }
                    const info = make('div', 'geek-widget-epic-info');
                    info.appendChild(make('div', 'geek-widget-extra-title', pick(item, ['title']) || '—'));
                    const meta = [
                        pick(item, ['original_price_desc']),
                        pick(item, ['free_end']) ? '免费至 ' + pick(item, ['free_end']) : ''
                    ].filter(Boolean).join(' · ');
                    info.appendChild(make('div', 'geek-widget-extra-meta', meta || '限时免费'));
                    card.appendChild(info);
                    grid.appendChild(card);
                });
                box.appendChild(grid);
            }
            function hotList(items, limit, listClass) {
                const list = make('ol', listClass);
                items.slice(0, limit).forEach((item, index) => {
                    const title = typeof item === 'string' ? item
                        : pick(item, ['title', 'name', 'word', 'keyword', 'hotword', 'query']);
                    const url = (item && typeof item === 'object') ? safeUrl(pick(item, ['url', 'link'])) : '';
                    const hot = (item && typeof item === 'object') ? pick(item, ['hot_value', 'hot']) : '';
                    const li = make('li');
                    li.appendChild(make('span', 'geek-widget-rank', String(index + 1).padStart(2, '0')));
                    let node;
                    if (url) {
                        node = make('a', '', title || url);
                        node.href = url;
                        node.target = '_blank';
                        node.rel = 'noopener noreferrer';
                    } else {
                        node = make('span', 'geek-widget-hot-title', title || '—');
                    }
                    li.appendChild(node);
                    if (hot) li.appendChild(make('span', 'geek-widget-hot-value', hot));
                    list.appendChild(li);
                });
                return list;
            }
            function renderBoardAll(box, data) {
                const items = toArray(data);
                if (!items.length) throw new Error('该平台暂无热榜');
                box.appendChild(hotList(items, 10, 'geek-widget-extra-list'));
            }
            function renderWallpaperDetail(box, data) {
                const thumb = safeUrl(pick(data, ['image_url_1080', 'image_url']));
                const full = safeUrl(pick(data, ['image_url_4k', 'image_url'])) || thumb;
                if (!thumb) throw new Error('壁纸地址缺失');
                const grid = make('div', 'geek-widget-wall-detail');
                const img = make('img', 'geek-widget-thumb');
                img.loading = 'lazy';
                img.decoding = 'async';
                img.alt = pick(data, ['title']) || '必应每日壁纸';
                img.addEventListener('error', () => { img.hidden = true; });
                img.addEventListener('click', () => openLightbox(
                    full, pick(data, ['title']), pick(data, ['copyright'])
                ));
                img.style.cursor = 'zoom-in';
                img.src = thumb;
                grid.appendChild(img);

                const info = make('div');
                info.appendChild(make('div', 'geek-widget-extra-title',
                    pick(data, ['title', 'headline']) || '今日壁纸'));
                const rows = [
                    ['日期', pick(data, ['date'])],
                    ['版权', pick(data, ['copyright'])],
                    ['简介', pick(data, ['description'])]
                ].filter(row => row[1]);
                rows.forEach(row => {
                    const line = make('div', 'geek-widget-extra-line');
                    line.appendChild(make('b', '', row[0]));
                    line.appendChild(make('span', '', row[1].slice(0, 160)));
                    info.appendChild(line);
                });
                const actions = make('div', 'geek-widget-extra-actions');
                const dl = make('button', 'geek-widget-btn', '下载壁纸');
                dl.type = 'button';
                dl.setAttribute('data-geek-download', '1');
                const open = make('a', 'geek-widget-btn', '打开 4K 原图');
                open.href = full;
                open.target = '_blank';
                open.rel = 'noopener noreferrer';
                actions.appendChild(dl);
                actions.appendChild(open);
                info.appendChild(actions);
                grid.appendChild(info);
                box.appendChild(grid);
            }
            function renderWordDetail(box, data) {
                renderWord(box, data);
                const entry = (data && data.detail && data.detail.entry) || {};
                const defs = Array.isArray(entry.definitions) ? entry.definitions : [];
                if (defs.length > 1) {
                    box.appendChild(make('div', 'geek-widget-extra-meta', '全部释义'));
                    const list = make('ul', 'geek-widget-def-list');
                    defs.slice(0, 8).forEach(item => {
                        const text = pick(item, ['meaning', 'definition']);
                        if (text) list.appendChild(make('li', '', text));
                    });
                    box.appendChild(list);
                }
            }
            function renderHolidayDetail(box, data) {
                const days = (data && Array.isArray(data.days)) ? data.days : [];
                const day = days[0] || {};
                const events = ['legal_holiday_name', 'solar_festival', 'lunar_festival']
                    .map(key => pick(day, [key])).filter(Boolean).join(' / ');
                const rows = [
                    ['公历', [pick(day, ['date']), pick(day, ['weekday_cn'])].filter(Boolean).join(' ')],
                    ['农历', pick(day, ['lunar_month_name']) + pick(day, ['lunar_day_name'])],
                    ['干支', [pick(day, ['ganzhi_year']), pick(day, ['ganzhi_month']), pick(day, ['ganzhi_day'])].filter(Boolean).join(' ')],
                    ['节气', pick(day, ['solar_term'])],
                    ['节日', events],
                    ['状态', day.is_rest_day ? '休息日' : (day.is_workday ? '工作日' : '')]
                ].filter(row => row[1] && row[1].trim());
                if (!rows.length) throw new Error('日历字段缺失');
                rows.forEach(row => {
                    const line = make('div', 'geek-widget-extra-line');
                    line.appendChild(make('b', '', row[0]));
                    line.appendChild(make('span', '', row[1]));
                    box.appendChild(line);
                });
                const holidays = (data && Array.isArray(data.holidays)) ? data.holidays : [];
                if (holidays.length) {
                    box.appendChild(make('div', 'geek-widget-extra-meta', '近期节日'));
                    const list = make('ul', 'geek-widget-def-list');
                    holidays.slice(0, 8).forEach(item => {
                        const text = [pick(item, ['date']), pick(item, ['name'])].filter(Boolean).join(' · ');
                        if (text) list.appendChild(make('li', '', text));
                    });
                    box.appendChild(list);
                } else {
                    box.appendChild(make('div', 'geek-widget-extra-meta', '近期无节假日事件'));
                }
            }
            function renderSayingDetail(box, data) {
                const text = pick(data, ['content', 'saying', 'hitokoto', 'text', 'quote']);
                if (!text) throw new Error('语录字段缺失');
                box.appendChild(make('p', 'geek-widget-quote-text', '「' + text + '」'));
                const meta = [pick(data, ['source']), pick(data, ['author'])].filter(Boolean).join(' · ');
                box.appendChild(make('div', 'geek-widget-quote-meta', meta || '—'));
                if (hasCjk(text)) return;
                const trans = make('div', 'geek-widget-quote-trans', '译文中…');
                box.appendChild(trans);
                loadTranslation(text, trans);
            }

            // ---------- 模块表：路径固定，参数只由后端白名单决定 ----------
            const MODULES = [
                { key: 'holiday', path: () => '/v1/tools/holiday', cacheKey: () => 'holiday', render: renderHoliday },
                { key: 'saying', path: () => '/v1/tools/saying', freshPath: () => '/v1/tools/saying?fresh=1', cacheKey: () => 'saying', render: renderSaying },
                {
                    key: 'weather',
                    path: () => '/v1/tools/weather?city=' + encodeURIComponent(currentCity()),
                    cacheKey: () => 'weather:' + currentCity(),
                    render: renderWeather
                },
                { key: 'hotboard', path: () => '/v1/tools/hotboard', cacheKey: () => 'hotboard', render: renderHotboard },
                { key: 'daily_word', path: () => '/v1/tools/daily_word', cacheKey: () => 'daily_word', render: renderWord },
                { key: 'bing_wallpaper', path: () => '/v1/tools/bing_wallpaper', cacheKey: () => 'bing_wallpaper', render: renderWallpaper }
            ];
            // 独立分区页：后 4 项复用首页的 localStorage 缓存键，进入时零网络请求。
            const EXTRA_MODULES = [
                { key: 'extra_epic', path: () => '/v1/tools/epic_free', cacheKey: () => 'epic_free', render: renderEpic },
                {
                    key: 'extra_board',
                    path: () => '/v1/tools/hotboard?type=' + encodeURIComponent(currentBoard()),
                    cacheKey: () => 'hotboard:' + currentBoard(),
                    render: renderBoardAll
                },
                { key: 'extra_wallpaper', path: () => '/v1/tools/bing_wallpaper', cacheKey: () => 'bing_wallpaper', render: renderWallpaperDetail },
                { key: 'extra_word', path: () => '/v1/tools/daily_word', cacheKey: () => 'daily_word', render: renderWordDetail },
                { key: 'extra_holiday', path: () => '/v1/tools/holiday', cacheKey: () => 'holiday', render: renderHolidayDetail },
                { key: 'extra_saying', path: () => '/v1/tools/saying', freshPath: () => '/v1/tools/saying?fresh=1', cacheKey: () => 'saying', render: renderSayingDetail }
            ];
            const ALL_MODULES = MODULES.concat(EXTRA_MODULES);
            function moduleOf(key) {
                return ALL_MODULES.find(item => item.key === key) || null;
            }

            async function fetchTool(path) {
                const resp = await api(path, { signal: AbortSignal.timeout(TIMEOUT_MS) });
                const json = await parseJsonResponse(resp);
                if (!resp.ok || json.code !== 0) throw new Error(json.msg || '服务暂不可用');
                return json.data || {};
            }
            function applySuccess(mod, data) {
                const box = bodyEl(mod.key);
                if (!box) return;
                try {
                    box.innerHTML = '';
                    mod.render(box, data);
                    setState(mod.key, 'success');
                } catch (err) {
                    setState(mod.key, 'error');
                    setErrorMsg(mod.key, '数据格式异常：' + (err && err.message ? err.message : '请重试'));
                }
            }
            function applyFailure(mod, err) {
                setState(mod.key, 'error');
                setErrorMsg(mod.key, '加载失败：' + ((err && err.message) ? err.message.slice(0, 60) : '请重试'));
            }
            function updateSync(mode, syncId) {
                const node = byId(syncId || 'geekWidgetSync');
                if (!node) return;
                const now = new Date();
                const hh = String(now.getHours()).padStart(2, '0');
                const mm = String(now.getMinutes()).padStart(2, '0');
                node.textContent = (mode === 'CACHE' ? 'LOCAL CACHE' : 'SYNC') + ' · ' + hh + ':' + mm;
            }

            // 并发 + 独立降级：任一接口失败只影响对应 slot，绝不白屏
            async function loadModules(list, syncId) {
                const pending = [];
                list.forEach(mod => {
                    const cached = cacheGet(mod.cacheKey());
                    if (cached) { applySuccess(mod, cached); return; }  // 命中本地缓存：零网络请求
                    setState(mod.key, 'loading');
                    pending.push(mod);
                });
                if (!pending.length) { updateSync('CACHE', syncId); return; }
                const results = await Promise.allSettled(pending.map(mod => fetchTool(mod.path())));
                results.forEach((res, index) => {
                    const mod = pending[index];
                    if (res.status === 'fulfilled') {
                        cacheSet(mod.cacheKey(), res.value);
                        applySuccess(mod, res.value);
                    } else {
                        applyFailure(mod, res.reason);
                    }
                });
                updateSync('SYNC', syncId);
            }
            function loadAll() { return loadModules(MODULES, 'geekWidgetSync'); }
            function loadExtra() { return loadModules(EXTRA_MODULES, 'geekExtraSync'); }

            async function refreshOne(key) {
                const mod = moduleOf(key);
                if (!mod || inflight[key]) return;
                inflight[key] = true;
                setBusy(key, true);
                setState(key, 'loading');
                try {
                    // 一言走 fresh=1 真正回源，其余模块走普通路径
                    const path = (mod.freshPath || mod.path)();
                    const data = await fetchTool(path);
                    cacheSet(mod.cacheKey(), data);
                    applySuccess(mod, data);
                    if (key === 'saying' || key === 'extra_saying') {
                        const other = moduleOf(key === 'saying' ? 'extra_saying' : 'saying');
                        if (other) applySuccess(other, data);
                    }
                    updateSync('SYNC', key.startsWith('extra_') ? 'geekExtraSync' : 'geekWidgetSync');
                } catch (err) {
                    applyFailure(mod, err);
                } finally {
                    delete inflight[key];
                    setBusy(key, false);
                }
            }
            async function loadModule(key) {
                const mod = moduleOf(key);
                if (!mod) return;
                const cached = cacheGet(mod.cacheKey());
                if (cached) { applySuccess(mod, cached); return; }
                await refreshOne(key);
            }
            function applyCity(city) {
                const next = String(city || '').trim().slice(0, 20);
                if (!next || next === currentCity()) return;
                setCity(next);
                const input = byId('geekWidgetCity');
                if (input) input.value = next;
                loadModule('weather');
            }
            function applyBoard(board) {
                setBoard(BOARDS.indexOf(board) >= 0 ? board : BOARDS[0]);
                loadModule('extra_board');
            }

            // ---------- 玄学一问：答案之书（交互式，不缓存，每次回源） ----------
            async function askAnswerbook(question, input, btn) {
                const oracle = byId('geekOracle');
                const answerEl = byId('geekOracleAnswer');
                const errorEl = byId('geekOracleError');
                if (!oracle) return;
                if (btn) btn.disabled = true;
                if (input) input.disabled = true;
                oracle.setAttribute('data-state', 'loading');
                if (answerEl) { answerEl.textContent = ''; answerEl.removeAttribute('data-q'); }
                if (errorEl) errorEl.textContent = '';
                try {
                    const resp = await api(
                        '/v1/tools/answerbook?question=' + encodeURIComponent(question.slice(0, 200)),
                        { signal: AbortSignal.timeout(TIMEOUT_MS) }
                    );
                    const json = await parseJsonResponse(resp);
                    if (!resp.ok || json.code !== 0) {
                        throw new Error(json.msg || '答案之书暂时无法回答');
                    }
                    const data = json.data || {};
                    const answer = pick(data, ['answer', 'content', 'text', 'reply']);
                    if (!answer) throw new Error('答案之书未返回有效答案');
                    if (answerEl) {
                        answerEl.textContent = answer;
                        answerEl.setAttribute('data-q', question.slice(0, 120));
                        oracle.setAttribute('data-state', 'success');
                    }
                } catch (err) {
                    if (errorEl) {
                        errorEl.textContent = '出错了：' + ((err && err.message) ? err.message.slice(0, 80) : '请稍后重试');
                    }
                    oracle.setAttribute('data-state', 'error');
                } finally {
                    if (btn) btn.disabled = false;
                    if (input) input.disabled = false;
                }
            }

            // ---------- 实用工具：时间差 / 随机图片 / Gravatar 头像 ----------
            async function calcDateDiff() {
                const startEl = byId('geekDiffStart');
                const endEl = byId('geekDiffEnd');
                const resultEl = byId('geekDiffResult');
                const btn = byId('geekDiffBtn');
                if (!startEl || !endEl || !resultEl) return;
                const s = startEl.value.trim();
                const e = endEl.value.trim();
                if (!s || !e) {
                    if (typeof showToast === 'function') showToast('请先选择开始与结束时间', 'warning');
                    return;
                }
                if (btn) btn.disabled = true;
                resultEl.textContent = '计算中…';
                try {
                    const resp = await api(
                        '/v1/tools/date-diff',
                        {
                            method: 'POST',
                            body: JSON.stringify({ start_date: s, end_date: e }),
                            signal: AbortSignal.timeout(TIMEOUT_MS),
                        }
                    );
                    const json = await parseJsonResponse(resp);
                    if (!resp.ok || json.code !== 0) throw new Error(json.msg || '计算失败');
                    renderDiffResult(resultEl, json.data || {});
                } catch (err) {
                    resultEl.textContent = '出错了：' + ((err && err.message) ? err.message.slice(0, 80) : '请稍后重试');
                } finally {
                    if (btn) btn.disabled = false;
                }
            }
            function renderDiffResult(el, data) {
                el.innerHTML = '';
                const entries = Object.keys(data || {}).filter(k => k !== '_meta')
                    .map(k => [k, data[k]]);
                if (!entries.length) { el.textContent = '暂无结果'; return; }
                entries.forEach(([k, v]) => {
                    const row = make('div', 'geek-widget-diff-row');
                    row.appendChild(make('span', 'geek-widget-diff-k', String(k)));
                    row.appendChild(make('span', 'geek-widget-diff-v', String(v)));
                    el.appendChild(row);
                });
            }
            function refreshRandomImage() {
                const img = byId('geekRandomImg');
                if (!img) return;
                img.removeAttribute('data-err');
                img.src = '/v1/tools/random-image?r=' + Date.now();
            }
            function generateAvatar() {
                const emailEl = byId('geekAvatarEmail');
                const img = byId('geekAvatarImg');
                if (!emailEl || !img) return;
                const email = emailEl.value.trim();
                if (!email || email.indexOf('@') < 0) {
                    if (typeof showToast === 'function') showToast('请输入有效的邮箱地址', 'warning');
                    return;
                }
                img.src = '/v1/tools/avatar?email=' + encodeURIComponent(email) + '&size=120';
            }

            // ---------- 流式翻译：fetch ReadableStream + 打字机逐字渲染 ----------
            async function streamTranslate() {
                const inputEl = byId('geekTranslateInput');
                const outEl = byId('geekTranslateOut');
                const statusEl = byId('geekTranslateStatus');
                const btn = byId('geekTranslateBtn');
                if (!inputEl || !outEl || !btn) return;

                const text = inputEl.value.trim();
                if (!text) {
                    if (typeof showToast === 'function') showToast('请先输入要翻译的文本', 'warning');
                    return;
                }

                // 重置上一次状态
                btn.disabled = true;
                outEl.textContent = '';
                outEl.classList.remove('is-error');
                outEl.classList.add('is-streaming');   // 显示闪烁光标
                if (statusEl) statusEl.textContent = '翻译中…';

                // 打字机缓冲：上游可能一次推一大块，改为逐字吐出更真实
                let charQueue = '';
                let pumping = false;
                let totalChars = 0;
                let finished = false;
                let aborted = false;
                function pump() {
                    if (pumping || aborted) return;
                    pumping = true;
                    (function step() {
                        if (aborted) { pumping = false; return; }
                        if (charQueue.length === 0) {
                            pumping = false;
                            outEl.classList.remove('is-streaming');   // 缓冲吐完，收起光标
                            return;
                        }
                        const batch = charQueue.slice(0, 2);   // 每次吐 2 字，节奏接近真人
                        charQueue = charQueue.slice(2);
                        outEl.textContent += batch;
                        outEl.scrollTop = outEl.scrollHeight;
                        setTimeout(step, 14);
                    })();
                }

                try {
                    const resp = await api('/v1/tools/translate-stream', {
                        method: 'POST',
                        body: JSON.stringify({ text: text, target_lang: 'zh' }),
                    });
                    if (!resp.ok) {
                        let detail = '请求失败（' + resp.status + '）';
                        try {
                            const errData = await parseJsonResponse(resp);
                            detail = errData.msg || errData.message || errData.detail || detail;
                        } catch (e) { /* 保留状态码提示 */ }
                        throw new Error(detail);
                    }
                    if (!resp.body) throw new Error('当前浏览器不支持流式响应');

                    const reader = resp.body.getReader();
                    const decoder = new TextDecoder();
                    let buffer = '';

                    while (!finished) {
                        const { done, value } = await reader.read();
                        if (done) break;
                        buffer += decoder.decode(value, { stream: true });
                        const lines = buffer.split(/\r?\n/);   // 兼容 \n 与 \r\n
                        buffer = lines.pop();                  // 保留未完成的半行
                        for (const line of lines) {
                            const di = line.indexOf('data:');
                            if (di === -1) continue;
                            const dataStr = line.slice(line.indexOf(':', di) + 1).trim();
                            if (!dataStr) continue;
                            if (dataStr === '[DONE]') { finished = true; break; }
                            let evt;
                            try { evt = JSON.parse(dataStr); } catch (e) { continue; }
                            if (!evt || typeof evt !== 'object') continue;
                            if (evt.type === 'error') {
                                throw new Error(evt.message || '翻译失败');
                            }
                            // ChatGPT 风格：choices[0].delta.content；兼容易读字段
                            let content = '';
                            if (Array.isArray(evt.choices) && evt.choices[0] && evt.choices[0].delta) {
                                content = evt.choices[0].delta.content || '';
                            } else {
                                content = pick(evt, ['content', 'text', 'translated', 'result']);
                            }
                            if (content) {
                                charQueue += content;
                                totalChars += content.length;
                                pump();
                            }
                        }
                    }
                } catch (err) {
                    aborted = true;
                    // 已缓冲但未吐出的字符先落盘，避免与错误说明交错
                    if (charQueue) { outEl.textContent += charQueue; charQueue = ''; }
                    outEl.classList.remove('is-streaming');
                    outEl.classList.add('is-error');
                    outEl.textContent += (outEl.textContent ? '\n' : '') +
                        '出错：' + ((err && err.message) ? err.message.slice(0, 120) : '请稍后重试');
                    if (statusEl) statusEl.textContent = '出错了';
                    return;
                } finally {
                    if (statusEl && statusEl.textContent !== '出错了') {
                        statusEl.textContent = finished ? ('完成 · ' + totalChars + ' 字') : '已完成';
                    }
                    // 若全程没有任何 delta（上游只回 [DONE]），pump 从未启动，
                    // 需在此收起光标，避免闪烁符悬空。
                    if (!pumping && !charQueue) outEl.classList.remove('is-streaming');
                    btn.disabled = false;
                }
            }

            // ---------- 1 秒防抖 + 请求中禁用，杜绝连点刷爆后端 ----------
            function debounce(fn, wait) {
                let timer = null;
                return function () {
                    clearTimeout(timer);
                    timer = setTimeout(fn, wait);
                };
            }
            const actions = {
                holiday: debounce(() => refreshOne('holiday'), DEBOUNCE_MS),
                saying: debounce(() => refreshOne('saying'), DEBOUNCE_MS),
                weather: debounce(() => refreshOne('weather'), DEBOUNCE_MS),
                hotboard: debounce(() => refreshOne('hotboard'), DEBOUNCE_MS),
                daily_word: debounce(() => refreshOne('daily_word'), DEBOUNCE_MS),
                bing_wallpaper: debounce(() => refreshOne('bing_wallpaper'), DEBOUNCE_MS),
                extra_epic: debounce(() => refreshOne('extra_epic'), DEBOUNCE_MS),
                extra_board: debounce(() => refreshOne('extra_board'), DEBOUNCE_MS),
                extra_wallpaper: debounce(() => refreshOne('extra_wallpaper'), DEBOUNCE_MS),
                extra_word: debounce(() => refreshOne('extra_word'), DEBOUNCE_MS),
                extra_holiday: debounce(() => refreshOne('extra_holiday'), DEBOUNCE_MS),
                extra_saying: debounce(() => refreshOne('extra_saying'), DEBOUNCE_MS)
            };
            function bindEvents() {
                // 全局委托：首页卡片、独立页与挂在 body 下的 lightbox 统一处理
                document.addEventListener('click', event => {
                    const target = event.target;
                    if (!target || !target.closest) return;
                    const dl = target.closest('[data-geek-download]');
                    if (dl) { event.preventDefault(); downloadWallpaper(); return; }
                    const btn = target.closest('[data-geek-action], [data-geek-retry]');
                    if (!btn || btn.disabled) return;
                    const key = btn.dataset.geekRetry || btn.dataset.geekAction;
                    if (actions[key]) actions[key]();
                });
                const cityInput = byId('geekWidgetCity');
                if (cityInput) {
                    cityInput.value = currentCity();
                    const onCity = debounce(() => applyCity(cityInput.value), DEBOUNCE_MS);
                    cityInput.addEventListener('input', onCity);
                    cityInput.addEventListener('change', onCity);
                }
                const boardSelect = byId('geekBoardSelect');
                if (boardSelect) {
                    boardSelect.value = currentBoard();
                    boardSelect.addEventListener('change',
                        debounce(() => applyBoard(boardSelect.value), DEBOUNCE_MS));
                }
                const askForm = byId('geekAskForm');
                if (askForm) {
                    const askInput = byId('geekAskInput');
                    const askBtn = byId('geekAskBtn');
                    askForm.addEventListener('submit', event => {
                        event.preventDefault();
                        const q = (askInput && askInput.value || '').trim();
                        if (!q) {
                            if (typeof showToast === 'function') showToast('先输入一个问题再问吧', 'warning');
                            return;
                        }
                        askAnswerbook(q, askInput, askBtn);
                    });
                }
                const diffBtn = byId('geekDiffBtn');
                if (diffBtn) diffBtn.addEventListener('click', () => calcDateDiff());
                const imgBtn = byId('geekImgBtn');
                if (imgBtn) imgBtn.addEventListener('click', () => refreshRandomImage());
                const avatarBtn = byId('geekAvatarBtn');
                if (avatarBtn) avatarBtn.addEventListener('click', () => generateAvatar());
                const translateBtn = byId('geekTranslateBtn');
                if (translateBtn) translateBtn.addEventListener('click', () => streamTranslate());
                const translateInput = byId('geekTranslateInput');
                if (translateInput) {
                    translateInput.addEventListener('keydown', event => {
                        // Enter 换行，Ctrl/⌘+Enter 发送（与聊天框习惯一致）
                        if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
                            event.preventDefault();
                            streamTranslate();
                        }
                    });
                }
                const randomImg = byId('geekRandomImg');
                if (randomImg) randomImg.addEventListener('error', () => {
                    randomImg.setAttribute('data-err', '1');
                });
                const avatarImg = byId('geekAvatarImg');
                if (avatarImg) avatarImg.addEventListener('error', () => {
                    avatarImg.removeAttribute('src');
                });
                const back = byId('geekBack');
                if (back) back.addEventListener('click', () => showView('view-modes'));
                const reload = byId('geekReloadAll');
                if (reload) {
                    reload.addEventListener('click', debounce(() => {
                        EXTRA_MODULES.forEach(mod => refreshOne(mod.key));
                    }, DEBOUNCE_MS));
                }
            }

            // ---------- 灰度开关：下线时隐藏入口且停发所有工具请求 ----------
            async function ensureWidgetEnabled() {
                // 灰度配置单独用 30 秒短 TTL：切换视图不发请求，但改 .env 后
                // 重启后端最多 30 秒即可全量生效（工具数据仍是 10 分钟）。
                const cached = cacheGet('config', 30000);
                if (cached) return cached.widget_enabled !== false;
                try {
                    const cfg = await fetchTool('/v1/tools/config');
                    cacheSet('config', cfg);
                    return cfg.widget_enabled !== false;
                } catch (e) {
                    return true;   // 配置接口异常时默认上线，避免整块功能凭空消失
                }
            }
            function applyGraySwitch(enabled) {
                ['geekWidget', 'geekModeCard', 'geekExtraRoot'].forEach(id => {
                    const node = byId(id);
                    if (node) node.style.display = enabled ? '' : 'none';
                });
            }

            let initialized = false;
            let widgetEnabled = true;
            window.geekWidgetInit = async function () {
                const root = byId('geekWidget');
                if (!root) return;
                if (!initialized) {
                    initialized = true;
                    bindEvents();
                    renderLocalDate();
                }
                widgetEnabled = await ensureWidgetEnabled();
                applyGraySwitch(widgetEnabled);
                if (!widgetEnabled) return;   // 灰度下线：零工具请求
                // 每次进入工作台都检查：10 分钟内全部命中本地缓存则零网络请求。
                loadAll();
            };
            window.geekWidgetEnter = function () {
                if (!widgetEnabled) return;
                loadExtra();
            };
        })();
