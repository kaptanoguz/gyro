import base64
import hashlib
import html as html_lib
import json
import logging
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse, urlunparse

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


def _extract_poster_url(value, base_url: str) -> str | None:
    """Extract and normalize a poster URL from JSON-LD string, dict, or list."""
    if not value:
        return None
    if isinstance(value, str):
        candidate = value.strip()
        return urljoin(base_url, candidate) if candidate else None
    if isinstance(value, dict):
        for key in ('url', '@id'):
            raw = value.get(key)
            if isinstance(raw, str) and raw.strip():
                return urljoin(base_url, raw.strip())
        return None
    if isinstance(value, list):
        for item in value:
            found = _extract_poster_url(item, base_url)
            if found:
                return found
    return None


def _validate_segment_data(data: bytes) -> bytes | None:
    """Reject error/placeholder payloads and strip decoy image headers over TS."""
    if not data:
        return None
    head = data[:64].lstrip().lower()
    if head.startswith((b'<!doctype', b'<html', b'<?xml', b'{', b'error')):
        return None

    is_image = (
        data.startswith(b'\x89PNG\r\n\x1a\n')
        or data.startswith(b'\xff\xd8\xff')
        or data.startswith((b'GIF87a', b'GIF89a'))
    )
    if is_image:
        limit = min(len(data), 4096)
        pos = 0
        while pos < limit:
            pos = data.find(b'\x47', pos, limit)
            if pos == -1:
                break
            if (
                pos + 188 < len(data)
                and data[pos + 188] == 0x47
                and (pos + 376 >= len(data) or data[pos + 376] == 0x47)
            ):
                return data[pos:]
            pos += 1
        return None

    return data


def _is_mpegts_file(path: str) -> bool:
    """Return True if the file starts with MPEG-TS sync bytes."""
    try:
        with open(path, 'rb') as f:
            header = f.read(376)
    except OSError:
        return False
    if not header or header[0] != 0x47:
        return False
    if len(header) >= 189 and header[188] != 0x47:
        return False
    return True


def _host_of(url: str) -> str:
    # netloc (host:port) so per-port rate limits stay isolated.
    return (urlparse(url).netloc or '').lower()


def _url_on_host(url: str, host: str) -> str:
    """Rebuild a segment URL on another CDN host, keeping path/query intact."""
    p = urlparse(url)
    return urlunparse((p.scheme or 'https', host, p.path, p.params, p.query, ''))


def _fallback_hosts(urls) -> list:
    return list(dict.fromkeys(_host_of(u) for u in urls if _host_of(u)))


def _parse_retry_after(value) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        return None


def _make_download_job(kind, idx, url, path, refresh, hosts, referer, all_urls):
    alternates = [
        _url_on_host(url, h) for h in hosts if h and _host_of(url) != h
    ]
    return {
        'kind': kind,
        'idx': idx,
        'url': url,
        'urls': [url] + alternates,
        'url_index': 0,
        'path': path,
        'refresh': refresh,
        'hosts': list(hosts),
        'all_urls': all_urls,
        'referer': referer,
    }


def _parse_attrs(tag: str) -> dict:
    attrs = {}
    for m in re.finditer(r'([A-Za-z0-9\-]+)=(?:"([^"]*)"|([^,]*))', tag or ''):
        key = m.group(1).upper()
        value = m.group(2) if m.group(2) is not None else m.group(3)
        attrs[key] = value
    return attrs


