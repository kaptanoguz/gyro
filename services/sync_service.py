from concurrent.futures import ThreadPoolExecutor
import copy
import logging
import threading
import time
import requests

from config import Config


class RemoteSyncService:
    def __init__(self):
        self._lock = threading.Lock()
        self._last_progress_ts = {}
        self._tracked_ids = set()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='gyro-sync')

    @staticmethod
    def is_enabled() -> bool:
        return bool(Config.REMOTE_SYNC_URL and Config.SYNC_TOKEN)

    @staticmethod
    def _should_sync_item(item: dict) -> bool:
        if not isinstance(item, dict) or not item.get('id'):
            return False
        info = item.get('info') or {}
        return info.get('target', 'drive') == 'drive'

    @staticmethod
    def _prepare_remote_item(item: dict) -> dict:
        cloned = copy.deepcopy(item)
        cloned['origin'] = cloned.get('origin') or 'PC'
        return cloned

    def _post_sync(self, payload: dict):
        if not self.is_enabled():
            return
        url = f'{Config.REMOTE_SYNC_URL}/api/sync/queue'
        headers = {'X-Sync-Token': Config.SYNC_TOKEN}
        try:
            requests.post(url, json=payload, headers=headers, timeout=5)
        except Exception as e:
            logging.debug(f'Remote queue sync error: {e}')

    def _submit(self, payload: dict):
        if not self.is_enabled():
            return
        try:
            self._executor.submit(self._post_sync, payload)
        except Exception as e:
            logging.debug(f'Remote sync submit skipped: {e}')

    def track_item(self, item: dict):
        if self._should_sync_item(item):
            with self._lock:
                self._tracked_ids.add(item['id'])

    def sync_snapshot(self, items: list[dict], blocking: bool = False):
        if not self.is_enabled():
            return
        filtered = []
        with self._lock:
            for item in items:
                if self._should_sync_item(item):
                    self._tracked_ids.add(item['id'])
                    filtered.append(self._prepare_remote_item(item))

        if not filtered:
            return
        payload = {'action': 'snapshot', 'items': filtered[-30:]}
        if blocking:
            self._post_sync(payload)
        else:
            self._submit(payload)

    def sync_item(self, item: dict):
        if not self.is_enabled() or not self._should_sync_item(item):
            return
        self.track_item(item)
        self._submit({
            'action': 'upsert',
            'item': self._prepare_remote_item(item),
        })

    def sync_progress(self, data: dict):
        if not self.is_enabled() or not isinstance(data, dict):
            return
        dl_id = data.get('id')
        if not dl_id:
            return

        status = data.get('status')
        now = time.monotonic()
        with self._lock:
            if dl_id not in self._tracked_ids:
                return
            if status == 'downloading':
                last = self._last_progress_ts.get(dl_id, 0.0)
                if now - last < 1.5:
                    return
                self._last_progress_ts[dl_id] = now

        self._submit({'action': 'progress', 'data': dict(data)})


remote_sync = RemoteSyncService()
