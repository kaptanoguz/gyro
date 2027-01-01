import logging
import os
import threading
from .db_service import db_service
from .drive_service import drive_service
from .sync_service import remote_sync


class DownloadService:
    def __init__(self, engine, socketio):
        self.engine = engine
        self.socketio = socketio
        self.queue = []
        self.items = {}
        self.queue_lock = threading.Lock()
        self.is_running = False

        # Load recent history (mark stale local interrupted downloads as error)
        for h in db_service.get_history()[-30:]:
            item = dict(h)
            if item.get('status') in ('pending', 'downloading') and item.get('origin') != 'PC':
                item['status'] = 'error'
                item['error'] = item.get('error') or 'Önceki oturumda yarıda kesildi.'
            self.items[item['id']] = item

        if remote_sync.is_enabled() and self.items:
            remote_sync.sync_snapshot(list(self.items.values())[-30:])

    def get_queue_items(self):
        with self.queue_lock:
            return list(self.items.values())[-30:]

    def add_to_queue(self, download_item):
        with self.queue_lock:
            self.queue.append(download_item)
            self.items[download_item['id']] = download_item
        db_service.add_history(download_item)
        if remote_sync.is_enabled():
            remote_sync.sync_item(download_item)
        self.start_worker()

    def remove_item(self, item_id):
        """Remove a finished/pending item from the queue and history."""
        with self.queue_lock:
            item = self.items.get(item_id)
            if not item:
                return {'ok': False, 'error': 'Kuyrukta bu indirme bulunamadı.'}, 404
            if item.get('status') == 'downloading':
                return {
                    'ok': False,
                    'error': 'Aktif indirme kaldırılamaz. Lütfen bitmesini bekleyin.',
                }, 409
            self.queue[:] = [x for x in self.queue if x.get('id') != item_id]
            self.items.pop(item_id, None)

        db_service.delete_history(item_id)
        if remote_sync.is_enabled():
            remote_sync.sync_snapshot(list(self.items.values())[-30:])
        if self.socketio:
            self.socketio.emit('queue_item_removed', {'id': item_id}, namespace='/')
        return {'ok': True, 'id': item_id}, 200

    def clear_errors(self):
        """Remove all failed items (never active downloads)."""
        removed_ids = []
        with self.queue_lock:
            for item_id, item in list(self.items.items()):
                if item.get('status') == 'error':
                    self.queue[:] = [x for x in self.queue if x.get('id') != item_id]
                    self.items.pop(item_id, None)
                    removed_ids.append(item_id)

        if removed_ids:
            db_service.delete_history_ids(removed_ids)
            if remote_sync.is_enabled():
                remote_sync.sync_snapshot(list(self.items.values())[-30:])
            if self.socketio:
                for item_id in removed_ids:
                    self.socketio.emit(
                        'queue_item_removed', {'id': item_id}, namespace='/'
                    )
        return {'ok': True, 'removed': len(removed_ids), 'ids': removed_ids}

    def apply_remote_snapshot(self, items: list[dict]):
        for raw_item in items:
            if isinstance(raw_item, dict) and raw_item.get('id'):
                self.apply_remote_upsert(raw_item)

    def apply_remote_upsert(self, item: dict):
        dl_id = item.get('id')
        if not dl_id:
            return
        with self.queue_lock:
            is_new = dl_id not in self.items
            existing = self.items.get(dl_id, {})
            merged = dict(existing)
            merged.update(item)
            if merged.get('status') != 'downloading':
                merged.pop('last_progress', None)
            self.items[dl_id] = merged
        db_service.upsert_history(merged)
        if self.socketio:
            if is_new:
                self.socketio.emit('queue_item_added', merged, namespace='/')
            self.socketio.emit(
                'queue_update',
                {
                    'id': dl_id,
                    'status': merged.get('status', 'pending'),
                    'error': merged.get('error', ''),
                    'item': merged,
                },
                namespace='/',
            )

    def apply_remote_progress(self, data: dict):
        dl_id = data.get('id') if isinstance(data, dict) else None
        if not dl_id:
            return
        with self.queue_lock:
            if dl_id in self.items:
                self.items[dl_id]['last_progress'] = dict(data)
        if self.socketio:
            self.socketio.emit('download_progress', data, namespace='/')

    def worker(self):
        while True:
            item = None
            with self.queue_lock:
                if self.queue:
                    item = self.queue.pop(0)
                else:
                    self.is_running = False
                    break

            if not item:
                break

            self.socketio.sleep(0.5)
            item['status'] = 'downloading'
            item.pop('error', None)
            self.socketio.emit(
                'queue_update',
                {'id': item['id'], 'status': 'downloading', 'item': item},
                namespace='/',
            )
            if remote_sync.is_enabled():
                remote_sync.sync_item(item)

            error_msg = None
            plugin = self.engine.get_plugin(item['info'].get('url', ''))
            try:
                success = self.engine.download_episode(item['info'], item['id'])
                if not success:
                    error_msg = (
                        getattr(plugin, 'last_error', None)
                        or 'İndirme başarısız oldu.'
                    )
            except Exception as e:
                logging.error(f"Download failed for {item['id']}: {e}")
                success = False
                error_msg = str(e)

            if success and drive_service.is_enabled() and not item['info'].get('skip_upload'):
                local_file = item['info'].get('output_path')
                drive_rel_path = item['info'].get('drive_rel_path')
                if local_file and drive_rel_path and os.path.isfile(local_file):
                    def status_cb(msg, _item_id=item['id']):
                        payload = {'id': _item_id, 'status': 'info', 'message': msg}
                        self.socketio.emit(
                            'download_progress',
                            payload,
                            namespace='/',
                        )
                        if remote_sync.is_enabled():
                            remote_sync.sync_progress(payload)

                    try:
                        drive_service.upload_file(local_file, drive_rel_path, status_cb=status_cb)
                    except Exception as e:
                        logging.error(f"Drive upload failed for {item['id']}: {e}")
                        success = False
                        error_msg = str(e)

            item['status'] = 'completed' if success else 'error'
            if error_msg and not success:
                item['error'] = error_msg

            self.socketio.emit(
                'queue_update',
                {
                    'id': item['id'],
                    'status': item['status'],
                    'error': item.get('error', ''),
                    'item': item,
                },
                namespace='/',
            )
            if remote_sync.is_enabled():
                remote_sync.sync_item(item)

            db_service.update_history_status(
                item['id'], item['status'], error=item.get('error')
            )
            self.socketio.sleep(1)

    def start_worker(self):
        with self.queue_lock:
            if not self.is_running:
                self.is_running = True
                self.socketio.start_background_task(self.worker)
