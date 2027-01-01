import hmac
import os
import shutil
import subprocess
import sys
import time
import uuid

from flask import Blueprint, jsonify, request

from config import Config
from plugins.base_crawler import SiteBlockedError
from services.library_service import get_library_data

api_bp = Blueprint('api', __name__)


def init_api_routes(download_service, engine):

    @api_bp.route('/sources')
    def get_sources():
        sources = [
            {
                'id': s['id'],
                'name': s['name'],
                'url': s['url'],
                'mirrors': s.get('mirrors', []),
                'host_pattern': s['host_pattern'],
                'category': s['category'],
                'badge': s['badge'],
            }
            for s in Config.SOURCES
        ]
        return jsonify({'sources': sources})

    @api_bp.route('/library')
    def get_library():
        result = get_library_data()
        return jsonify(result)

    @api_bp.route('/queue')
    def get_queue():
        return jsonify({'downloads': download_service.get_queue_items()})

    @api_bp.route('/queue/errors', methods=['DELETE'])
    def clear_queue_errors():
        return jsonify(download_service.clear_errors())

    @api_bp.route('/queue/<dl_id>', methods=['DELETE'])
    def remove_queue_item(dl_id):
        result, status = download_service.remove_item(dl_id)
        return jsonify(result), status

    @api_bp.route('/add_download', methods=['POST'])
    def add_download():
        data = request.get_json(silent=True) or {}
        url = (data.get('url') or '').strip()
        mode = data.get('mode', 'single')
        req_target = (data.get('target') or '').strip().lower()

        if Config.DRIVE_UPLOAD_ENABLED:
            target = 'drive' if Config.HEADLESS else ('local' if req_target == 'local' else 'drive')
        else:
            target = 'local'

        allowed, reason = Config.is_allowed_url(url)
        if not allowed:
            status_code = 400 if reason in ('URL gereklidir', 'URL çok uzun', 'Geçersiz URL formatı') else 403
            return jsonify({'error': reason}), status_code

        info_list = []
        if mode == 'season':
            try:
                links = engine.get_season_links(url)
                if not links:
                    return jsonify({'error': 'Sezon linkleri bulunamadı'}), 404
                seen = set()
                for link in links:
                    if link in seen:
                        continue
                    seen.add(link)
                    try:
                        info = engine.get_episode_info(link)
                        if info:
                            info_list.append(info)
                    except SiteBlockedError:
                        raise
                    except Exception:
                        continue
                if not info_list:
                    return jsonify({'error': 'Sezon bölümlerinin bilgisi alınamadı'}), 404
            except SiteBlockedError as e:
                return jsonify({'error': str(e)}), 503
            except Exception as e:
                return jsonify({'error': str(e)}), 500
        else:
            try:
                info = engine.get_episode_info(url)
                if info:
                    info_list.append(info)
                else:
                    return jsonify({'error': 'Bölüm bilgisi alınamadı'}), 404
            except SiteBlockedError as e:
                return jsonify({'error': str(e)}), 503
            except Exception as e:
                return jsonify({'error': str(e)}), 500

        new_downloads = []
        for info in info_list:
            if not info:
                continue
            info['target'] = target
            info['skip_upload'] = (target != 'drive')
            download_id = str(uuid.uuid4())
            download_item = {
                'id': download_id,
                'info': info,
                'status': 'pending',
                'added_at': time.time(),
            }
            new_downloads.append(download_item)
            download_service.add_to_queue(download_item)

        return jsonify({'downloads': new_downloads})

    @api_bp.route('/config_info')
    def config_info():
        return jsonify({
            'headless': Config.HEADLESS,
            'drive_upload': Config.DRIVE_UPLOAD_ENABLED,
            'auth_enabled': bool(Config.AUTH_PASSWORD),
            'rclone_remote': Config.RCLONE_REMOTE if Config.DRIVE_UPLOAD_ENABLED else '',
        })

    @api_bp.route('/watch_vlc', methods=['POST'])
    def watch_vlc():
        if Config.HEADLESS:
            return jsonify({'error': 'Bu özellik yalnızca yerel masaüstü kurulumunda kullanılabilir.'}), 400
        data = request.get_json(silent=True) or {}
        path = data.get('path')

        if not path:
            return jsonify({'error': 'Yol belirtilmedi'}), 400

        if not Config.is_path_allowed(path):
            return jsonify({'error': 'Yetkisiz yol erişimi'}), 403

        abs_path = os.path.realpath(path)
        if not os.path.isfile(abs_path):
            return jsonify({'error': 'Dosya bulunamadı'}), 404

        vlc_executable = shutil.which('vlc') or shutil.which('vlc.exe')
        if not vlc_executable:
            return jsonify({'error': 'VLC oynatıcı sistemde bulunamadı.'}), 500

        try:
            subprocess.Popen([vlc_executable, abs_path])
            return jsonify({'success': True})
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @api_bp.route('/open_downloads', methods=['POST'])
    def open_downloads():
        if Config.HEADLESS:
            return jsonify({'error': 'Bu özellik yalnızca yerel masaüstü kurulumunda kullanılabilir.'}), 400
        try:
            data = request.get_json(silent=True) or {}
            req_path = (data.get('path') or '').strip()

            if req_path == 'Filmler':
                downloads_path = os.path.realpath(Config.MOVIES_DIR)
            elif not req_path:
                downloads_path = os.path.realpath(Config.SERIES_DIR)
            elif Config.is_path_allowed(req_path) and os.path.isdir(os.path.realpath(req_path)):
                downloads_path = os.path.realpath(req_path)
            else:
                downloads_path = os.path.realpath(Config.BASE_DOWNLOADS)

            if not os.path.exists(downloads_path):
                os.makedirs(downloads_path, exist_ok=True)

            if sys.platform == 'win32':
                os.startfile(downloads_path)
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', downloads_path])
            else:
                subprocess.Popen(['xdg-open', downloads_path])
            return jsonify({'success': True})
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    @api_bp.route('/sync/queue', methods=['POST'])
    def sync_queue():
        token = request.headers.get('X-Sync-Token', '')
        if not Config.SYNC_TOKEN or not hmac.compare_digest(token, Config.SYNC_TOKEN):
            return jsonify({'error': 'Yetkisiz senkronizasyon isteği'}), 401

        payload = request.get_json(silent=True) or {}
        action = payload.get('action')
        if action == 'snapshot':
            items = payload.get('items') or []
            if isinstance(items, list):
                download_service.apply_remote_snapshot(items)
        elif action == 'upsert':
            item = payload.get('item')
            if isinstance(item, dict):
                download_service.apply_remote_upsert(item)
        elif action == 'progress':
            data = payload.get('data')
            if isinstance(data, dict):
                download_service.apply_remote_progress(data)
        else:
            return jsonify({'error': 'Geçersiz senkronizasyon eylemi'}), 400

        return jsonify({'ok': True})

    return api_bp
