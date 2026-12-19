(() => {
  'use strict';
  const storageKey = 'post-theme';
  const root = document.documentElement;
  const button = document.querySelector('[data-theme-toggle]');
  let saved = null;
  try {
    saved = localStorage.getItem(storageKey);
  } catch {
    // Default to light mode when browser storage is unavailable.
  }
  const initial = saved === 'dark' ? 'dark' : 'light';

  function applyTheme(theme) {
    root.dataset.theme = theme;
    if (!button) return;
    const nextLabel = theme === 'dark' ? '라이트 모드로 전환' : '다크 모드로 전환';
    button.setAttribute('aria-label', nextLabel);
    button.setAttribute('title', nextLabel);
    button.setAttribute('aria-pressed', String(theme === 'dark'));
  }

  applyTheme(initial);
  button?.addEventListener('click', () => {
    const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next);
    try {
      localStorage.setItem(storageKey, next);
    } catch {
      // Keep the current page usable even if preference persistence is blocked.
    }
  });

  function hideBrokenNewsImage(img) {
    if (!img || !img.classList || !img.classList.contains('news-image')) return;
    const thumb = img.closest('.news-thumbnail');
    const item = img.closest('.news-item');
    if (thumb) {
      if (item && item.classList.contains('has-video')) {
        img.hidden = true;
        thumb.classList.add('no-poster');
      } else {
        thumb.hidden = true;
        item?.classList.remove('has-image');
      }
      return;
    }
    img.hidden = true;
  }

  document.addEventListener('error', (event) => {
    if (event.target instanceof HTMLImageElement) {
      hideBrokenNewsImage(event.target);
    }
  }, true);

  document.querySelectorAll('img.news-image').forEach((img) => {
    if (img.complete && img.currentSrc && img.naturalWidth === 0) {
      hideBrokenNewsImage(img);
    }
  });
})();
