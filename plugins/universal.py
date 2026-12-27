import base64
import json
import os
import re
import tempfile
import urllib.parse
from urllib.parse import urljoin, urlparse

import yt_dlp
from bs4 import BeautifulSoup

from config import Config
from plugins.base_crawler import BaseCrawler, SiteBlockedError
from services.drive_service import drive_service

EPISODE_URL_RE = re.compile(r'(?:/bolum/|(\d+)-sezon-(\d+)-bolum)', re.IGNORECASE)
EPISODE_TITLE_RE = re.compile(r'(\d+)\.\s*Sezon\s*(\d+)\.\s*Bölüm', re.IGNORECASE)

NATIVE_YTDLP_HOSTS = (
    'ok.ru',
    'odnoklassniki.ru',
    'vk.com',
    'dailymotion.com',
    'vimeo.com',
    'rutube.ru',
    'my.mail.ru',
)

SKIP_URL_SUBSTRINGS = (
    'facebook.com',
    'twitter.com',
    'x.com/',
    'instagram.com',
    't.me/',
    'telegram.',
    'whatsapp.',
    'disqus.com',
    'googletagmanager',
    'google-analytics',
    'doubleclick',
    'googlesyndication',
    'yandex.',
    'wp-json',
    'hitma.mp4',
    'hitmo.mp4',
    '/contact',
    'iletisim',
    'about:blank',
)

STREAM_URL_RE = re.compile(
    r"""https?:\\?/\\?/[^\s'"<>]+?\.(?:m3u8|mp4)(?:[^\s'"<>]*)?""",
    re.IGNORECASE,
)


