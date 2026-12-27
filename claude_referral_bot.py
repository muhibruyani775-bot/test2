"""
Bot Pemantau Link Referral Claude dari X (Twitter) ke Telegram
Tanpa X/Twitter API Key — menggunakan Playwright.

Mendukung login dari HP Android maupun PC:
- Mode cookies.json (Paling mudah dari HP Android via Cookie-Editor)
- Mode --login (Login manual lewat browser di PC, tersimpan di x_profile)

Fitur:
- Input Bot Token & Chat ID Telegram manual saat pertama kali jalan (config.json)
- Anti-duplikat otomatis dengan database SQLite (seen_links.db)
- Notifikasi Telegram terformat rapi (link referral, status, tautan tweet, waktu WIB)
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import random
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from playwright.async_api import BrowserContext, Page, async_playwright

BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "config.json"
COOKIES_PATH = BASE_DIR / "cookies.json"
PROFILE_DIR = BASE_DIR / "x_profile"
DB_PATH = BASE_DIR / "seen_links.db"

DEFAULT_CONFIG = {
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "search_query": "claude.ai/referral",
    "check_interval_seconds": 45,
    "jitter_seconds": 15,
    "headless": True,
    "only_send_valid": False,
}

WIB = timezone(timedelta(hours=7))
REFERRAL_REGEX = re.compile(r"claude\.ai/referral/([A-Za-z0-9_-]{6,32})", re.IGNORECASE)
TWEET_URL_REGEX = re.compile(r"^https?://(?:x|twitter)\.com/[^/]+/status/(\d+)")

# Kata kunci pengecekan status halaman referral Claude (bisa disesuaikan jika teks berubah)
INVALID_KEYWORDS = (
    "already claimed",
    "has been claimed",
    "already been used",
    "no longer valid",
    "expired",
    "invalid",
    "not found",
    "sudah diklaim",
    "tidak valid",
    "kedaluwarsa",
    "limit reached",
    "maximum",
    "this link isn't valid",
)
VALID_KEYWORDS = (
    "claim",
    "invited",
    "free",
    "accept",
    "referral",
    "get started",
    "try claude",
    "klaim",
    "diundang",
)


# ==========================
# KONFIGURASI MANUAL TELEGRAM
# ==========================
def load_or_prompt_config(force_setup: bool = False) -> dict:
    config = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                config.update(loaded)
        except Exception as e:
            print(f"[WARN] Gagal membaca config.json ({e}), membuat ulang...")

    token = str(config.get("telegram_bot_token", "")).strip()
    chat_id = str(config.get("telegram_chat_id", "")).strip()

    if force_setup or not token or not chat_id:
        print("\n=== SETUP BOT TELEGRAM (MANUAL) ===")
        print("Dapatkan Bot Token dari @BotFather di Telegram.")
        print("Chat ID grup/channel biasanya diawali -100... (bisa dicek lewat @userinfobot / @RawDataBot).\n")

        while True:
            new_token = input(
                f"Masukkan TELEGRAM_BOT_TOKEN [{token or 'kosong'}]: "
            ).strip()
            if new_token:
                token = new_token
            if token:
                break
            print("Bot Token tidak boleh kosong!")

        while True:
            new_chat_id = input(
                f"Masukkan TELEGRAM_CHAT_ID [{chat_id or 'kosong'}]: "
            ).strip()
            if new_chat_id:
                chat_id = new_chat_id
            if chat_id:
                break
            print("Chat ID tidak boleh kosong!")

        config["telegram_bot_token"] = token
        config["telegram_chat_id"] = chat_id
        CONFIG_PATH.write_text(
            json.dumps(config, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"\nKonfigurasi Telegram disimpan ke: {CONFIG_PATH}\n")

    return config


# ==========================
# LOADER COOKIES.JSON (DARI HP ANDROID / PC)
# ==========================
def normalize_cookies(raw_data: object) -> list[dict]:
    """
    Mengonversi format ekspor Cookie-Editor / browser ekstensi ke format Playwright.
    """
    if isinstance(raw_data, dict) and isinstance(raw_data.get("cookies"), list):
        items = raw_data["cookies"]
    elif isinstance(raw_data, list):
        items = raw_data
    else:
        return []

    samesite_map = {
        "strict": "Strict",
        "lax": "Lax",
        "none": "None",
        "no_restriction": "None",
    }

    cleaned: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        value = item.get("value")
        domain = item.get("domain")
        if not name or value is None or not domain:
            continue

        cookie: dict = {
            "name": str(name),
            "value": str(value),
            "domain": str(domain),
            "path": str(item.get("path") or "/"),
        }

        if isinstance(item.get("httpOnly"), bool):
            cookie["httpOnly"] = item["httpOnly"]
        if isinstance(item.get("secure"), bool):
            cookie["secure"] = item["secure"]

        exp = item.get("expirationDate", item.get("expires"))
        if isinstance(exp, (int, float)) and exp > 0 and not item.get("session", False):
            cookie["expires"] = float(exp)

        raw_ss = str(item.get("sameSite", "")).strip().lower()
        if raw_ss in samesite_map:
            mapped_ss = samesite_map[raw_ss]
            if mapped_ss == "None":
                cookie["secure"] = True
            cookie["sameSite"] = mapped_ss

        cleaned.append(cookie)

    return cleaned


def load_cookies_file() -> list[dict]:
    if not COOKIES_PATH.exists():
        return []
    try:
        raw_text = COOKIES_PATH.read_text(encoding="utf-8").strip()
        if not raw_text:
            return []
        data = json.loads(raw_text)
        return normalize_cookies(data)
    except Exception as e:
        print(f"[WARN] Gagal membaca cookies.json: {e}")
        return []


# ==========================
# DATABASE ANTI-DUPLIKAT
# ==========================
def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS seen_referrals (
            code TEXT PRIMARY KEY,
            tweet_id TEXT,
            tweet_url TEXT,
            status TEXT,
            created_at TEXT
        )
        """
    )
    conn.commit()
    return conn