class DizipalPlugin(BaseCrawler):
    """Dizipal (dizipal2339.com+) support.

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
        from requests.adapters import HTTPAdapter

        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=64, max_retries=0)
        self.session.mount('https://', adapter)
        self.session.mount('http://', adapter)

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

    def _solve_gate_with_salt(self, cfg: dict, salt: str) -> str:
        gate = cfg.get('gate') or {}
        nonce = str(gate.get('n') or '')
        if not nonce:
            return '0'

        # NP_GATE in the player page:
        #   candidate = counter.toString(36)
        #   if sha256(candidate + '|' + salt + '|' + nonce)[6] >>> 20 == 0:
        #       return candidate
        start = time.time()
        i = 0
        while i < 5_000_000:
            candidate = self._to_base36(i)
            digest = hashlib.sha256(
                f'{candidate}|{salt}|{nonce}'.encode('utf-8')
            ).digest()
            # The player checks hash word #6 (bytes 24..28), top 4 bits.
            word = int.from_bytes(digest[24:28], 'big')
            if (word >> 20) == 0:
                logging.info(
                    f'[dizipal] gate çözüldü: {candidate} ({(time.time() - start):.2f}s)'
                )
                return candidate
            i += 1
        raise RuntimeError('Player gate çözümlenemedi.')

    @staticmethod
    def _to_base36(value: int) -> str:
        if value == 0:
            return '0'
        chars = '0123456789abcdefghijklmnopqrstuvwxyz'
        out = ''
        while value:
            out = chars[value % 36] + out
            value //= 36
        return out

    @staticmethod
    def _to_base(value: int, base: int) -> str:
        if value == 0:
            return '0'
        chars = '0123456789abcdefghijklmnopqrstuvwxyz'
        if base < 2 or base > 36:
            raise ValueError('Unsupported base')
        out = ''
        while value:
            out = chars[value % base] + out
            value //= base
        return out

    @staticmethod
    def _np_gate_params(iframe_html: str):
        """Parse the site's NP_GATE proof-of-work parameters.

        The player embeds a minified gate function.  The salt, base, word
        index and concatenation order can vary between titles, so read them
        from the page instead of assuming one formula.
        """
        text = iframe_html or ''
        start = text.find('window.NP_GATE=')
        if start == -1:
            return None
        text = text[start:]
        m = re.search(
            r'window\.NP_GATE=function\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)',
            text,
        )
        if not m:
            return None
        nonce_var, hash_var = m.group(1), m.group(2)

        salt_m = re.search(
            r'var\s+(\w+)\s*=\s*String\.fromCharCode\(([^)]*)\)',
            text,
        )
        if not salt_m:
            return None
        salt_var, salt_nums = salt_m.group(1), salt_m.group(2)
        nums = [int(x) for x in re.findall(r'\d+', salt_nums)]
        if not nums:
            return None
        try:
            salt = ''.join(chr(n) for n in nums)
        except Exception:
            return None

        cand_m = re.search(
            r'var\s+(\w+)\s*=\s*(\w+)\.toString\((\d+)\)',
            text,
        )
        if not cand_m:
            return None
        cand_var, _counter_var, base_s = cand_m.group(1), cand_m.group(2), cand_m.group(3)
        try:
            base = int(base_s)
        except ValueError:
            return None
        if base < 2 or base > 36:
            return None

        cond_m = re.search(
            r'if\s*\(\s*\(\s*' + re.escape(hash_var) + r'\s*\(\s*(.*?)\s*\)\s*\[\s*(\d+)\s*\]\s*>>>\s*20\s*\)\s*===?\s*0\s*\)',
            text,
            re.S,
        )
        if not cond_m:
            return None
        expr, word_index_s = cond_m.group(1), cond_m.group(2)
        try:
            word_index = int(word_index_s)
        except ValueError:
            return None
        if word_index < 0 or word_index * 4 + 4 > 32:
            return None

        return {
            'salt': salt,
            'salt_var': salt_var,
            'nonce_var': nonce_var,
            'cand_var': cand_var,
            'base': base,
            'word_index': word_index,
            'expr': expr,
        }

    def _solve_np_gate(self, cfg: dict, iframe_html: str):
        """Solve the NP_GATE challenge using the parameters from the page."""
        params = self._np_gate_params(iframe_html)
        if not params:
            return None
        nonce = str((cfg.get('gate') or {}).get('n') or '')
        if not nonce:
            return None

        salt = params['salt']
        salt_var = params['salt_var']
        nonce_var = params['nonce_var']
        cand_var = params['cand_var']
        base = params['base']
        word_index = params['word_index']
        expr_template = params['expr']

        # The salt variable can appear more than once (e.g. nonce+salt+data+salt).
        # Prefer the two observed layouts explicitly; the generic replacement
        # below is only a fallback for minified variants we have not seen.
        salt_var = params['salt_var']
        expr = params['expr']
        salt_re = re.compile(r'\b' + re.escape(salt_var) + r'\b')
        nonce_re = re.compile(r'\b' + re.escape(nonce_var) + r'\b')
        cand_re = re.compile(r'\b' + re.escape(cand_var) + r'\b')
        direct_prefix = None
        if '.' in expr and expr.count(salt_var) == 1:
            # salt + nonce + '.' + candidate
            direct_prefix = f'{salt}{nonce}.'
        elif expr.count(salt_var) == 2:
            # nonce + salt + candidate + salt
            direct_prefix = None

        limit = 100_000_000
        for i in range(limit):
            cand = self._to_base(i, base)
            if direct_prefix is not None:
                expr_str = direct_prefix + cand
            elif expr.count(salt_var) == 2:
                expr_str = f'{nonce}{salt}{cand}{salt}'
            else:
                expr_str = expr_template
                expr_str = salt_re.sub(lambda _m: salt, expr_str)
                expr_str = nonce_re.sub(lambda _m: nonce, expr_str)
                expr_str = cand_re.sub(lambda _m: cand, expr_str)
            digest = hashlib.sha256(expr_str.encode('utf-8')).digest()
            start = word_index * 4
            word = int.from_bytes(digest[start:start + 4], 'big')
            if (word >> 20) == 0:
                return cand
        return None

    def _solve_gate_fallback(self, cfg: dict) -> str:
        """Gate used by np.js when the page does not provide NP_GATE.

        np.js: sha256(nonce + ':' + counter)[0] >>> (32 - bits) == 0,
        returns the decimal counter.
        """
        gate = cfg.get('gate') or {}
        nonce = str(gate.get('n') or '')
        bits = int(gate.get('b') or 12)
        if not nonce:
            return '0'
        i = 0
        while i < 5_000_000:
            digest = hashlib.sha256(f'{nonce}:{i}'.encode('utf-8')).digest()
            word = int.from_bytes(digest[:4], 'big')
            if (word >> (32 - bits)) == 0:
                return str(i)
            i += 1
        raise RuntimeError('Player gate çözümlenemedi.')

    def _solve_gate(self, cfg: dict, iframe_html: str) -> str:
        return self._solve_gate_with_salt(cfg, self._extract_gate_salt(iframe_html))

    @staticmethod
    def _host_variants(url: str):
        """Other dplayer82 player nodes for the same master URL."""
        p = urlparse(url)
        host = p.hostname or ''
        if not host.endswith('.dplayer82.site'):
            return []
        domain = host.split('.', 1)[1]
        variants = []
        for label in ('sn', 'four', 'three', 'two', 'five'):
            new_host = f'{label}.{domain}'
            if new_host != host:
                variants.append(
                    urlunparse((p.scheme, new_host, p.path, p.params, p.query, p.fragment))
                )
        return variants

    def _master_candidates(self, cfg: dict, iframe_html: str):
        """Master URL variants: real NP_GATE, current formula, fallback/default salt, other nodes."""
        candidates = []
        # Titles use slightly different NP_GATE formulas (salt position, base,
        # word index, separator).  Solve the one embedded in this page.
        p_np = self._solve_np_gate(cfg, iframe_html)
        if p_np:
            for url in self._master_urls(cfg, p_np):
                candidates.append((f'NP_GATE p={p_np}', url))

        gate = self._solve_gate(cfg, iframe_html)
        for url in self._master_urls(cfg, gate):
            candidates.append((f'p={gate}', url))

        # np.js uses its own fallback gate when the page has no NP_GATE.
        fallback = self._solve_gate_fallback(cfg)
        if fallback != gate:
            for url in self._master_urls(cfg, fallback):
                candidates.append((f'np.js fallback p={fallback}', url))

        salt = self._extract_gate_salt(iframe_html)
        if salt != DEFAULT_GATE_SALT:
            gate_default = self._solve_gate_with_salt(cfg, DEFAULT_GATE_SALT)
            if gate_default != gate:
                for url in self._master_urls(cfg, gate_default):
                    candidates.append((f'default-salt p={gate_default}', url))

        if candidates:
            first_label, first_url = candidates[0]
            for variant in self._host_variants(first_url):
                if variant != first_url:
                    candidates.append(
                        (f'{first_label} @ {urlparse(variant).hostname}', variant)
                    )
            no_p = first_url.rsplit('&p=', 1)[0]
            candidates.append(('p yok', no_p))

        seen = set()
        unique = []
        for label, url in candidates:
            if url not in seen:
                seen.add(url)
                unique.append((label, url))
        return unique

    def _resolve_stream_urls(self, episode_url, download_id=None, attempts=3):
        """Resolve iframe/player config/gate/master and HLS playlists.

        The player host/gate/master can rotate or expire; on failure a fresh
        iframe/config is resolved and the master is retried with its normal,
        default-salt and gate-less variants.
        """
        last_error = None
        for attempt in range(attempts):
            try:
                if download_id:
                    self.emit_status(download_id, 'Dizipal oynatıcısı çözümleniyor...')
                iframe_url = self._resolve_iframe(episode_url)
                cfg, iframe_html = self._fetch_player_config(iframe_url, episode_url)
                candidates = self._master_candidates(cfg, iframe_html)

                master = None
                used_url = None
                last_master_err = None
                for label, candidate in candidates:
                    try:
                        master = self._fetch_playlist(candidate, iframe_url)
                        used_url = candidate
                        logging.info(
                            '[dizipal] master alındı (%s, %s)',
                            urlparse(candidate).netloc, label,
                        )
                        break
                    except Exception as e:
                        last_master_err = e
                        logging.warning(
                            '[dizipal] master denemesi başarısız (%s): %s', label, e
                        )
                if master is None:
                    raise RuntimeError(f'Master oynatma listesi alınamadı: {last_master_err}')

                video_uri, audio_uri, _ = self._parse_master(master, used_url)
                if download_id:
                    self.emit_status(
                        download_id,
                        f'Video: {urlparse(video_uri).netloc or "player"} | '
                        f'Ses: {"evet" if audio_uri else "hayır"}',
                    )

                video_playlist = self._fetch_playlist(video_uri, iframe_url)
                video_urls, _ = self._parse_playlist(video_playlist, video_uri)
                if not video_urls:
                    raise RuntimeError('Video oynatma listesi boş.')

                audio_urls = []
                if audio_uri:
                    audio_playlist = self._fetch_playlist(audio_uri, iframe_url)
                    audio_urls, _ = self._parse_playlist(audio_playlist, audio_uri)

                return iframe_url, video_uri, audio_uri, video_urls, audio_urls
            except Exception as e:
                last_error = e
                logging.warning(
                    '[dizipal] Akış çözümlenmesi denemesi %d/%d başarısız: %s',
                    attempt + 1, attempts, e,
                )
                if attempt < attempts - 1:
                    time.sleep(2 + attempt * 3)
        raise RuntimeError(f'Oynatıcı akışı çözümlenemedi: {last_error}')

    @staticmethod
    def _master_urls(cfg: dict, gate_value: str) -> list[str]:
        sources = cfg.get('sources') or []
        if not sources:
            raise RuntimeError('Player yapılandırmasında video kaynağı yok.')
        urls = []
        for src in sources:
            master = (src.get('master') if isinstance(src, dict) else '') or ''
            if not master:
                continue
            sep = '&' if '?' in master else '?'
            candidate = f'{master}{sep}p={gate_value}'
            if candidate not in urls:
                urls.append(candidate)
        if not urls:
            raise RuntimeError('Player master kaynağı boş.')
        return urls

    @classmethod
    def _master_url(cls, cfg: dict, gate_value: int) -> str:
        return cls._master_urls(cfg, gate_value)[0]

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

    def _download_jobs(
        self,
        jobs,
        download_id,
        workers=20,
        progress_total=None,
        label='segment',
    ):
        """Download jobs (video/audio segments) across all CDN hosts.

        A segment whose own host rate-limits (429) or expires (404) is retried
        on the other hosts listed in the playlist. If every host fails, the
        relevant playlist is refreshed and the segment is remapped by filename.
        """
        if not jobs:
            return [], [], 0

        total = len(jobs)
        progress_total = progress_total or total
        state = {'bytes': 0, 'last_emit': 0.0, 'start': time.time(), 'done': 0}
        lock = self._segment_lock
        cooldown_lock = threading.Lock()
        cooldowns = {}
        warned_hosts = set()
        refresh_locks = {'video': threading.Lock(), 'audio': threading.Lock()}
        refresh_cache = {}

        def set_cooldown(host, seconds):
            with cooldown_lock:
                cooldowns[host] = max(
                    cooldowns.get(host, 0.0), time.time() + max(1.0, seconds)
                )

        def get_cooldown(host):
            with cooldown_lock:
                return cooldowns.get(host, 0.0)

        def next_url(job, exclude=None):
            urls = job['urls']
            start = job['url_index']
            for k in range(1, len(urls) + 1):
                cand = urls[(start + k) % len(urls)]
                if cand == exclude:
                    continue
                if time.time() < get_cooldown(_host_of(cand)):
                    continue
                job['url_index'] = (start + k) % len(urls)
                return cand
            return None

        def earliest_cooldown():
            with cooldown_lock:
                times = [t for t in cooldowns.values() if t > time.time()]
            return min(times) if times else None

        def refresh_job(job):
            refresh = job.get('refresh')
            if not refresh:
                return None
            kind = job.get('kind') or 'video'
            kind_lock = refresh_locks.setdefault(kind, threading.Lock())
            new_urls = None
            with kind_lock:
                cached = refresh_cache.get(kind)
                if cached and (time.time() - cached[0]) < 10.0:
                    new_urls = cached[1]
                else:
                    try:
                        new_urls = refresh()
                    except Exception as e:
                        logging.warning(
                            '[dizipal] %s oynatma listesi yenilenemedi: %s',
                            label, e,
                        )
                        return None
                    if new_urls:
                        refresh_cache[kind] = (time.time(), new_urls)
            if not new_urls:
                return None
            old_base = os.path.basename(urlparse(job['urls'][0]).path)
            new_url = next(
                (u for u in new_urls if os.path.basename(urlparse(u).path) == old_base),
                None,
            )
            if new_url is None and len(new_urls) == len(job.get('all_urls', [])):
                new_url = new_urls[job['idx']]
            if new_url is None or new_url == job['urls'][0]:
                return None
            hosts = job.get('hosts') or _fallback_hosts(new_urls)
            alternates = [
                _url_on_host(new_url, h) for h in hosts if h and _host_of(new_url) != h
            ]
            job['urls'] = [new_url] + alternates
            job['url_index'] = 0
            job['hosts'] = list(dict.fromkeys([_host_of(new_url)] + hosts))
            return new_url

        def fetch_one(job):
            url = job['urls'][job['url_index']]
            last_exc = None
            refreshes = 0
            deadline = time.time() + 900
            attempt = 0
            while time.time() < deadline:
                host = _host_of(url)
                if time.time() < get_cooldown(host):
                    nxt = next_url(job)
                    if nxt:
                        url = nxt
                        continue
                    ready = earliest_cooldown()
                    wait = max(0.5, min(30.0, (ready or time.time() + 1) - time.time()))
                    time.sleep(wait)
                    continue
                attempt += 1
                try:
                    with self.session.get(
                        url,
                        headers={
                            'Referer': job.get('referer', ''),
                            'User-Agent': self.session.headers.get('User-Agent'),
                        },
                        stream=True,
                        timeout=30,
                    ) as r:
                        if r.status_code == 429:
                            wait = _parse_retry_after(r.headers.get('Retry-After')) or 20.0
                            cooldown = min(300.0, max(1.0, wait)) + random.uniform(0, 3)
                            set_cooldown(host, cooldown)
                            last_exc = RuntimeError('HTTP 429')
                            should_warn = False
                            with cooldown_lock:
                                if host not in warned_hosts:
                                    warned_hosts.add(host)
                                    should_warn = True
                            if should_warn:
                                self.emit_status(
                                    download_id,
                                    f'CDN 429 alındı ({host}); alternatif hostlar kullanılıyor...',
                                )
                                logging.warning(
                                    '[dizipal] %s: host %s 429 aldı, %.0fs cooldown; '
                                    'alternatif CDN hostlarına geçiyorum',
                                    label, host, cooldown,
                                )
                            nxt = next_url(job, exclude=url)
                            if nxt:
                                url = nxt
                                continue
                            time.sleep(min(30.0, max(1.0, wait)))
                            continue
                        if r.status_code in (403, 404):
                            last_exc = RuntimeError(f'HTTP {r.status_code}')
                            nxt = next_url(job, exclude=url)
                            if nxt:
                                url = nxt
                                continue
                            if refreshes < 3:
                                new_url = refresh_job(job)
                                if new_url:
                                    refreshes += 1
                                    logging.warning(
                                        "[dizipal] %s segmenti %s CDN'de 404; "
                                        'oynatma listesi yenilendi, yeni URL denendi',
                                        label, host,
                                    )
                                    url = new_url
                                    continue
                            time.sleep(min(10.0, 1.0 + attempt))
                            continue
                        r.raise_for_status()
                        data = r.content
                        expected_len = (r.headers.get('Content-Length') or '').strip()
                        if expected_len.isdigit() and len(data) < int(expected_len):
                            last_exc = RuntimeError(
                                f'Eksik segment ({len(data)}/{expected_len} bayt)'
                            )
                            nxt = next_url(job, exclude=url)
                            if nxt:
                                url = nxt
                                continue
                            time.sleep(min(10.0, 1.0 + attempt))
                            continue
                    validated = _validate_segment_data(data)
                    if validated is None:
                        last_exc = RuntimeError('Geçersiz veya boş segment verisi')
                        nxt = next_url(job, exclude=url)
                        if nxt:
                            url = nxt
                            continue
                        time.sleep(1)
                        continue
                    data = validated
                    with open(job['path'], 'wb') as f:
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
                                progress=95.0 * state['done'] / progress_total,
                                downloaded_bytes=state['bytes'],
                                total_bytes=0,
                                speed=speed,
                                eta=eta,
                            )
                    return job['idx'], len(data)
                except Exception as e:
                    last_exc = e
                    nxt = next_url(job, exclude=url)
                    if nxt:
                        url = nxt
                        continue
                    time.sleep(min(10.0, 1.0 + attempt))
            raise RuntimeError(
                f'{label} segmenti indirilemedi ({job["idx"] + 1}/{total}): {last_exc}'
            )

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(fetch_one, job) for job in jobs]
            for future in as_completed(futures):
                future.result()

        video_paths = [j['path'] for j in jobs if j['kind'] == 'video']
        audio_paths = [j['path'] for j in jobs if j['kind'] == 'audio']
        return video_paths, audio_paths, state['bytes']

    def _mux_playlists(
        self,
        video_paths,
        audio_paths,
        output_path,
        download_id,
        work_dir=None,
    ):
        work_dir = work_dir or os.path.dirname(output_path) or '.'
        os.makedirs(work_dir, exist_ok=True)
        temp_files = []

        def write_list(path, paths):
            with open(path, 'w', encoding='utf-8') as f:
                for p in paths:
                    f.write(f"file '{p.replace(chr(39), chr(92) + chr(39))}'\n")
            temp_files.append(path)

        def concat_ts(paths, dest_path):
            with open(dest_path, 'wb') as out_f:
                for p in paths:
                    with open(p, 'rb') as in_f:
                        shutil.copyfileobj(in_f, out_f, length=1024 * 1024)
            temp_files.append(dest_path)

        def format_ffmpeg_err(stderr_bytes):
            text = (stderr_bytes or b'').decode('utf-8', errors='replace')
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            tail = ' | '.join(lines[-6:])
            if len(tail) > 500:
                tail = tail[-500:]
            return tail or 'bilinmeyen ffmpeg hatası'

        def run_ffmpeg(cmd):
            try:
                return subprocess.run(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3600
                )
            except FileNotFoundError:
                raise RuntimeError('ffmpeg sistemi kurulu değil; indirme yapılmadı.')
            except subprocess.TimeoutExpired:
                raise RuntimeError('Birleştirme (ffmpeg) zaman aşımına uğradı.')

        try:
            input_args = []
            if video_paths and _is_mpegts_file(video_paths[0]):
                video_ts = os.path.join(work_dir, 'video.ts')
                concat_ts(video_paths, video_ts)
                input_args += [
                    '-fflags', '+discardcorrupt+genpts',
                    '-err_detect', 'ignore_err',
                    '-f', 'mpegts', '-i', video_ts,
                ]
            else:
                video_list = os.path.join(work_dir, '.video_concat.txt')
                write_list(video_list, video_paths)
                input_args += [
                    '-fflags', '+discardcorrupt+genpts',
                    '-err_detect', 'ignore_err',
                    '-f', 'concat', '-safe', '0', '-i', video_list,
                ]

            if audio_paths:
                if _is_mpegts_file(audio_paths[0]):
                    audio_ts = os.path.join(work_dir, 'audio.ts')
                    concat_ts(audio_paths, audio_ts)
                    input_args += [
                        '-fflags', '+discardcorrupt+genpts',
                        '-err_detect', 'ignore_err',
                        '-f', 'mpegts', '-i', audio_ts,
                    ]
                else:
                    audio_list = os.path.join(work_dir, '.audio_concat.txt')
                    write_list(audio_list, audio_paths)
                    input_args += [
                        '-fflags', '+discardcorrupt+genpts',
                        '-err_detect', 'ignore_err',
                        '-f', 'concat', '-safe', '0', '-i', audio_list,
                    ]
                map_args = ['-map', '0:v:0', '-map', '1:a:0']
                copy_args = ['-c', 'copy', '-bsf:a', 'aac_adtstoasc', '-movflags', '+faststart']
            else:
                map_args = ['-map', '0:v:0', '-map', '0:a?']
                copy_args = ['-c', 'copy', '-movflags', '+faststart']

            base_cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y'] + input_args + map_args
            result = run_ffmpeg(base_cmd + copy_args + [output_path])

            if (
                result.returncode != 0
                or not os.path.isfile(output_path)
                or os.path.getsize(output_path) == 0
            ):
                logging.warning(
                    '[dizipal] Stream copy birleştirme başarısız (%s); '
                    'ses AAC olarak yeniden kodlanarak deneniyor...',
                    format_ffmpeg_err(result.stderr),
                )
                fallback_args = [
                    '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k',
                    '-movflags', '+faststart',
                ]
                result = run_ffmpeg(base_cmd + fallback_args + [output_path])

            if (
                result.returncode != 0
                or not os.path.isfile(output_path)
                or os.path.getsize(output_path) == 0
            ):
                raise RuntimeError(
                    f'Video birleştirilemedi: {format_ffmpeg_err(result.stderr)}'
                )
        finally:
            for tmp in temp_files:
                try:
                    if os.path.isfile(tmp):
                        os.remove(tmp)
                except OSError:
                    pass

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
                    poster = poster or _extract_poster_url(node.get('image'), url)
                    break
            if show:
                break

        # 2) h1 / og:title fallbacks (before URL slug so proper titles win)
        h1 = soup.find('h1')
        h1_text = h1.get_text(' ', strip=True) if h1 else ''
        h1_clean = re.sub(r'^\d+\.\s*Bölüm\s*[—–\-:|]\s*', '', h1_text, flags=re.IGNORECASE)
        if not show and h1_clean:
            # e.g. "1. Bölüm — Beklenen Mehdi 1. Sezon 1. Bölüm İzle"
            m_h1 = re.search(
                r'(?P<show>.+?)\s+(?P<season>\d+)\.\s*Sezon\s+'
                r'(?P<episode>\d+)\.\s*Bölüm',
                h1_clean,
                re.IGNORECASE,
            )
            if m_h1:
                show = m_h1.group('show').strip(' —–-')
                season = season or m_h1.group('season')
                episode = episode or m_h1.group('episode')

        if not show:
            og_title = soup.find('meta', property='og:title')
            if og_title and og_title.get('content'):
                og_clean = re.sub(
                    r'^\d+\.\s*Bölüm\s*[—–\-:|]\s*',
                    '',
                    og_title.get('content', '').strip(),
                    flags=re.IGNORECASE,
                )
                m_og = re.search(
                    r'^(?P<show>.+?)\s+(?P<season>\d+)\.\s*Sezon\s+'
                    r'(?P<episode>\d+)\.\s*Bölüm',
                    og_clean,
                    re.IGNORECASE,
                )
                if m_og:
                    show = m_og.group('show').strip()
                    season = season or m_og.group('season')
                    episode = episode or m_og.group('episode')

        # 3) URL slug fallback (also fills missing season/episode)
        m_url = EPISODE_URL_RE.search(url)
        if m_url:
            if not show:
                show = m_url.group('show').replace('-', ' ').strip().title()
            season = season or m_url.group('season')
            episode = episode or m_url.group('episode')

        if not show:
            raise RuntimeError('Dizi adı/sezon/bölüm bilgisi bulunamadı.')

        if not poster:
            og_image = soup.find('meta', property='og:image')
            if og_image and og_image.get('content'):
                poster = _extract_poster_url(og_image.get('content'), url)

        return {
            'show': show,
            'season': str(season) if season is not None else '',
            'episode': str(episode) if episode is not None else '',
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

        norm_url = url.split('?')[0].split('#')[0].rstrip('/')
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
            if show_slug and m.group('show').lower() != show_slug.lower():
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
                                if href.split('?')[0].split('#')[0].rstrip('/') == norm_url:
                                    continue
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
                    info.get('title') or info.get('show') or 'video'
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

            iframe_url, video_uri, audio_uri, video_urls, audio_urls = self._resolve_stream_urls(
                info['url'], download_id
            )

            total_urls = len(video_urls) + len(audio_urls)
            if total_urls == 0:
                raise RuntimeError('İndirilebilir segment bulunamadı.')

            tmp_dir = tempfile.mkdtemp(prefix='gyro_dizipal_', dir=save_dir)
            try:
                video_hosts = _fallback_hosts(video_urls)
                audio_hosts = _fallback_hosts(audio_urls)

                def refresh_video():
                    text = self._fetch_playlist(video_uri, iframe_url)
                    return self._parse_playlist(text, video_uri)[0]

                def refresh_audio():
                    if not audio_uri:
                        return []
                    text = self._fetch_playlist(audio_uri, iframe_url)
                    return self._parse_playlist(text, audio_uri)[0]

                jobs = []
                for i, u in enumerate(video_urls):
                    jobs.append(_make_download_job(
                        'video', i, u,
                        os.path.join(tmp_dir, f'video_{i:06d}.ts'),
                        refresh_video, video_hosts, iframe_url, video_urls,
                    ))
                for i, u in enumerate(audio_urls):
                    jobs.append(_make_download_job(
                        'audio', i, u,
                        os.path.join(tmp_dir, f'audio_{i:06d}.ts'),
                        refresh_audio, audio_hosts, iframe_url, audio_urls,
                    ))

                self.emit_status(
                    download_id,
                    f'{len(jobs)} segment indiriliyor...',
                )

                video_paths, audio_paths, total_bytes = self._download_jobs(
                    jobs,
                    download_id,
                    workers=20,
                    progress_total=len(jobs),
                    label='segment',
                )

                self._emit_progress(
                    download_id,
                    progress=95,
                    downloaded_bytes=total_bytes,
                    total_bytes=0,
                    speed=0,
                    eta=0,
                    message='Dosya birleştiriliyor...',
                )
                self._mux_playlists(
                    video_paths, audio_paths, output_path, download_id, work_dir=tmp_dir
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