class UniversalFilmPlugin(BaseCrawler):
    """Multi-site extractor supporting standard Turkish movie & series portals."""

    def __init__(self, socketio=None):
        super().__init__(socketio)

    @staticmethod
    def _is_ignored_url(url: str) -> bool:
        low = (url or '').strip().lower()
        if not low or low.startswith(('javascript:', 'mailto:', 'tel:', 'data:', '#')):
            return True
        return any(bad in low for bad in SKIP_URL_SUBSTRINGS)

    @staticmethod
    def _is_youtube_url(url: str) -> bool:
        low = (url or '').lower()
        return 'youtube.com/' in low or 'youtu.be/' in low

    @staticmethod
    def _is_native_ytdlp(url: str) -> bool:
        try:
            host = (urlparse(url).hostname or '').lower()
        except Exception:
            return False
        return any(host == h or host.endswith('.' + h) for h in NATIVE_YTDLP_HOSTS)

    @staticmethod
    def _is_direct_stream(url: str) -> bool:
        low = (url or '').lower()
        return bool(re.search(r'\.(?:m3u8|mp4)(?:$|[?#])', low))

    def _fetch(self, url: str, headers=None, timeout: int = 15):
        resp = self.session.get(url, headers=headers, timeout=timeout)
        host = (urlparse(url).hostname or '').lower()
        if self.is_cloudflare_challenge(resp):
            raise SiteBlockedError(
                f'{host} şu anda Cloudflare koruması arkasında olduğu için otomatik indirilemiyor.'
            )
        if resp.status_code == 403:
            raise SiteBlockedError(
                f'{host} bu IP veya istek için erişimi engelledi (HTTP 403).'
            )
        resp.raise_for_status()
        return resp

    def get_season_links(self, url):
        try:
            r = self._fetch(url, timeout=15)
            soup = BeautifulSoup(r.text, 'html.parser')
            base_host = (urlparse(url).hostname or '').lower()

            links = []
            seen = set()
            for a in soup.find_all('a', href=True):
                href = urljoin(url, a['href'])
                parsed = urlparse(href)
                if parsed.hostname and parsed.hostname.lower() != base_host:
                    continue
                if EPISODE_URL_RE.search(href) and href not in seen:
                    seen.add(href)
                    links.append(href)
            return links or [url]
        except SiteBlockedError:
            raise
        except Exception:
            return [url]

    @staticmethod
    def _clean_title(raw_title: str) -> str:
        title = (raw_title or '').split('|')[0].split(' – ')[0].split(' - ')[0]
        title = re.sub(
            r'\b(?:full\s*hd|1080p|720p|4k|türkçe\s*dublaj|türkçe\s*altyazılı|altyazılı|dublaj|hd\s*film|izle|tek\s*parça)\b',
            '',
            title,
            flags=re.IGNORECASE,
        )
        title = ' '.join(title.split()).strip(' -|–:')
        return title or 'Bilinmiyor'

    def get_info(self, url):
        r = self._fetch(url, timeout=15)
        soup = BeautifulSoup(r.text, 'html.parser')

        raw_title = ''
        meta_title = soup.find('meta', property='og:title')
        if meta_title and meta_title.get('content'):
            raw_title = meta_title['content']
        elif soup.find('h1'):
            raw_title = soup.find('h1').get_text(' ', strip=True)
        elif soup.title:
            raw_title = soup.title.get_text(' ', strip=True)

        title = self._clean_title(raw_title)

        poster_url = 'N/A'
        for selector, attr in (
            ('meta[property="og:image"]', 'content'),
            ('meta[itemprop="image"]', 'content'),
            ('img.poster', 'src'),
        ):
            tag = soup.select_one(selector)
            if tag and tag.get(attr):
                poster_url = urljoin(url, tag[attr].strip())
                break

        source_name = Config.get_source_name(url)
        is_series = (
            '/dizi/' in url.lower()
            or '/bolum/' in url.lower()
            or bool(EPISODE_URL_RE.search(url))
            or bool(EPISODE_TITLE_RE.search(raw_title))
        )

        if is_series:
            season_no, episode_no = '1', '1'
            m_title = EPISODE_TITLE_RE.search(raw_title)
            m_url = re.search(r'(\d+)-sezon-(\d+)-bolum', url, re.IGNORECASE)
            if m_title:
                season_no, episode_no = m_title.group(1), m_title.group(2)
            elif m_url:
                season_no, episode_no = m_url.group(1), m_url.group(2)

            show_name = re.split(
                r'\d+\s*\.?\s*Sezon', title, flags=re.IGNORECASE
            )[0].strip(' -|') or title

            return {
                'show': show_name,
                'season': season_no,
                'episode': episode_no,
                'title': title,
                'poster': poster_url,
                'url': url,
                'source': source_name,
            }

        return {
            'show': 'Film',
            'season': '-',
            'episode': '-',
            'title': title,
            'poster': poster_url,
            'url': url,
            'source': source_name,
        }

    def _resolve_wp_ajax_candidates(self, soup, html: str, page_url: str) -> list[str]:
        nonce = None
        ajax_block = re.search(r'videoAjax\s*=\s*\{([^}]+)\}', html, re.DOTALL)
        if ajax_block:
            m = re.search(r"""nonce\s*:\s*['"]([a-f0-9]{8,16})['"]""", ajax_block.group(1))
            if m:
                nonce = m.group(1)
        if not nonce:
            matches = re.findall(r"""nonce\s*:\s*['"]([a-f0-9]{10,12})['"]""", html)
            if matches:
                nonce = matches[0]
        if not nonce:
            return []

        parsed = urlparse(page_url)
        origin = f'{parsed.scheme}://{parsed.netloc}'
        ajax_url = f'{origin}/wp-admin/admin-ajax.php'
        headers = {
            'Referer': page_url,
            'X-Requested-With': 'XMLHttpRequest',
            'Origin': origin,
        }

        urls = []
        for tag in soup.find_all(['a', 'button', 'li', 'div']):
            post_id = tag.get('data-post-id')
            if not post_id:
                continue
            payload = {
                'action': 'get_video_url',
                'nonce': nonce,
                'post_id': post_id,
                'player_name': tag.get('data-player-name') or '',
                'part_key': tag.get('data-part-key') or '',
            }
            try:
                r = self.session.post(ajax_url, data=payload, headers=headers, timeout=10)
                data = r.json()
                if data.get('success') and data.get('data'):
                    val = data['data']
                    u = val['url'] if isinstance(val, dict) and 'url' in val else str(val)
                    if u and not self._is_ignored_url(u):
                        urls.append(urljoin(page_url, u))
            except Exception:
                continue
        return urls

    def _collect_page_candidates(self, soup, html: str, page_url: str) -> list[str]:
        candidates = []
        yt_fallbacks = []
        seen = set()

        def add_candidate(raw_url: str, allow_youtube: bool = False):
            if not raw_url:
                return
            cleaned = raw_url.replace('\\/', '/').strip()
            if self._is_ignored_url(cleaned):
                return
            resolved = urljoin(page_url, cleaned)
            if self._is_youtube_url(resolved):
                if allow_youtube and resolved not in seen:
                    yt_fallbacks.append(resolved)
                return
            if resolved not in seen:
                seen.add(resolved)
                candidates.append(resolved)

        # 1. Iframes
        for ifr in soup.find_all('iframe'):
            for attr in ('src', 'data-src', 'data-lazy-src', 'data-litespeed-src'):
                add_candidate(ifr.get(attr), allow_youtube=True)

        # 2. Data attributes on player tabs/buttons (skip images)
        for tag in soup.find_all(True):
            if tag.name in ('img', 'picture', 'source', 'link', 'meta'):
                continue
            if 'fragman' in (tag.get('data-source') or '').lower():
                continue
            for attr in ('data-url', 'data-src', 'data-video', 'data-video-src', 'data-embed', 'data-frame', 'data-source'):
                val = tag.get(attr)
                if val and ('http' in val or val.startswith('//') or val.startswith('/')):
                    add_candidate(val)

        # 3. JSON-LD embedUrl (e.g. venusfilmizle.com)
        for m in re.finditer(r'"embedUrl"\s*:\s*"([^"]+)"', html):
            add_candidate(m.group(1))

        # 4. WordPress admin-ajax player tabs
        for ajax_u in self._resolve_wp_ajax_candidates(soup, html, page_url):
            add_candidate(ajax_u)

        # 5. Direct .m3u8/.mp4 streams in scripts
        for m in STREAM_URL_RE.finditer(html):
            add_candidate(m.group(0))

        # Only include YouTube trailer embeds if no real movie player candidates were found
        return candidates if candidates else yt_fallbacks

    @staticmethod
    def _extract_stream_from_text(text: str, base_url: str) -> str | None:
        if not text:
            return None
        for m in STREAM_URL_RE.finditer(text):
            candidate = m.group(0).replace('\\/', '/')
            low = candidate.lower()
            if any(b in low for b in ('hitma.mp4', 'hitmo.mp4', 'reklam', 'thumb', '.jpg', '.png')):
                continue
            return candidate

        for m_file in re.finditer(
            r"""(?:file|videoSrc|src)\s*[:=]\s*['"](https?:\\?/\\?/[^'"]+)['"]""",
            text,
            re.IGNORECASE,
        ):
            candidate = m_file.group(1).replace('\\/', '/')
            if any(ext in candidate.lower() for ext in ('.m3u8', '.mp4', '.txt', '/sheila', '/videos/play/')):
                if candidate.endswith('.txt'):
                    candidate += '#.m3u8'
                return candidate
        return None

    def _resolve_embed(
        self,
        embed_url: str,
        referer: str,
        download_id: str,
        depth: int = 0,
        visited: set | None = None,
    ) -> tuple[str | None, str | None]:
        if visited is None:
            visited = set()
        if depth > 3 or not embed_url or embed_url in visited or self._is_ignored_url(embed_url):
            return None, None
        visited.add(embed_url)

        if self._is_direct_stream(embed_url) or self._is_native_ytdlp(embed_url) or self._is_youtube_url(embed_url):
            return embed_url, referer

        parsed = urlparse(embed_url)
        host = (parsed.hostname or '').lower()

        if 'fastplay.' in host:
            origin = f'{parsed.scheme}://{parsed.netloc}'
            vid_id = embed_url.rstrip('/').split('/')[-1]
            return f'{origin}/manifests/{vid_id}/master.txt', f'{origin}/'

        try:
            r = self.session.get(embed_url, headers={'Referer': referer}, timeout=12)
            if r.status_code >= 400:
                return None, None
            text = r.text or ''
        except Exception:
            return None, None

        # 1. VideoSeyred playlistUrl JSON
        m_pl = re.search(r"""playlistUrl\s*=\s*['"]([^'"]+)['"]""", text)
        if m_pl:
            try:
                pl_url = urljoin(embed_url, m_pl.group(1))
                rp = self.session.get(pl_url, headers={'Referer': embed_url}, timeout=10)
                pl_data = rp.json()
                if isinstance(pl_data, list) and pl_data:
                    for src in pl_data[0].get('sources', []):
                        file_url = src.get('file')
                        if file_url:
                            return file_url.replace('\\/', '/'), embed_url
            except Exception:
                pass

        # 2. MolyStream / PopcornVakti CryptoJS.AES.decrypt
        m_aes = re.search(r'CryptoJS\.AES\.decrypt\("([^"]+)",\s*"([^"]+)"\)', text, re.DOTALL)
        if m_aes:
            try:
                dec = self.decrypt_cryptojs_aes(m_aes.group(1), m_aes.group(2))
                found = self._extract_stream_from_text(dec, embed_url)
                if found:
                    return found, embed_url
                dec_soup = BeautifulSoup(dec, 'html.parser')
                src_tag = dec_soup.find('source')
                if src_tag and src_tag.get('src'):
                    return urljoin(embed_url, src_tag['src']), embed_url
            except Exception:
                pass

        # 3. FirePlayer inline config or POST ?do=getVideo
        m_fire = re.search(r'FirePlayer\([^,]+,\s*(\{.*?\})\s*,\s*(?:false|true)\);', text, re.DOTALL)
        if m_fire:
            try:
                data = json.loads(m_fire.group(1))
                v_path = (data.get('videoUrl') or '').replace('\\/', '/')
                v_srv = str(data.get('videoServer') or '')
                domains = data.get('hostList', {}).get(v_srv, [])
                if domains and v_path:
                    return f'https://{domains[0]}{v_path}#.m3u8', embed_url
            except Exception:
                pass

        if 'FirePlayer' in text or '/fireplayer/' in embed_url.lower():
            m_hash = re.search(r'/video/([a-zA-Z0-9_-]+)', parsed.path)
            if m_hash:
                try:
                    post_url = embed_url.split('?')[0] + '?do=getVideo'
                    r_fp = self.session.post(
                        post_url,
                        data={'hash': m_hash.group(1), 'r': referer},
                        headers={
                            'Referer': embed_url,
                            'X-Requested-With': 'XMLHttpRequest',
                        },
                        timeout=10,
                    )
                    fp_json = r_fp.json()
                    v_src = (fp_json.get('videoSrc') or '').replace('\\/', '/')
                    if v_src:
                        if self._is_direct_stream(v_src):
                            return v_src, embed_url
                        sub_u, sub_ref = self._resolve_embed(
                            v_src, embed_url, download_id, depth + 1, visited
                        )
                        if sub_u:
                            return sub_u, sub_ref
                        return v_src, embed_url
                except Exception:
                    pass

        # 4. atob(unescape("...")) obfuscated iframe
        m_atob = re.search(r'atob\(unescape\("([^"]+)"\)\)', text)
        if m_atob:
            try:
                decoded = base64.b64decode(urllib.parse.unquote(m_atob.group(1))).decode(
                    'utf-8', errors='replace'
                )
                found = self._extract_stream_from_text(decoded, embed_url)
                if found:
                    return found, embed_url
                for ifr in BeautifulSoup(decoded, 'html.parser').find_all('iframe'):
                    src = ifr.get('src')
                    if src:
                        sub_u, sub_ref = self._resolve_embed(
                            urljoin(embed_url, src), embed_url, download_id, depth + 1, visited
                        )
                        if sub_u:
                            return sub_u, sub_ref
            except Exception:
                pass

        # 5. Dean Edwards packed JS
        if 'eval(function(p,a,c,k,e,' in text:
            unpacked = self.unpack_dean_edwards(text)
            found = self._extract_stream_from_text(unpacked, embed_url)
            if found:
                return found, embed_url

        # 6. LoadVidConfig (/videos/resolve-token returning raw #EXTM3U playlist)
        if 'LoadVidConfig' in text and 'videoToken' in text and 'videoHash' in text:
            try:
                m_tok = re.search(r"""videoToken\s*:\s*['"]([^'"]+)['"]""", text)
                m_hsh = re.search(r"""videoHash\s*:\s*['"]([^'"]+)['"]""", text)
                m_csrf = re.search(r"""<meta[^>]+name=['"]csrf-token['"][^>]+content=['"]([^'"]+)['"]""", text, re.I)
                if not m_csrf:
                    m_csrf = re.search(r"""<meta[^>]+content=['"]([^'"]+)['"][^>]+name=['"]csrf-token['"]""", text, re.I)
                if m_tok and m_hsh:
                    resolve_url = urljoin(embed_url, '/videos/resolve-token')
                    hdrs = {
                        'Referer': embed_url,
                        'Accept': 'application/vnd.apple.mpegurl,*/*',
                    }
                    if m_csrf:
                        hdrs['X-CSRF-TOKEN'] = m_csrf.group(1)
                    rp = self.session.post(
                        resolve_url,
                        json={'token': m_tok.group(1), 'hash': m_hsh.group(1)},
                        headers=hdrs,
                        timeout=12,
                    )
                    if rp.status_code == 200 and '#EXTM3U' in rp.text:
                        fd, tmp_m3u8 = tempfile.mkstemp(prefix='gyro_', suffix='.m3u8')
                        with os.fdopen(fd, 'w', encoding='utf-8') as f:
                            f.write(rp.text)
                        return f'file://{tmp_m3u8}', embed_url
            except Exception:
                pass

        # 7. bbstream /Api/?vid=...
        m_bb = re.search(r"""https?://[^'"\s]+/Api/\?vid=[^'"\s]+""", text)
        if m_bb:
            try:
                r_bb = self.session.get(
                    m_bb.group(0), headers={'Referer': embed_url}, timeout=6
                )
                found = self._extract_stream_from_text(r_bb.text, embed_url)
                if found:
                    return found, embed_url
            except Exception:
                pass

        # 8. Direct stream regex in current embed HTML
        found = self._extract_stream_from_text(text, embed_url)
        if found:
            return found, embed_url

        # 9. Nested iframes (HTML <iframe> tags and JS iframe.src = "...")
        embed_soup = BeautifulSoup(text, 'html.parser')
        nested_srcs = [
            ifr.get('src') or ifr.get('data-src')
            for ifr in embed_soup.find_all('iframe')
        ]
        for m_js_ifr in re.finditer(
            r"""iframe\.src\s*=\s*['"](https?:\\?/\\?/[^'"]+)['"]""",
            text,
            re.IGNORECASE,
        ):
            nested_srcs.append(m_js_ifr.group(1).replace('\\/', '/'))

        for src in nested_srcs:
            if not src or self._is_ignored_url(src):
                continue
            sub_u, sub_ref = self._resolve_embed(
                urljoin(embed_url, src), embed_url, download_id, depth + 1, visited
            )
            if sub_u:
                return sub_u, sub_ref

        return None, None

    def download(self, info, download_id):
        self.last_error = None
        url = info['url']

        try:
            show_name = info.get('show', 'Film')
            is_movie = show_name == 'Film' or info.get('season') == '-'

            if is_movie:
                save_dir, filename, drive_rel_path = self.build_movie_output(info['title'])
                info['media_type'] = 'movie'
            else:
                save_dir, filename, drive_rel_path = self.build_series_output(
                    show_name,
                    info.get('season', '1'),
                    info.get('episode', '1'),
                    info.get('title', ''),
                )
                info['media_type'] = 'series'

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
                    if (not is_movie and Config.LUMBUZ_NAMING)
                    else save_dir
                )
                self.download_poster(info['poster'], os.path.join(poster_dir, 'poster.jpg'))

            self.emit_status(download_id, f"{info.get('source', 'Kaynak')} video kaynağı çözümleniyor...")
            r = self._fetch(url, timeout=20)
            soup = BeautifulSoup(r.text, 'html.parser')

            candidates = self._collect_page_candidates(soup, r.text, url)
            if not candidates:
                raise RuntimeError('Sayfada video oynatıcı veya kaynak bağlantısı bulunamadı.')

            video_url, referer = None, None
            visited = set()
            for cand in candidates:
                video_url, referer = self._resolve_embed(
                    cand, url, download_id, depth=0, visited=visited
                )
                if video_url:
                    break

            if not video_url:
                # Final attempt: hand the first non-YouTube iframe candidate to yt-dlp directly
                non_yt = [c for c in candidates if not self._is_youtube_url(c)]
                if non_yt:
                    video_url, referer = non_yt[0], url
                else:
                    raise RuntimeError('Bu sayfadaki oynatıcıdan indirilebilir video akışı çıkarılamadı.')

            ydl_opts = {
                'outtmpl': output_path,
                'quiet': True,
                'no_warnings': True,
                'http_headers': {
                    'Referer': referer or url,
                    'User-Agent': self.session.headers.get('User-Agent'),
                },
                'progress_hooks': [lambda d: self.progress_hook(d, download_id)],
                'retries': 10,
                'fragment_retries': 10,
                'concurrent_fragment_downloads': 10,
                'nocheckcertificate': True,
                'ignoreerrors': False,
                'noplaylist': True,
                'merge_output_format': 'mp4',
                'external_downloader_args': ['-loglevel', 'panic', '-hide_banner'],
            }
            if Config.DOWNLOAD_PROXY:
                ydl_opts['proxy'] = Config.DOWNLOAD_PROXY
            if video_url.startswith('file://'):
                ydl_opts['enable_file_urls'] = True

            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.download([video_url])
            finally:
                if video_url.startswith('file://'):
                    tmp_path = video_url[len('file://'):]
                    try:
                        if os.path.isfile(tmp_path):
                            os.remove(tmp_path)
                    except OSError:
                        pass

            if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
                raise RuntimeError('İndirme sonrası video dosyası oluşturulamadı.')

            return True
        except Exception as e:
            self.emit_status(download_id, str(e), status='error')
            return False
