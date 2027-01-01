<div align="center">
  <img src="static/gyro_logo.png" alt="Gyro Logo" width="140">
</div>

# Gyro

Dizibox Downloader'ın komut satırı aracını, **güvenliği artırılmış modüler mimari** ve modern bir Web (Glassmorphism) arayüzüne dönüştürülmüş halidir. 

### 🌟 Premium V2 Özellikleri

*   **Modern Web Arayüzü :** Koyu tema, akıllı bildirimler (Toasts), neon vurgular ve indirme animasyonlarıyla göz alıcı bir tasarım.
*   **Modüler Crawler Mimarisi:** Dizibox, HDFilmCehennemi, Dizipal (`dizipal2337.com` ve aynaları) gibi birden fazla siteyi `plugins/` klasörü üzerinden kolayca destekler ve eş zamanlı dizi/film indirir.
*   **Kapsamlı Güvenlik:** CORS (Sadece yerel izinler), URL doğrulama, Domain filtreleri, Path Traversal korumaları ve atomik DB yazımlarıyla tamamen güvenli arka plan.
*   **Dahili Gelişmiş Video Oynatıcı:** Kısayol (Space/F/Oklar) uyumlu, modal içi tam ekran ve özel progress çubuğu ile entegre izleme.
*   **10 Kat Hız (Paralel İndirme):** HLS/Fragment tabanlı videoları yt-dlp 10 kanallı paralel indirme desteği ile kurar.
*   **Afiş ve Kütüphane Izgarası:** İndirilenlerin posterleri alınarak "Filmler" ve "Diziler" şeklinde şık kart tasarımlarında listelenir. "Klasörü Aç" butonları ile yerel dosyalara hızlı erişim.

### 📦 Debian / Ubuntu / Linux Mint (`.deb`) Kurulumu

En güncel sürümü [Releases](https://github.com/kaptanoguz/gyro/releases/latest) sayfasından indirip kurabilirsiniz:

```bash
sudo apt install ./gyro_2.0.6_all.deb
```

Kurulumdan sonra uygulama menüsünden **Gyro**'yu açabilir veya terminalden yönetebilirsiniz:

```bash
gyro              # Arka planda başlatır ve tarayıcıda açar
gyro --no-open    # Arka planda başlatır (tarayıcı açmaz)
gyro --server     # Ön planda sunucu olarak çalıştırır
gyro --status     # Çalışma durumunu gösterir
gyro --stop       # Çalışan Gyro sürecini durdurur
```

Kullanıcı ayarları `~/.config/gyro/.env` dosyasından okunur (örnek için `.env.example` dosyasına bakabilirsiniz). Log dosyası ve veritabanı varsayılan olarak kullanıcı yapılandırma dizininde tutulur (`~/.config/gyro/gyro.log`, `~/.config/gyro/db.json`).

**`.deb` paketini yerelde oluşturmak için:**

```bash
./packaging/build-deb.sh 2.0.6
```

Çıktı `dist/gyro_2.0.6_all.deb` ve `dist/SHA256SUMS.txt` olarak üretilir.

### 🚀 Kaynaktan Kurulum

1.  **Sanal Ortam ve Bağımlılıkları Yükleyin:**
    ```bash
    python3 -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    ```

2.  **Konfigürasyonu Ayarlayın:**
    ```bash
    cp .env.example .env
    ```
    *(İsteğe bağlı)* `.env` dosyası içindeki `SECRET_KEY` değerini değiştirebilirsiniz (Örn: `python3 -c "import secrets; print(secrets.token_hex(32))"`).

3.  **Uygulamayı Başlatın:**
    ```bash
    python3 app.py
    ```

4.  **Tarayıcıdan Erişin:**
    `http://localhost:5006` adresine gidin.

### 🛠️ Teknolojiler

*   **Backend:** Python 3.12+, Flask, Flask-SocketIO
*   **Güvenlik ve Mimari:** python-dotenv, Service-Routes ayrımı, Thread-safe JSON Yönetimi.
*   **Frontend:** Vanilla JS, CSS (Glassmorphism), FontAwesome
*   **Motor:** yt-dlp, BeautifulSoup4

### 📝 Notlar
- İndirmelerin hızlı ve stabil olması için sisteminizde `ffmpeg` ve `vlc` yüklü olması önerilir.
- Tüm I/O işlemleri Atomik yapıya geçirilerek ani kapanmalarda veri bozulması önlenmiştir.
- ANSI renk kodları arayüzde temizlenerek tertemiz bir indirme özeti sunulur.

---
Geliştirici: **trakir** | Premium Modüler Mimari & Optimizasyon: **Antigravity AI**
