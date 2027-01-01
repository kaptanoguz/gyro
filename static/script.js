const socket = io();

// ---------------------------
// AUTH & CONFIG STATUS
// ---------------------------
let serverDriveUploadEnabled = false;
let serverHeadless = false;

const targetToggleWrap = document.getElementById('target-toggle-wrap');
const targetToggle = document.getElementById('target-toggle');
const labelLocal = document.getElementById('label-local');
const labelDrive = document.getElementById('label-drive');

function updateTargetLabels() {
    if (!targetToggle || !labelLocal || !labelDrive) return;
    if (targetToggle.checked) {
        labelLocal.classList.remove('active');
        labelDrive.classList.add('active');
    } else {
        labelDrive.classList.remove('active');
        labelLocal.classList.add('active');
    }
}

if (targetToggle) {
    targetToggle.addEventListener('change', () => {
        updateTargetLabels();
        try {
            localStorage.setItem('gyro_target', targetToggle.checked ? 'drive' : 'local');
        } catch {}
    });
}

async function initAppStatus() {
    try {
        const res = await fetch('/api/config_info');
        if (res.status === 401) {
            window.location.href = '/login';
            return;
        }
        if (!res.ok) return;
        const cfg = await res.json();
        serverDriveUploadEnabled = Boolean(cfg.drive_upload);
        serverHeadless = Boolean(cfg.headless);

        const drivePill = document.getElementById('drive-status-pill');
        if (drivePill && cfg.drive_upload) {
            drivePill.style.display = 'flex';
        }

        if (targetToggleWrap && cfg.drive_upload && !cfg.headless) {
            targetToggleWrap.style.display = 'flex';
            let saved = 'drive';
            try {
                saved = localStorage.getItem('gyro_target') || localStorage.getItem('cipherdrop_target') || 'drive';
            } catch {}
            targetToggle.checked = (saved !== 'local');
            updateTargetLabels();
        }

        const logoutBtn = document.getElementById('btn-logout');
        if (logoutBtn && cfg.auth_enabled) {
            logoutBtn.style.display = 'flex';
            logoutBtn.onclick = async () => {
                await fetch('/api/logout', { method: 'POST' });
                window.location.href = '/login';
            };
        }

        if (cfg.headless) {
            document.querySelectorAll('.btn-open-folder').forEach(b => {
                b.style.display = 'none';
            });
        }
    } catch (err) {
        console.error('Config info error:', err);
    }
}
initAppStatus();

// ---------------------------
// HELPERS
// ---------------------------
function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

let supportedHostPatterns = [
    /^(www\.)?(dizibox|dizipal|hdfilmcehennemi|hdcehennemi|filmmakinesi|filmdozu|hdfilmdiziizle|hdfilmkedisi|filmlerizlesene|bicaps|venusfilmizle|filmmodu|filmizyon|hdfullonlinefilmizle|hdfilmhome|yenifilmlerizle|buzfilmizle|fullhdfilmizlesene|fullhdfilm)\d*\.[a-z]{2,10}$/i
];

function isSupportedUrl(val) {
    try {
        const parsed = new URL(val);
        if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
            return false;
        }
        return supportedHostPatterns.some(re => re.test(parsed.hostname));
    } catch {
        return false;
    }
}

// ---------------------------
// TOAST NOTIFICATION SYSTEM
// ---------------------------
function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;

    let icon = 'fa-info-circle';
    if (type === 'success') icon = 'fa-check-circle';
    if (type === 'error') icon = 'fa-exclamation-circle';

    toast.innerHTML = `
        <i class="fas ${icon}"></i>
        <div class="toast-message">${escapeHtml(message)}</div>
    `;

    container.appendChild(toast);

    setTimeout(() => {
        toast.classList.add('closing');
        setTimeout(() => toast.remove(), 300);
    }, 4000);
}

// ---------------------------
// NAVIGATION
// ---------------------------
document.querySelectorAll('.nav-item').forEach(item => {
    item.addEventListener('click', (e) => {
        e.preventDefault();
        document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));
        item.classList.add('active');

        const targetId = item.getAttribute('data-target');
        document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
        document.getElementById(targetId).classList.add('active');
    });
});

// ---------------------------
// SOURCES DIRECTORY & PASTE
// ---------------------------
let cachedSources = [];
let activeSourceCategory = 'all';

function switchToView(targetId) {
    document.querySelectorAll('.nav-item').forEach(n => {
        n.classList.toggle('active', n.getAttribute('data-target') === targetId);
    });
    document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
    const el = document.getElementById(targetId);
    if (el) el.classList.add('active');
}

