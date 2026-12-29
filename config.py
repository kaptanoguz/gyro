import os
import re
import secrets
from urllib.parse import urlparse
from dotenv import load_dotenv

def _load_env_files() -> None:
    """Load .env files in precedence order without overriding explicit env vars."""
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(os.getcwd(), '.env'),
        os.path.join(home, '.config', 'gyro', '.env'),
        os.path.join(home, '.config', 'cipherdrop', '.env'),
        '/etc/gyro/gyro.env',
    ]
    seen = set()
    for path in candidates:
        real = os.path.realpath(path)
        if real in seen or not os.path.isfile(path):
            continue
        seen.add(real)
        load_dotenv(path, override=False)


_load_env_files()


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ('1', 'true', 'yes', 'on')


class Config:
    SECRET_KEY = (
        os.environ.get('SECRET_KEY')
        or os.environ.get('FLASK_SECRET')
        or secrets.token_hex(32)
    )
    HOME_DIR = os.path.expanduser("~")
    BASE_DOWNLOADS = os.environ.get(
        'DOWNLOADS_DIR', os.path.join(HOME_DIR, 'Downloads', 'Gyro')
    )

    # Category specific directories (staging / download target)
    SERIES_DIR = os.environ.get('SERIES_DIR', BASE_DOWNLOADS)
    MOVIES_DIR = os.environ.get(
        'MOVIES_DIR', os.path.join(BASE_DOWNLOADS, 'Filmler')
    )

    # Library browse directories (can point to read-only Drive mount on server)
    LIBRARY_SERIES_DIR = os.environ.get('LIBRARY_SERIES_DIR', SERIES_DIR)
    LIBRARY_MOVIES_DIR = os.environ.get('LIBRARY_MOVIES_DIR', MOVIES_DIR)

    # Security: List of all allowed base paths for traversal checks
    ALLOWED_ROOTS = [
        os.path.realpath(p)
        for p in (
            BASE_DOWNLOADS,
            SERIES_DIR,
            MOVIES_DIR,
            LIBRARY_SERIES_DIR,
            LIBRARY_MOVIES_DIR,
        )
    ]

    _LEGACY_CONFIG_DIR = os.path.join(HOME_DIR, '.config', 'cipherdrop')
    CONFIG_DIR = (
        _LEGACY_CONFIG_DIR
        if os.path.exists(_LEGACY_CONFIG_DIR)
        else os.path.join(HOME_DIR, '.config', 'gyro')
    )
    DB_FILE = os.environ.get('DB_FILE', os.path.join(CONFIG_DIR, 'db.json'))
    LOG_FILE = os.environ.get('LOG_FILE', os.path.join(CONFIG_DIR, 'gyro.log'))

    HOST = os.environ.get('HOST', '0.0.0.0')
    PORT = int(os.environ.get('PORT', 5006))
    HEADLESS = _env_bool('HEADLESS', False)
    AUTH_PASSWORD = (
        os.environ.get('AUTH_PASSWORD')
        or os.environ.get('LUMBUZ_ADMIN_PASSWORD')
        or os.environ.get('LUMBUZ_PASSWORD')
        or ''
    ).strip()

    ALLOWED_ORIGINS = os.environ.get(
        'ALLOWED_ORIGINS', f'http://localhost:{PORT},http://127.0.0.1:{PORT}'
    )

    SOURCES = [
        {
            'id': 'dizibox',
            'name': 'Dizibox',
            'url': 'https://www.dizibox.live/',
            'host_pattern': r'^(?:www\.)?dizibox\d*\.[a-z]{2,10}$',
            'category': 'dizi',
            'badge': 'Dizi',
        },
        {
            'id': 'dizipal',
            'name': 'Dizipal',
            'url': 'https://dizipal2339.com/',
            'mirrors': [
                'https://dizipal2339.com/',
                'https://dizipal2340.com/',
                'https://dizipal2341.com/',
                'https://dizipal2342.com/',
                'https://dizipal2343.com/',
            ],
            'host_pattern': r'^(?:www\.)?dizipal\d*\.[a-z]{2,10}$',
            'category': 'dizi',
            'badge': 'Dizi',
        },
        {
            'id': 'hdfilmcehennemi',
            'name': 'HDFilmCehennemi',
            'url': 'https://www.hdfilmcehennemi.nl/',
            'host_pattern': r'^(?:www\.)?hdfilmcehennemi\d*\.[a-z]{2,10}$',
            'category': 'film-dizi',
            'badge': 'Film & Dizi',
        },
        {
            'id': 'hdcehennemi',
            'name': 'HDCehennemi',
            'url': 'https://hdcehennemi.com/',
            'host_pattern': r'^(?:www\.)?hdcehennemi\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'filmmakinesi',
            'name': 'FilmMakinesi',
            'url': 'https://filmmakinesi.to/',
            'host_pattern': r'^(?:www\.)?filmmakinesi\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'filmdozu',
            'name': 'FilmDozu',
            'url': 'https://filmdozu.net/',
            'host_pattern': r'^(?:www\.)?filmdozu\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'hdfilmdiziizle',
            'name': 'HDFilmDiziİzle',
            'url': 'https://www.hdfilmdiziizle.com/',
            'host_pattern': r'^(?:www\.)?hdfilmdiziizle\d*\.[a-z]{2,10}$',
            'category': 'film-dizi',
            'badge': 'Film & Dizi',
        },
        {
            'id': 'hdfilmkedisi',
            'name': 'HDFilmKedisi',
            'url': 'https://hdfilmkedisi.com/',
            'host_pattern': r'^(?:www\.)?hdfilmkedisi\d*\.[a-z]{2,10}$',
            'category': 'film-dizi',
            'badge': 'Film & Dizi',
        },
        {
            'id': 'filmlerizlesene',
            'name': 'Filmlerİzlesene',
            'url': 'https://www.filmlerizlesene.com/',
            'host_pattern': r'^(?:www\.)?filmlerizlesene\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'bicaps',
            'name': 'BiCaps',
            'url': 'https://www.bicaps.live/',
            'host_pattern': r'^(?:www\.)?bicaps\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'venusfilmizle',
            'name': 'VenusFilmİzle',
            'url': 'https://venusfilmizle.com/',
            'host_pattern': r'^(?:www\.)?venusfilmizle\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'filmmodu',
            'name': 'FilmModu',
            'url': 'https://filmmodu.cc/',
            'host_pattern': r'^(?:www\.)?filmmodu\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'filmizyon',
            'name': 'Filmizyon',
            'url': 'https://www.filmizyon.net/',
            'host_pattern': r'^(?:www\.)?filmizyon\d*\.[a-z]{2,10}$',
            'category': 'film-dizi',
            'badge': 'Film & Dizi',
        },
        {
            'id': 'hdfullonlinefilmizle',
            'name': 'HDFullOnlineFilmİzle',
            'url': 'https://hdfullonlinefilmizle.com/',
            'host_pattern': r'^(?:www\.)?hdfullonlinefilmizle\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'hdfilmhome',
            'name': 'HDFilmHome',
            'url': 'https://hdfilmhome.com/en-cok-izlenen-filmler/',
            'host_pattern': r'^(?:www\.)?hdfilmhome\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'yenifilmlerizle',
            'name': 'YeniFilmlerİzle',
            'url': 'https://www.yenifilmlerizle.net/',
            'host_pattern': r'^(?:www\.)?yenifilmlerizle\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'buzfilmizle',
            'name': 'BuzFilmİzle',
            'url': 'https://www.buzfilmizle3.com/',
            'host_pattern': r'^(?:www\.)?buzfilmizle\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'fullhdfilmizlesene',
            'name': 'FullHDFilmİzlesene',
            'url': 'https://fullhdfilmizlesene.us/',
            'host_pattern': r'^(?:www\.)?fullhdfilmizlesene\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
        {
            'id': 'fullhdfilm',
            'name': 'FullHDFilm',
            'url': 'https://fullhdfilm.org/',
            'host_pattern': r'^(?:www\.)?fullhdfilm\d*\.[a-z]{2,10}$',
            'category': 'film',
            'badge': 'Film',
        },
    ]

    ALLOWED_DOMAIN_PATTERNS = [
        re.compile(src['host_pattern'], re.IGNORECASE) for src in SOURCES
    ]
    EXTRA_ALLOWED_DOMAINS = {
        d.strip().lower()
        for d in os.environ.get('EXTRA_ALLOWED_DOMAINS', '').split(',')
        if d.strip()
    }
    MAX_URL_LENGTH = 500

    # Lumbuz & Google Drive Integration
    LUMBUZ_NAMING = _env_bool('LUMBUZ_NAMING', True)
    DRIVE_UPLOAD_ENABLED = _env_bool('DRIVE_UPLOAD_ENABLED', False)
    DRIVE_DELETE_LOCAL = _env_bool('DRIVE_DELETE_LOCAL', True)
    RCLONE_REMOTE = os.environ.get('RCLONE_REMOTE', 'lumbuzdrive:Lumbuz').rstrip('/')
    RCLONE_CONFIG = os.environ.get('RCLONE_CONFIG', '').strip()
    LUMBUZ_SCAN_URL = os.environ.get('LUMBUZ_SCAN_URL', '').strip()
    LUMBUZ_SCAN_SSH_HOST = os.environ.get('LUMBUZ_SCAN_SSH_HOST', '').strip()
    LUMBUZ_RESCAN_DELAY = int(os.environ.get('LUMBUZ_RESCAN_DELAY', 70))

    # Optional HTTP/SOCKS proxy for downloading
    DOWNLOAD_PROXY = os.environ.get('DOWNLOAD_PROXY', '').strip()

    # Remote queue sync (Local PC -> remote Gyro server)
    REMOTE_SYNC_URL = os.environ.get('REMOTE_SYNC_URL', '').strip().rstrip('/')
    SYNC_TOKEN = os.environ.get('SYNC_TOKEN', '').strip()

    @classmethod
    def get_allowed_roots(cls):
        return [
            os.path.realpath(p)
            for p in (
                cls.BASE_DOWNLOADS,
                cls.SERIES_DIR,
                cls.MOVIES_DIR,
                cls.LIBRARY_SERIES_DIR,
                cls.LIBRARY_MOVIES_DIR,
            )
        ]

    @classmethod
    def get_source_name(cls, url: str) -> str:
        try:
            hostname = (urlparse(url).hostname or '').lower()
        except Exception:
            return 'Web'
        for src, pattern in zip(cls.SOURCES, cls.ALLOWED_DOMAIN_PATTERNS):
            if pattern.match(hostname):
                return src['name']
        return hostname or 'Web'

    @classmethod
    def is_allowed_url(cls, url: str) -> tuple[bool, str]:
        if not url or not isinstance(url, str):
            return False, 'URL gereklidir'
        if len(url) > cls.MAX_URL_LENGTH:
            return False, 'URL çok uzun'
        try:
            parsed = urlparse(url)
        except Exception:
            return False, 'Geçersiz URL formatı'

        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return False, 'Geçersiz URL formatı'

        hostname = parsed.hostname.lower()
        if hostname in cls.EXTRA_ALLOWED_DOMAINS:
            return True, hostname
        for pattern in cls.ALLOWED_DOMAIN_PATTERNS:
            if pattern.match(hostname):
                return True, hostname
        return False, 'Desteklenmeyen domain'

    @classmethod
    def is_path_allowed(cls, target_path: str) -> bool:
        if not target_path or not isinstance(target_path, str):
            return False
        abs_path = os.path.realpath(target_path)
        for root in cls.get_allowed_roots():
            try:
                if os.path.commonpath([abs_path, root]) == root:
                    return True
            except ValueError:
                continue
        return False
