#!/usr/bin/env python3
"""Build the station from the show folders next to radio/, and the jams and mixes listed in manifests/ (see manifest_tracks).

Converts any FLAC (or incoming/ MP3) without an MP3 in audio/ yet (192k, loudness-normalized to -14 LUFS), then writes:
  schedule.json       local paths (audio/...), used by server.py; each track carries its song's BIP slug
  site/schedule.json  R2 URLs (?v=<content hash>, so re-encoded files bypass caches),
                      deployed to Cloudflare Pages with the pages and site/static/
  site/clips.json     archive.org recordings of every song's debut and latest version (see archive.py),
                      for the song facts on the radio and the /first-played timeline
  site/shows.json     Biscuits Show Radio's program (shows.py), with shows/index.html and the station picker home.html
  site/shows-api.json the program as the API reads it (shows.api_program: no setlists, titles or files)

One Pages deploy serves three sites by host name (functions/_middleware.js): the jam radio at jams.biscomusic.com,
the show radio at shows.biscomusic.com, and the picker at biscomusic.com.
"""
import base64, csv, hashlib, json, math, os, re, shutil, subprocess, sys, urllib.parse, urllib.request
from array import array
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import archive, bip, mixes, shows

HERE = os.path.dirname(os.path.abspath(__file__))
SHOWS = os.path.dirname(HERE)
AUDIO = os.path.join(HERE, 'audio')
MANIFESTS = os.path.join(HERE, 'manifests')
INCOMING = os.path.join(HERE, 'incoming')
SITE = os.path.join(HERE, 'site')
R2_URL = 'https://audio.biscomusic.com/'
JAMS_URL = 'https://jams.biscomusic.com'
HOME_URL = 'https://biscomusic.com'   # First time played's address (functions/_hosts.js)
# Requests that skip functions/ (the host routing in _middleware.js): files every site shares or never routes.
ROUTES = {'version': 1, 'include': ['/*'],
          'exclude': ['/static/*', '/waves/*', '/shows/*', '/schedule.json', '/clips.json', '/nominees.json', '/shows.json', '/shows-api.json', '/sw.js']}
WAVES = os.path.join(HERE, 'waves')
# The radio's panels (index.html, "Panels"). Each address gets the radio page with its own link preview
# (Pages serves best.html at /best); the page opens the panel from its address.
# name: (title, description, og:description)
PANELS = {
    'best': ('Best moments',
             'The most-loved and most talked-about moments on Jam Radio. Vote to hear one again.',
             'The most-loved and most talked-about moments on the station. Vote to hear one again.'),
    'nominate': ('Nominate jams',
                 'Search every Disco Biscuits show on Nugs and upvote the jams you want on Jam Radio.',
                 'Search every Disco Biscuits show on Nugs and upvote the jams you want on the station.'),
    'install': ('Get the app',
                'Install biscomusic Jam Radio on your iPhone, iPad, Android, Mac or Windows PC. Opens like an app and keeps playing from your lock screen.',
                'Install biscomusic Jam Radio on iPhone, iPad, Android, Mac or Windows. No app store needed.'),
    'first-played': ('First time played',
                     'Every Disco Biscuits song on the night it debuted. Hear the first performance and the latest, see how often each song has been played since, and request its jams on Jam Radio.',
                     'Every Disco Biscuits song on the night it debuted. Hear the first performance next to the latest one.'),
}
WAVE_BARS = 200
WAVE_RANGE_DB = 8           # loudness range the timeline shows, below each track's peak
# Every jam at the same perceived loudness: -14 LUFS integrated, peaks under -1 dBTP.
LOUDNORM = 'I=-14:TP=-1:LRA=11'

SHOW_RE = re.compile(r'^The Disco Biscuits - (\d{4}-\d{2}-\d{2}) (.+?) \[')
TRACK_RE = re.compile(r'^(\d+)\. (.+?)(?: - jam (\d+))?\.flac$', re.I)

def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout

