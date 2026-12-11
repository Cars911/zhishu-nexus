/* 募捐页：把爱发电地址做成可配置项，不在 HTML 里硬编码创作者主页。 */
(function () {
    'use strict';

    var FALLBACK = 'https://afdian.com/';
    var links = [
        document.getElementById('afdianLink'),
        document.getElementById('afdianLinkBottom')
    ].filter(Boolean);

    function apply(url) {
        if (typeof url !== 'string' || url.indexOf('https://') !== 0) return;
        links.forEach(function (link) {
            link.href = url;
            link.setAttribute('rel', 'noopener noreferrer');
        });
    }

    if (!links.length || !window.fetch) {
        return;
    }

    fetch('/v1/public-links', {
        method: 'GET',
        headers: { 'Accept': 'application/json' },
        cache: 'no-store'
    }).then(function (resp) {
        return resp.ok ? resp.json() : null;
    }).then(function (data) {
        if (data && typeof data.afdian_url === 'string' && data.afdian_url) {
            apply(data.afdian_url);
        } else {
            apply(FALLBACK);
        }
    }).catch(function () {
        apply(FALLBACK);
    });
})();