const btnAllSources = document.getElementById('btn-all-sources');
if (btnAllSources) {
    btnAllSources.addEventListener('click', () => switchToView('view-sources'));
}

async function copyText(text, okMessage) {
    try {
        await navigator.clipboard.writeText(text);
        showToast(okMessage, 'success');
    } catch {
        showToast('Pano erişimi reddedildi, lütfen adresi elle kopyalayın.', 'info');
    }
}

function renderQuickSources(sources) {
    const container = document.getElementById('quick-sources-list');
    if (!container) return;
    container.innerHTML = '';

    sources.forEach(src => {
        const chip = document.createElement('a');
        chip.className = 'quick-source-chip';
        chip.href = src.url;
        chip.target = '_blank';
        chip.rel = 'noopener noreferrer';
        chip.title = `${src.name} aç (${src.url})`;
        chip.innerHTML = `
            <span class="quick-source-dot ${escapeHtml(src.category)}"></span>
            <span class="quick-source-name">${escapeHtml(src.name)}</span>
            <i class="fas fa-external-link-alt"></i>
        `;
        container.appendChild(chip);
    });
}

function renderSourcesGrid() {
    const grid = document.getElementById('sources-grid');
    if (!grid) return;
    const searchEl = document.getElementById('search-sources');
    const q = searchEl ? searchEl.value.trim().toLowerCase() : '';

    const filtered = cachedSources.filter(src => {
        const catOk = activeSourceCategory === 'all' || src.category === activeSourceCategory;
        const mirrorOk = (src.mirrors || []).some(m => m.toLowerCase().includes(q));
        const qOk = !q || src.name.toLowerCase().includes(q) || src.url.toLowerCase().includes(q) || mirrorOk;
        return catOk && qOk;
    });

    grid.innerHTML = '';
    if (filtered.length === 0) {
        grid.innerHTML = '<div class="empty-state"><i class="fas fa-globe"></i><p>Eşleşen kaynak bulunamadı.</p></div>';
        return;
    }

    filtered.forEach(src => {
        let hostText = src.url;
        try {
            hostText = new URL(src.url).hostname;
        } catch {}

        let mirrorsHtml = '';
        if (Array.isArray(src.mirrors) && src.mirrors.length > 1) {
            const pills = src.mirrors.slice(1).map(m => {
                let mHost = m;
                try {
                    mHost = new URL(m).hostname;
                } catch {}
                return `<a href="${escapeHtml(m)}" target="_blank" rel="noopener noreferrer" class="source-mirror-pill mono-font">${escapeHtml(mHost)}</a>`;
            }).join('');
            mirrorsHtml = `<div class="source-mirrors">${pills}</div>`;
        }

        const card = document.createElement('div');
        card.className = 'source-card panel';
        card.innerHTML = `
            <div class="source-card-top">
                <div>
                    <h3>${escapeHtml(src.name)}</h3>
                    <p class="source-domain mono-font">${escapeHtml(hostText)}</p>
                </div>
                <span class="source-badge ${escapeHtml(src.category)}">${escapeHtml(src.badge)}</span>
            </div>
            ${mirrorsHtml}
            <div class="source-actions">
                <a href="${escapeHtml(src.url)}" target="_blank" rel="noopener noreferrer" class="btn-secondary source-btn">
                    <i class="fas fa-external-link-alt"></i> Siteyi Aç
                </a>
                <button type="button" class="btn-ghost source-btn btn-copy-source">
                    <i class="fas fa-copy"></i> Kopyala
                </button>
            </div>
        `;
        card.querySelector('.btn-copy-source').onclick = () => {
            copyText(src.url, `${src.name} adresi kopyalandı!`);
        };
        grid.appendChild(card);
    });
}

async function loadSources() {
    try {
        const res = await fetch('/api/sources');
        if (res.status === 401 || !res.ok) return;
        const data = await res.json();
        cachedSources = data.sources || [];
        if (cachedSources.length > 0) {
            supportedHostPatterns = cachedSources
                .map(s => {
                    try {
                        return new RegExp(s.host_pattern, 'i');
                    } catch {
                        return null;
                    }
                })
                .filter(Boolean);
        }
        renderQuickSources(cachedSources);
        renderSourcesGrid();
    } catch (err) {
        console.error('Sources load error:', err);
    }
}
loadSources();

document.querySelectorAll('#source-filters .filter-pill').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('#source-filters .filter-pill').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        activeSourceCategory = btn.getAttribute('data-cat') || 'all';
        renderSourcesGrid();
    });
});

const searchSourcesInput = document.getElementById('search-sources');
if (searchSourcesInput) {
    searchSourcesInput.addEventListener('input', renderSourcesGrid);
}

