/* TeemoBKK /thai/ native Capacitor bridge + mobile UX enhancements */
(function () {
  var cap = window.Capacitor || null;
  var isNative = Boolean(cap && typeof cap.isNativePlatform === 'function' && cap.isNativePlatform());
  var platform = isNative && typeof cap.getPlatform === 'function' ? cap.getPlatform() : 'web';
  var plugins = (cap && cap.Plugins) || {};

  if (document.body) {
    document.body.setAttribute('data-app-platform', platform);
  }

  // Tag GA4 with platform so web vs Android/iOS traffic & conversions separate cleanly.
  if (typeof window.gtag === 'function') {
    window.gtag('set', { app_platform: platform, is_native_app: isNative ? 'true' : 'false' });
  }

  // 1) Offline / online banner (uses @capacitor/network in native app, browser events on web).
  var offlineBanner = null;
  function setOffline(isOffline) {
    if (isOffline) {
      if (!offlineBanner) {
        offlineBanner = document.createElement('div');
        offlineBanner.className = 'app-offline-banner';
        offlineBanner.setAttribute('role', 'status');
        offlineBanner.textContent = '인터넷 연결이 끊겼습니다. 연결을 확인해 주세요.';
        document.body.appendChild(offlineBanner);
      }
    } else if (offlineBanner) {
      offlineBanner.remove();
      offlineBanner = null;
    }
  }

  if (plugins.Network && typeof plugins.Network.getStatus === 'function') {
    plugins.Network.getStatus().then(function (s) {
      if (s && s.connected === false) setOffline(true);
    }).catch(function () {});
    if (typeof plugins.Network.addListener === 'function') {
      plugins.Network.addListener('networkStatusChange', function (s) {
        setOffline(Boolean(s && s.connected === false));
      });
    }
  } else {
    window.addEventListener('offline', function () { setOffline(true); });
    window.addEventListener('online', function () { setOffline(false); });
    if (navigator.onLine === false) setOffline(true);
  }

  // 2) Open external affiliate / map links smoothly in Capacitor in-app browser.
  if (isNative && plugins.Browser && typeof plugins.Browser.open === 'function') {
    document.addEventListener('click', function (ev) {
      var a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
      if (!a) return;
      var href = a.getAttribute('href') || '';
      if (!/^https?:\/\//i.test(href)) return;
      try {
        var url = new URL(href);
        var host = url.hostname.toLowerCase();
        var isInternal = host === 'teemobkk.io' || host.endsWith('.teemobkk.io');
        var isAuth = host === 'accounts.google.com';
        if (!isInternal && !isAuth) {
          ev.preventDefault();
          plugins.Browser.open({ url: href, toolbarColor: '#0f172a' }).catch(function () {
            window.open(href, '_blank', 'noopener,noreferrer');
          });
        }
      } catch (e) {}
    });
  }

  // 3) Native Share FAB on article / community detail pages on mobile.
  var isDetailPage = /\/thai\/(newsroom\/[0-9a-f]{64}|community\/\d+)\/?$/.test(window.location.pathname);
  if (isDetailPage && (isNative || typeof navigator.share === 'function')) {
    var shareBtn = document.createElement('button');
    shareBtn.type = 'button';
    shareBtn.className = 'app-share-fab';
    shareBtn.setAttribute('aria-label', '이 글 공유하기');
    shareBtn.textContent = '공유';
    shareBtn.addEventListener('click', function () {
      var title = document.title || 'TeemoBKK';
      var url = window.location.href;
      if (isNative && plugins.Share && typeof plugins.Share.share === 'function') {
        plugins.Share.share({ title: title, text: title, url: url, dialogTitle: '공유하기' }).catch(function () {});
      } else if (typeof navigator.share === 'function') {
        navigator.share({ title: title, url: url }).catch(function () {});
      }
      if (typeof window.gtag === 'function') {
        window.gtag('event', 'content_share', { app_platform: platform, page_path: window.location.pathname });
      }
    });
    document.body.appendChild(shareBtn);
  }

  // 4) Simple Pull-to-Refresh on mobile when scrolled to top.
  var ptrStartY = 0;
  var ptrActive = false;
  var ptrReady = false;
  var ptrEl = null;
  function getPtr() {
    if (!ptrEl) {
      ptrEl = document.createElement('div');
      ptrEl.className = 'app-ptr-indicator';
      ptrEl.textContent = '당겨서 새로고침';
      document.body.appendChild(ptrEl);
    }
    return ptrEl;
  }
  window.addEventListener('touchstart', function (ev) {
    if (window.scrollY > 0 || !ev.touches || ev.touches.length !== 1) {
      ptrActive = false;
      return;
    }
    ptrStartY = ev.touches[0].clientY;
    ptrActive = true;
    ptrReady = false;
  }, { passive: true });
  window.addEventListener('touchmove', function (ev) {
    if (!ptrActive || window.scrollY > 0 || !ev.touches || ev.touches.length !== 1) return;
    var delta = ev.touches[0].clientY - ptrStartY;
    if (delta > 50) {
      var el = getPtr();
      el.classList.add('is-visible');
      ptrReady = delta > 95;
      el.textContent = ptrReady ? '놓으면 새로고침' : '당겨서 새로고침';
    }
  }, { passive: true });
  window.addEventListener('touchend', function () {
    if (ptrEl) ptrEl.classList.remove('is-visible');
    if (ptrActive && ptrReady) {
      window.location.reload();
    }
    ptrActive = false;
    ptrReady = false;
  }, { passive: true });

  // 5) Compact mobile listing header + floating search magnifying-glass button
  var listSearchForm = document.querySelector('.news-search, form.filters');
  if (listSearchForm && !isDetailPage) {
    document.body.setAttribute('data-list-page', 'true');
    var qInput = listSearchForm.querySelector('input[type="search"], input[name="q"]');
    var hasQuery = Boolean(qInput && qInput.value && qInput.value.trim());

    var searchFab = document.createElement('button');
    searchFab.type = 'button';
    searchFab.className = 'app-search-fab' + (hasQuery ? ' has-query' : '');
    searchFab.setAttribute('aria-label', '검색 열기');
    searchFab.setAttribute('aria-expanded', 'false');
    searchFab.innerHTML =
      '<svg viewBox="0 0 24 24" aria-hidden="true">' +
      '<circle cx="11" cy="11" r="7"></circle>' +
      '<path d="M20 20l-3.5-3.5"></path>' +
      '</svg>';

    searchFab.addEventListener('click', function () {
      var open = listSearchForm.classList.toggle('is-search-open');
      searchFab.setAttribute('aria-expanded', open ? 'true' : 'false');
      searchFab.setAttribute('aria-label', open ? '검색 닫기' : '검색 열기');
      if (open) {
        window.scrollTo({ top: 0, behavior: 'smooth' });
        if (qInput) {
          setTimeout(function () { qInput.focus(); }, 180);
        }
      }
    });
    document.body.appendChild(searchFab);
  }

  // 6) Auto-hide compact mobile header on scroll down, reveal on scroll up.
  var mobileHeader = document.querySelector('header.header');
  if (mobileHeader) {
    var lastY = window.scrollY || 0;
    var ticking = false;
    window.addEventListener('scroll', function () {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(function () {
        var y = window.scrollY || 0;
        if (window.innerWidth <= 600) {
          if (y > 90 && y > lastY + 8) {
            mobileHeader.classList.add('is-header-hidden');
          } else if (y < lastY - 8 || y <= 40) {
            mobileHeader.classList.remove('is-header-hidden');
          }
        } else {
          mobileHeader.classList.remove('is-header-hidden');
        }
        lastY = y;
        ticking = false;
      });
    }, { passive: true });
  }

  // 7) Show the same "새 뉴스 N건 보기" live alert on detail & community pages
  // (home and news lists already have their own [data-news-live] handled by news-unread.js).
  if (!document.querySelector('[data-news-live]')) {
    var params = new URLSearchParams(window.location.search);
    var isGlobalFeed = params.get('from') && params.get('from').indexOf('feed=global') !== -1;
    var apiBase = (document.body && document.body.dataset.scriptPrefix || '') + '/api/v1/news/?page=1' + (isGlobalFeed ? '&feed=global' : '');
    var targetListUrl = (document.body && document.body.dataset.scriptPrefix || '') + (isGlobalFeed ? '/economic-news/' : '/newsroom/');
    var alertBtn = document.createElement('button');
    alertBtn.type = 'button';
    alertBtn.className = 'news-live-update app-global-news-alert';
    alertBtn.hidden = true;
    alertBtn.setAttribute('aria-live', 'polite');
    alertBtn.setAttribute('aria-atomic', 'true');
    alertBtn.addEventListener('click', function () {
      window.location.href = targetListUrl;
    });
    document.body.appendChild(alertBtn);

    var seenIds = new Set();
    var freshIds = new Set();
    var baselineReady = false;
    var polling = false;
    var pollNews = async function () {
      if (polling || document.hidden) return;
      polling = true;
      try {
        var res = await fetch(apiBase, { cache: 'no-store', headers: { Accept: 'application/json' } });
        if (!res.ok) return;
        var data = await res.json();
        var items = Array.isArray(data && data.results) ? data.results : [];
        if (!baselineReady) {
          items.forEach(function (a) { if (a && a.id) seenIds.add(String(a.id)); });
          baselineReady = true;
          return;
        }
        items.forEach(function (a) {
          var id = a && a.id ? String(a.id) : '';
          if (!id || seenIds.has(id)) return;
          seenIds.add(id);
          freshIds.add(id);
        });
        if (freshIds.size > 0) {
          alertBtn.textContent = '새 뉴스 ' + freshIds.size + '건 보기';
          alertBtn.hidden = false;
        }
      } catch (e) {
      } finally {
        polling = false;
      }
    };
    pollNews();
    window.setInterval(pollNews, 120000);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) pollNews();
    });
  }

  // 8) Dismissible mobile web install prompt banner (hidden inside native app / standalone PWA).
  var isStandalone = window.matchMedia && window.matchMedia('(display-mode: standalone)').matches;
  var deferredPrompt = null;
  if (!isNative && !isStandalone && !localStorage.getItem('teemobkk_install_dismissed')) {
    window.addEventListener('beforeinstallprompt', function (ev) {
      ev.preventDefault();
      deferredPrompt = ev;
      var main = document.getElementById('main');
      if (!main || document.querySelector('.app-install-banner')) return;
      var banner = document.createElement('div');
      banner.className = 'app-install-banner';
      banner.innerHTML =
        '<div><strong>TeemoBKK 앱으로 빠르게 열기</strong><span>홈 화면에 추가해 뉴스·환율을 한 번에 확인하세요.</span></div>' +
        '<div class="app-install-banner-actions">' +
        '<button type="button" class="primary" data-install-now>설치</button>' +
        '<button type="button" data-install-dismiss>닫기</button>' +
        '</div>';
      main.prepend(banner);
      banner.querySelector('[data-install-now]').addEventListener('click', function () {
        if (!deferredPrompt) return;
        deferredPrompt.prompt();
        deferredPrompt = null;
        banner.remove();
      });
      banner.querySelector('[data-install-dismiss]').addEventListener('click', function () {
        try { localStorage.setItem('teemobkk_install_dismissed', '1'); } catch (e) {}
        banner.remove();
      });
    });
  }
})();
