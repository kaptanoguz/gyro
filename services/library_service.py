import logging
import os
import re
from urllib.parse import quote

from config import Config
from .db_service import db_service

VIDEO_EXTS = ('.mp4', '.mkv', '.webm', '.m4v')


def _natural_key(text: str):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r'(\d+)', text)]


def _video_file_url(path: str) -> str:
    return f"/video_file?path={quote(path, safe='')}"


def _is_video_file(name: str) -> bool:
    return name.lower().endswith(VIDEO_EXTS)


def get_library_data():
    result = {'series': [], 'movies': []}
    history = db_service.get_history()

    # 1. Scan Movies
    movies_dir = Config.LIBRARY_MOVIES_DIR
    if os.path.exists(movies_dir):
        try:
            movie_items = sorted(os.listdir(movies_dir), key=_natural_key)
            for item in movie_items:
                full_path = os.path.join(movies_dir, item)

                movie_file = None
                movie_name = ''
                movie_root_path = ''

                try:
                    if os.path.isfile(full_path) and _is_video_file(item):
                        movie_file = item
                        movie_name = os.path.splitext(item)[0]
                        movie_root_path = movies_dir
                    elif os.path.isdir(full_path):
                        movie_name = item
                        movie_root_path = full_path
                        for f in sorted(os.listdir(full_path), key=_natural_key):
                            if _is_video_file(f):
                                movie_file = f
                                break
                except OSError:
                    continue

                if movie_file:
                    poster_url = None
                    poster_in_folder = os.path.join(movie_root_path, 'poster.jpg')
                    poster_next_to_file = os.path.join(movies_dir, f'{movie_name}.jpg')
                    if os.path.isfile(poster_in_folder):
                        poster_url = _video_file_url(poster_in_folder)
                    elif os.path.isfile(poster_next_to_file):
                        poster_url = _video_file_url(poster_next_to_file)

                    source = 'HDFilmCehennemi'
                    movie_name_lower = movie_name.lower()
                    for h in history:
                        info = h.get('info') or {}
                        title = (info.get('title') or '').lower()
                        if title and (title.startswith(movie_name_lower) or movie_name_lower in title):
                            source = info.get('source', 'HDFilmCehennemi')
                            break

                    movie_file_path = os.path.join(movie_root_path, movie_file)
                    result['movies'].append({
                        'name': movie_name,
                        'poster': poster_url,
                        'source': source,
                        'path': movie_file_path,
                        'folder_path': movie_root_path,
                        'url': _video_file_url(movie_file_path),
                    })
        except OSError as e:
            logging.error(f"Error reading movies directory: {e}")

    # 2. Scan Series (supports flat Show/*.mp4 and nested Show/Season N/*.mp4|*.mkv)
    series_dir = Config.LIBRARY_SERIES_DIR
    if os.path.exists(series_dir):
        try:
            movies_real = os.path.realpath(movies_dir)
            series_items = sorted(os.listdir(series_dir), key=_natural_key)
            for item in series_items:
                full_path = os.path.join(series_dir, item)
                try:
                    if os.path.realpath(full_path) == movies_real or item == 'Filmler':
                        continue
                    if not os.path.isdir(full_path):
                        continue
                except OSError:
                    continue

                episodes = []
                poster_url = None
                poster_path = os.path.join(full_path, 'poster.jpg')
                if os.path.isfile(poster_path):
                    poster_url = _video_file_url(poster_path)

                source = 'Dizibox'
                item_lower = item.lower()
                for h in history:
                    info = h.get('info') or {}
                    show = (info.get('show') or '').lower()
                    title = (info.get('title') or '').lower()
                    if (show and (item_lower.startswith(show) or show in item_lower)) or (
                        title and title.startswith(item_lower)
                    ):
                        source = info.get('source', 'Dizibox')
                        break

                try:
                    entries = sorted(os.listdir(full_path), key=_natural_key)
                except OSError:
                    continue

                for entry in entries:
                    entry_path = os.path.join(full_path, entry)
                    try:
                        if os.path.isfile(entry_path) and _is_video_file(entry):
                            episodes.append({
                                'name': os.path.splitext(entry)[0],
                                'path': entry_path,
                                'url': _video_file_url(entry_path),
                            })
                        elif os.path.isdir(entry_path):
                            for sub_file in sorted(os.listdir(entry_path), key=_natural_key):
                                sub_path = os.path.join(entry_path, sub_file)
                                if os.path.isfile(sub_path) and _is_video_file(sub_file):
                                    ep_stem = os.path.splitext(sub_file)[0]
                                    episodes.append({
                                        'name': f'{entry} / {ep_stem}',
                                        'path': sub_path,
                                        'url': _video_file_url(sub_path),
                                    })
                    except OSError:
                        continue

                if episodes:
                    result['series'].append({
                        'name': item,
                        'poster': poster_url,
                        'source': source,
                        'folder_path': full_path,
                        'episodes': episodes,
                    })
        except OSError as e:
            logging.error(f"Error reading series directory: {e}")

    return result