const btnPaste = document.getElementById('btn-paste');
if (btnPaste) {
    btnPaste.addEventListener('click', async () => {
        try {
            const text = (await navigator.clipboard.readText()).trim();
            if (!text) {
                showToast('Panoda metin bulunamadı.', 'info');
                return;
            }
            urlInput.value = text;
            urlInput.dispatchEvent(new Event('input'));
            urlInput.focus();
            showToast('Link yapıştırıldı.', 'success');
        } catch {
            showToast('Pano okunamadı, Ctrl+V ile yapıştırabilirsiniz.', 'info');
            urlInput.focus();
        }
    });
}

// ---------------------------
// URL VALIDATION & SMART SWITCH
// ---------------------------
const urlInput = document.getElementById('url-input');
const urlIndicator = document.getElementById('url-indicator');
const modeToggle = document.getElementById('mode-toggle');
const labelSingle = document.getElementById('label-single');
const labelSeason = document.getElementById('label-season');

urlInput.addEventListener('input', (e) => {
    const val = e.target.value.trim();
    if (val.length === 0) {
        urlIndicator.className = 'url-indicator';
        urlIndicator.innerHTML = '<i class="fas fa-check-circle"></i>';
        return;
    }

    if (isSupportedUrl(val)) {
        urlIndicator.className = 'url-indicator valid';
        urlIndicator.innerHTML = '<i class="fas fa-check-circle"></i>';
    } else {
        urlIndicator.className = 'url-indicator invalid';
        urlIndicator.innerHTML = '<i class="fas fa-times-circle"></i>';
    }

    if (val.includes('/diziler/') && !val.includes('-bolum')) {
        modeToggle.checked = true;
        updateModeLabels();
    }
});

modeToggle.addEventListener('change', updateModeLabels);

function updateModeLabels() {
    if (modeToggle.checked) {
        labelSingle.classList.remove('active');
        labelSeason.classList.add('active');
    } else {
        labelSeason.classList.remove('active');
        labelSingle.classList.add('active');
    }
}

// ---------------------------
// DOWNLOAD LOGIC & QUEUE
// ---------------------------
const btnDownload = document.getElementById('btn-download');
const queueList = document.getElementById('queue-list');
const queueCount = document.getElementById('queue-count');
const btnClearErrors = document.getElementById('btn-clear-errors');

let activeDownloads = {};

function getStatusText(status) {
    if (status === 'downloading') return 'İNDİRİLİYOR';
    if (status === 'completed') return 'TAMAMLANDI';
    if (status === 'error') return 'HATA';
    return 'BEKLİYOR';
}

function formatQueueTitle(info) {
    if (!info) return 'Bilinmeyen Medya';
    const isMovie = info.show === 'Film' || info.season === '-' || info.episode === '-';
    if (isMovie) {
        return info.title || info.show || 'Film';
    }
    return `${info.show} - ${info.season}.S ${info.episode}.B`;
}

btnDownload.addEventListener('click', async () => {
    const url = urlInput.value.trim();
    if (!url) {
        showToast('Lütfen bir URL girin.', 'error');
        return;
    }

    const mode = modeToggle.checked ? 'season' : 'single';
    const target = (serverDriveUploadEnabled && !serverHeadless && targetToggle)
        ? (targetToggle.checked ? 'drive' : 'local')
        : (serverDriveUploadEnabled ? 'drive' : 'local');

    btnDownload.disabled = true;
    btnDownload.innerHTML = '<i class="fas fa-spinner fa-spin"></i> İşleniyor...';

    try {
        const response = await fetch('/api/add_download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url, mode, target })
        });
        if (response.status === 401) {
            window.location.href = '/login';
            return;
        }

        const data = await response.json();

        if (response.ok) {
            showToast(`${data.downloads.length} öğe kuyruğa eklendi.`, 'success');
            urlInput.value = '';
            urlIndicator.className = 'url-indicator';

            const emptyState = queueList.querySelector('.empty-state');
            if (emptyState) emptyState.remove();

            data.downloads.forEach(dl => {
                createQueueItem(dl);
                activeDownloads[dl.id] = dl;
            });
            updateQueueCount();
        } else {
            showToast(data.error || 'İndirme başlatılamadı.', 'error');
        }
    } catch (err) {
        showToast('Sunucu ile bağlantı kurulamadı.', 'error');
    } finally {
        btnDownload.disabled = false;
        btnDownload.innerHTML = '<i class="fas fa-download"></i> İndirmeyi Başlat';
    }
});

