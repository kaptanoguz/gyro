import json
import os
import re
import shutil
from urllib.parse import urljoin, urlparse

import yt_dlp
from bs4 import BeautifulSoup

from config import Config
from plugins.base_crawler import BaseCrawler, SiteBlockedError
from services.drive_service import drive_service

EPISODE_URL_RE = re.compile(r'(?:/bolum/|(\d+)-sezon-(\d+)-bolum)', re.IGNORECASE)
EPISODE_TITLE_RE = re.compile(r'(\d+)\.\s*Sezon\s*(\d+)\.\s*Bölüm', re.IGNORECASE)


class HDFPlugin(BaseCrawler):
    def __init__(self, socketio=None):
        super().__init__(socketio)

    def _log_and_emit(self, download_id, msg, is_error=False):
        self.emit_status(download_id, msg, status='error' if is_error else 'info')

    def check_ffmpeg(self, download_id):
        if not shutil.which('ffmpeg'):
            self._log_and_emit(
                download_id,
                'UYARI: ffmpeg sisteminizde yüklü değil! M3U8 (HLS) videoları indirilemeyebilir.',
            )

    @staticmethod
    def _get_origin(url: str) -> str:
        parsed = urlparse(url)
        return f'{parsed.scheme}://{parsed.netloc}'

    def _fetch(self, url: str, headers=None, timeout: int = 20):
        r = self.session.get(url, headers=headers, timeout=timeout)
        if self.is_cloudflare_challenge(r):
            raise SiteBlockedError(
                'Bu HDFilmCehennemi adresi şu anda Cloudflare bot koruması (challenge) '
                'arkasında olduğu için otomatik indirilemiyor. Korumasız güncel bir ayna adres deneyin.'
            )
        r.raise_for_status()
        return r

    def extract_fallback(self, soup, download_id, base_origin: str):
        keywords = ('embed', 'player', 'vidmoly', 'dood', 'stream', 'aparat', 'fastplay', 'setplay')
        for iframe in soup.find_all('iframe'):
            src = iframe.get('src') or iframe.get('data-src')
            if src and any(k in src.lower() for k in keywords):
                resolved = urljoin(base_origin + '/', src)
                self._log_and_emit(download_id, f'Uyumlu Iframe kaynağı bulundu: {resolved}')
                return resolved

        for script in soup.find_all('script'):
            if script.string:
                match = re.search(r'https?://[^\'"\s]+\.m3u8[^\'"]*', script.string)
                if match:
                    src = match.group(0)
                    self._log_and_emit(download_id, f'Script içerisinde HLS/m3u8 akışı bulundu: {src}')
                    return src

        for tag in soup.find_all(['div', 'video', 'span', 'a']):
            src = tag.get('data-video-src') or tag.get('data-source') or tag.get('data-src')
            if src and 'http' in src:
                self._log_and_emit(download_id, f'Data attribute kaynağı bulundu: {src}')
                return src

        return None

    def get_season_links(self, url):
        try:
            r = self._fetch(url, timeout=15)
            soup = BeautifulSoup(r.text, 'html.parser')
            base_host = (urlparse(url).hostname or '').lower()

            links = []
            seen = set()
            for a in soup.find_all('a', href=True):
                href = urljoin(url, a['href'])
                parsed_href = urlparse(href)
                if parsed_href.hostname and parsed_href.hostname.lower() != base_host:
                    continue
                if EPISODE_URL_RE.search(href) and href not in seen:
                    seen.add(href)
                    links.append(href)
            return links or [url]
        except SiteBlockedError:
            raise
        except Exception:
            return [url]

    def get_info(self, url):
        r = self._fetch(url, timeout=15)
        soup = BeautifulSoup(r.text, 'html.parser')

        title = 'Bilinmiyor'
        meta_title = soup.find('meta', property='og:title')
        if meta_title and meta_title.get('content'):
            title = meta_title.get('content')
        else:
            title_tag = soup.find('h1')
            if title_tag:
                title = title_tag.get_text(strip=True)

        title = title.split('|')[0]
        title = re.sub(r'\b(?:full\s*hd|hd|izle)\b', '', title, flags=re.IGNORECASE)
        title = ' '.join(title.split()).strip(' -|') or 'Bilinmiyor'

        poster_url = 'N/A'
        meta_poster = soup.find('meta', property='og:image')
        if meta_poster and meta_poster.get('content'):
            poster_url = urljoin(url, meta_poster.get('content').strip())

        is_series = '/dizi/' in url or '/bolum/' in url or bool(
            re.search(r'-\d+-sezon-\d+-bolum', url, re.IGNORECASE)
        )

        if is_series:
            season_no, episode_no = '1', '1'
            m_title = EPISODE_TITLE_RE.search(title)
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
                'source': 'HDFilmCehennemi',
            }

        return {
            'show': 'Film',
            'season': '-',
            'episode': '-',
            'title': title,
            'poster': poster_url,
            'url': url,
            'source': 'HDFilmCehennemi',
        }

    def _resolve_ajax_players(self, soup, page_url: str, base_origin: str, nonce: str, download_id: str):
        tabs = []
        for a in soup.find_all('a'):
            if a.get('data-post-id') and (a.get('data-player-name') or 'options2' in (a.get('class') or [])):
                tabs.append(a)

        def tab_priority(tag):
            name = (tag.get('data-player-name') or '').lower()
            if 'fastplay' in name:
                return 0
            if 'setplay' in name:
                return 1
            return 2

        tabs.sort(key=tab_priority)
        ajax_url = f'{base_origin}/wp-admin/admin-ajax.php'
        headers = {
            'Referer': page_url,
            'X-Requested-With': 'XMLHttpRequest',
            'Origin': base_origin,
        }

        for tab in tabs:
            player_name = tab.get('data-player-name') or 'Unknown'
            payload = {
                'action': 'get_video_url',
                'nonce': nonce,
                'post_id': tab.get('data-post-id'),
                'player_name': player_name,
                'part_key': tab.get('data-part-key') or '',
            }
            self._log_and_emit(download_id, f'AJAX isteği gönderiliyor... (Oynatıcı: {player_name})')
            try:
                r_ajax = self.session.post(ajax_url, data=payload, headers=headers, timeout=20)
                if self.is_cloudflare_challenge(r_ajax):
                    raise SiteBlockedError(
                        'HDFilmCehennemi AJAX isteği Cloudflare korumasına takıldı.'
                    )
                ajax_data = r_ajax.json()
            except SiteBlockedError:
                raise
            except ValueError:
                self._log_and_emit(download_id, f'AJAX geçersiz JSON yanıtı döndü ({player_name}).')
                continue
            except Exception as e:
                self._log_and_emit(download_id, f'AJAX isteği başarısız ({player_name}): {e}')
                continue

            if ajax_data.get('success') and ajax_data.get('data'):
                data_val = ajax_data['data']
                video_url = data_val['url'] if isinstance(data_val, dict) and 'url' in data_val else str(data_val)
                self._log_and_emit(download_id, f'AJAX Başarılı! Oynatıcı URL: {video_url}')
                return video_url
            self._log_and_emit(download_id, f'AJAX başarısız ({player_name}): {ajax_data}')

        return None

    def download(self, info, download_id):
        self.last_error = None
        url = info['url']
        base_origin = self._get_origin(url)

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
                self._log_and_emit(
                    download_id,
                    'Dosya zaten Google Drive kütüphanesinde mevcut, atlanıyor.',
                )
                info['skip_upload'] = True
                return True

            if os.path.isfile(output_path) and os.path.getsize(output_path) > 1024 * 1024:
                self._log_and_emit(download_id, 'Dosya zaten mevcut, atlanıyor.')
                return True

            r = self._fetch(url, timeout=30)
            soup = BeautifulSoup(r.text, 'html.parser')

            self.check_ffmpeg(download_id)
            self._log_and_emit(download_id, 'HDFilmCehennemi video kaynağı çözümleniyor...')

            nonce = None
            video_ajax_block = re.search(r'videoAjax\s*=\s*\{([^}]+)\}', r.text, re.DOTALL)
            if video_ajax_block:
                m = re.search(r'nonce\s*:\s*[\'"]([a-f0-9]{10,12})[\'"]', video_ajax_block.group(1))
                if m:
                    nonce = m.group(1)

            if not nonce:
                nonce_matches = re.findall(r'nonce\s*:\s*[\'"]([a-f0-9]{10,12})[\'"]', r.text)
                if nonce_matches:
                    nonce = nonce_matches[0]

            if not nonce:
                self._log_and_emit(download_id, 'HDF Nonce bulunamadı! Alternatif kaynak araması denenecek.')
            else:
                self._log_and_emit(download_id, f'HDF Nonce yakalandı: {nonce}')

            video_url_orig = None
            if nonce:
                video_url_orig = self._resolve_ajax_players(soup, url, base_origin, nonce, download_id)

            if not video_url_orig:
                self._log_and_emit(download_id, 'Alternatif modda oynatıcı/iframe aranıyor...')
                video_url_orig = self.extract_fallback(soup, download_id, base_origin)

            if not video_url_orig:
                raise RuntimeError(
                    'Analiz edilen sayfada bilinen hiçbir video kaynağı (FastPlay, SetPlay, Iframe, M3U8) bulunamadı.'
                )

            video_url = video_url_orig
            if 'fastplay.' in video_url:
                fast_origin = self._get_origin(video_url)
                video_id = video_url.rstrip('/').split('/')[-1]
                video_url = f'{fast_origin}/manifests/{video_id}/master.txt'
                self._log_and_emit(download_id, f'FastPlay Manifest URL oluşturuldu: {video_url}')
            elif 'setplay.' in video_url or 'index.php' in video_url:
                self._log_and_emit(download_id, f'SetPlay/Ara Oynatıcı çözümleniyor: {video_url}')
                try:
                    player_r = self.session.get(video_url, headers={'Referer': url}, timeout=15)
                    match = re.search(
                        r'FirePlayer\([^,]+,\s*(\{.*?\})\s*,\s*(?:false|true)\);',
                        player_r.text,
                        re.DOTALL,
                    )
                    if match:
                        data = json.loads(match.group(1))
                        video_url_path = data.get('videoUrl', '')
                        video_server = str(data.get('videoServer', ''))
                        domain_list = data.get('hostList', {}).get(video_server, [])
                        if domain_list and video_url_path:
                            domain = domain_list[0]
                            video_url_path = video_url_path.replace('\\/', '/')
                            video_url = f'https://{domain}{video_url_path}#.m3u8'
                            self._log_and_emit(download_id, f'SetPlay Manifest URL: {video_url}')
                    if video_url == video_url_orig:
                        m_file = re.search(
                            r'(?:file|src)\s*:\s*[\'"](https?://[^\'"]+)[\'"]', player_r.text
                        )
                        if m_file:
                            video_url = m_file.group(1).replace('\\/', '/')
                            if video_url.endswith('.txt'):
                                video_url += '#.m3u8'
                            self._log_and_emit(download_id, f'Ara oynatıcı URL: {video_url}')
                except Exception as e:
                    self._log_and_emit(download_id, f'Ara oynatıcı çözümlenirken hata: {e}')

            self._log_and_emit(download_id, f'Hedef Dosya Yolu: {output_path}')
            if info.get('poster') and info.get('poster') != 'N/A' and not use_drive:
                poster_dir = (
                    os.path.dirname(save_dir)
                    if (not is_movie and Config.LUMBUZ_NAMING)
                    else save_dir
                )
                self.download_poster(info['poster'], os.path.join(poster_dir, 'poster.jpg'))

            parsed_player = urlparse(video_url_orig)
            player_origin = f'{parsed_player.scheme}://{parsed_player.netloc}' if parsed_player.netloc else base_origin
            fixed_referer = f'{player_origin}/'

            self._log_and_emit(download_id, f'yt-dlp Motoru Başlatılıyor... | Referer: {fixed_referer}')

            ydl_opts = {
                'outtmpl': output_path,
                'quiet': True,
                'no_warnings': True,
                'http_headers': {
                    'User-Agent': self.session.headers.get('User-Agent'),
                    'Referer': fixed_referer,
                    'Origin': player_origin,
                    'Accept': '*/*',
                    'Accept-Language': 'tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7',
                },
                'progress_hooks': [lambda d: self.progress_hook(d, download_id)],
                'retries': 15,
                'fragment_retries': 15,
                'concurrent_fragment_downloads': 10,
                'nocheckcertificate': True,
                'ignoreerrors': False,
                'noplaylist': True,
                'merge_output_format': 'mp4',
                'hls_prefer_ffmpeg': True,
                'external_downloader_args': ['-loglevel', 'panic', '-hide_banner'],
            }
            if Config.DOWNLOAD_PROXY:
                ydl_opts['proxy'] = Config.DOWNLOAD_PROXY

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([video_url])

            if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
                raise RuntimeError('İndirme sonrası video dosyası oluşturulamadı.')

            self._log_and_emit(download_id, 'İndirme motoru işlemi tamamladı.')
            return True
        except Exception as e:
            self._log_and_emit(download_id, str(e), is_error=True)
            return False
