import logging
import os
import shutil
import subprocess
import threading
import requests
from config import Config

VIDEO_EXTS = ('.mp4', '.mkv', '.webm', '.m4v')


class DriveService:
    def __init__(self):
        self._rescan_lock = threading.Lock()
        self._rescan_timer = None

    @staticmethod
    def is_enabled() -> bool:
        return bool(Config.DRIVE_UPLOAD_ENABLED)

    @staticmethod
    def exists_in_library(drive_rel_path: str) -> bool:
        if not drive_rel_path:
            return False
        norm = drive_rel_path.lstrip('/')
        if norm.startswith('Diziler/'):
            if os.path.realpath(Config.LIBRARY_SERIES_DIR) == os.path.realpath(Config.SERIES_DIR):
                return False
            rel = norm[len('Diziler/'):]
            candidate = os.path.join(Config.LIBRARY_SERIES_DIR, rel)
            return os.path.isfile(candidate) and os.path.getsize(candidate) > 0
        if norm.startswith('Filmler/'):
            if os.path.realpath(Config.LIBRARY_MOVIES_DIR) == os.path.realpath(Config.MOVIES_DIR):
                return False
            rel = norm[len('Filmler/'):]
            candidate = os.path.join(Config.LIBRARY_MOVIES_DIR, rel)
            return os.path.isfile(candidate) and os.path.getsize(candidate) > 0
        return False

    def _build_rclone_cmd(self, local_path: str, drive_rel_path: str) -> list[str]:
        rclone_bin = shutil.which('rclone')
        if not rclone_bin:
            raise RuntimeError('rclone sistemde bulunamadı.')

        subcmd = 'moveto' if Config.DRIVE_DELETE_LOCAL else 'copyto'
        remote_target = f"{Config.RCLONE_REMOTE}/{drive_rel_path.lstrip('/')}"
        cmd = [
            rclone_bin,
            subcmd,
            local_path,
            remote_target,
            '--drive-chunk-size', '64M',
            '--drive-pacer-min-sleep', '10ms',
            '--retries', '3',
            '--low-level-retries', '10',
            '--stats', '2s',
            '--stats-one-line',
        ]
        if Config.RCLONE_CONFIG:
            cmd.extend(['--config', Config.RCLONE_CONFIG])
        return cmd

    @staticmethod
    def _cleanup_staging_dirs(local_path: str):
        stop_roots = {
            os.path.realpath(p)
            for p in (Config.BASE_DOWNLOADS, Config.SERIES_DIR, Config.MOVIES_DIR)
            if p
        }
        cur = os.path.realpath(os.path.dirname(local_path))
        while cur and cur not in stop_roots:
            try:
                entries = os.listdir(cur)
                has_video = any(e.lower().endswith(VIDEO_EXTS) for e in entries)
                if not has_video and 'poster.jpg' in entries and len(entries) == 1:
                    os.remove(os.path.join(cur, 'poster.jpg'))
                    entries = os.listdir(cur)
                if not entries:
                    os.rmdir(cur)
                    cur = os.path.dirname(cur)
                else:
                    break
            except OSError:
                break

    def upload_file(self, local_path: str, drive_rel_path: str, status_cb=None) -> bool:
        if not os.path.isfile(local_path) or os.path.getsize(local_path) == 0:
            raise RuntimeError('Yüklenecek yerel video dosyası bulunamadı.')

        cmd = self._build_rclone_cmd(local_path, drive_rel_path)
        if status_cb:
            status_cb("Google Drive'a yükleniyor...")
        logging.info(f"Starting rclone upload -> {drive_rel_path}")

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        last_line = ''
        if proc.stdout is not None:
            for line in proc.stdout:
                cleaned = line.strip()
                if not cleaned:
                    continue
                last_line = cleaned
                if '%' in cleaned and status_cb:
                    status_cb(f"Google Drive'a yükleniyor: {cleaned}")
        returncode = proc.wait()

        if returncode != 0:
            raise RuntimeError(
                f"Google Drive yükleme hatası (kod {returncode}): {last_line}"
            )

        if Config.DRIVE_DELETE_LOCAL:
            self._cleanup_staging_dirs(local_path)

        if status_cb:
            status_cb("Google Drive'a yüklendi! Lumbuz taraması tetikleniyor...")
        self.trigger_lumbuz_scan()
        return True

    @staticmethod
    def _run_scan_once():
        if Config.LUMBUZ_SCAN_URL:
            try:
                requests.post(Config.LUMBUZ_SCAN_URL, timeout=15)
                logging.info(f"Triggered Lumbuz scan via {Config.LUMBUZ_SCAN_URL}")
            except Exception as e:
                logging.warning(f"Lumbuz scan HTTP failed: {e}")
        elif Config.LUMBUZ_SCAN_SSH_HOST:
            try:
                subprocess.run(
                    [
                        'ssh',
                        '-o', 'BatchMode=yes',
                        '-o', 'ConnectTimeout=5',
                        Config.LUMBUZ_SCAN_SSH_HOST,
                        'curl -s -X POST http://127.0.0.1:5000/api/scan',
                    ],
                    timeout=20,
                    capture_output=True,
                    text=True,
                )
                logging.info(
                    f"Triggered Lumbuz scan via SSH ({Config.LUMBUZ_SCAN_SSH_HOST})"
                )
            except Exception as e:
                logging.warning(f"Lumbuz scan SSH failed: {e}")

    def trigger_lumbuz_scan(self):
        if not (Config.LUMBUZ_SCAN_URL or Config.LUMBUZ_SCAN_SSH_HOST):
            return

        threading.Thread(target=self._run_scan_once, daemon=True).start()

        delay = max(1, int(Config.LUMBUZ_RESCAN_DELAY or 70))
        with self._rescan_lock:
            if self._rescan_timer is not None:
                self._rescan_timer.cancel()
            timer = threading.Timer(delay, self._run_scan_once)
            timer.daemon = True
            timer.start()
            self._rescan_timer = timer


drive_service = DriveService()
