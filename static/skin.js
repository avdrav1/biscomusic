// Skins, on every page: the look of the site, chosen with the switch in the header.
// "laser" is the site as app.css draws it; static/skins.css has the others: "retro", a 90s desktop media
// player, "fansite", a 90s fan page, "hifi", a 70s stereo receiver, and "terminal", a green-screen terminal.
// One menu lists them all.
// Loaded in <head>, so <html data-skin="..."> is set before the first paint. The choice is kept in a cookie
// for all of biscomusic.com (jams., shows. and the picker are separate origins, which localStorage can't span)
// and in localStorage (server.py and Pages previews). A "skinchange" event tells scripts to look again.
(() => {
  const KEY = 'skin', root = document.documentElement;
  const SKINS = [['laser', 'Laser'], ['retro', 'Media player'], ['fansite', 'Fan site'], ['hifi', 'Hi-fi receiver'], ['terminal', 'Terminal']];
  const THEME = { retro: '#22252c', fansite: '#000022', hifi: '#1a110a', terminal: '#000000' };   // the browser's toolbar colour; laser keeps the page's own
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

  let menu, laserTheme;
  function apply() {
    const skin = chosen();
    if (skin !== 'laser') root.dataset.skin = skin; else delete root.dataset.skin;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      laserTheme ??= meta.content;
      meta.content = THEME[skin] || laserTheme;
    }
    if (menu) menu.value = skin;
    document.dispatchEvent(new Event('skinchange'));
  }
  apply();

  // The menu, in the header beside the pause-animations button: "Skin", then the skin that's on
  document.addEventListener('DOMContentLoaded', () => {
    const side = document.querySelector('header .hside');
    if (!side) return;
    const label = document.createElement('label');
    label.className = 'skinpick';
    const word = document.createElement('span');
    word.textContent = 'Skin';
    menu = document.createElement('select');
    menu.id = 'skin';
    for (const [value, name] of SKINS) menu.add(new Option(name, value));
    menu.addEventListener('change', () => { keep(menu.value); apply(); });
    label.append(word, menu);
    side.append(label);
    apply();
  });
  // Another tab, or a page restored from the back/forward cache, follows the latest choice
  addEventListener('storage', e => { if (e.key === KEY) apply(); });
  addEventListener('pageshow', e => { if (e.persisted) apply(); });
})();