def is_seen(conn: sqlite3.Connection, code: str) -> bool:
    cur = conn.execute("SELECT 1 FROM seen_referrals WHERE code = ?", (code,))
    return cur.fetchone() is not None


def mark_seen(
    conn: sqlite3.Connection,
    code: str,
    tweet_id: str,
    tweet_url: str,
    status: str,
) -> None:
    now_wib = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT OR IGNORE INTO seen_referrals (code, tweet_id, tweet_url, status, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (code, tweet_id, tweet_url, status, now_wib),
    )
    conn.commit()


# ==========================
# TELEGRAM NOTIFIER
# ==========================
def _send_telegram_sync(bot_token: str, chat_id: str, message_html: str) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message_html,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        print(f"[ERROR] Gagal kirim Telegram ({e.code}): {body}")
        return False
    except Exception as e:
        print(f"[ERROR] Gagal kirim Telegram: {e}")
        return False


async def send_telegram(bot_token: str, chat_id: str, message_html: str) -> bool:
    return await asyncio.to_thread(_send_telegram_sync, bot_token, chat_id, message_html)


def format_notification(code: str, status_label: str, tweet_url: str) -> str:
    referral_url = f"https://claude.ai/referral/{code}"
    timestamp_wib = datetime.now(WIB).strftime("%d/%m/%y, %H.%M.%S WIB")
    return (
        f"🎯 {referral_url}\n"
        f"🕒 {timestamp_wib}"
    )