function createQueueItem(dl) {
    if (document.getElementById(`queue-${dl.id}`)) return;

    const item = document.createElement('div');
    item.className = 'queue-item';
    item.id = `queue-${dl.id}`;

    const info = dl.info || {};
    const status = dl.status || 'pending';
    const isDownloading = status === 'downloading';
    let subText = info.title || 'Hazırlanıyor...';
    if (status === 'completed') subText = 'Tamamlandı';
    if (status === 'error') subText = dl.error || 'İndirme başarısız oldu.';

    const targetTag = info.target
        ? `<span class="target-tag ${info.target === 'drive' ? 'drive' : ''}">${info.target === 'drive' ? 'Google Drive' : 'Bilgisayarım'}</span>`
        : '';
    const originTag = dl.origin === 'PC'
        ? '<span class="target-tag">PC</span>'
        : '';

    item.innerHTML = `
        <div class="queue-info">
            <h4>${escapeHtml(formatQueueTitle(info))}${targetTag}${originTag}</h4>
            <p id="progress-text-${escapeHtml(dl.id)}">${escapeHtml(subText)}</p>
        </div>
        <div class="queue-actions">
            <div class="status-badge status-${escapeHtml(status)}" id="badge-${escapeHtml(dl.id)}">
                ${getStatusText(status)}
            </div>
            <button type="button" class="queue-remove" id="remove-${escapeHtml(dl.id)}"
                title="${isDownloading ? 'Aktif indirme kaldırılamaz' : 'Kaldır'}"
                aria-label="Kaldır" ${isDownloading ? 'disabled' : ''}>
                <i class="fas fa-times"></i>
            </button>
        </div>
        <div class="shimmer-progress" id="progress-bar-${escapeHtml(dl.id)}"></div>
    `;
    queueList.prepend(item);

    const rmBtn = item.querySelector('.queue-remove');
    if (rmBtn) {
        rmBtn.addEventListener('click', () => removeQueueItem(dl.id, rmBtn));
    }

    const pb = document.getElementById(`progress-bar-${dl.id}`);
    if (pb) {
        if (status === 'completed') {
            pb.style.width = '100%';
            pb.style.background = 'var(--success)';
        } else if (status === 'error') {
            pb.style.width = '100%';
            pb.style.background = 'var(--error)';
        } else if (status === 'downloading' && dl.last_progress) {
            applyProgressToDom(dl.last_progress);
        }
    }

    updateClearErrorsButton();
}

function updateClearErrorsButton() {
    if (!btnClearErrors) return;
    const hasErrors = !!document.querySelector('#queue-list .status-badge.status-error');
    btnClearErrors.hidden = !hasErrors;
}

function removeQueueItemFromDom(id) {
    const el = document.getElementById(`queue-${id}`);
    if (el) el.remove();
    delete activeDownloads[id];
    updateQueueCount();
    updateClearErrorsButton();
}

function setRemoveButtonState(button, status) {
    if (!button) return;
    const isDownloading = status === 'downloading';
    button.disabled = isDownloading;
    button.title = isDownloading ? 'Aktif indirme kaldırılamaz' : 'Kaldır';
    button.innerHTML = '<i class="fas fa-times"></i>';
}

