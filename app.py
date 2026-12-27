import hashlib
import hmac
import logging
import os
import time

from flask import Flask, jsonify, make_response, redirect, render_template, request, send_from_directory
from flask_socketio import SocketIO
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from downloader_engine import DiziboxEngine
from routes.api import init_api_routes
from routes.views import views_bp
from services.download_service import DownloadService

# Loglama Konfigürasyonu (Console ve Dosya)
log_dir = os.path.dirname(os.path.abspath(Config.LOG_FILE))
if log_dir:
    os.makedirs(log_dir, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    filename=Config.LOG_FILE,
)
console = logging.StreamHandler()
console.setLevel(logging.INFO)
logging.getLogger('').addHandler(console)

app = Flask(__name__)
app.config.from_object(Config)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# CORS güvenliği (threading async_mode Python 3.10/3.12 uyumlu)
allowed_origins = [
    origin.strip()
    for origin in Config.ALLOWED_ORIGINS.split(',')
    if origin.strip()
]
socketio = SocketIO(
    app,
    cors_allowed_origins=allowed_origins,
    async_mode='threading',
)

for directory in (Config.BASE_DOWNLOADS, Config.SERIES_DIR, Config.MOVIES_DIR):
    os.makedirs(directory, exist_ok=True)

COOKIE_NAME = 'gyro_sess'
LOGIN_FAILS = {}  # ip -> [count, blocked_until]


def _secret_bytes() -> bytes:
    return str(Config.SECRET_KEY).encode('utf-8')


def _sign_session() -> str:
    exp = str(int(time.time()) + 7 * 86400)
    sig = hmac.new(_secret_bytes(), exp.encode('utf-8'), hashlib.sha256).hexdigest()
    return f'{exp}.{sig}'


def is_authed() -> bool:
    if not Config.AUTH_PASSWORD:
        return True
    tok = request.cookies.get(COOKIE_NAME, '')
    if '.' not in tok:
        return False
    exp, sig = tok.split('.', 1)
    if not exp.isdigit() or int(exp) < time.time():
        return False
    good = hmac.new(_secret_bytes(), exp.encode('utf-8'), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, good)


@app.before_request
def require_auth():
    if not Config.AUTH_PASSWORD:
        return None
    path = request.path or '/'
    if path in ('/login', '/api/login', '/api/logout', '/api/health', '/favicon.ico') or path.startswith('/static/'):
        return None
    if path == '/api/sync/queue':
        token = request.headers.get('X-Sync-Token', '')
        if Config.SYNC_TOKEN and hmac.compare_digest(token, Config.SYNC_TOKEN):
            return None
        return jsonify({'error': 'Yetkisiz senkronizasyon isteği'}), 401
    if is_authed():
        return None
    if path.startswith('/api/') or path == '/video_file':
        return jsonify({'error': 'Oturum gerekli'}), 401
    return redirect('/login')


@socketio.on('connect')
def on_socket_connect():
    if not is_authed():
        return False


@app.route('/login')
def login_page():
    if is_authed():
        return redirect('/')
    return render_template('login.html')


@app.route('/api/health')
def health():
    return jsonify({
        'ok': True,
        'drive_upload': Config.DRIVE_UPLOAD_ENABLED,
        'auth_enabled': bool(Config.AUTH_PASSWORD),
        'headless': Config.HEADLESS,
    })


@app.route('/api/login', methods=['POST'])
def api_login():
    ip = request.headers.get('CF-Connecting-IP') or request.remote_addr or 'local'
    st = LOGIN_FAILS.get(ip, [0, 0])
    now = time.time()
    if st[1] > now:
        return jsonify({'error': f'Çok fazla hatalı deneme. {int(st[1] - now)} sn bekleyin.'}), 429

    pw = ((request.get_json(force=True, silent=True) or {}).get('password') or '').strip()
    expected = Config.AUTH_PASSWORD
    if expected and not hmac.compare_digest(pw, expected):
        st[0] += 1
        if st[0] >= 5:
            st[1] = now + 30
        LOGIN_FAILS[ip] = st
        return jsonify({'error': 'Parola hatalı'}), 401

    LOGIN_FAILS.pop(ip, None)
    resp = make_response(jsonify({'ok': True}))
    is_https = request.headers.get('X-Forwarded-Proto', '').lower() == 'https' or request.is_secure
    resp.set_cookie(
        COOKIE_NAME,
        _sign_session(),
        httponly=True,
        samesite='Strict',
        secure=is_https,
        max_age=7 * 86400,
    )
    return resp


@app.route('/api/logout', methods=['POST'])
def api_logout():
    resp = make_response(jsonify({'ok': True}))
    resp.delete_cookie(COOKIE_NAME)
    return resp


# Servisler
engine = DiziboxEngine(socketio=socketio)
download_service = DownloadService(engine=engine, socketio=socketio)

# Rotaları Kayıt Et
app.register_blueprint(views_bp)
api_bp = init_api_routes(download_service, engine)
app.register_blueprint(api_bp, url_prefix='/api')


@app.route('/favicon.ico')
def favicon():
    return send_from_directory(
        os.path.join(app.root_path, 'static'),
        'favicon.png',
        mimetype='image/png',
    )


@app.route('/video_file')
def video_file():
    target_path = request.args.get('path')
    if not target_path:
        return 'Path required', 400

    if not Config.is_path_allowed(target_path):
        return 'Unauthorized', 403

    abs_path = os.path.realpath(target_path)
    if not os.path.isfile(abs_path):
        return 'Not Found', 404

    directory = os.path.dirname(abs_path)
    filename = os.path.basename(abs_path)
    return send_from_directory(directory, filename)


if __name__ == '__main__':
    logging.info(f"Starting Gyro on {Config.HOST}:{Config.PORT}")
    socketio.run(
        app,
        host=Config.HOST,
        port=Config.PORT,
        debug=False,
        allow_unsafe_werkzeug=True,
    )