# ==========================
# CEK & EKSTRAKSI LINK
# ==========================
def _resolve_tco_sync(url: str) -> str:
    """Mengikuti redirect t.co untuk mendapatkan URL asli."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.geturl()
    except urllib.error.HTTPError as e:
        return e.geturl() or url
    except Exception:
        return url


async def check_referral_status(context: BrowserContext, code: str) -> tuple[str, bool]:
    """
    Mengecek halaman referral Claude menggunakan browser Playwright.
    Mengembalikan (label_status, is_valid).
    """
    url = f"https://claude.ai/referral/{code}"
    page = await context.new_page()
    try:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        await page.wait_for_timeout(2500)

        http_status = resp.status if resp else 0
        final_url = page.url.lower()
        body_text = (await page.inner_text("body")).lower()

        if http_status == 404:
            return "🔴 TIDAK VALID / Tidak ditemukan", False
        if "just a moment" in body_text or "cloudflare" in body_text:
            return "🟡 PERLU CEK MANUAL (terhalang Cloudflare)", False
        if any(k in body_text for k in INVALID_KEYWORDS):
            return "🔴 TIDAK VALID / Sudah diklaim", False
        if any(k in body_text for k in VALID_KEYWORDS) or "/referral/" in final_url:
            return "🟢 VALID — Belum diklaim!", True

        return "🟡 STATUS TIDAK PASTI — Cek manual", False
    except Exception as e:
        print(f"[WARN] Gagal validasi {url}: {e}")
        return "🟡 GAGAL CEK — Cek manual", False
    finally:
        await page.close()


async def scrape_tweets(page: Page, search_query: str) -> list[dict[str, str]]:
    """Membuka pencarian terbaru X dan mengekstrak kandidat link referral."""
    encoded_q = urllib.parse.quote(search_query, safe="")
    search_url = f"https://x.com/search?q={encoded_q}&src=typed_query&f=live"

    await page.goto(search_url, wait_until="domcontentloaded", timeout=35000)
    await page.wait_for_timeout(4500)

    if "/login" in page.url or "/i/flow/login" in page.url:
        raise RuntimeError(
            "Sesi login X belum aktif atau sudah kedaluwarsa. "
            "Perbarui cookies.json dari HP Android atau jalankan: python claude_referral_bot.py --login"
        )

    await page.mouse.wheel(0, 900)
    await page.wait_for_timeout(1500)

    articles = page.locator('article[data-testid="tweet"]')
    count = await articles.count()
    results: list[dict[str, str]] = []

    for i in range(min(count, 15)):
        article = articles.nth(i)
        try:
            text = await article.inner_text()

            tweet_url = ""
            tweet_id = ""
            time_links = article.locator('a[href*="/status/"]')
            link_count = await time_links.count()
            for j in range(link_count):
                href = await time_links.nth(j).get_attribute("href")
                if not href:
                    continue
                full_url = f"https://x.com{href}" if href.startswith("/") else href
                m = TWEET_URL_REGEX.match(full_url)
                if m:
                    tweet_url = f"https://x.com/{href.lstrip('/')}" if href.startswith("/") else full_url
                    tweet_id = m.group(1)
                    break

            if not tweet_url:
                continue

            found_codes: set[str] = set(REFERRAL_REGEX.findall(text))

            if not found_codes:
                anchors = article.locator('a[href^="https://t.co/"]')
                anchor_count = await anchors.count()
                for k in range(min(anchor_count, 5)):
                    a_el = anchors.nth(k)
                    a_text = (await a_el.inner_text()) or ""
                    found_codes.update(REFERRAL_REGEX.findall(a_text))
                    if not found_codes:
                        tco_url = await a_el.get_attribute("href")
                        if tco_url:
                            resolved = await asyncio.to_thread(_resolve_tco_sync, tco_url)
                            found_codes.update(REFERRAL_REGEX.findall(resolved))

            for code in found_codes:
                results.append(
                    {
                        "code": code,
                        "tweet_id": tweet_id,
                        "tweet_url": tweet_url,
                    }
                )
        except Exception as e:
            print(f"[WARN] Skip tweet #{i}: {e}")
            continue

    return results


# ==========================
# MODE LOGIN & MODE MONITOR
# ==========================
async def run_login() -> None:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 800},
        )
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://x.com/login", wait_until="domcontentloaded")
        print("\n=== MODE LOGIN X (TWITTER) MANUAL ===")
        print("1. Login ke akun X (disarankan akun cadangan) di jendela browser yang terbuka.")
        print("2. Setelah berhasil masuk ke beranda X, kembali ke terminal ini lalu tekan ENTER.")
        await asyncio.to_thread(input)
        await context.close()
        print(f"Sesi login tersimpan di: {PROFILE_DIR}\n")


async def run_monitor(config: dict) -> None:
    bot_token = str(config["telegram_bot_token"]).strip()
    chat_id = str(config["telegram_chat_id"]).strip()
    search_query = str(config.get("search_query", "claude.ai/referral"))
    check_interval = int(config.get("check_interval_seconds", 45))
    jitter = int(config.get("jitter_seconds", 15))
    headless = bool(config.get("headless", True))
    only_send_valid = bool(config.get("only_send_valid", False))

    cookies = load_cookies_file()
    if cookies:
        print(f"[INFO] Menggunakan {len(cookies)} cookies dari {COOKIES_PATH.name}.")
    elif PROFILE_DIR.exists():
        print(f"[INFO] cookies.json kosong/tidak ada, menggunakan profil browser di {PROFILE_DIR.name}/.")
    else:
        print("\n[PERINGATAN] Belum ada sesi login X!")
        print("Pilih salah satu cara:")
        print("  1. (HP Android) Ekspor cookies x.com dalam format JSON via Cookie-Editor,")
        print("     lalu paste/upload ke file cookies.json di folder ini.")
        print("  2. (PC/VNC) Jalankan: python claude_referral_bot.py --login\n")
        return

    conn = init_db()
    print(f"Bot dimulai! Memantau '{search_query}' tiap ~{check_interval} detik... (Ctrl+C untuk berhenti)")

    async with async_playwright() as p:
        if cookies:
            browser = await p.chromium.launch(headless=headless)
            context = await browser.new_context(viewport={"width": 1280, "height": 800})
            await context.add_cookies(cookies)
        else:
            browser = None
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                headless=headless,
                viewport={"width": 1280, "height": 800},
            )

        search_page = context.pages[0] if context.pages else await context.new_page()

        try:
            while True:
                now_str = datetime.now(WIB).strftime("%H:%M:%S WIB")
                try:
                    items = await scrape_tweets(search_page, search_query)
                    print(f"[{now_str}] Ditemukan {len(items)} kandidat referral.")

                    for item in items:
                        code = item["code"]
                        if is_seen(conn, code):
                            continue

                        status_label, is_valid = await check_referral_status(context, code)
                        mark_seen(conn, code, item["tweet_id"], item["tweet_url"], status_label)

                        if only_send_valid and not is_valid:
                            print(f"  [-] Dilewati (bukan VALID): {code} -> {status_label}")
                            continue

                        msg = format_notification(code, status_label, item["tweet_url"])
                        sent = await send_telegram(bot_token, chat_id, msg)
                        print(f"  [+] {code} | {status_label} | Telegram: {'TERKIRIM' if sent else 'GAGAL'}")

                except RuntimeError as e:
                    print(f"[FATAL] {e}")
                    break
                except Exception as e:
                    print(f"[{now_str}] Error saat scraping: {e}")

                sleep_for = check_interval + random.randint(0, max(jitter, 0))
                await asyncio.sleep(sleep_for)
        finally:
            await context.close()
            if browser is not None:
                await browser.close()
            conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Bot Notifikasi Referral Claude dari X ke Telegram")
    parser.add_argument("--setup", action="store_true", help="Ubah / isi ulang Bot Token & Chat ID Telegram")
    parser.add_argument("--login", action="store_true", help="Buka browser untuk login manual ke akun X (PC/VNC)")
    args = parser.parse_args()

    try:
        if args.login:
            asyncio.run(run_login())
            return

        config = load_or_prompt_config(force_setup=args.setup)
        if args.setup:
            return

        asyncio.run(run_monitor(config))
    except KeyboardInterrupt:
        print("\nBot dihentikan oleh pengguna.")


if __name__ == "__main__":
    main()