async function removeQueueItem(id, button) {
    if (button) {
        button.disabled = true;
        button.innerHTML = '<i class="fas fa-spinner fa-spin"></i>';
    }
    try {
        const res = await fetch(`/api/queue/${encodeURIComponent(id)}`, {
            method: 'DELETE',
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            const status = activeDownloads[id]?.status;
            setRemoveButtonState(button, status || 'error');
            showToast(data.error || 'Kuyruktan kaldırılamadı.', 'error');
            return;
        }
        removeQueueItemFromDom(id);
        showToast('Kuyruktan kaldırıldı.', 'success');
    } catch (err) {
        const status = activeDownloads[id]?.status;
        setRemoveButtonState(button, status || 'error');
        showToast('Sunucu ile bağlantı kurulamadı.', 'error');
    }
}

function updateQueueCount() {
    const count = Object.keys(activeDownloads).length;
    queueCount.textContent = `${count} Öğe`;
}

async function loadQueue() {
    try {
        const res = await fetch('/api/queue');
        if (!res.ok) return;
        const data = await res.json();
        const downloads = data.downloads || [];
        if (downloads.length === 0) return;

        const emptyState = queueList.querySelector('.empty-state');
        if (emptyState) emptyState.remove();

        downloads.forEach(dl => {
            createQueueItem(dl);
            activeDownloads[dl.id] = dl;
        });
        updateQueueCount();
        updateClearErrorsButton();
    } catch (err) {
        console.error('Queue load error:', err);
    }
}

loadQueue();

function applyProgressToDom(data) {
    const pText = document.getElementById(`progress-text-${data.id}`);
    const pBar = document.getElementById(`progress-bar-${data.id}`);
    if (!pText || !pBar) return;

    if (data.status === 'downloading') {
        let percent = 0;
        if (data.total_bytes > 0) {
            percent = (data.downloaded_bytes / data.total_bytes) * 100;
        } else if (data.progress !== undefined) {
            percent = parseFloat(data.progress) || 0;
        }
        percent = Math.max(0, Math.min(100, percent));

        const speedStr = data.speed > 0 ? ` - ${formatBytes(data.speed)}/s` : '';
        pText.textContent = `%${percent.toFixed(1)}${speedStr}`;
        pBar.style.width = `${percent}%`;
    } else if (data.status === 'info' && data.message) {
        pText.textContent = data.message;
    } else if (data.status === 'error') {
        pText.textContent = data.error || data.message || 'İndirme hatası';
    }
}

// Socket.io listeners
socket.on('queue_item_added', (dl) => {
    if (!dl || !dl.id) return;
    const emptyState = queueList.querySelector('.empty-state');
    if (emptyState) emptyState.remove();
    createQueueItem(dl);
    activeDownloads[dl.id] = dl;
    updateQueueCount();
});

socket.on('queue_update', (data) => {
    if (!document.getElementById(`queue-${data.id}`) && data.item) {
        const emptyState = queueList.querySelector('.empty-state');
        if (emptyState) emptyState.remove();
        createQueueItem(data.item);
        activeDownloads[data.id] = data.item;
        updateQueueCount();
    }

    const badge = document.getElementById(`badge-${data.id}`);
    const pText = document.getElementById(`progress-text-${data.id}`);
    const pb = document.getElementById(`progress-bar-${data.id}`);

    if (activeDownloads[data.id]) {
        activeDownloads[data.id].status = data.status;
    }

    if (badge) {
        badge.className = `status-badge status-${data.status}`;
        badge.textContent = getStatusText(data.status);

        if (data.status === 'completed') {
            showToast('İndirme tamamlandı!', 'success');
            if (pText) pText.textContent = 'Tamamlandı';
            if (pb) {
                pb.style.width = '100%';
                pb.style.background = 'var(--success)';
            }
        } else if (data.status === 'error') {
            const errMsg = data.error || 'İndirme sırasında bir hata oluştu.';
            showToast(errMsg, 'error');
            if (pText) pText.textContent = errMsg;
            if (pb) {
                pb.style.width = '100%';
                pb.style.background = 'var(--error)';
            }
        }
    }

    const rmBtn = document.getElementById(`remove-${data.id}`);
    if (rmBtn) setRemoveButtonState(rmBtn, data.status);
    updateClearErrorsButton();
});

socket.on('queue_item_removed', (data) => {
    if (!data || !data.id) return;
    removeQueueItemFromDom(data.id);
});

socket.on('download_progress', (data) => {
    applyProgressToDom(data);
});

if (btnClearErrors) {
    btnClearErrors.addEventListener('click', async () => {
        btnClearErrors.disabled = true;
        btnClearErrors.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Temizleniyor...';
        try {
            const res = await fetch('/api/queue/errors', { method: 'DELETE' });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                showToast(data.error || 'Hatalar temizlenemedi.', 'error');
                return;
            }
            document.querySelectorAll('#queue-list .queue-item').forEach(el => {
                if (el.querySelector('.status-badge.status-error')) {
                    const id = el.id.replace('queue-', '');
                    delete activeDownloads[id];
                    el.remove();
                }
            });
            updateQueueCount();
            updateClearErrorsButton();
            showToast(`${data.removed || 0} hata öğesi kuyruktan kaldırıldı.`, 'success');
        } catch (err) {
            showToast('Sunucu ile bağlantı kurulamadı.', 'error');
        } finally {
            btnClearErrors.disabled = false;
            btnClearErrors.innerHTML = '<i class="fas fa-trash-alt"></i> Hataları Temizle';
        }
    });
}

