====================================================
BOT NOTIFIKASI REFERRAL CLAUDE (X -> TELEGRAM)
Tanpa X/Twitter API Key | Support Login HP Android
====================================================

1. PERSIAPAN (Cukup 1x)
   Di VM Ubuntu/Debian:
       sudo apt update && sudo apt install -y python3 python3-venv python3-pip unzip
       python3 -m venv venv
       source venv/bin/activate
       pip install -r requirements.txt
       playwright install --with-deps chromium

   Di PC Windows:
       pip install -r requirements.txt
       playwright install chromium

2. SETUP BOT TELEGRAM (MANUAL)
       python claude_referral_bot.py --setup
   Masukkan TELEGRAM_BOT_TOKEN (dari @BotFather) dan TELEGRAM_CHAT_ID grup/channel.
   (Pastikan bot sudah dijadikan Admin di grup/channel Telegram.)

3. LOGIN X (TWITTER) DARI HP ANDROID (TANPA PC)
   a. Install Kiwi Browser atau Firefox Android, lalu pasang ekstensi "Cookie-Editor".
   b. Buka x.com dan login secara manual (disarankan akun cadangan).
   c. Buka ekstensi Cookie-Editor -> klik Export -> pilih JSON.
   d. Paste/upload hasilnya ke file "cookies.json" di folder bot ini.

   (Alternatif di PC/VNC: jalankan `python claude_referral_bot.py --login`.)

4. JALANKAN BOT
       python claude_referral_bot.py
   Bot otomatis memprioritaskan "cookies.json" jika terisi, atau memakai
   folder "x_profile" jika kamu login lewat mode --login.

5. CATATAN
   - Set "only_send_valid": true di config.json jika hanya ingin mengirim link VALID.
   - Set "headless": false di config.json jika ingin melihat jendela browser.
   - Jika status halaman Claude berubah atau muncul Cloudflare, sesuaikan
     INVALID_KEYWORDS / VALID_KEYWORDS di claude_referral_bot.py.
