import os
import re
import base64
import urllib.parse
from urllib.parse import urljoin, urlparse

import yt_dlp
from bs4 import BeautifulSoup

from config import Config
from plugins.base_crawler import BaseCrawler, SiteBlockedError
from services.drive_service import drive_service

EPISODE_SLUG_RE = re.compile(r'-(\d+)-sezon-(\d+)-bolum', re.IGNORECASE)


class DiziboxPlugin(BaseCrawler):
    def __init__(self, socketio=None):
        super().__init__(socketio)

    def decrypt(self, encrypted_data, password):
        return self.decrypt_cryptojs_aes(encrypted_data, password)

    @staticmethod
    def _normalize_episode_url(url: str) -> str:
        """Strip trailing player index like /2/ from a Dizibox episode URL."""
        cleaned = url.strip()
        if re.search(r'/\d+/?$', cleaned):
            cleaned = re.sub(r'/\d+/?$', '/', cleaned)
        return cleaned

    def _fetch(self, url: str, headers=None, timeout: int = 20):
        resp = self.session.get(url, headers=headers, timeout=timeout)
        if resp.status_code == 403 and 'VPN veya Server ip adresi' in (resp.text or ''):
            raise SiteBlockedError(
                "Dizibox bu sunucu/VPN IP adresini engelliyor. Ev IP'si üzerinden çalışan yerel kurulumu veya DOWNLOAD_PROXY ayarını kullanın."
            )
        if self.is_cloudflare_challenge(resp):
            raise SiteBlockedError(
                'Dizibox adresi şu anda Cloudflare bot koruması (challenge) arkasında olduğu için erişilemiyor.'
            )
        resp.raise_for_status()
        return resp

    def get_season_links(self, url):
        try:
            norm_url = self._normalize_episode_url(url)
            r = self._fetch(norm_url, timeout=15)
            soup = BeautifulSoup(r.text, 'html.parser')

            links = []
            seen = set()

            # 1. Episode page: #related-posts > ul
            ul = soup.select_one('#related-posts > ul')
            if ul:
                for li in ul.find_all('li'):
                    a = li.find('a', href=True)
                    if a:
                        href = urljoin(norm_url, a['href'])
                        if href not in seen:
                            seen.add(href)
                            links.append(href)
                if links:
                    return links

            # 2. Series overview page (/diziler/<slug>/)
            parsed = urlparse(norm_url)
            path_parts = [p for p in parsed.path.split('/') if p]
            series_slug = None
            if len(path_parts) >= 2 and path_parts[0] == 'diziler':
                series_slug = path_parts[1].lower()

            for a in soup.find_all('a', href=True):
                href = urljoin(norm_url, a['href'])
                if not EPISODE_SLUG_RE.search(href):
                    continue
                if '/diziler/' in href:
                    continue
                if series_slug and series_slug not in href.lower():
                    continue
                if href not in seen:
                    seen.add(href)
                    links.append(href)

            return links or [norm_url]
        except SiteBlockedError:
            raise
        except Exception:
            return [url]

    @staticmethod
    def _extract_poster(soup, base_url: str):
        for selector, attr in (
            ('meta[property="og:image"]', 'content'),
            ('meta[itemprop="image"]', 'content'),
            ('img.main-cover', 'src'),
            ('img[itemprop="image"]', 'src'),
            ('.figure img', 'src'),
        ):
            tag = soup.select_one(selector)
            if tag and tag.get(attr):
                return urljoin(base_url, tag[attr].strip())
        return None

    def get_info(self, url):
        norm_url = self._normalize_episode_url(url)
        r = self._fetch(norm_url, timeout=15)
        soup = BeautifulSoup(r.text, 'html.parser')

        dizi_adi_tag = soup.select_one(
            '#main-wrapper > div.content-wrapper > div.title > h1 > span.tv-title-archive > span'
        )
        sezon_bolum_tag = soup.select_one(
            '#main-wrapper > div.content-wrapper > div.title > h1 > span.tv-title-episode'
        )
        bolum_adi_tag = soup.select_one(
            '#main-wrapper > div.content-wrapper > div.title > h1 > small'
        )

        dizi_adi = dizi_adi_tag.get_text(strip=True) if dizi_adi_tag else ''
        sezon_bolum_text = sezon_bolum_tag.get_text(strip=True) if sezon_bolum_tag else ''
        bolum_adi = (
            re.sub(r'^\s*\((.*?)\)\s*$', r'\1', bolum_adi_tag.get_text(strip=True))
            if bolum_adi_tag
            else ''
        )

        # Fallback from h1 / URL slug if theme markup changes
        if not dizi_adi:
            h1 = soup.select_one('h1')
            if h1:
                raw_h1 = h1.get_text(' ', strip=True)
                dizi_adi = re.split(r'\d+\s*\.?\s*Sezon', raw_h1, flags=re.IGNORECASE)[0].strip(' -|')

        sezon_no_match = re.search(r'(\d+)\s*\.?\s*Sezon', sezon_bolum_text, re.IGNORECASE)
        bolum_no_match = re.search(r'(\d+)\s*\.?\s*Bölüm', sezon_bolum_text, re.IGNORECASE)

        if not (sezon_no_match and bolum_no_match):
            slug_match = EPISODE_SLUG_RE.search(norm_url)
            if slug_match:
                sezon_no = slug_match.group(1)
                bolum_no = slug_match.group(2)
            else:
                return None
        else:
            sezon_no = sezon_no_match.group(1)
            bolum_no = bolum_no_match.group(1)

        if not dizi_adi:
            return None

        return {
            'show': dizi_adi,
            'season': sezon_no,
            'episode': bolum_no,
            'title': bolum_adi,
            'url': url,
            'poster': self._extract_poster(soup, norm_url),
            'source': 'Dizibox',
        }

    def _extract_from_king_moly(self, soup, episode_url: str):
        king_iframe = soup.find('iframe', {'src': re.compile(r'king\.php', re.IGNORECASE)})
        if not king_iframe or not king_iframe.get('src'):
            return None, None

        king_url = urljoin(episode_url, king_iframe['src'])
        r_king = self._fetch(king_url, headers={'Referer': episode_url}, timeout=25)
        soup_king = BeautifulSoup(r_king.text, 'html.parser')

        moly_iframe = soup_king.find(
            'iframe', {'src': re.compile(r'molystream\.org/embed/', re.IGNORECASE)}
        )
        if not moly_iframe:
            moly_iframe = soup_king.find('iframe', {'src': re.compile(r'embed', re.IGNORECASE)})
        if not moly_iframe or not moly_iframe.get('src'):
            return None, None

        moly_url = urljoin(king_url, moly_iframe['src'])
        r_moly = self._fetch(moly_url, headers={'Referer': king_url}, timeout=25)

        match = re.search(
            r'CryptoJS\.AES\.decrypt\("([^"]+)",\s*"([^"]+)"\)',
            r_moly.text,
            re.DOTALL,
        )
        if not match:
            return None, None

        decrypted_html = self.decrypt(match.group(1), match.group(2))

        # Strategy 1: JWPlayer file: 'https://.../embed/sheila/...'
        m_file = re.search(r"""file\s*:\s*['"](https?://[^'"]+)['"]""", decrypted_html)
        if m_file:
            return m_file.group(1), moly_url

        # Strategy 2: Legacy <source src="...">
        source_tag = BeautifulSoup(decrypted_html, 'html.parser').find('source')
        if source_tag and source_tag.get('src'):
            return urljoin(moly_url, source_tag['src']), moly_url

        # Strategy 3: Direct m3u8 / mp4 URL
        m_stream = re.search(
            r"""https?://[^\s'"<>]+\.(?:m3u8|mp4)[^\s'"<>]*""", decrypted_html
        )
        if m_stream:
            return m_stream.group(0), moly_url

        return None, None

    def _extract_from_moly_plus(self, soup, episode_url: str):
        norm_url = self._normalize_episode_url(episode_url)
        candidate_urls = []

        # Collect Moly+ or other non-Odnok player URLs from select options
        for opt in soup.select('select option'):
            val = (opt.get('value') or '').strip()
            label = opt.get_text(strip=True).lower()
            if val.startswith('http') and 'odnok' not in label:
                candidate_urls.append(val)

        alt_default = norm_url.rstrip('/') + '/2/'
        if alt_default not in candidate_urls:
            candidate_urls.append(alt_default)

        for alt_url in candidate_urls:
            try:
                r_alt = self._fetch(alt_url, timeout=20)
                soup_alt = BeautifulSoup(r_alt.text, 'html.parser')
                moly_php = soup_alt.find(
                    'iframe', {'src': re.compile(r'moly\.php', re.IGNORECASE)}
                )
                if not moly_php or not moly_php.get('src'):
                    continue

                moly_php_url = urljoin(alt_url, moly_php['src'])
                r_mp = self._fetch(moly_php_url, headers={'Referer': alt_url}, timeout=20)

                m_atob = re.search(r'atob\(unescape\("([^"]+)"\)\)', r_mp.text)
                if m_atob:
                    decoded_html = base64.b64decode(
                        urllib.parse.unquote(m_atob.group(1))
                    ).decode('utf-8', errors='replace')
                else:
                    decoded_html = r_mp.text

                nested_iframe = BeautifulSoup(decoded_html, 'html.parser').find('iframe')
                if not nested_iframe or not nested_iframe.get('src'):
                    continue

                embed_url = urljoin(moly_php_url, nested_iframe['src'])
                parsed_ep = urlparse(norm_url)
                ep_origin = f"{parsed_ep.scheme}://{parsed_ep.netloc}/"
                r_embed = self._fetch(embed_url, headers={'Referer': ep_origin}, timeout=20)

                m_m3u8 = re.search(
                    r"""https?://[^\s'"<>]+\.(?:m3u8|mp4)[^\s'"<>]*""", r_embed.text
                )
                if m_m3u8:
                    return m_m3u8.group(0), embed_url
            except SiteBlockedError:
                raise
            except Exception:
                continue

        return None, None

    def download(self, info, download_id):
        self.last_error = None
        try:
            episode_url = info['url']
            save_dir, filename, drive_rel_path = self.build_series_output(
                info['show'],
                info['season'],
                info['episode'],
                info.get('title', ''),
            )

            os.makedirs(save_dir, exist_ok=True)
            output_path = os.path.join(save_dir, filename)
            info['output_path'] = output_path
            info['drive_rel_path'] = drive_rel_path
            info['media_type'] = 'series'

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

            if info.get('poster') and not use_drive:
                poster_dir = os.path.dirname(save_dir) if Config.LUMBUZ_NAMING else save_dir
                self.download_poster(info['poster'], os.path.join(poster_dir, 'poster.jpg'))

            self.emit_status(download_id, 'Dizibox video kaynağı çözümleniyor...')
            r = self._fetch(episode_url, timeout=25)
            soup = BeautifulSoup(r.text, 'html.parser')

            video_url, referer = self._extract_from_king_moly(soup, episode_url)
            if not video_url:
                self.emit_status(
                    download_id, 'Ana oynatıcı bulunamadı, alternatif kaynak (Moly+) deneniyor...'
                )
                video_url, referer = self._extract_from_moly_plus(soup, episode_url)

            if not video_url:
                raise RuntimeError('Video kaynağı (MolyStream / Moly+) çözümlenemedi.')

            ydl_opts = {
                'outtmpl': output_path,
                'quiet': True,
                'no_warnings': True,
                'http_headers': {
                    'Referer': referer or episode_url,
                    'User-Agent': self.session.headers.get('User-Agent'),
                },
                'progress_hooks': [lambda d: self.progress_hook(d, download_id)],
                'retries': 10,
                'fragment_retries': 10,
                'concurrent_fragment_downloads': 10,
                'nocheckcertificate': True,
                'ignoreerrors': False,
                'merge_output_format': 'mp4',
                'external_downloader_args': ['-loglevel', 'panic', '-hide_banner'],
            }
            if Config.DOWNLOAD_PROXY:
                ydl_opts['proxy'] = Config.DOWNLOAD_PROXY

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([video_url])

            if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
                raise RuntimeError('İndirme sonrası video dosyası oluşturulamadı.')

            return True
        except Exception as e:
            self.emit_status(download_id, str(e), status='error')
            return False