function formatBytes(bytes, decimals = 2) {
    if (!+bytes) return '0 Bytes';
    const k = 1024;
    const dm = decimals < 0 ? 0 : decimals;
    const sizes = ['Bytes', 'KB', 'MB', 'GB', 'TB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return `${parseFloat((bytes / Math.pow(k, i)).toFixed(dm))} ${sizes[i]}`;
}

// ---------------------------
// LIBRARY, SEARCH & LAZY LOADING
// ---------------------------
let cachedSeries = [];
let cachedMovies = [];

async function loadLibrary() {
    try {
        const res = await fetch('/api/library');
        const data = await res.json();

        cachedSeries = data.series || [];
        cachedMovies = data.movies || [];

        const seriesSearch = document.getElementById('search-series');
        const moviesSearch = document.getElementById('search-movies');
        const seriesTerm = seriesSearch ? seriesSearch.value.trim().toLowerCase() : '';
        const moviesTerm = moviesSearch ? moviesSearch.value.trim().toLowerCase() : '';

        renderSeries(
            seriesTerm
                ? cachedSeries.filter(s => s.name.toLowerCase().includes(seriesTerm))
                : cachedSeries
        );
        renderMovies(
            moviesTerm
                ? cachedMovies.filter(m => m.name.toLowerCase().includes(moviesTerm))
                : cachedMovies
        );
    } catch (err) {
        showToast('Kütüphane yüklenemedi.', 'error');
    }
}

const searchSeriesInput = document.getElementById('search-series');
if (searchSeriesInput) {
    searchSeriesInput.addEventListener('input', (e) => {
        const q = e.target.value.trim().toLowerCase();
        renderSeries(q ? cachedSeries.filter(s => s.name.toLowerCase().includes(q)) : cachedSeries);
    });
}

const searchMoviesInput = document.getElementById('search-movies');
if (searchMoviesInput) {
    searchMoviesInput.addEventListener('input', (e) => {
        const q = e.target.value.trim().toLowerCase();
        renderMovies(q ? cachedMovies.filter(m => m.name.toLowerCase().includes(q)) : cachedMovies);
    });
}

const imageObserver = new IntersectionObserver((entries, observer) => {
    entries.forEach(entry => {
        if (entry.isIntersecting) {
            const img = entry.target;
            img.src = img.dataset.src;
            img.onload = () => img.classList.add('loaded');
            observer.unobserve(img);
        }
    });
}, { rootMargin: '50px' });

function renderSeries(seriesList) {
    const grid = document.getElementById('series-grid');
    const countEl = document.getElementById('series-count');
    if (countEl) countEl.textContent = String(seriesList.length);
    grid.innerHTML = '';

    seriesList.forEach(show => {
        const card = document.createElement('div');
        card.className = 'media-card';

        let posterHTML = '';
        if (show.poster) {
            posterHTML = `<img data-src="${escapeHtml(show.poster)}" src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=" alt="${escapeHtml(show.name)}">`;
        } else {
            const letter = escapeHtml((show.name || '?').charAt(0).toUpperCase());
            posterHTML = `<div class="avatar-placeholder">${letter}</div>`;
        }

        const folderBtn = serverHeadless
            ? ''
            : '<button class="overlay-btn vlc-btn" title="Klasörde Aç"><i class="fas fa-folder"></i></button>';

        card.innerHTML = `
            <div class="poster-wrapper">
                ${posterHTML}
                <div class="card-overlay">
                    <button class="overlay-btn play-btn" title="Bölümleri Gör"><i class="fas fa-play"></i></button>
                    ${folderBtn}
                </div>
            </div>
            <div class="card-info">
                <h3>${escapeHtml(show.name)}</h3>
                <p>${escapeHtml(show.source)} • ${show.episodes.length} Bölüm</p>
            </div>
        `;

        const img = card.querySelector('img');
        if (img) imageObserver.observe(img);

        card.onclick = () => openShowEpisodes(show);

        card.querySelector('.play-btn').onclick = (e) => {
            e.stopPropagation();
            openShowEpisodes(show);
        };

        const vlcBtn = card.querySelector('.vlc-btn');
        if (vlcBtn) {
            vlcBtn.onclick = async (e) => {
                e.stopPropagation();
                try {
                    const res = await fetch('/api/open_downloads', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ path: show.folder_path || '' })
                    });
                    const data = await res.json();
                    if (data.error) showToast(data.error, 'error');
                } catch (err) {
                    showToast('Klasör açılamadı', 'error');
                }
            };
        }

        grid.appendChild(card);
    });
}

