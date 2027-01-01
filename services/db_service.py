import json
import logging
import os
import tempfile
import threading
from config import Config


class DBService:
    def __init__(self):
        self.db_file = Config.DB_FILE
        self.lock = threading.Lock()
        self.db = self._load_db()

    def _load_db(self):
        if os.path.exists(self.db_file):
            try:
                with open(self.db_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        data.setdefault('downloads', [])
                        data.setdefault('history', [])
                        return data
            except Exception as e:
                logging.error(f"Error loading DB: {e}")
        return {'downloads': [], 'history': []}

    def save_db(self):
        with self.lock:
            try:
                db_dir = os.path.dirname(os.path.abspath(self.db_file))
                os.makedirs(db_dir, exist_ok=True)
                fd, temp_path = tempfile.mkstemp(dir=db_dir)
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump(self.db, f, indent=4, ensure_ascii=False)
                os.replace(temp_path, self.db_file)
            except Exception as e:
                logging.error(f"Save DB error: {e}")

    def get_history(self):
        with self.lock:
            return list(self.db['history'])

    def add_history(self, item):
        with self.lock:
            self.db['history'].append(item)
        self.save_db()

    def update_history_status(self, item_id, status, error=None):
        with self.lock:
            for h in self.db['history']:
                if h.get('id') == item_id:
                    h['status'] = status
                    if error is not None:
                        h['error'] = error
                    elif status == 'completed' and 'error' in h:
                        h.pop('error', None)
        self.save_db()

    def upsert_history(self, item):
        item_id = item.get('id')
        if not item_id:
            return
        with self.lock:
            for idx, h in enumerate(self.db['history']):
                if h.get('id') == item_id:
                    self.db['history'][idx] = item
                    break
            else:
                self.db['history'].append(item)
        self.save_db()

    def delete_history(self, item_id):
        with self.lock:
            before = len(self.db['history'])
            self.db['history'] = [
                h for h in self.db['history'] if h.get('id') != item_id
            ]
            changed = len(self.db['history']) != before
        if changed:
            self.save_db()
            return True
        return False

    def delete_history_ids(self, item_ids):
        ids = {i for i in item_ids if i}
        if not ids:
            return 0
        with self.lock:
            before = len(self.db['history'])
            self.db['history'] = [
                h for h in self.db['history'] if h.get('id') not in ids
            ]
            removed = before - len(self.db['history'])
        if removed:
            self.save_db()
        return removed


db_service = DBService()
