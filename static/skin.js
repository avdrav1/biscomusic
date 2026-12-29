// Skins, on every page: the look of the site, chosen with the switch in the header.
// "laser" is the site as app.css draws it; static/skins.css has the others: "retro", a 90s desktop media
// player, and "fansite", a 90s fan page. The switch steps through them and shows the one that's on.
// Loaded in <head>, so <html data-skin="..."> is set before the first paint. The choice is kept in a cookie
// for all of biscomusic.com (jams., shows. and the picker are separate origins, which localStorage can't span)
// and in localStorage (server.py and Pages previews). A "skinchange" event tells scripts to look again.
(() => {
  const KEY = 'skin', root = document.documentElement;
  const SKINS = [['laser', 'Laser'], ['retro', 'Player'], ['fansite', 'Fan site']];
  const THEME = { retro: '#22252c', fansite: '#000022' };   // the browser's toolbar colour; laser keeps the page's own
  const site = /(^|\.)biscomusic\.com$/.test(location.hostname);

  function chosen() {
    const m = document.cookie.match(/(?:^|; )skin=(\w+)/);
    let skin = m && m[1];
    if (!skin) try { skin = localStorage.getItem(KEY); } catch (e) {}
    return SKINS.some(s => s[0] === skin) ? skin : 'laser';
  }
  function keep(skin) {
    document.cookie = `${KEY}=${skin}; path=/; max-age=31536000; SameSite=Lax${site ? '; domain=biscomusic.com; Secure' : ''}`;
    try { localStorage.setItem(KEY, skin); } catch (e) {}
  }

  let button, laserTheme;
  function apply() {
    const skin = chosen(), name = SKINS.find(s => s[0] === skin)[1];
    if (skin !== 'laser') root.dataset.skin = skin; else delete root.dataset.skin;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      laserTheme ??= meta.content;
      meta.content = THEME[skin] || laserTheme;
    }
    if (button) {
      button.textContent = name;
      button.setAttribute('aria-label', `Skin: ${name}. Switch skin`);
    }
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
    button.title = 'Switch skin: ' + SKINS.map(s => s[1]).join(', ');
    button.addEventListener('click', () => {
      const i = SKINS.findIndex(s => s[0] === chosen());
      keep(SKINS[(i + 1) % SKINS.length][0]);
      apply();
    });
    side.append(button);
    apply();
  });
  // Another tab, or a page restored from the back/forward cache, follows the latest choice
  addEventListener('storage', e => { if (e.key === KEY) apply(); });
  addEventListener('pageshow', e => { if (e.persisted) apply(); });
})();
