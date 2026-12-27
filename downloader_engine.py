import re
from urllib.parse import urlparse

from config import Config
from plugins.dizibox import DiziboxPlugin
from plugins.dizipal import DizipalPlugin
from plugins.hdf import HDFPlugin
from plugins.universal import UniversalFilmPlugin

DIZIBOX_HOST_RE = re.compile(r'^(?:www\.)?dizibox\d*\.[a-z]{2,10}$', re.IGNORECASE)
DIZIPAL_HOST_RE = re.compile(r'^(?:www\.)?dizipal\d*\.[a-z]{2,10}$', re.IGNORECASE)
HDF_HOST_RE = re.compile(r'^(?:www\.)?hdfilmcehennemi\d*\.[a-z]{2,10}$', re.IGNORECASE)


class DiziboxEngine:
    def __init__(self, socketio=None):
        self.socketio = socketio
        self.plugins = {
            'dizibox': DiziboxPlugin(socketio),
            'dizipal': DizipalPlugin(socketio),
            'hdfilmcehennemi': HDFPlugin(socketio),
            'universal': UniversalFilmPlugin(socketio),
        }

    def get_plugin(self, url):
        if not url:
            return None
        try:
            hostname = (urlparse(url).hostname or '').lower()
        except Exception:
            return None

        if DIZIBOX_HOST_RE.match(hostname) or hostname.startswith('dizibox.'):
            return self.plugins['dizibox']
        if DIZIPAL_HOST_RE.match(hostname) or hostname.startswith('dizipal.'):
            return self.plugins['dizipal']
        if HDF_HOST_RE.match(hostname) or hostname.startswith('hdfilmcehennemi'):
            return self.plugins['hdfilmcehennemi']

        allowed, _ = Config.is_allowed_url(url)
        if allowed:
            return self.plugins['universal']
        return None

    def get_season_links(self, url):
        plugin = self.get_plugin(url)
        if plugin and hasattr(plugin, 'get_season_links'):
            return plugin.get_season_links(url)
        return [url]

    def get_episode_info(self, url):
        plugin = self.get_plugin(url)
        if plugin:
            return plugin.get_info(url)
        return None

    def download_episode(self, info, download_id):
        url = info.get('url', '')
        plugin = self.get_plugin(url)
        if plugin:
            return plugin.download(info, download_id)
        return False