def duration(path):
    return round(float(run('ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                           '-of', 'csv=p=0', path)), 3)

def split_place(place):
    """"Venue, City, ST" -> (venue, "City, ST"); a venue may hold commas of its own."""
    parts = [p.strip() for p in place.split(',')]
    return ', '.join(parts[:-2]) or parts[0], ', '.join(parts[-2:])

def mix_song(title):
    """A mix track's title, which is its source file's: mostly "Song > Song (YYYY-MM-DD)", but a few kept the
    taper's name, "db221110 03. 4th Of July" or "db220623d1 02 - Jam": those become "4th Of July (2022-11-10)"."""
    m = re.match(r'db(\d\d)(\d\d)(\d\d)(?:d\d+)?\s+\d+\.?\s*(?:-\s*)?(.+)$', title)
    return f'{m[4].strip()} (20{m[1]}-{m[2]}-{m[3]})' if m else re.sub(r'\s{2,}', ' > ', title)   # "Hope  Tamarin Alley": a lost ">"

def manifest_tracks():
    """Jams that came already cut, as MP3s, with a manifest: manifests/<name>.csv lists them
    (target, kind, show_date, venue, song, track_no, jam_no, ...) and the files themselves wait in
    incoming/<name>/<target> until converted. A "show" row's target is its audio/ key. A "mix" row is a
    track of a compilation (target mixes/<YYYY-01-01-mix-slug>/<NN>-jam1.mp3, venue "Mix <title>", the
    date only its year): it goes on the air as audio/mix-<slug>-<NN>.mp3 with a "mix" title in place of a show."""
    if not os.path.isdir(MANIFESTS):
        return
    for name in sorted(os.listdir(MANIFESTS)):
        if not name.endswith('.csv'):
            continue
        with open(os.path.join(MANIFESTS, name), newline='') as f:
            for r in csv.DictReader(f):
                src = os.path.join(INCOMING, name[:-4], r['target'])
                num, jam = int(r['track_no']), int(r['jam_no']) if r['jam_no'] else None
                if r['kind'] == 'show':
                    venue, city = split_place(r['venue'])
                    yield r['target'], (src, {'_order': (r['show_date'], '', num, jam or 0), 'song': r['song'], 'jam': jam,
                                              'date': r['show_date'], 'venue': venue, 'city': city})
                elif r['kind'] == 'mix':
                    folder = r['target'].split('/')[1]
                    slug = re.sub(r'^\d{4}-\d{2}-\d{2}-mix-', '', folder)
                    title = re.sub(r'^Mix\s+', '', r['venue'])
                    yield f'mix-{slug}-{num:02d}.mp3', (src, {'_order': (r['show_date'], folder, num, 0), 'song': mix_song(r['song']),
                                                              'jam': None, 'date': r['show_date'], 'venue': title, 'city': '',
                                                              'mix': title})

def convert(flac, mp3):
    """Two-pass loudnorm: measure, then apply one linear gain (keeps the jam's dynamics).
    Takes a FLAC, or an MP3 from incoming/ (re-encoded so every jam sits at the same loudness)."""
    print(f'  converting {os.path.basename(flac)}')
    out = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', '-i', flac, '-af',
                          f'loudnorm={LOUDNORM}:print_format=json', '-f', 'null', '-'],
                         check=True, capture_output=True, text=True).stderr
    m = json.loads(out[out.rindex('{'):out.rindex('}') + 1])
    measured = (f"measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
                f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    # just the number: for some MP3s ffprobe's csv ends the line with a stray comma ("48000,")
    rate = re.match(r'\d+', run('ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=sample_rate',
                                 '-of', 'csv=p=0', flac).strip())[0]
    tmp = mp3 + '.part.mp3'
    run('ffmpeg', '-v', 'error', '-y', '-i', flac, '-vn', '-af', f'loudnorm={LOUDNORM}:{measured}',
        '-ar', rate, '-codec:a', 'libmp3lame', '-b:a', '192k',
        '-map_metadata', '0', '-id3v2_version', '3', tmp)
    os.replace(tmp, mp3)

def waveform(mp3):
    """The player's timeline: WAVE_BARS loudness levels (RMS, 0-255) as base64 in waves/<id>.txt."""
    out = os.path.join(WAVES, os.path.basename(mp3)[:-4] + '.txt')
    if os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(mp3):
        return False
    pcm = subprocess.run(['ffmpeg', '-v', 'error', '-i', mp3, '-ac', '1', '-ar', '4000', '-f', 's16le', '-'],
                         check=True, capture_output=True).stdout
    samples = array('h'); samples.frombytes(pcm[:len(pcm) // 2 * 2])
    per = max(1, len(samples) // WAVE_BARS)
    rms = []
    for b in range(WAVE_BARS):
        chunk = samples[b * per:(b + 1) * per]
        rms.append(math.sqrt(sum(x * x for x in chunk) / len(chunk)) if chunk else 0.0)
    # Jams are mixed loud and steady, so a linear scale draws a flat wall. Scale in dB below the
    # track's loudest moment instead: a 3 dB dip reads as a visibly lower bar, a breakdown drops clearly.
    db = [20 * math.log10(max(r, 1.0)) for r in rms]
    top = max(db)
    levels = bytes(round(255 * min(1.0, max(0.06, (d - (top - WAVE_RANGE_DB)) / WAVE_RANGE_DB))) for d in db)
    with open(out + '.part', 'w') as f:
        f.write(base64.b64encode(levels).decode())
    os.replace(out + '.part', out)
    return True

def service_worker(versioned):
    """site/sw.js: the source with this build's version and the files to keep offline."""
    pages = ['/']   # offline, sw.js answers a panel's address with this page too
    fonts = sorted('/static/fonts/' + f for f in os.listdir(os.path.join(HERE, 'static', 'fonts')) if f.endswith('.woff2'))
    files = ['/' + v for v in versioned.values()] + fonts + [
        '/static/favicon.svg', '/static/icon-192.png', '/static/icon-512.png', '/static/apple-touch-icon.png',
        '/static/manifest.webmanifest', '/schedule.json']
    h = hashlib.md5()
    for f in ('index.html', 'sw.js', 'static/manifest.webmanifest'):
        h.update(open(os.path.join(HERE, f), 'rb').read())
    h.update(json.dumps(files).encode())
    with open(os.path.join(HERE, 'sw.js')) as f:
        src = f.read()
    src = src.replace("const VERSION = 'dev';", f"const VERSION = '{h.hexdigest()[:10]}';", 1)
    src = src.replace('const PRECACHE = [];', 'const PRECACHE = ' + json.dumps(pages + files, indent=1) + ';', 1)
    with open(os.path.join(SITE, 'sw.js'), 'w') as f:
        f.write(src)

def content_hash(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()[:10]

NUGS_CATALOG = os.path.join(SHOWS, 'nugs', 'catalog.json')   # from nugs/fetch_catalog.py
NOT_A_SONG = re.compile(r'^(crowd|intros?|banter|tuning|encore break|soundcheck|setbreak\b.*)$', re.I)

def song_key(title):
    return re.sub(r'[^a-z0-9]', '', title.lower())

def nominees(tracks):
    """site/nominees.json: every song performance on Nugs, for the nominations page.
    Compact: shows as [nugs id, date, venue, city]; tracks as [nugs track id, show index, title, seconds, on air].
    "on air" = a jam from that performance is already on the station (same date + song)."""
    try:
        with open(NUGS_CATALOG) as f:
            catalog = json.load(f)
    except FileNotFoundError:
        print('  no nugs/catalog.json, skipping nominations')
        return None
    on_air = {(t['date'], song_key(t['song'])) for t in tracks}
    shows, out = [], []
    for s in catalog:
        if s['type'] != 'Show' or not s['date']:
            continue    # studio albums
        songs = [t for t in s['tracks'] if not NOT_A_SONG.match(t['title'].strip())]
        if not songs:
            continue
        place = ', '.join(p for p in (s['city'], s['state']) if p)
        shows.append([s['container_id'], s['date'], s['venue'], place])
        out += [[t['track_id'], len(shows) - 1, t['title'], t['seconds'],
                 int((s['date'], song_key(t['title'])) in on_air)] for t in songs]
    data = {'shows': shows, 'tracks': out}
    with open(os.path.join(SITE, 'nominees.json'), 'w') as f:
        json.dump(data, f, separators=(',', ':'))
    print(f'  {len(out)} performances from {len(shows)} shows up for nomination')
    return data

BIP_API = 'https://discobiscuits.net/api/songs'
# Station titles (from the FLAC names) that BIP spells differently, as BIP song slugs.
BIP_ALIASES = {'More U Know': 'more-you-know', 'The Safety Dance': 'safety-dance',
               'Mishawaka Jam': 'mishawaka-improv-jam', 'Sixer Jam': 'sixer-improv-jam',
               "Improvised Score to 'Beetlejuice' (1988) Part 1": 'improvised-score-to-beetlejuice',
               "Improvised Score to 'Beetlejuice' (1988) Part 2": 'improvised-score-to-beetlejuice'}

def bip_catalog():
    """Every song on BIP, with its debut and last show (about 2 MB)."""
    with urllib.request.urlopen(urllib.request.Request(BIP_API, headers=bip.UA), timeout=60) as r:
        return json.load(r)

MIX_SHOW = ('date', 'venue', 'city', 'show', 'song', 'slug')   # what link_shows sets on a mix's track

def link_shows(tracks, catalog=()):
    """Give each track its show's BIP slug ("show"), which the player links to.
    A show's jam: the show on its date (on a night with two, the one at its venue, else the one playing its song).
    A date BIP's show lists don't have (a show newer than a list the build couldn't refresh) takes the show the
    song catalog names on it, as some song's debut or last play, when it names just one.
    A mix's track whose title gives its date ("Caterpillar-Voices (2023-07-08)") gets that show from BIP:
    its date, venue, city and show (BIP's slug), and its first song's slug. When the title's every word named
    one of that night's songs, it reads as the setlist does ("Caterpillar > Voices Insane"); otherwise it keeps
    its own words, less the date. See mixes.py."""
    mix = [t for t in tracks if t.get('mix')]
    jams = [t for t in tracks if not t.get('mix')]
    years = {int(m[1][:4]) for t in mix if (m := mixes.DATE_RE.search(t['song']))} | {int(t['date'][:4]) for t in jams}
    by_date = mixes.shows_by_date(years)
    named = {}   # date -> the shows the song catalog names on it
    for s in catalog:
        for show in (s.get('firstPlayedShow'), s.get('lastPlayedShow')):
            if show and show.get('date') and show.get('slug'):
                named.setdefault(show['date'][:10], set()).add(show['slug'])
    for t in jams:
        night = by_date.get(t['date'], [])
        if len(night) > 1:
            here = [s for s in night if song_key((s.get('venue') or {}).get('name') or '') == song_key(t['venue'])]
            night = here or [s for s in night if song_key(t['song']) in {song_key(x['title']) for x in mixes.setlist_of(s)}] or night
        if night:
            t['show'] = night[0]['show']['slug']
        elif len(named.get(t['date'], ())) == 1:
            t['show'] = min(named[t['date']])
    print(f'  shows: {sum(1 for t in jams if t.get("show"))} of {len(jams)} show jams linked to their show on BIP')
    linked = 0
    for t in mix:
        r = mixes.resolve(t['song'], by_date)
        if not r:
            continue
        t.update(date=r['date'], venue=r['venue'], city=r['city'], show=r['show'],
                 song=' > '.join(s['title'] for s in r['songs']) if r['whole'] else r['text'])
        if r['songs']:
            t['slug'] = r['songs'][0]['slug']
        linked += 1
    print(f'  mixes: {linked} of {len(mix)} tracks linked to their show, {sum(1 for t in mix if t.get("slug"))} to a song')

def link_songs(tracks, catalog):
    """Give each track its song's BIP slug, the key of /api/songs and clips.json (a mix's track may have it already)."""
    slugs = {s['slug'] for s in catalog}
    by_title = {song_key(s['title']): s['slug'] for s in catalog}
    missing = set()
    for t in tracks:
        if t.get('slug') in slugs:
            continue
        slug = BIP_ALIASES.get(t['song']) or by_title.get(song_key(t['song']))
        if slug in slugs:
            t['slug'] = slug
        elif not t.get('mix'):   # a mix's undated or unmatched titles ("Part 1", "Tetris") are expected
            missing.add(t['song'])
    if missing:
        print(f'  not on BIP (add to BIP_ALIASES): {", ".join(sorted(missing))}')

def clips(catalog):
    """site/clips.json: { built, clips: { slug: { debut, latest, top } } }, recordings found by archive.py.
    A clip: { url, item, track, length, how, date, show, venue, place }; the show is the one it was taped at.
    top: the song's best rated versions (ratings.py), best first:
      [{ date, show, venue, place, score, bip: { rating, votes }|null, ia: { rating, reviews }|null, all_timer, clip|null }]"""
    songs = [s for s in catalog if s.get('firstPlayedShow')]
    wanted = [{'slug': s['slug'], 'id': s['id'], 'title': s['title'], 'date': s['firstPlayedShow']['date'],
               'show_id': s['firstPlayedShow']['id'], 'last_show': (s.get('lastPlayedShow') or s['firstPlayedShow'])['slug'],
               'plays': s.get('timesPlayed') or 0}
              for s in songs]
    debut, latest, _ = archive.find_audio(wanted)
    top = archive.top_versions(wanted)

    def clip(hit, song):
        first = song['firstPlayedShow']
        out = {'url': f"https://archive.org/download/{hit['id']}/{urllib.parse.quote(hit['file'])}",
               'item': hit['id'], 'track': hit['track'], 'length': hit['length'], 'how': hit['how'],
               # "title" and "setlist" clips are from the debut, the others say which show they're from
               'date': first['date'], 'show': first['slug'],
               'venue': (first.get('venue') or {}).get('name') or 'Unknown venue', 'place': bip.place(first.get('venue'))}
        out.update({k: hit[k] for k in ('date', 'show', 'venue', 'place') if k in hit})
        return out

    def version(v, song):
        return {'date': v['date'], 'show': v['show'], 'venue': v['venue'], 'place': bip.place(v),
                'score': v['score'], 'bip': v['bip'], 'ia': v['ia'], 'all_timer': v['all_timer'],
                'clip': clip(v['clip'], song) if v['clip'] else None}

    out = {}
    for s in songs:
        found = {k: clip(v[s['slug']], s) for k, v in (('debut', debut), ('latest', latest)) if s['slug'] in v}
        if s['slug'] in top:
            found['top'] = [version(v, s) for v in top[s['slug']]]
        if found:
            out[s['slug']] = found
    # A lookup that failed this build (archive.org or BIP rate-limiting, say) leaves a song or field out:
    # keep what the last build found for it rather than dropping it from the site
    try:
        with open(os.path.join(SITE, 'clips.json')) as f:
            last = json.load(f)['clips']
    except (FileNotFoundError, ValueError, KeyError):
        last = {}
    known = {s['slug'] for s in songs}
    for slug, prev in last.items():
        if slug in known:
            out[slug] = {**prev, **out.get(slug, {})}
    with open(os.path.join(SITE, 'clips.json'), 'w') as f:
        json.dump({'built': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'clips': out}, f, separators=(',', ':'))
    print(f'  archive.org: {len(debut)} of {len(songs)} songs have a debut clip, {len(latest)} a newer latest one')
    print(f'  ratings: {len(top)} songs have rated versions, '
          f'{sum(1 for vs in top.values() for v in vs if v["clip"])} of their top versions are taped')

def main():
    os.makedirs(AUDIO, exist_ok=True)
    old = {}
    try:
        with open(os.path.join(HERE, 'schedule.json')) as f:
            meta = json.load(f)
        old = {t['file']: t['duration'] for t in meta['tracks']}
    except FileNotFoundError:
        meta = {'station': 'Biscuits Jam Radio', 'epoch': '2026-01-01T00:00:00Z'}

    found = {}   # key -> (source, track); a show folder's FLAC wins over a manifest row for the same key
    for show in sorted(os.listdir(SHOWS)):
        m = SHOW_RE.match(show)
        if not m or not os.path.isdir(os.path.join(SHOWS, show)):
            continue
        date, place = m.groups()
        venue, city = split_place(place)
        for name in os.listdir(os.path.join(SHOWS, show)):
            t = TRACK_RE.match(name)
            if not t:
                continue
            num, song, jam = int(t[1]), t[2], int(t[3]) if t[3] else None
            key = f'{date}-{num:02d}' + (f'-jam{jam}' if jam else '') + '.mp3'
            found[key] = (os.path.join(SHOWS, show, name),
                          {'_order': (date, '', num, jam or 0), 'song': song, 'jam': jam, 'date': date, 'venue': venue, 'city': city})
    for key, track in manifest_tracks():
        found.setdefault(key, track)

    tracks, todo = [], []
    for key, (src, t) in found.items():
        mp3 = os.path.join(AUDIO, key)
        t = {'_order': t.pop('_order'), 'file': 'audio/' + key, **t}
        if not os.path.exists(mp3):
            if not os.path.exists(src):
                print(f'  skipping {key}: no MP3 yet and its source is missing ({src})')
                continue
            todo.append((src, mp3))
            old.pop(t['file'], None)   # new encode: measure its duration again
        tracks.append(t)
    with ThreadPoolExecutor(os.cpu_count() or 4) as pool:
        list(pool.map(lambda job: convert(*job), todo))
    for t in tracks:
        t['duration'] = old.get(t['file']) or duration(os.path.join(HERE, t['file']))

    tracks.sort(key=lambda t: t.pop('_order'))
    for t in tracks:
        if t['duration'] > VAULT_SECS:
            t['vault'] = True   # the 2019 mix's long parts (~3 hours each): by request only, or no vote counts for hours
        else:
            t.pop('vault', None)
    if not tracks:
        sys.exit('No tracks found: no FLACs next to radio/ and nothing in manifests/')

    try:
        catalog = bip_catalog()
        link_shows(tracks, catalog)
        link_songs(tracks, catalog)
    except OSError as e:   # BIP down: the radio still deploys, with the song and show links of the last build
        catalog = None
        print(f'  BIP unreachable ({e}): keeping song and show links and clips.json from the last build')
        before = {t['file']: t for t in meta.get('tracks', [])}
        for t in tracks:
            last = before.get(t['file'], {})
            if t.get('mix') and last.get('show'):
                t.update({k: last[k] for k in MIX_SHOW if k in last})
                continue
            for k in ('slug', 'show'):
                if last.get(k):
                    t[k] = last[k]

    tracks = rotation(tracks)
    local = {'station': meta['station'], 'epoch': meta['epoch'], 'tracks': tracks}
    with open(os.path.join(HERE, 'schedule.json'), 'w') as f:
        json.dump(local, f, indent=1)

    os.makedirs(WAVES, exist_ok=True)
    with ThreadPoolExecutor(6) as pool:
        made = sum(pool.map(waveform, [os.path.join(HERE, t['file']) for t in tracks]))
    if made:
        print(f'  {made} waveform(s) drawn')

    os.makedirs(SITE, exist_ok=True)
    remote = dict(local, tracks=[dict(t, file=R2_URL + t['file'][len('audio/'):] + '?v=' + content_hash(os.path.join(HERE, t['file'])))
                                 for t in tracks])
    with open(os.path.join(SITE, 'schedule.json'), 'w') as f:
        json.dump(remote, f, indent=1)
    # Browsers may keep static/ files for hours, so point the deployed pages at versioned CSS/JS.
    versioned = {f: f'{f}?v={content_hash(os.path.join(HERE, f))}' for f in (
        'static/app.css', 'static/icon.js', 'static/station.js', 'static/icons.svg', 'static/nominees.js', 'static/pwa.js', 'static/songs.js',
        'static/oil.js', 'static/a11y.js', 'static/skins.css', 'static/skin.js', 'static/best.js', 'static/nominate.js', 'static/install.js', 'static/first-played.js')}
    nominees(tracks)
    if catalog:
        try:
            clips(catalog)
        except OSError as e:
            print(f'  archive.org unreachable ({e}): keeping clips.json from the last build')
    with open(os.path.join(HERE, 'index.html')) as f:
        html = stamp(f.read(), versioned)
    with open(os.path.join(SITE, 'index.html'), 'w') as f:
        f.write(html)
    for name in PANELS:
        with open(os.path.join(SITE, name + '.html'), 'w') as f:
            f.write(panel_page(html, name))
    shutil.copytree(os.path.join(HERE, 'static'), os.path.join(SITE, 'static'), dirs_exist_ok=True)
    shutil.copytree(WAVES, os.path.join(SITE, 'waves'), dirs_exist_ok=True)
    service_worker(versioned)
    other_sites(versioned)
    print(f'  {len(tracks)} tracks, {sum(t["duration"] for t in tracks) / 3600:.1f} hours')

VAULT_SECS = 90 * 60
SPREAD = 4   # tracks before the rotation returns to a show, a mix or a song

def rotation(tracks):
    """The rotation's order, as schedule.json lists it: a fixed shuffle (by a hash of each track id, so a deploy only
    moves what it adds), dealt so a show, a mix or a song doesn't come back within SPREAD tracks when it can be helped.
    The station and the player keep their place by track id, so a new order doesn't make the radio jump."""
    tid = lambda t: os.path.basename(t['file'])[:-4]
    deck = sorted(tracks, key=lambda t: hashlib.sha1(tid(t).encode()).hexdigest())
    tags = lambda t: {('show', t.get('show') or t['date']), ('mix', t.get('mix')), ('song', t.get('slug') or t['song'])} - {('mix', None)}
    out, recent = [], []
    while deck:
        busy = set().union(*recent[-SPREAD:])
        k = next((k for k, t in enumerate(deck) if not tags(t) & busy), 0)
        out.append(deck.pop(k))
        recent.append(tags(out[-1]))
    return out

def stamp(html, versioned):
    """Point a page at the versioned static files: "static/x" and "static/icons.svg#name"."""
    for f, v in versioned.items():
        html = re.sub(re.escape(f) + r'(?=["#])', v, html)
    return html

def other_sites(versioned):
    """The station picker (home.html) and Biscuits Show Radio (shows/index.html, playing shows.json), deployed with
    the jam radio; functions/_middleware.js serves each on its own host name."""
    try:
        shows.build()
    except OSError as e:   # archive.org or BIP down: the show radio keeps its last program
        print(f'  shows: archive.org or BIP unreachable ({e}): keeping the last shows.json')
    files = dict(versioned, **{f: f'{f}?v={content_hash(os.path.join(HERE, f))}' for f in ('static/shows.js', 'static/shows.css')})
    for page in ('home.html', os.path.join('shows', 'index.html')):
        with open(os.path.join(HERE, page)) as f:
            html = stamp(f.read(), files)
        os.makedirs(os.path.dirname(os.path.join(SITE, page)), exist_ok=True)
        with open(os.path.join(SITE, page), 'w') as f:
            f.write(html)
    shutil.copy(os.path.join(HERE, 'shows.json'), os.path.join(SITE, 'shows.json'))
    with open(os.path.join(HERE, 'shows.json')) as f, open(os.path.join(SITE, 'shows-api.json'), 'w') as out:
        json.dump(shows.api_program(json.load(f)), out, separators=(',', ':'))
    with open(os.path.join(SITE, '_routes.json'), 'w') as f:
        json.dump(ROUTES, f, indent=1)

def panel_page(html, name):
    """The radio page as served at /<name>: the panel's title and description in its link preview."""
    title, description, og = PANELS[name]
    full = f'{title} · Jam Radio · biscomusic'
    for pattern, value in ((r'(<title>)[^<]*(</title>)', full),
                           (r'(<meta name="description" content=")[^"]*(")', description),
                           (r'(<meta property="og:title" content=")[^"]*(")', full),
                           (r'(<meta name="twitter:title" content=")[^"]*(")', full),
                           (r'(<meta property="og:description" content=")[^"]*(")', og),
                           (r'(<meta name="twitter:description" content=")[^"]*(")', og),
                           (r'(<meta property="og:url" content=")[^"]*(")', f'{HOME_URL if name == "first-played" else JAMS_URL}/{name}')):
        html, n = re.subn(pattern, lambda m: m[1] + value + m[2], html, count=1)
        if not n:
            sys.exit(f'index.html has no {pattern!r} to set for /{name}')
    return html

if __name__ == '__main__':
    main()
