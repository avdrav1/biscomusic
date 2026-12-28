// Skins, on every page: the look of the site, chosen with the switch in the header.
// "laser" is the site as app.css draws it; "retro" (static/skins.css) is a 90s desktop media player.
// Loaded in <head>, so <html data-skin="retro"> is set before the first paint. The choice is kept in a cookie
// for all of biscomusic.com (jams., shows. and the picker are separate origins, which localStorage can't span)
// and in localStorage (server.py and Pages previews). A "skinchange" event tells scripts to look again.
(() => {
  const KEY = 'skin', root = document.documentElement;
  const THEME = { retro: '#22252c' };   // the browser's toolbar colour; laser keeps the page's own
  const site = /(^|\.)biscomusic\.com$/.test(location.hostname);

  function chosen() {
    const m = document.cookie.match(/(?:^|; )skin=(\w+)/);
    if (m) return m[1];
    try { return localStorage.getItem(KEY); } catch (e) { return null; }
  }
  function keep(skin) {
    document.cookie = `${KEY}=${skin}; path=/; max-age=31536000; SameSite=Lax${site ? '; domain=biscomusic.com; Secure' : ''}`;
    try { localStorage.setItem(KEY, skin); } catch (e) {}
  }

  let button, laserTheme;
  function apply() {
    const retro = chosen() === 'retro';
    if (retro) root.dataset.skin = 'retro'; else delete root.dataset.skin;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      laserTheme ??= meta.content;
      meta.content = retro ? THEME.retro : laserTheme;
    }
    button?.setAttribute('aria-checked', retro);
    document.dispatchEvent(new Event('skinchange'));
  }
  apply();

  // The switch, in the header beside the pause-animations button
  document.addEventListener('DOMContentLoaded', () => {
    const side = document.querySelector('header .hside');
    if (!side) return;
    button = document.createElement('button');
    button.type = 'button';
    button.className = 'ghost skin';
    button.id = 'skin';
    button.setAttribute('role', 'switch');
    button.setAttribute('aria-label', 'Retro skin');
    button.title = 'Switch between the laser and retro skins';
    button.textContent = 'Retro';
    button.addEventListener('click', () => { keep(chosen() === 'retro' ? 'laser' : 'retro'); apply(); });
    side.append(button);
    apply();
  });
  // Another tab, or a page restored from the back/forward cache, follows the latest choice
  addEventListener('storage', e => { if (e.key === KEY) apply(); });
  addEventListener('pageshow', e => { if (e.persisted) apply(); });
})();