function renderMovies(movieList) {
    const grid = document.getElementById('movies-grid');
    const countEl = document.getElementById('movies-count');
    if (countEl) countEl.textContent = String(movieList.length);
    grid.innerHTML = '';

    movieList.forEach(movie => {
        const card = document.createElement('div');
        card.className = 'media-card';

        let posterHTML = '';
        if (movie.poster) {
            posterHTML = `<img data-src="${escapeHtml(movie.poster)}" src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=" alt="${escapeHtml(movie.name)}">`;
        } else {
            const letter = escapeHtml((movie.name || '?').charAt(0).toUpperCase());
            posterHTML = `<div class="avatar-placeholder">${letter}</div>`;
        }

        const vlcOverlayBtn = serverHeadless
            ? ''
            : '<button class="overlay-btn vlc-btn" title="VLC\'de İzle"><i class="fas fa-external-link-alt"></i></button>';

        card.innerHTML = `
            <div class="poster-wrapper">
                ${posterHTML}
                <div class="card-overlay">
                    <button class="overlay-btn play-btn" title="İzle"><i class="fas fa-play"></i></button>
                    ${vlcOverlayBtn}
                </div>
            </div>
            <div class="card-info">
                <h3>${escapeHtml(movie.name)}</h3>
                <p>Film • ${escapeHtml(movie.source)}</p>
            </div>
        `;

        const img = card.querySelector('img');
        if (img) imageObserver.observe(img);

        card.onclick = () => openPlayer(movie.url, movie.name, 'Film');

        card.querySelector('.play-btn').onclick = (e) => {
            e.stopPropagation();
            openPlayer(movie.url, movie.name, 'Film');
        };

        const movieVlcBtn = card.querySelector('.vlc-btn');
        if (movieVlcBtn) {
            movieVlcBtn.onclick = async (e) => {
                e.stopPropagation();
                try {
                    const res = await fetch('/api/watch_vlc', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ path: movie.path })
                    });
                    const data = await res.json();
                    if (data.error) showToast(data.error, 'error');
                } catch (err) {
                    showToast('VLC açılamadı.', 'error');
                }
            };
        }

        grid.appendChild(card);
    });
}

// ---------------------------
// EPISODES MODAL
// ---------------------------
const epModal = document.getElementById('episodes-modal');
const epList = document.getElementById('episodes-list');

function openShowEpisodes(show) {
    document.getElementById('ep-show-name').textContent = show.name;
    epList.innerHTML = '';

    show.episodes.forEach((ep, i) => {
        const row = document.createElement('div');
        row.className = 'ep-row';
        const epVlcBtn = serverHeadless
            ? ''
            : '<div class="ep-action-btn vlc" title="VLC\'de İzle"><i class="fas fa-external-link-alt"></i></div>';

        const epNumPadded = String(i + 1).padStart(2, '0');
        row.innerHTML = `
            <div class="ep-num mono-font">${epNumPadded}</div>
            <div class="ep-name">${escapeHtml(ep.name)}</div>
            <div class="ep-actions">
                ${epVlcBtn}
                <div class="ep-action-btn play" title="İzle"><i class="fas fa-play"></i></div>
            </div>
        `;

        row.onclick = () => {
            epModal.classList.remove('active');
            openPlayer(ep.url, ep.name, show.name);
        };

        row.querySelector('.play').onclick = (e) => {
            e.stopPropagation();
            epModal.classList.remove('active');
            openPlayer(ep.url, ep.name, show.name);
        };

        const epVlc = row.querySelector('.vlc');
        if (epVlc) {
            epVlc.onclick = async (e) => {
                e.stopPropagation();
                try {
                    const res = await fetch('/api/watch_vlc', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ path: ep.path })
                    });
                    const data = await res.json();
                    if (data.error) showToast(data.error, 'error');
                } catch (err) {
                    showToast('VLC açılamadı.', 'error');
                }
            };
        }

        epList.appendChild(row);
    });

    epModal.classList.add('active');
}

document.querySelector('.close-modal-ep').onclick = () => epModal.classList.remove('active');

// ---------------------------
// CUSTOM VIDEO PLAYER
// ---------------------------
const playerModal = document.getElementById('player-modal');
const videoElement = document.getElementById('custom-video');
const playPauseBtn = document.getElementById('play-pause-btn');
const muteBtn = document.getElementById('mute-btn');
const volumeSlider = document.getElementById('volume-slider');
const progressContainer = document.getElementById('progress-container');
const progressBar = document.getElementById('progress-bar');
const currentTimeEl = document.getElementById('current-time');
const durationEl = document.getElementById('duration');
const fullscreenBtn = document.getElementById('fullscreen-btn');
const playerContainer = document.querySelector('.player-container');

function openPlayer(url, title, subtitle) {
    document.getElementById('player-title').textContent = title;
    document.getElementById('player-subtitle').textContent = subtitle;
    videoElement.src = url;
    playerModal.classList.add('active');

    videoElement.play().catch(() => {
        showToast('Otomatik oynatma tarayıcı tarafından engellendi.', 'info');
        playPauseBtn.innerHTML = '<i class="fas fa-play"></i>';
    });
}

