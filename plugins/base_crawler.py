import base64
from hashlib import md5
import logging
import os
import re
import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

from config import Config
from services.sync_service import remote_sync

ANSI_ESCAPE_RE = re.compile(r'\x1b\[[0-9;]*m')
PACKER_RE = re.compile(
    r"eval\(function\(p,a,c,k,e,[dr]\)\{.*?\}\('(.*?)',(\d+),(\d+),'(.*?)'\.split\('\|'\)",
    re.DOTALL,
)


class SiteBlockedError(Exception):
    """Raised when a target site blocks automated requests (e.g. Cloudflare challenge or IP block)."""


class BaseCrawler:
    def __init__(self, socketio=None):
        self.socketio = socketio
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': (
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                'AppleWebKit/537.36 (KHTML, like Gecko) '
                'Chrome/131.0.0.0 Safari/537.36'
            ),
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
            'Accept-Language': 'tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7',
        })
        if Config.DOWNLOAD_PROXY:
            self.session.proxies.update({
                'http': Config.DOWNLOAD_PROXY,
                'https': Config.DOWNLOAD_PROXY,
            })
        self.last_error = None

    @staticmethod
    def is_cloudflare_challenge(response) -> bool:
        if response is None:
            return False
        if response.status_code not in (403, 503):
            return False
        if response.headers.get('cf-mitigated', '').lower() == 'challenge':
            return True
        text = response.text or ''
        if (
            'Just a moment...' in text
            or 'cf-browser-verification' in text
            or '_cf_chl_opt' in text
        ):
            return True
        server = (response.headers.get('server') or '').lower()
        if 'cloudflare' in server and (
            'Sorry, you have been blocked' in text
            or 'Attention Required! | Cloudflare' in text
            or 'cf-error-details' in text
        ):
            return True
        return False

    @staticmethod
    def _evp_bytes_to_key(data: bytes, salt: bytes, output: int = 48) -> bytes:
        data += salt
        key = md5(data).digest()
        final_key = key
        while len(final_key) < output:
            key = md5(key + data).digest()
            final_key += key
        return final_key[:output]

    @classmethod
    def decrypt_cryptojs_aes(cls, encrypted_data: str, password: str) -> str:
        encrypted_bytes = base64.b64decode(encrypted_data)
        salt = encrypted_bytes[8:16]
        ciphertext = encrypted_bytes[16:]
        key_iv = cls._evp_bytes_to_key(password.encode('utf-8'), salt, 48)
        cipher = AES.new(key_iv[:32], AES.MODE_CBC, key_iv[32:])
        return unpad(cipher.decrypt(ciphertext), AES.block_size).decode('utf-8')

    @staticmethod
    def unpack_dean_edwards(html: str) -> str:
        unpacked_chunks = []
        for m in PACKER_RE.finditer(html or ''):
            payload, radix_s, count_s, symtab_s = m.groups()
            radix = int(radix_s)
            count = int(count_s)
            symtab = symtab_s.split('|')
            if len(symtab) < count:
                continue

            alphabet = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'

            def encode_base(n: int) -> str:
                prefix = '' if n < radix else encode_base(n // radix)
                rem = n % radix
                char = chr(rem + 29) if rem > 35 else alphabet[rem]
                return prefix + char

            lookup = {}
            for i in range(count):
                key = encode_base(i)
                lookup[key] = symtab[i] or key

            def repl(match):
                word = match.group(0)
                return lookup.get(word, word)

            unpacked_chunks.append(re.sub(r'\b\w+\b', repl, payload))
        return '\n'.join(unpacked_chunks)

    def sanitize_filename(self, filename: str) -> str:
        cleaned = ' '.join((filename or '').split())
        cleaned = re.sub(r'[\\/*?:"<>|]', '', cleaned)
        cleaned = cleaned.strip(' .')
        return cleaned or 'video'

    def build_series_output(
        self, show: str, season: str, episode: str, title: str = ''
    ) -> tuple[str, str, str]:
        if Config.LUMBUZ_NAMING:
            show_dir = self.sanitize_filename(show)
            season_num = int(season) if str(season).isdigit() else 1
            ep_num = int(episode) if str(episode).isdigit() else 1
            season_folder = f'Season {season_num}'
            title_clean = self.sanitize_filename(title) if title and title.strip() else ''
            title_part = f' - {title_clean}' if title_clean else ''
            filename = self.sanitize_filename(
                f'{show_dir} - S{season_num:02d}E{ep_num:02d}{title_part}.mp4'
            )
            save_dir = os.path.join(Config.SERIES_DIR, show_dir, season_folder)
            drive_rel_path = f'Diziler/{show_dir}/{season_folder}/{filename}'
            return save_dir, filename, drive_rel_path

        folder_name = self.sanitize_filename(f'{show} {season}.Sezon')
        title_part = f' - {title}' if title and title.strip() else ''
        filename = self.sanitize_filename(f'{episode}. Bölüm{title_part}.mp4')
        save_dir = os.path.join(Config.SERIES_DIR, folder_name)
        drive_rel_path = f'Diziler/{folder_name}/{filename}'
        return save_dir, filename, drive_rel_path

    def build_movie_output(self, title: str) -> tuple[str, str, str]:
        title_sanitized = self.sanitize_filename(title)
        save_dir = os.path.join(Config.MOVIES_DIR, title_sanitized)
        filename = f'{title_sanitized}.mp4'
        drive_rel_path = f'Filmler/{title_sanitized}/{filename}'
        return save_dir, filename, drive_rel_path

    def emit_status(self, download_id: str, message: str, status: str = 'info'):
        if status == 'error':
            self.last_error = message
            logging.error(f"[{download_id}] {message}")
        else:
            logging.info(f"[{download_id}] {message}")

        if download_id:
            payload = {
                'id': download_id,
                'status': status,
                'message': message,
            }
            if status == 'error':
                payload['error'] = message
            if self.socketio:
                self.socketio.emit('download_progress', payload, namespace='/')
            if remote_sync.is_enabled():
                remote_sync.sync_progress(payload)

    def progress_hook(self, d, download_id):
        status = d.get('status')
        if status == 'downloading':
            downloaded = d.get('downloaded_bytes') or 0
            total = d.get('total_bytes') or d.get('total_bytes_estimate') or 0

            raw_percent = ANSI_ESCAPE_RE.sub('', str(d.get('_percent_str') or '')).replace('%', '').strip()
            if total > 0:
                percent = round((downloaded / total) * 100, 1)
            elif raw_percent and raw_percent != 'N/A':
                try:
                    percent = round(float(raw_percent), 1)
                except ValueError:
                    percent = 0.0
            else:
                percent = 0.0

            progress_data = {
                'id': download_id,
                'progress': percent,
                'speed': d.get('speed') or 0,
                'eta': d.get('eta') or 0,
                'downloaded_bytes': downloaded,
                'total_bytes': total,
                'status': 'downloading',
            }
            if self.socketio:
                self.socketio.emit('download_progress', progress_data, namespace='/')
            if remote_sync.is_enabled():
                remote_sync.sync_progress(progress_data)
        elif status == 'finished':
            finished_data = {'id': download_id, 'status': 'finished', 'progress': 100}
            if self.socketio:
                self.socketio.emit(
                    'download_progress',
                    finished_data,
                    namespace='/',
                )
            if remote_sync.is_enabled():
                remote_sync.sync_progress(finished_data)

    def download_poster(self, poster_url: str, save_path: str):
        try:
            if not poster_url or poster_url == 'N/A':
                return
            if os.path.isfile(save_path) and os.path.getsize(save_path) > 0:
                return
            r = self.session.get(poster_url, stream=True, timeout=15)
            if r.status_code == 200:
                with open(save_path, 'wb') as f:
                    for chunk in r.iter_content(8192):
                        if chunk:
                            f.write(chunk)
        except Exception as e:
            logging.warning(f"Poster indirme hatası: {e}")

    def get_info(self, url):
        """Her plugin kendi info çekme mantığını burada kuracak"""
        raise NotImplementedError

    def download(self, info, download_id):
        """Her plugin kendi indirme mantığını burada kuracak"""
        raise NotImplementedError
