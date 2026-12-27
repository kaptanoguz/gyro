import base64
import hashlib
import html as html_lib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

from config import Config
from plugins.base_crawler import BaseCrawler, SiteBlockedError
from services.drive_service import drive_service
from services.sync_service import remote_sync

# /dizi/<show>/<season>-sezon/<episode>-bolum[/<part>]
EPISODE_URL_RE = re.compile(
    r'/dizi/(?P<show>[^/]+)/(?P<season>\d+)-sezon/(?P<episode>\d+)-bolum(?:-(?P<part>\d+))?',
    re.IGNORECASE,
)
RM_K_RE = re.compile(r'data-rm-k="([^"]*)"', re.IGNORECASE)
NP_CONFIG_START = 'window.NP_CONFIG = '

# Fallback PBKDF2 secret from assets/js-m3/app.min.js (version 61.47).
# The plugin normally extracts this value from the served bundle at runtime.
_FALLBACK_SECRET = (
    '3hPn4uCjTVtfYWcjIcoJQ4cL1WWk1qxXI39egLYOmNv6IblA7eKJz68uU3eLzux1biZLCms0qu'
    'EjTYniGv5z1JcKbNIsDQFSeIZOBZJz4is6pD7UyWDggWWzTLBQbHcQFpBQdClnuQaMNUHtLHTpz'
    'CvZy33p6I7wFBvL4fnXBYH84aUIyWGTRvM2G5cfoNf4705tO2kv'
)
DEFAULT_GATE_SALT = 'HUoAGh2FCm'
STREAM_RE = re.compile(r'\.([A-Za-z0-9]+)(\?[^#\s]*)?$', re.IGNORECASE)


def _parse_attrs(tag: str) -> dict:
    attrs = {}
    for m in re.finditer(r'([A-Za-z0-9\-]+)=(?:"([^"]*)"|([^,]*))', tag or ''):
        key = m.group(1).upper()
        value = m.group(2) if m.group(2) is not None else m.group(3)
        attrs[key] = value
    return attrs