function closePlayer() {
    playerModal.classList.remove('active');
    videoElement.pause();
    videoElement.src = '';
    if (document.fullscreenElement) document.exitFullscreen();
}

document.querySelector('.close-player').onclick = closePlayer;

let controlsTimeout;
function showControls() {
    playerContainer.classList.add('show-controls');
    clearTimeout(controlsTimeout);
    controlsTimeout = setTimeout(() => {
        if (!videoElement.paused) {
            playerContainer.classList.remove('show-controls');
        }
    }, 3000);
}

playerContainer.onmousemove = showControls;
playerContainer.addEventListener('touchstart', showControls, { passive: true });
videoElement.onplay = showControls;

playPauseBtn.onclick = togglePlay;
videoElement.onclick = togglePlay;

function togglePlay() {
    if (videoElement.paused) {
        videoElement.play();
        playPauseBtn.innerHTML = '<i class="fas fa-pause"></i>';
    } else {
        videoElement.pause();
        playPauseBtn.innerHTML = '<i class="fas fa-play"></i>';
    }
}

videoElement.addEventListener('timeupdate', () => {
    const percent = (videoElement.currentTime / videoElement.duration) * 100 || 0;
    progressBar.style.width = `${percent}%`;
    currentTimeEl.textContent = formatTime(videoElement.currentTime);
});

videoElement.addEventListener('loadedmetadata', () => {
    durationEl.textContent = formatTime(videoElement.duration);
});

progressContainer.addEventListener('click', (e) => {
    const rect = progressContainer.getBoundingClientRect();
    const pos = (e.clientX - rect.left) / rect.width;
    videoElement.currentTime = pos * videoElement.duration;
});

muteBtn.onclick = () => {
    videoElement.muted = !videoElement.muted;
    muteBtn.innerHTML = videoElement.muted ? '<i class="fas fa-volume-mute"></i>' : '<i class="fas fa-volume-up"></i>';
    volumeSlider.value = videoElement.muted ? 0 : videoElement.volume;
};

volumeSlider.addEventListener('input', (e) => {
    videoElement.volume = e.target.value;
    videoElement.muted = e.target.value == 0;
    muteBtn.innerHTML = videoElement.muted ? '<i class="fas fa-volume-mute"></i>' : '<i class="fas fa-volume-up"></i>';
});

fullscreenBtn.onclick = () => {
    if (!document.fullscreenElement) {
        if (playerContainer.requestFullscreen) {
            playerContainer.requestFullscreen().catch(() => {
                if (typeof videoElement.webkitEnterFullscreen === 'function') {
                    videoElement.webkitEnterFullscreen();
                } else {
                    showToast('Tam ekran desteklenmiyor', 'error');
                }
            });
        } else if (typeof videoElement.webkitEnterFullscreen === 'function') {
            videoElement.webkitEnterFullscreen();
        } else {
            showToast('Tam ekran desteklenmiyor', 'error');
        }
    } else {
        document.exitFullscreen();
    }
};

function formatTime(seconds) {
    if (isNaN(seconds)) return '00:00';
    const m = Math.floor(seconds / 60);
    const s = Math.floor(seconds % 60);
    return `${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
}

// Keybindings
document.addEventListener('keydown', (e) => {
    if (!playerModal.classList.contains('active')) return;

    switch (e.key.toLowerCase()) {
        case ' ':
        case 'k':
            e.preventDefault();
            togglePlay();
            break;
        case 'f':
            e.preventDefault();
            fullscreenBtn.click();
            break;
        case 'm':
            e.preventDefault();
            muteBtn.click();
            break;
        case 'arrowright':
            e.preventDefault();
            videoElement.currentTime = Math.min(videoElement.duration, videoElement.currentTime + 10);
            break;
        case 'arrowleft':
            e.preventDefault();
            videoElement.currentTime = Math.max(0, videoElement.currentTime - 10);
            break;
        case 'escape':
            if (!document.fullscreenElement) closePlayer();
            break;
    }
});

// Open folder buttons
document.querySelectorAll('.btn-open-folder').forEach(btn => {
    btn.addEventListener('click', async () => {
        try {
            const reqPath = btn.getAttribute('data-path') || '';
            const res = await fetch('/api/open_downloads', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: reqPath })
            });
            const data = await res.json();
            if (data.error) showToast(data.error, 'error');
        } catch (e) {
            showToast('Klasör açılamadı', 'error');
        }
    });
});

// Modal dismiss by clicking outside
window.onclick = (e) => {
    if (e.target === playerModal) closePlayer();
    if (e.target === epModal) epModal.classList.remove('active');
};
