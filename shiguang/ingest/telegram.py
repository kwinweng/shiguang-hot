"""Telegram: fetch the public t.me pages of each channel into tg.db, then read messages back.

Images are cached in their original format (jpg/png/webp/gif; legacy webp kept) under media/<channel>/
for 14 days (by message time); tg.db keeps the text for good. With fetch=False (NO_FETCH=1) the database
is opened read-only and nothing is fetched.
"""
import io, json, os, re, shutil, sqlite3, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from bs4 import BeautifulSoup
from PIL import Image
from shiguang.config import ROOT
from shiguang.model import BEIJING
from shiguang.ingest import http

D = str(ROOT)
MEDIA = os.path.join(D, 'media')
MEDIA_DAYS = 14
GAP_PAGES = 20
IMAGE_EXTS = ('.jpg', '.png', '.webp', '.gif')
_FORMAT_TO_EXT = {
    'JPEG': '.jpg',
    'MPO': '.jpg',
    'PNG': '.png',
    'WEBP': '.webp',
    'GIF': '.gif',
}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000


def open_db(fetch):
    """tg.db, migrated to the current schema when writable. Returns (db, images_migrated)."""
    if fetch: os.makedirs(MEDIA, exist_ok=True)
    db = sqlite3.connect(os.path.join(D, 'tg.db')) if fetch else sqlite3.connect('file:' + os.path.join(D, 'tg.db') + '?mode=ro', uri=True)
    if not fetch: db.execute('pragma query_only=on')
    cols = [r[1] for r in db.execute("pragma table_info(msg)")]
    if fetch and cols and "html" not in cols: db.execute("alter table msg add column html text")  # 保留旧库消息，兼容缺少 HTML 的历史结构
    if fetch: db.execute("create table if not exists msg(ch text,id int,ts text,text text,links text,html text,primary key(ch,id))")
    images_migrated = "images" not in [r[1] for r in db.execute("pragma table_info(msg)")]
    if images_migrated and fetch:
        db.execute("alter table msg add column images text not null default '[]'")
    if fetch: db.execute("create table if not exists status(ch text primary key,ok int,err text,at text)")
    if fetch: db.execute("create table if not exists gap(ch text,before int,newest int,at text,primary key(ch,before))")
    return db, images_migrated


def extract(tx):
    """根因修复：旧版 get_text("\\n") 会在每个内联元素(#话题链接/加粗/emoji)两侧插换行。
    这里只把 <br> 变成换行，其余内联元素无缝拼接。"""
    for br in tx.find_all("br"): br.replace_with("\n")
    t = tx.get_text("").replace("\xa0", " ")
    t = re.sub(r"[ \t]+\n", "\n", t); t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


class FetchError(Exception):
    pass


def get(u, batch=None):
    if batch:
        body = batch.get('telegram', u).body.decode('utf-8', errors='replace')
        if not re.search(r'tgme_(?:channel|widget)', body):
            error = http.FetchFailure('invalid_content')
            batch.resource_error('telegram', u, error)
            raise error
        return body
    result = subprocess.run(["curl", "-sL", "-m", "25", "-A", "Mozilla/5.0", u], capture_output=True, text=True)
    if result.returncode:
        raise FetchError(f"curl exit {result.returncode}: {result.stderr.strip()[:150]}")
    if not result.stdout.strip(): raise FetchError("页面为空")
    if not re.search(r'tgme_(?:channel|widget)', result.stdout): raise FetchError("非 Telegram 频道页面")
    return result.stdout


def image_urls(m):
    urls = []
    for node in m.select('.tgme_widget_message_photo_wrap, .tgme_widget_message_video_thumb, .link_preview_image'):
        match = re.search(r"background-image\s*:\s*url\(\s*(['\"]?)(.*?)\1\s*\)", node.get('style', ''), re.I)
        url = match.group(2) if match else node.get('src')
        if url:
            if url.startswith('//'): url = 'https:' + url
            if url.startswith('https://') and url not in urls: urls.append(url)
    return urls