class DizipalPlugin(BaseCrawler):
    """Dizipal (dizipal2337.com) support.

    The site is a JS player:
      1. Episode page contains an encrypted iframe URL in [data-rm-k].
      2. The iframe page carries NP_CONFIG with an encrypted-ish master URL
         and a proof-of-work gate.
      3. The master points to nl.php playlists whose segments are MPEG-TS
         but with a .jpg filename extension.
    """

    def __init__(self, socketio=None):
        super().__init__(socketio)
        self._secret_cache = {}
        self._segment_lock = threading.RLock()

    # ------------------------------------------------------------------ #
    # Generic helpers
    # ------------------------------------------------------------------ #
    def _fetch(self, url: str, headers=None, timeout: int = 25):
        resp = self.session.get(url, headers=headers, timeout=timeout)
        if self.is_cloudflare_challenge(resp):
            raise SiteBlockedError(
                'Dizipal/player adresi Cloudflare bot koruması arkasında; '
                'biraz sonra tekrar deneyin veya DOWNLOAD_PROXY ayarını kullanın.'
            )
        if resp.status_code == 403:
            raise SiteBlockedError(
                f'Dizipal erişimi reddetti (HTTP 403): {urlparse(url).hostname}'
            )
        resp.raise_for_status()
        return resp

    def _get_pbkdf2_secrets(self, host: str, page_html: str = ''):
        """Return candidate PBKDF2 secrets from the site's app.min.js bundle."""
        if host in self._secret_cache:
            return self._secret_cache[host]

        candidates = []
        if page_html:
            for m in re.finditer(
                r'<script[^>]+src="([^"]*app\.min\.js[^"]*)"', page_html, re.I
            ):
                candidates.append(urljoin(f'https://{host}/', m.group(1)))
        candidates.append(f'https://{host}/assets/js-m3/app.min.js')

        for url in dict.fromkeys(candidates):
            try:
                r = self.session.get(url, timeout=20)
                if r.status_code != 200:
                    continue
                # The secret is a long assignment: var S="<long token>";
                found = re.findall(
                    r'var\s+S\s*=\s*"([A-Za-z0-9_+/=-]{80,})"', r.text
                )
                if found:
                    secrets = list(dict.fromkeys(found + [_FALLBACK_SECRET]))
                    self._secret_cache[host] = secrets
                    return secrets
            except Exception:
                continue

        self._secret_cache[host] = [_FALLBACK_SECRET]
        return [_FALLBACK_SECRET]

    def _extract_rmk_payload(self, page_html: str):
        """Return the encrypted iframe payload JSON from the page."""
        soup = BeautifulSoup(page_html or '', 'html.parser')
        tag = soup.find(attrs={'data-rm-k': True})
        if tag is not None:
            text = (tag.get_text() or '').strip()
            if text.startswith('{'):
                try:
                    return json.loads(text)
                except Exception:
                    pass
            # Some templates store the JSON directly in the attribute.
            raw = tag.get('data-rm-k') or ''
            if raw.strip().startswith('{'):
                try:
                    return json.loads(html_lib.unescape(raw))
                except Exception:
                    pass

        m = RM_K_RE.search(page_html or '')
        if m:
            raw = m.group(1)
            if raw.strip().startswith('{'):
                try:
                    return json.loads(html_lib.unescape(raw))
                except Exception:
                    pass
        return None

    def _decrypt_rmk(self, page_html: str, secrets) -> str:
        """Decrypt the data-rm-k payload to the iframe URL."""
        payload = self._extract_rmk_payload(page_html)
        if not payload:
            raise RuntimeError('Sayfada oynatıcı bilgisi (data-rm-k) bulunamadı.')

        last_error = None
        for secret in secrets:
            try:
                salt = bytes.fromhex(payload['salt'])
                iv = bytes.fromhex(payload['iv'])
                ciphertext = base64.b64decode(payload['ciphertext'])
                key = hashlib.pbkdf2_hmac(
                    'sha512', secret.encode('utf-8'), salt, 999, 32
                )
                plain = unpad(
                    AES.new(key, AES.MODE_CBC, iv).decrypt(ciphertext),
                    AES.block_size,
                )
                iframe_url = plain.decode('utf-8').strip()
                if iframe_url.startswith('//'):
                    iframe_url = 'https:' + iframe_url
                elif iframe_url.startswith('http://'):
                    iframe_url = 'https://' + iframe_url[len('http://'):]
                if iframe_url.startswith('http'):
                    return iframe_url
                last_error = RuntimeError('Çözümlenen veri URL değil.')
            except Exception as e:
                last_error = e
                continue

        raise RuntimeError(f'Oynatıcı verisi çözümlenemedi: {last_error}')

    def _resolve_iframe(self, episode_url: str) -> str:
        r = self._fetch(episode_url, timeout=25)
        host = urlparse(episode_url).hostname or ''
        secrets = self._get_pbkdf2_secrets(host, r.text)
        try:
            return self._decrypt_rmk(r.text, secrets)
        except RuntimeError:
            # The site may have rotated the player bundle/secret; refresh once.
            self._secret_cache.pop(host, None)
            secrets = self._get_pbkdf2_secrets(host, r.text)
            return self._decrypt_rmk(r.text, secrets)

    # ------------------------------------------------------------------ #
    # Player / gate
    # ------------------------------------------------------------------ #
    def _fetch_player_config(self, iframe_url: str, referer: str):
        last_error = None
        for attempt in range(5):
            try:
                r = self.session.get(
                    iframe_url,
                    headers={
                        'Referer': referer,
                        'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8',
                    },
                    timeout=25,
                )
                if self.is_cloudflare_challenge(r):
                    last_error = SiteBlockedError(
                        'Player sunucusu (sn.dplayer82.site) Cloudflare koruması '
                        'aranında; indirme başlatılamadı.'
                    )
                    time.sleep(3 + attempt * 4)
                    continue
                r.raise_for_status()
                html = r.text or ''
                idx = html.find(NP_CONFIG_START)
                if idx == -1:
                    raise RuntimeError('Player sayfasında NP_CONFIG bulunamadı.')
                cfg, _ = json.JSONDecoder().raw_decode(
                    html[idx + len(NP_CONFIG_START):]
                )
                return cfg, html
            except SiteBlockedError as e:
                last_error = e
                time.sleep(3 + attempt * 4)
            except Exception as e:
                last_error = e
                break

        if isinstance(last_error, SiteBlockedError):
            raise last_error
        raise RuntimeError(f'Player yapılandırması alınamadı: {last_error}')

    @staticmethod
    def _extract_gate_salt(iframe_html: str) -> str:
        """Read the String.fromCharCode(...) payload used by NP_GATE."""
        m = re.search(
            r'NP_GATE=function.{0,3000}?String\.fromCharCode\(([^)]*)\)',
            iframe_html or '',
            re.S,
        )
        if not m:
            return DEFAULT_GATE_SALT
        nums = [int(x) for x in re.findall(r'\d+', m.group(1))]
        if not nums:
            return DEFAULT_GATE_SALT
        try:
            return ''.join(chr(n) for n in nums)
        except Exception:
            return DEFAULT_GATE_SALT

    def _solve_gate(self, cfg: dict, iframe_html: str) -> int:
        gate = cfg.get('gate') or {}
        nonce = str(gate.get('n') or '')
        bits = int(gate.get('b') or 12)
        if not nonce:
            return 0

        salt = self._extract_gate_salt(iframe_html)
        prefix = nonce + salt
        suffix = salt
        mask = (1 << bits) - 1
        start = time.time()
        i = 0
        while i < 5_000_000:
            digest = hashlib.sha256(
                (prefix + str(i) + suffix).encode('utf-8')
            ).digest()
            # NP_GATE checks digest word #2 (bytes 8..12) & mask == 0
            if (int.from_bytes(digest[8:12], 'big') & mask) == 0:
                logging.info(
                    f"[dizipal] gate çözüldü: {i} ({(time.time() - start):.2f}s)"
                )
                return i
            i += 1
        raise RuntimeError('Player gate çözümlenemedi.')

    @staticmethod
    def _master_url(cfg: dict, gate_value: int) -> str:
        sources = cfg.get('sources') or []
        if not sources:
            raise RuntimeError('Player yapılandırmasında video kaynağı yok.')
        master = sources[0].get('master') or ''
        if not master:
            raise RuntimeError('Player master kaynağı boş.')
        sep = '&' if '?' in master else '?'
        return f'{master}{sep}p={gate_value}'

    # ------------------------------------------------------------------ #
    # HLS parsing / downloading
    # ------------------------------------------------------------------ #
    def _fetch_playlist(self, url: str, referer: str) -> str:
        last = None
        for attempt in range(4):
            try:
                r = self.session.get(
                    url,
                    headers={
                        'Referer': referer,
                        'Accept': 'application/vnd.apple.mpegurl,application/x-mpegURL,*/*',
                    },
                    timeout=30,
                )
                if self.is_cloudflare_challenge(r):
                    last = SiteBlockedError('Player oynatma listesi Cloudflare ile engellendi.')
                    time.sleep(3 + attempt * 3)
                    continue
                r.raise_for_status()
                return r.text or ''
            except SiteBlockedError as e:
                last = e
                time.sleep(3 + attempt * 3)
            except Exception as e:
                last = e
                break
        raise RuntimeError(f'Oynatma listesi alınamadı: {last}')

    @staticmethod
    def _rewrite_segment_extensions(playlist: str) -> str:
        """The player serves MPEG-TS with .jpg/.m4s-looking names; normalize to .ts."""
        out = []
        for line in playlist.splitlines():
            s = line.strip()
            if s and not s.startswith('#'):
                m = STREAM_RE.search(s)
                if m and m.group(1).lower() not in ('ts', 'm4s'):
                    s = s[: m.start()] + 'ts' + (m.group(2) or '')
            out.append(line)
        return '\n'.join(out)

    @staticmethod
    def _parse_playlist(playlist: str, base_url: str):
        segments = []
        duration = 0.0
        pending = None
        for line in playlist.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith('#EXTINF:'):
                try:
                    pending = float(s.split(':', 1)[1].split(',', 1)[0])
                except ValueError:
                    pending = None
                continue
            if s.startswith('#'):
                continue
            segments.append(urljoin(base_url, s))
            if pending is not None:
                duration += pending
            pending = None
        return segments, duration

    def _parse_master(self, master: str, master_url: str):
        audio_groups = {}
        streams = []
        lines = master.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i].strip()
            if line.startswith('#EXT-X-MEDIA:'):
                attrs = _parse_attrs(line)
                uri = attrs.get('URI')
                if attrs.get('TYPE') == 'AUDIO' and uri:
                    audio_groups[attrs.get('GROUP-ID', '')] = urljoin(master_url, uri)
            elif line.startswith('#EXT-X-STREAM-INF:'):
                attrs = _parse_attrs(line)
                if i + 1 < len(lines):
                    uri = lines[i + 1].strip()
                    if uri and not uri.startswith('#'):
                        streams.append((attrs, urljoin(master_url, uri)))
                i += 1
            i += 1

        if not streams:
            raise RuntimeError('Master playlist' + "te video kalıntısı yok.")

        # Prefer a stream that uses the first audio group, then highest resolution.
        first_audio_group = next(iter(audio_groups), '')
        candidates = [
            s for s in streams
            if not first_audio_group or s[0].get('AUDIO') in (None, '', first_audio_group)
        ] or streams

        def quality(item):
            attrs, _ = item
            m = re.match(r'(\d+)x(\d+)', attrs.get('RESOLUTION', ''))
            w, h = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
            return (h, w, int(attrs.get('BANDWIDTH', 0) or 0))

        video_attrs, video_uri = max(candidates, key=quality)
        audio_uri = audio_groups.get(first_audio_group)
        return video_uri, audio_uri, video_attrs

    def _emit_progress(
        self,
        download_id,
        progress,
        downloaded_bytes=0,
        total_bytes=0,
        speed=0,
        eta=0,
        message=None,
    ):
        if message:
            self.emit_status(download_id, message)
        payload = {
            'id': download_id,
            'status': 'downloading',
            'progress': round(max(0.0, min(100.0, float(progress))), 1),
            'downloaded_bytes': int(downloaded_bytes),
            'total_bytes': int(total_bytes),
            'speed': float(speed or 0),
            'eta': float(eta or 0),
        }
        if self.socketio:
            self.socketio.emit('download_progress', payload, namespace='/')
        if remote_sync.is_enabled():
            remote_sync.sync_progress(payload)

    def _download_segments(
        self,
        urls,
        referer,
        prefix,
        temp_dir,
        download_id,
        label='video',
        workers=3,
        progress_offset=0,
        progress_total=None,
    ):
        if not urls:
            return [], 0

        paths = [os.path.join(temp_dir, f'{prefix}_{i:06d}.ts') for i in range(len(urls))]
        state = {'bytes': 0, 'last_emit': 0.0, 'start': time.time(), 'done': 0}
        lock = self._segment_lock
        total_urls = len(urls)
        progress_total = progress_total or total_urls

        def fetch_one(idx):
            url = urls[idx]
            last_exc = None
            for attempt in range(4):
                try:
                    r = self.session.get(
                        url,
                        headers={
                            'Referer': referer,
                            'User-Agent': self.session.headers.get('User-Agent'),
                        },
                        stream=True,
                        timeout=30,
                    )
                    if r.status_code in (403, 404):
                        last_exc = RuntimeError(f'HTTP {r.status_code}')
                        r.close()
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    r.raise_for_status()
                    data = r.content
                    if not data:
                        last_exc = RuntimeError('Boş segment')
                        continue
                    # Guard against HTML error pages returned with 200.
                    head = data[:64].lstrip()
                    if head.lower().startswith((b'<!doctype', b'<html')):
                        last_exc = RuntimeError('Segment HTML hata sayfası döndü.')
                        continue
                    with open(paths[idx], 'wb') as f:
                        f.write(data)
                    with lock:
                        state['bytes'] += len(data)
                        state['done'] += 1
                        now = time.time()
                        if now - state['last_emit'] >= 2.0:
                            state['last_emit'] = now
                            elapsed = max(0.001, now - state['start'])
                            speed = state['bytes'] / elapsed
                            avg_segment = state['bytes'] / max(1, state['done'])
                            remaining = max(0, progress_total - state['done'])
                            eta = (remaining * avg_segment / speed) if speed > 0 else 0
                            self._emit_progress(
                                download_id,
                                progress=100.0
                                * (progress_offset + state['done'])
                                / progress_total,
                                downloaded_bytes=state['bytes'],
                                total_bytes=0,
                                speed=speed,
                                eta=eta,
                            )
                    return idx, len(data)
                except Exception as e:
                    last_exc = e
                    time.sleep(1.0 * (attempt + 1))
            raise RuntimeError(f'{label} segmenti indirilemedi ({idx + 1}/{total_urls}): {last_exc}')

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(fetch_one, i) for i in range(total_urls)]
            for future in as_completed(futures):
                future.result()

        return paths, state['bytes']

    def _mux_playlists(
        self,
        video_paths,
        audio_paths,
        output_path,
        download_id,
    ):
        temp_dir = os.path.dirname(output_path) or '.'
        video_list = os.path.join(temp_dir, '.video_concat.txt')
        audio_list = os.path.join(temp_dir, '.audio_concat.txt')

        def write_list(path, paths):
            with open(path, 'w', encoding='utf-8') as f:
                for p in paths:
                    f.write(f"file '{p.replace(chr(39), chr(92) + chr(39))}'\n")

        write_list(video_list, video_paths)
        if audio_paths:
            write_list(audio_list, audio_paths)

        cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y']
        if audio_paths:
            cmd += ['-f', 'concat', '-safe', '0', '-i', video_list,
                    '-f', 'concat', '-safe', '0', '-i', audio_list]
        else:
            cmd += ['-f', 'concat', '-safe', '0', '-i', video_list]
        cmd += ['-c', 'copy', '-movflags', '+faststart', output_path]

        try:
            result = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3600
            )
        except FileNotFoundError:
            raise RuntimeError('ffmpeg sistemi kurulu değil; indirme yapılmadı.')
        except subprocess.TimeoutExpired:
            raise RuntimeError('Birleştirme (ffmpeg) zaman aşımına uğradı.')
        finally:
            for tmp in (video_list, audio_list):
                try:
                    if os.path.isfile(tmp):
                        os.remove(tmp)
                except OSError:
                    pass

        if result.returncode != 0 or not os.path.isfile(output_path):
            err = (result.stderr or b'').decode('utf-8', errors='replace')[-1000:]
            raise RuntimeError(f'Vediyo birleştirilemedi: {err[-500:]}')

        self.emit_status(download_id, 'Video birleştirildi, dosya hazır.')

    # ------------------------------------------------------------------ #
    # Public plugin API
    # ------------------------------------------------------------------ #
    def get_info(self, url):
        r = self._fetch(url, timeout=25)
        soup = BeautifulSoup(r.text, 'html.parser')
        host = urlparse(url).hostname or ''

        show = season = episode = None
        title = ''
        poster = None

        # 1) JSON-LD TVEpisode
        for script in soup.find_all('script', type='application/ld+json'):
            raw = script.string or script.get_text() or ''
            if not raw.strip():
                continue
            try:
                data = json.loads(raw)
            except Exception:
                continue
            nodes = data if isinstance(data, list) else [data]
            if isinstance(data, dict):
                nodes = data.get('@graph', [data])
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                if node.get('@type') not in ('TVEpisode', 'Episode', None):
                    continue
                name = node.get('name') or ''
                m = re.match(
                    r'^(?P<show>.+?)\s+(?P<season>\d+)\.\s*Sezon\s+'
                    r'(?P<episode>\d+)\.\s*Bölüm$',
                    name,
                    re.IGNORECASE,
                )
                if m:
                    show = m.group('show').strip()
                    season = m.group('season')
                    episode = m.group('episode')
                    poster = poster or node.get('image')
                    break
            if show:
                break

        # 2) URL / h1 / og:title fallbacks
        m_url = EPISODE_URL_RE.search(url)
        if m_url:
            if not show:
                show = m_url.group('show').replace('-', ' ').strip()
            season = season or m_url.group('season')
            episode = episode or m_url.group('episode')

        h1 = soup.find('h1')
        h1_text = h1.get_text(' ', strip=True) if h1 else ''
        if not show:
            # e.g. "1. Bölüm — Beklenen Mehdi 1. Sezon 1. Bölüm İzle"
            m_h1 = re.search(
                r'(?P<show>.+?)\s+(?P<season>\d+)\.\s*Sezon\s+'
                r'(?P<episode>\d+)\.\s*Bölüm',
                h1_text,
                re.IGNORECASE,
            )
            if m_h1:
                show = m_h1.group('show').strip(' —-')
                season = season or m_h1.group('season')
                episode = episode or m_h1.group('episode')

        if not show:
            og_title = soup.find('meta', property='og:title')
            if og_title and og_title.get('content'):
                m_og = re.search(
                    r'^(?P<show>.+?)\s+(?P<season>\d+)\.\s*Sezon\s+'
                    r'(?P<episode>\d+)\.\s*Bölüm',
                    og_title.get('content', ''),
                    re.IGNORECASE,
                )
                if m_og:
                    show = m_og.group('show').strip()
                    season = season or m_og.group('season')
                    episode = episode or m_og.group('episode')

        if not show:
            raise RuntimeError('Dizi adı/sezon/bölüm bilgisi bulunamadı.')

        if not poster:
            og_image = soup.find('meta', property='og:image')
            if og_image and og_image.get('content'):
                poster = urljoin(url, og_image.get('content').strip())

        if not season or not episode:
            m_url = EPISODE_URL_RE.search(url)
            if m_url:
                season = season or m_url.group('season')
                episode = episode or m_url.group('episode')

        return {
            'show': show,
            'season': str(season),
            'episode': str(episode),
            'title': title,
            'poster': poster or 'N/A',
            'url': url.split('?')[0].rstrip('/'),
            'source': 'Dizipal',
        }

    def get_season_links(self, url):
        try:
            r = self._fetch(url, timeout=25)
        except SiteBlockedError:
            raise
        except Exception:
            return [url]

        soup = BeautifulSoup(r.text, 'html.parser')
        m_url = EPISODE_URL_RE.search(url)
        m_season = None
        if m_url:
            show_slug = m_url.group('show')
            season = m_url.group('season')
        else:
            m_season = re.search(
                r'/dizi/(?P<show>[^/]+)/(?P<season>\d+)-sezon/?$', url
            )
            if m_season:
                show_slug = m_season.group('show')
                season = m_season.group('season')
            else:
                show_slug = season = None

        links = []
        seen = set()

        def add(href, base=None):
            base = base or url
            href = urljoin(base, href).split('?')[0].split('#')[0].rstrip('/')
            if href in seen:
                return
            m = EPISODE_URL_RE.search(href)
            if not m:
                return
            if show_slug and m.group('show') != show_slug:
                return
            if season and m.group('season') != season:
                return
            seen.add(href)
            links.append(href)

        for a in soup.find_all('a', href=True):
            add(a['href'])

        # If this was a season/episode page and no links were found, try the
        # canonical series page from the breadcrumb.
        if not links:
            for script in soup.find_all('script', type='application/ld+json'):
                raw = script.string or script.get_text() or ''
                try:
                    data = json.loads(raw)
                except Exception:
                    continue
                nodes = data if isinstance(data, list) else [data]
                if isinstance(data, dict):
                    nodes = data.get('@graph', [data])
                for node in nodes:
                    if isinstance(node, dict) and node.get('@type') == 'BreadcrumbList':
                        for item in node.get('itemListElement', []):
                            href = (item.get('item') or {}).get('@id') if isinstance(item.get('item'), dict) else item.get('item')
                            if isinstance(href, str) and '/dizi/' in href:
                                try:
                                    r2 = self._fetch(href, timeout=25)
                                    soup2 = BeautifulSoup(r2.text, 'html.parser')
                                    for a in soup2.find_all('a', href=True):
                                        add(a['href'], href)
                                except Exception:
                                    pass
                                if links:
                                    break
                if links:
                    break

        # Season URLs often render a landing page; try the canonical series
        # page (/dizi/<slug>-dizi-izle) as a fallback.
        if not links and m_season:
            parsed = urlparse(url)
            series_url = (
                f"{parsed.scheme}://{parsed.netloc}/dizi/"
                f"{m_season.group('show')}-dizi-izle"
            )
            try:
                r2 = self._fetch(series_url, timeout=25)
                soup2 = BeautifulSoup(r2.text, 'html.parser')
                for a in soup2.find_all('a', href=True):
                    add(a['href'], series_url)
            except Exception:
                pass

        if not links:
            return [url] if EPISODE_URL_RE.search(url) else []

        # Dizipal sometimes exposes the same episode twice (e.g. 6-bolum and
        # 6-bolum-2). Keep one entry per season/episode, preferring the
        # canonical URL without a "-part" suffix.
        deduped = {}
        for href in links:
            m = EPISODE_URL_RE.search(href)
            if not m:
                continue
            key = (int(m.group('season') or 0), int(m.group('episode') or 0))
            part = int(m.group('part') or 0)
            if key not in deduped:
                deduped[key] = href
                continue
            old = EPISODE_URL_RE.search(deduped[key])
            old_part = int(old.group('part') or 0) if old else 0
            if old_part != 0 and part == 0:
                deduped[key] = href

        links = list(deduped.values())

        def sort_key(href):
            m = EPISODE_URL_RE.search(href)
            if not m:
                return (0, 0, 0, href)
            return (
                int(m.group('season') or 0),
                int(m.group('episode') or 0),
                int(m.group('part') or 1),
                href,
            )

        return sorted(links, key=sort_key)

    def download(self, info, download_id):
        self.last_error = None
        tmp_dir = None
        try:
            is_series = str(info.get('season', '')) not in ('', '-')
            if is_series:
                save_dir, filename, drive_rel_path = self.build_series_output(
                    info['show'],
                    info['season'],
                    info['episode'],
                    info.get('title', ''),
                )
                info['media_type'] = 'series'
            else:
                save_dir, filename, drive_rel_path = self.build_movie_output(
                    info['title']
                )
                info['media_type'] = 'movie'

            os.makedirs(save_dir, exist_ok=True)
            output_path = os.path.join(save_dir, filename)
            info['output_path'] = output_path
            info['drive_rel_path'] = drive_rel_path

            use_drive = drive_service.is_enabled() and not info.get('skip_upload')
            if use_drive and drive_service.exists_in_library(drive_rel_path):
                self.emit_status(
                    download_id,
                    'Dosya zaten Google Drive kütüphanesinde mevcut, atlanıyor.',
                )
                info['skip_upload'] = True
                return True

            if os.path.isfile(output_path) and os.path.getsize(output_path) > 1024 * 1024:
                self.emit_status(download_id, 'Dosya zaten mevcut, atlanıyor.')
                return True

            if info.get('poster') and info.get('poster') != 'N/A' and not use_drive:
                poster_dir = (
                    os.path.dirname(save_dir)
                    if (is_series and Config.LUMBUZ_NAMING)
                    else save_dir
                )
                self.download_poster(
                    info['poster'], os.path.join(poster_dir, 'poster.jpg')
                )

            if not shutil.which('ffmpeg'):
                raise RuntimeError(
                    'ffmpeg sistemi kurulu değil. Dizipal indirmeleri için ffmpeg gerekli.'
                )

            self.emit_status(download_id, 'Dizipal oynatıcısı çözümleniyor...')
            iframe_url = self._resolve_iframe(info['url'])
            self.emit_status(download_id, 'Player yapılandırması ve gate çözümleniyor...')
            cfg, iframe_html = self._fetch_player_config(iframe_url, info['url'])
            gate_value = self._solve_gate(cfg, iframe_html)
            master_url = self._master_url(cfg, gate_value)

            self.emit_status(download_id, 'HLS akışı hazırlanıyor...')
            master = self._fetch_playlist(master_url, iframe_url)
            video_uri, audio_uri, _ = self._parse_master(master, master_url)
            self.emit_status(
                download_id,
                f'Video: {urlparse(video_uri).netloc or "player"} | '
                f'Ses: {"evet" if audio_uri else "hayır"}',
            )

            video_playlist = self._fetch_playlist(video_uri, iframe_url)
            video_playlist = self._rewrite_segment_extensions(video_playlist)
            video_urls, video_duration = self._parse_playlist(
                video_playlist, video_uri
            )
            if not video_urls:
                raise RuntimeError('Video oynatma listesi boş.')

            audio_paths = []
            if audio_uri:
                audio_playlist = self._fetch_playlist(audio_uri, iframe_url)
                audio_playlist = self._rewrite_segment_extensions(audio_playlist)
                audio_urls, _ = self._parse_playlist(audio_playlist, audio_uri)
            else:
                audio_urls = []

            total_urls = len(video_urls) + len(audio_urls)
            if total_urls == 0:
                raise RuntimeError('İndirilebilir segment bulunamadı.')

            tmp_dir = tempfile.mkdtemp(prefix='gyro_dizipal_', dir=save_dir)
            try:
                self.emit_status(
                    download_id,
                    f'{len(video_urls)} video + {len(audio_urls)} ses segmenti indiriliyor...',
                )

                video_paths, video_bytes = self._download_segments(
                    video_urls,
                    iframe_url,
                    'video',
                    tmp_dir,
                    download_id,
                    label='video',
                    workers=3,
                    progress_offset=0,
                    progress_total=total_urls,
                )
                # Resume overall progress scale after video
                audio_paths, audio_bytes = [], 0
                if audio_urls:
                    audio_paths, audio_bytes = self._download_segments(
                        audio_urls,
                        iframe_url,
                        'audio',
                        tmp_dir,
                        download_id,
                        label='ses',
                        workers=3,
                        progress_offset=len(video_urls),
                        progress_total=total_urls,
                    )

                self._emit_progress(
                    download_id,
                    progress=95,
                    downloaded_bytes=video_bytes + audio_bytes,
                    total_bytes=0,
                    speed=0,
                    eta=0,
                    message='Dosya birleştiriliyor...',
                )
                self._mux_playlists(
                    video_paths, audio_paths, output_path, download_id
                )
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

            if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
                raise RuntimeError('İndirme sonrası dosya oluşturulamadı.')

            self._emit_progress(
                download_id,
                progress=100,
                downloaded_bytes=os.path.getsize(output_path),
                total_bytes=0,
                speed=0,
                eta=0,
                message='İndirme tamamlandı.',
            )
            return True

        except Exception as e:
            self.last_error = str(e)
            self.emit_status(download_id, str(e), status='error')
            return False