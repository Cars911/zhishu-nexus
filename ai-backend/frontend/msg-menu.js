/* 智枢 · 消息气泡长按 / 右键菜单
   纯原生 JS，无第三方依赖；图标统一走 index.html 的 Lucide sprite。 */
(function () {
    'use strict';

    var win = window;
    var doc = typeof document !== 'undefined' ? document : null;
    var LONG_PRESS = 500;
    var MOVE_TOL = 10;
    var EDGE_PAD = 8;
    var CUSTOM_MENU_KEY = 'custom_context_menu';

    var menu = null;
    var currentMsg = null;
    var closeTimer = 0;
    var pressTimer = 0;
    var pressX = 0;
    var pressY = 0;
    var pressMoved = false;
    var suppressClickUntil = 0;
    var lastOpenAt = 0;
    var lastOpenSource = '';
    var closing = false;

    function icon(name) {
        return '<svg class="icon" aria-hidden="true"><use href="#i-' + name + '"></use></svg>';
    }

    function toast(message, type) {
        if (typeof win.NexusToast === 'function') {
            win.NexusToast(message, type || 'info');
        }
    }

    function shareUrl() {
        var link = doc && doc.querySelector('link[rel="canonical"]');
        if (link && link.href) return link.href;
        return (win.location && win.location.origin ? win.location.origin : 'https://zhishu.owo.lat') + '/';
    }

    function bubbleText(msg) {
        var bubble = msg && msg.querySelector('.bubble');
        return bubble ? String(bubble.innerText || '').replace(/\u00a0/g, ' ').trim() : '';
    }

    function isAiMessage(msg) {
        return !!(msg && msg.classList && msg.classList.contains('ai'));
    }

    /* 纯函数：根据锚点与菜单尺寸算最终坐标，靠近边缘时自动翻转 / 贴边。 */
    function computePlacement(x, y, width, height, viewportW, viewportH, pad) {
        var edge = pad == null ? EDGE_PAD : pad;
        var left = x;
        var top = y + 10;
        var flipUp = false;

        if (left + width > viewportW - edge) left = viewportW - width - edge;
        if (left < edge) left = edge;

        if (top + height > viewportH - edge) {
            top = y - height - 10;
            flipUp = true;
        }
        if (top < edge) {
            top = edge;
            flipUp = false;
        }
        return { left: Math.round(left), top: Math.round(top), flipUp: flipUp };
    }

    function ensureMenu() {
        if (menu || !doc) return menu;
        menu = doc.createElement('div');
        menu.id = 'msgMenu';
        menu.className = 'msg-menu';
        menu.setAttribute('role', 'menu');
        menu.setAttribute('aria-label', '消息操作');
        menu.hidden = true;
        doc.body.appendChild(menu);

        // 鼠标按下时阻止默认行为，避免抬起瞬间把刚建立的文本选区折叠掉；
        // 触摸端不能拦 pointerdown，否则会连 click 一起吞掉。
        menu.addEventListener('pointerdown', function (event) {
            if (event.pointerType === 'mouse' && event.target && event.target.closest && event.target.closest('[data-action]')) {
                event.preventDefault();
            }
        });

        menu.addEventListener('click', function (event) {
            var item = event.target && event.target.closest ? event.target.closest('[data-action]') : null;
            if (!item) return;
            event.preventDefault();
            event.stopPropagation();

            var action = item.getAttribute('data-action');
            var msg = currentMsg;
            if (!msg) return;

            if (action === 'speak') {
                startSpeak(msg, item);
                return;
            }
            closeMenu();
            runAction(action, msg);
        });

        return menu;
    }

    function renderItems(msg) {
        var ai = isAiMessage(msg);
        var items = [
            { action: 'copy', icon: 'copy', label: '复制' },
            { action: 'select', icon: 'text-select', label: '选择文本' }
        ];
        if (ai) {
            items.push(
                { action: 'regenerate', icon: 'refresh', label: '重新生成' },
                { action: 'like', icon: 'thumb-up', label: '喜欢' },
                { action: 'dislike', icon: 'thumb-down', label: '不喜欢' },
                { action: 'speak', icon: 'volume', label: '朗读' }
            );
        }
        items.push({ action: 'share', icon: 'share', label: '分享' });

        return items.map(function (item) {
            return '<button class="msg-menu-item" type="button" role="menuitem" data-action="' + item.action + '">' +
                icon(item.icon) + '<span>' + item.label + '</span></button>';
        }).join('');
    }

    function openMenu(msg, x, y, source) {
        if (!doc || !msg) return;
        ensureMenu();
        if (!menu) return;

        if (closeTimer) { win.clearTimeout(closeTimer); closeTimer = 0; }
        closing = false;
        currentMsg = msg;
        lastOpenAt = Date.now();
        lastOpenSource = source || 'mouse';
        if (lastOpenSource === 'touch') suppressClickUntil = Math.max(suppressClickUntil, lastOpenAt + 700);

        doc.querySelectorAll('.bubble.is-selecting').forEach(function (node) {
            if (node !== msg.querySelector('.bubble')) node.classList.remove('is-selecting');
        });

        menu.innerHTML = renderItems(msg);
        menu.hidden = false;
        menu.classList.remove('is-open', 'is-closing');
        menu.style.left = '0px';
        menu.style.top = '0px';
        void menu.offsetWidth;

        var rect = menu.getBoundingClientRect();
        // offsetWidth/Height 不受入场 scale 影响，避免按缩小后的尺寸算贴边导致溢出。
        var menuW = menu.offsetWidth || rect.width;
        var menuH = menu.offsetHeight || rect.height;
        var pos = computePlacement(x, y, menuW, menuH, win.innerWidth, win.innerHeight, EDGE_PAD);
        menu.style.left = pos.left + 'px';
        menu.style.top = pos.top + 'px';
        menu.style.transformOrigin = 'left ' + (pos.flipUp ? 'bottom' : 'top');

        win.requestAnimationFrame(function () {
            if (!menu.hidden) menu.classList.add('is-open');
        });
    }

    function closeMenu(immediate) {
        if (!menu || menu.hidden || closing) {
            currentMsg = null;
            return;
        }
        closing = true;
        menu.classList.remove('is-open');
        menu.classList.add('is-closing');
        if (closeTimer) win.clearTimeout(closeTimer);
        closeTimer = win.setTimeout(function () {
            closeTimer = 0;
            closing = false;
            if (menu) {
                menu.hidden = true;
                menu.classList.remove('is-closing');
            }
            currentMsg = null;
        }, immediate ? 0 : 130);
    }

    function fallbackCopy(text) {
        var area = doc.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
        doc.body.appendChild(area);
        area.select();
        var ok = false;
        try { ok = doc.execCommand('copy'); } catch (e) { ok = false; }
        doc.body.removeChild(area);
        return ok;
    }

    function copyText(text, okMessage) {
        var value = String(text || '').trim();
        if (!value) { toast('这条消息没有可复制的内容', 'info'); return Promise.resolve(false); }
        if (win.navigator && navigator.clipboard && navigator.clipboard.writeText) {
            return navigator.clipboard.writeText(value).then(function () {
                toast(okMessage || '已复制', 'success');
                return true;
            }).catch(function () {
                var ok = fallbackCopy(value);
                toast(ok ? (okMessage || '已复制') : '复制失败，请手动选择文本', ok ? 'success' : 'error');
                return ok;
            });
        }
        var copied = fallbackCopy(value);
        toast(copied ? (okMessage || '已复制') : '复制失败，请手动选择文本', copied ? 'success' : 'error');
        return Promise.resolve(copied);
    }

    function selectMessageText(msg) {
        var bubble = msg && msg.querySelector('.bubble');
        if (!bubble || !win.getSelection || !doc.createRange) return;
        // 移动端气泡默认禁用了原生选中，这里临时解锁，让用户能拖动选择手柄。
        bubble.classList.add('is-selecting');
        void bubble.offsetWidth; // 先让 answer-guard 的 user-select:none 被覆盖生效
        var range = doc.createRange();
        range.selectNodeContents(bubble);
        var selection = win.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        toast('已选中，可拖拽调整范围', 'info', 1800);
    }

    function startSpeak(msg, item) {
        var bubble = msg && msg.querySelector('.bubble');
        var voice = win.NexusVoice;
        var text = voice && voice.extractSpeakable ? voice.extractSpeakable(bubble) : bubbleText(msg);
        if (!text) {
            toast('这条消息没有可朗读的文字', 'info');
            closeMenu();
            return;
        }
        if (!voice || (!voice.playTTS && !voice.speakManual)) {
            toast('语音模块未加载，请刷新页面重试', 'warning');
            closeMenu();
            return;
        }

        item.classList.add('is-playing');
        var playing = voice.playTTS ? voice.playTTS(text, null) : voice.speakManual(text, null);
        if (playing && typeof playing.finally === 'function') {
            playing.finally(function () {
                if (item && item.classList) item.classList.remove('is-playing');
            });
        }
        // 让高亮状态被看见，再平滑收起菜单。
        win.setTimeout(function () { closeMenu(); }, 420);
    }

    function buildShareText(msg) {
        var text = bubbleText(msg).replace(/\s+/g, ' ');
        var snippet = text.slice(0, 120) + (text.length > 120 ? '…' : '');
        return '来自智枢 AI 的回复：' + snippet + '\n体验链接：' + shareUrl();
    }

    function shareMessage(msg) {
        var text = buildShareText(msg);
        // 桌面端直接复制更可控；触屏设备优先调起系统分享面板。
        var preferSystemShare = isCoarsePointer() || (win.navigator && navigator.maxTouchPoints > 0);
        if (preferSystemShare && win.navigator && typeof navigator.share === 'function') {
            navigator.share({ title: '智枢 AI 的回复', text: text }).then(function () {
                return true;
            }).catch(function (error) {
                if (error && error.name === 'AbortError') return false;
                copyText(text, '分享文案已复制');
                return false;
            });
            return;
        }
        copyText(text, '分享文案已复制');
    }

    function runAction(action, msg) {
        if (action === 'copy') {
            copyText(bubbleText(msg));
        } else if (action === 'select') {
            selectMessageText(msg);
        } else if (action === 'regenerate') {
            if (win.NexusChat && typeof win.NexusChat.regenerate === 'function') {
                win.NexusChat.regenerate(msg);
            } else {
                toast('重新生成暂不可用，请刷新页面', 'warning');
            }
        } else if (action === 'like' || action === 'dislike') {
            var likeBtn = msg.querySelector('.msg-like');
            if (likeBtn && action === 'like') likeBtn.setAttribute('aria-pressed', 'true');
            if (win.NexusChat && typeof win.NexusChat.feedback === 'function') {
                win.NexusChat.feedback(msg, action);
            } else {
                toast('反馈已记录', 'success');
            }
        } else if (action === 'share') {
            shareMessage(msg);
        }
    }

    /* ---------------- 触发：右键 / 长按 ---------------- */

    function isCustomMenuEnabled() {
        try { return win.localStorage.getItem(CUSTOM_MENU_KEY) !== 'false'; } catch (e) { return true; }
    }

    function onContextMenu(event) {
        // 每次右键都实时读取开关，设置页改完立即生效，无需刷新。
        var customEnabled = isCustomMenuEnabled();
        var bubble = event.target && event.target.closest ? event.target.closest('.msg .bubble') : null;
        if (!bubble) return;
        // 链接保留浏览器原生菜单，避免覆盖“新标签打开”等能力。
        if (event.target.closest('a')) return;

        var touchRecent = lastOpenSource === 'touch' && Date.now() - lastOpenAt < 900;
        if (!customEnabled) {
            // 开关关闭：PC 端完全不拦截；但移动端长按刚弹出的菜单不能被原生右键盖住。
            if (touchRecent) event.preventDefault();
            return;
        }

        event.preventDefault();
        // 移动端长按后系统还会补发一次 contextmenu，此时保持已弹出的菜单即可。
        if (touchRecent) return;
        openMenu(bubble.closest('.msg'), event.clientX, event.clientY, 'mouse');
    }

    function clearPress() {
        if (pressTimer) {
            win.clearTimeout(pressTimer);
            pressTimer = 0;
        }
    }

    function onTouchStart(event) {
        if (!event.touches || event.touches.length !== 1) return;
        var bubble = event.target && event.target.closest ? event.target.closest('.msg .bubble') : null;
        if (!bubble) return;
        if (event.target.closest('a')) return;

        var touch = event.touches[0];
        pressX = touch.clientX;
        pressY = touch.clientY;
        pressMoved = false;
        clearPress();
        pressTimer = win.setTimeout(function () {
            pressTimer = 0;
            if (pressMoved) return;
            if (!bubble.isConnected) return;
            var selection = win.getSelection && win.getSelection();
            if (selection) selection.removeAllRanges();
            suppressClickUntil = Date.now() + 900;
            openMenu(bubble.closest('.msg'), pressX, pressY, 'touch');
            if (navigator.vibrate) {
                try { navigator.vibrate(10); } catch (e) { /* 部分浏览器禁止 */ }
            }
        }, LONG_PRESS);
    }

    function onTouchMove(event) {
        if (!pressTimer || !event.touches || !event.touches.length) return;
        var touch = event.touches[0];
        if (Math.abs(touch.clientX - pressX) > MOVE_TOL || Math.abs(touch.clientY - pressY) > MOVE_TOL) {
            pressMoved = true;
            clearPress();
        }
    }

    function onTouchEnd(event) {
        clearPress();
        // 只拦长按气泡后补发的那次 click，不能误伤菜单项自己的点按。
        if (Date.now() < suppressClickUntil && event.cancelable) {
            var target = event.target;
            if (target && target.closest && target.closest('.msg .bubble')) event.preventDefault();
        }
    }

    function isCoarsePointer() {
        return !!(win.matchMedia && win.matchMedia('(pointer: coarse)').matches);
    }

    function onSelectStart(event) {
        if (!isCoarsePointer()) return;
        var bubble = event.target && event.target.closest ? event.target.closest('.msg .bubble') : null;
        if (bubble && !bubble.classList.contains('is-selecting')) event.preventDefault();
    }

    function init() {
        if (!doc) return;
        doc.addEventListener('contextmenu', onContextMenu, true);
        doc.addEventListener('touchstart', onTouchStart, { passive: true });
        doc.addEventListener('touchmove', onTouchMove, { passive: true });
        doc.addEventListener('touchend', onTouchEnd, { passive: false });
        doc.addEventListener('touchcancel', clearPress, { passive: true });
        doc.addEventListener('selectstart', onSelectStart, true);

        doc.addEventListener('pointerdown', function (event) {
            if (!menu || menu.hidden) return;
            if (menu.contains(event.target)) return;
            if (Date.now() < suppressClickUntil) return;
            closeMenu();
        }, true);

        // click 兜底：某些合成点击不经过 pointerdown，仍应关闭菜单。
        doc.addEventListener('click', function (event) {
            if (!menu || menu.hidden) return;
            if (menu.contains(event.target)) return;
            if (Date.now() < suppressClickUntil) return;
            closeMenu();
        }, true);

        win.addEventListener('scroll', function () {
            if (menu && !menu.hidden) closeMenu();
        }, true);

        win.addEventListener('resize', function () {
            if (menu && !menu.hidden) closeMenu(true);
        });

        doc.addEventListener('keydown', function (event) {
            if (event.key === 'Escape') closeMenu();
        });
    }

    var api = {
        open: openMenu,
        close: closeMenu,
        __test: { computePlacement: computePlacement, isCustomMenuEnabled: isCustomMenuEnabled }
    };

    win.NexusMsgMenu = api;
    if (doc) {
        if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', init);
        else init();
    }
})();