def _detect_magic_ext(data):
    """Map upstream image magic bytes to canonical lowercase suffix, or None."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 6:
        return None
    if data[:3] == b'\xff\xd8\xff':
        return '.jpg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return '.png'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return '.gif'
    return None


def _validate_image_bytes(data):
    """Validate raw upstream image bytes with magic bytes + Pillow (no re-encoding).

    Returns (ext, width, height). Raises ValueError/OSError/DecompressionBombError on invalid or
    oversized inputs.
    """
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError('image_empty')
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError('image_too_large')
    magic_ext = _detect_magic_ext(data)
    if not magic_ext:
        raise ValueError('unsupported_image_magic')
    with Image.open(io.BytesIO(data)) as source:
        fmt = (source.format or '').upper()
        ext = _FORMAT_TO_EXT.get(fmt)
        if not ext or ext != magic_ext:
            raise ValueError('image_format_mismatch')
        width, height = source.size
        if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
            raise ValueError('image_dimensions_exceeded')
        source.verify()
    return ext, width, height


def _is_valid_image_file(path):
    try:
        if os.path.getsize(path) > MAX_IMAGE_BYTES:
            return False
        with Image.open(path) as image:
            fmt = (image.format or '').upper()
            width, height = image.size
            if fmt not in _FORMAT_TO_EXT or width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                return False
            image.verify()
        return True
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def existing_image_rel(c, i, j):
    """Return existing relative media path for (c, i, j) across all supported extensions (including legacy .webp)."""
    for ext in IMAGE_EXTS:
        rel = f"media/{c}/{i}_{j}{ext}"
        if os.path.isfile(os.path.join(D, rel)):
            return rel
    return None


def _find_valid_existing_rel(c, i, j):
    for ext in IMAGE_EXTS:
        rel = f"media/{c}/{i}_{j}{ext}"
        path = os.path.join(D, rel)
        if os.path.isfile(path) and _is_valid_image_file(path):
            return rel
    return None


def save_image(c, i, j, url, batch=None):
    tmp_path = None
    try:
        rel = _find_valid_existing_rel(c, i, j)
        if rel:
            path = os.path.join(D, rel)
            if batch:
                batch.cached += 1
        else:
            cached = batch.image_cache.get(batch.key('image', url)) if batch else None
            cached_ext = Path(cached).suffix.lower() if cached else ''
            if cached and cached_ext in IMAGE_EXTS and os.path.isfile(cached) and _is_valid_image_file(cached):
                rel = f"media/{c}/{i}_{j}{cached_ext}"
                path = os.path.join(D, rel)
                tmp_path = path + '.tmp'
                os.makedirs(os.path.dirname(path), exist_ok=True)
                shutil.copyfile(cached, tmp_path)
                os.replace(tmp_path, path)
                tmp_path = None
                batch.cached += 1
            else:
                data = batch.get('image', url).body if batch else subprocess.run(
                    ['curl', '--fail', '-sL', '--max-time', '25', '--max-filesize', str(MAX_IMAGE_BYTES),
                     '-A', 'Mozilla/5.0', url], capture_output=True, check=True).stdout
                ext, _w, _h = _validate_image_bytes(data)
                rel = f"media/{c}/{i}_{j}{ext}"
                path = os.path.join(D, rel)
                tmp_path = path + '.tmp'
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(tmp_path, 'wb') as out:
                    out.write(data)
                os.replace(tmp_path, path)
                tmp_path = None
            keep_ext = Path(rel).suffix.lower()
            for other_ext in IMAGE_EXTS:
                if other_ext == keep_ext:
                    continue
                stale = os.path.join(D, f"media/{c}/{i}_{j}{other_ext}")
                if os.path.isfile(stale):
                    try:
                        os.unlink(stale)
                    except OSError:
                        pass
        if batch:
            batch.image_cache[batch.key('image', url)] = path
            batch.release_image_response(url)
            batch.clear_error('image', url)
        return rel
    except sqlite3.Error:
        raise
    except Exception as ex:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        if batch:
            error = ex if isinstance(ex, http.FetchFailure) else http.FetchFailure('image_invalid')
            batch.release_image_response(url, error)
            batch.resource_error('image', url, error)
        print(f'image {c}/{i}/{j}: ' + (ex.code if isinstance(ex, http.FetchFailure) else 'image_failed'), file=sys.stderr)
        return None


def download_images(c, i, urls, batch=None, owner=None, image_at=None):
    if batch:
        # SQLite state stays on the collection thread; concurrency never exceeds the old cap (6).
        # Register the full response's image work before an early blocked/429 stops downloads.
        for j, url in enumerate(urls, 1):
            batch.image_task(url, [*owner, c, i, j, url, (image_at or batch.now).isoformat()])
        paths = []
        for j, url in enumerate(urls, 1):
            path = save_image(c, i, j, url, batch)
            if path: paths.append(path)
            if batch.halted: break
        return paths
    with ThreadPoolExecutor(max_workers=6) as pool:
        return [path for path in pool.map(lambda item: save_image(c, i, *item), enumerate(urls, 1)) if path]


def channel_text(c, t):
    if c != 'freechinese': return t
    if len(t) < 160 and re.search(r'@onelovecn\s*$', t, re.I): return None
    # Only explicit standalone promotion labels; news about advertising remains intact.
    if re.match(r'^\s*(?:【(?:广告|推广|赞助)】|\[(?:广告|推广|赞助)\])', t): return None
    # A terminal channel handle is attribution/traffic text, never remove inline quotations.
    return re.sub(r'(?:\n[ \t]*)+@(?:freechinese|onelovecn)\s*$', '', t, flags=re.I).strip()


def fetch(db, channels, now, images_migrated, batch=None, *, first_page_only=False):
    """Page back through each channel until the newest stored message (or 72 hours on first run)."""
    media_floor = now - timedelta(days=MEDIA_DAYS)
    for c in channels:
        last = db.execute("select max(id) from msg where ch=?", (c,)).fetchone()[0]
        floor = now - timedelta(hours=72) if last is None else None
        # Revisit two weeks once after schema migration to populate images on existing messages.
        backfill = images_migrated or any(
            not os.path.isfile(os.path.join(D, path))
            for (stored,) in db.execute("select images from msg where ch=? and ts>=?", (c, media_floor.isoformat()))
            for path in json.loads(stored))
        before = None; n = 0; err = None; seen = set()
        # Only retry gaps from prior runs. newest is the stored id bound before the failed run;
        # at preserves that run's 72-hour floor when no stored id existed.
        gaps = db.execute("select before,newest,at from gap where ch=? order by before desc", (c,)).fetchall()

        def store_page(ms, last, floor, backfill, seen):
            nonlocal n
            ids = []; stop = False
            for m in ms:
                i = int(m["data-post"].split("/")[1]); ids.append(i)
                if i in seen: continue
                seen.add(i)
                tm = m.select_one("time[datetime]")
                if not tm: continue
                dt = datetime.fromisoformat(tm["datetime"]).astimezone(BEIJING)
                if (floor and dt < floor) or (not floor and backfill and dt < media_floor): stop = True; continue
                if last is not None and i <= last and not backfill: stop = True; continue
                tx = m.select_one(".tgme_widget_message_text")
                t = channel_text(c, extract(tx) if tx else '')
                if t is None: continue
                urls = image_urls(m)
                if not t and not urls: continue
                image_args = dict(batch=batch, owner=('msg', c, i), image_at=dt) if batch else {}
                images = download_images(c, i, urls, **image_args) if dt >= media_floor and not first_page_only else []
                links = [a["href"] for a in tx.select("a[href]")] if tx else []
                cur = db.execute("insert or ignore into msg(ch,id,ts,text,links,html,images) values(?,?,?,?,?,?,?)", (c, i, dt.isoformat(), t or '[图片]', json.dumps(links), str(tx) if tx else '', json.dumps(images)))
                n += cur.rowcount
                if images: db.execute("update msg set images=? where ch=? and id=?", (json.dumps(images), c, i))
            return ids, stop

        def read_page(url):
            return BeautifulSoup(get(url, batch=batch) if batch else get(url), 'html.parser')

        active_gap = None

        def set_active_gap(cursor):
            nonlocal active_gap
            if active_gap is not None and active_gap != cursor:
                db.execute('delete from gap where ch=? and before=?', (c, active_gap))
                active_gap = None
            if cursor is not None and active_gap != cursor:
                # Track only rows created by this run so pre-existing gaps are never deleted on completion.
                cur = db.execute('insert or ignore into gap values(?,?,?,?)', (c, cursor, last, now.isoformat()))
                if cur.rowcount:
                    active_gap = cursor

        try:
            for _ in range(200):
                s = read_page(f"https://t.me/s/{c}" + (f"?before={before}" if before else ""))
                ms = s.select("div.tgme_widget_message[data-post]")
                if not ms:
                    set_active_gap(None)
                    err = "页面无消息/打不开" if n == 0 and before is None else None
                    break
                if not first_page_only and before is None:
                    page_ids = [int(m["data-post"].split("/")[1]) for m in ms]
                    if page_ids:
                        # Persisted before store_page so mid-page image commits can never outrun gap state.
                        set_active_gap(max(page_ids) + 1)
                ids, stop = store_page(ms, last, floor, backfill, seen)
                if batch:
                    batch.progress += 1
                    if batch.halted:
                        if ids and not stop:
                            set_active_gap(min(ids))
                            active_gap = None
                        else:
                            set_active_gap(None)
                        raise batch.errors[-1]
                if first_page_only or stop or not ids:
                    set_active_gap(None)
                    break
                next_before = min(ids)
                if before is not None and next_before >= before:
                    set_active_gap(None)
                    break
                before = next_before
                # Commit current page + unclosed gap atomically before the next network wait,
                # preventing both cross-page loss and an open SQLite journal across curl I/O.
                set_active_gap(before)
                db.commit()
            else:
                err = "达到翻页上限，历史回填未完成"
                if batch and before is not None:
                    set_active_gap(before)
                    active_gap = None
                else:
                    set_active_gap(None)
        except Exception as ex:
            if isinstance(ex, sqlite3.Error): raise
            if batch: batch.note(ex)
            err = (ex.code if isinstance(ex, http.FetchFailure) else 'invalid_content') if batch else (
                "页面无消息/打不开" if before is None else (str(ex)[:200] or type(ex).__name__))
            if before is not None:
                set_active_gap(before)
                active_gap = None
                print(c, "gap", before, "bound", last, err, file=sys.stderr)
            else:
                set_active_gap(None)
        for gap_before, gap_last, gap_at in ([] if first_page_only or (batch and batch.halted) else gaps):
            cursor = gap_before; filled = False; gap_seen = set()
            gap_floor = datetime.fromisoformat(gap_at) - timedelta(hours=72) if gap_last is None else None
            try:
                for _ in range(GAP_PAGES):
                    s = read_page(f"https://t.me/s/{c}?before={cursor}")
                    ms = s.select("div.tgme_widget_message[data-post]")
                    if not ms: filled = True; break
                    ids, stop = store_page(ms, gap_last, gap_floor, False, gap_seen)
                    if batch:
                        batch.progress += 1
                        if batch.halted: raise batch.errors[-1]
                    if stop or not ids: filled = True; break
                    next_before = min(ids)
                    if next_before >= cursor: raise FetchError("缺口翻页未前进")
                    cursor = next_before
                if not filled: err = err or "达到缺口回填上限，历史回填未完成"
            except Exception as ex:
                if isinstance(ex, sqlite3.Error): raise
                if batch: batch.note(ex)
                err = err or ((ex.code if isinstance(ex, http.FetchFailure) else 'invalid_content') if batch else (str(ex)[:200] or type(ex).__name__))
            if filled:
                db.execute("delete from gap where ch=? and before=?", (c, gap_before))
            else:
                db.execute("update or ignore gap set before=? where ch=? and before=?", (cursor, c, gap_before))
                print(c, "gap", cursor, "bound", gap_last, err, file=sys.stderr)
        db.execute("insert or replace into status values(?,?,?,?)", (c, 0 if err else 1, err, now.isoformat()))
        if batch:
            batch.new += n
            if err and not batch.errors: batch.note(http.FetchFailure('incomplete_pages'))
        print(c, "new", n, err or "", file=sys.stderr)


def expire_media(db, now):
    """Expire by message timestamp, not cache-restored filesystem modification time."""
    media_floor = now - timedelta(days=MEDIA_DAYS)
    for c, i, ts, images in db.execute("select ch,id,ts,images from msg where images!='[]'").fetchall():
        if datetime.fromisoformat(ts) < media_floor:
            db.execute("update msg set images='[]' where ch=? and id=?", (c, i))
    if db.execute("select 1 from sqlite_master where type='table' and name='entry'").fetchone():
        for source, i, ts, images in db.execute("select source,id,ts,images from entry where images!='[]'").fetchall():
            if datetime.fromisoformat(ts) < media_floor:
                db.execute("update entry set images='[]' where source=? and id=?", (source, i))
        retained = {path for (images,) in db.execute("select images from msg union all select images from entry") for path in json.loads(images)}
    else:
        retained = {path for (images,) in db.execute("select images from msg") for path in json.loads(images)}
    for path in Path(MEDIA).rglob('*'):
        if path.is_file() and path.relative_to(D).as_posix() not in retained: path.unlink()


def messages(db):
    """Every stored message, newest first: (channel, id, ts, text, html, image paths that exist)."""
    for ch, i, ts, t, raw, images in db.execute('select ch,id,ts,text,html,images from msg order by ts desc'):
        yield ch, i, ts, t, raw, [p for p in json.loads(images) if os.path.isfile(os.path.join(D, p))]
