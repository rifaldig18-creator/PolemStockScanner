# -*- coding: utf-8 -*-
"""
POLEM STOCK SCANNER - engine scanner saham IDX (IHSG) + sinyal ke Telegram
---------------------------------------------------------------------------
- Scan semua saham IDX di timeframe D1 dan H1.
- Nilai tiap saham pakai checklist 5 poin. Skor >= skor_minimal -> kirim sinyal.
- Sumber "rame": volume, nilai transaksi, top gainer, dan berita (RSS).
- Data harga dari Yahoo Finance (gratis, telat sekitar 10-15 menit).

Cara pakai (lihat PANDUAN.md):
    python scanner.py --cari-chat-id     # cari Chat ID Telegram lu
    python scanner.py --tes-telegram     # tes kirim pesan
    python scanner.py --sekali           # scan sekali, lalu selesai
    python scanner.py                    # jalan terus selama jam bursa

Sinyal = alat bantu nyaring saham, BUKAN perintah beli. Keputusan tetap di lu.
"""

import argparse
import html
import json
import os
import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

import numpy as np
import pandas as pd
import requests

try:
    from zoneinfo import ZoneInfo
    WIB = ZoneInfo("Asia/Jakarta")
except Exception:  # Windows tanpa paket tzdata
    from datetime import timezone
    WIB = timezone(timedelta(hours=7))

FOLDER = os.path.dirname(os.path.abspath(__file__))
FILE_CONFIG = os.path.join(FOLDER, "config.json")
FILE_STATE = os.path.join(FOLDER, "sinyal_terkirim.json")
FILE_DAFTAR = os.path.join(FOLDER, "daftar_saham.txt")
FILE_CACHE_IDX = os.path.join(FOLDER, "cache_daftar_idx.txt")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

# Cadangan kalau daftar lengkap IDX gagal diambil (saham-saham likuid).
CADANGAN_SAHAM = """
BBRI BBCA BMRI BBNI BRIS ARTO BBTN BNGA NISP MEGA PNBN BJBR BJTM BTPS AGRO BBYB BANK
TLKM ISAT EXCL TOWR TBIG MTEL ASII UNTR AUTO SMSM ICBP INDF UNVR MYOR KLBF SIDO CMRY
GGRM HMSP ADRO AADI ADMR PTBA ITMG HRUM INDY BUMI DEWA BRMS MDKA ANTM INCO TINS NCKL
MBMA AMMN ESSA PGAS MEDC ELSA AKRA RAJA ENRG BREN PGEO TPIA BRPT CUAN PTRO BSDE CTRA
PWON SMRA ASRI LPKR DMAS JSMR WIKA PTPP ADHI SMGR INTP AMRT MIDI ACES MAPI MAPA ERAA
LPPF RALS CPIN JPFA MAIN AALI LSIP SSMS DSNG TAPG SGRO GOTO BUKA EMTK BELI WIFI DCII
SCMA MNCN HEAL MIKA SILO PRDA INKP TKIM MARK AVIA IMPC ARNA WOOD HRTA BIRD ASSA TMAS
SMDR MPMX DOID KIJA BSSR GEMS TOBA MAPB ULTJ ROTI SMBR TLDN NIKL ISSP KRAS PANI
""".split()

KONFIG_DEFAULT = {
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "skor_minimal": 4,
    "interval_scan_menit": 10,
    "timeframe": ["D1", "H1"],
    "nilai_transaksi_min_miliar": 5,
    "harga_min": 60,
    "kali_volume": 2.0,
    "rsi_min": 50,
    "rsi_max": 75,
    "bar_breakout": 20,
    "top_nilai_dianggap_rame": 30,
    "naik_persen_dianggap_rame": 4.0,
    "sumber_berita_rss": [
        "https://news.google.com/rss/search?q=saham+IHSG&hl=id&gl=ID&ceid=ID:id",
        "https://news.google.com/rss/search?q=emiten+saham+hari+ini&hl=id&gl=ID&ceid=ID:id",
        "https://www.cnbcindonesia.com/market/rss",
    ],
    "kirim_ringkasan_tiap_scan": False,
    "maks_sinyal_per_scan": 10,
}


# ----------------------------------------------------------------- utilitas
def log(msg):
    print(f"[{datetime.now(WIB):%H:%M:%S}] {msg}", flush=True)


def muat_config():
    cfg = dict(KONFIG_DEFAULT)
    if os.path.exists(FILE_CONFIG):
        with open(FILE_CONFIG, encoding="utf-8") as f:
            cfg.update(json.load(f))
    # Di server (GitHub Actions), token & chat id diambil dari Secrets
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        cfg["telegram_bot_token"] = os.environ["TELEGRAM_BOT_TOKEN"]
    if os.environ.get("TELEGRAM_CHAT_ID"):
        cfg["telegram_chat_id"] = os.environ["TELEGRAM_CHAT_ID"]
    return cfg


def rupiah(x):
    return f"{x:,.0f}".replace(",", ".")


def miliar(x):
    if x >= 1e12:
        return f"Rp{x / 1e12:,.1f} T".replace(".", ",")
    return f"Rp{x / 1e9:,.1f} M".replace(".", ",")


def fraksi(harga):
    """Fraksi harga (tick size) BEI."""
    if harga < 200:
        return 1
    if harga < 500:
        return 2
    if harga < 2000:
        return 5
    if harga < 5000:
        return 10
    return 25


def bulat_bawah(h):
    t = fraksi(h)
    return int(np.floor(h / t) * t)


def bulat_atas(h):
    t = fraksi(h)
    return int(np.ceil(h / t) * t)


# ------------------------------------------------------------ daftar saham
def ambil_daftar_saham():
    # 1) file buatan lu sendiri
    if os.path.exists(FILE_DAFTAR):
        kode = _baca_kode(FILE_DAFTAR)
        if kode:
            log(f"Daftar saham dari daftar_saham.txt: {len(kode)} kode")
            return kode
    # 2) daftar resmi IDX (kadang diblokir, makanya ada cache)
    try:
        url = ("https://www.idx.co.id/primary/StockData/GetSecuritiesStock"
               "?start=0&length=9999&code=&sector=&board=&language=id-id")
        r = requests.get(url, headers=UA, timeout=20)
        data = r.json().get("data", [])
        kode = sorted({d["Code"].strip().upper() for d in data if d.get("Code")})
        if len(kode) > 300:
            with open(FILE_CACHE_IDX, "w", encoding="utf-8") as f:
                f.write("\n".join(kode))
            log(f"Daftar saham dari IDX: {len(kode)} kode")
            return kode
    except Exception:
        pass
    if os.path.exists(FILE_CACHE_IDX):
        kode = _baca_kode(FILE_CACHE_IDX)
        if kode:
            log(f"Daftar saham dari cache IDX: {len(kode)} kode")
            return kode
    log(f"Pakai daftar cadangan ({len(CADANGAN_SAHAM)} saham likuid). "
        "Untuk semua saham, lihat PANDUAN.md bagian daftar_saham.txt")
    return sorted(set(CADANGAN_SAHAM))


def _baca_kode(path):
    with open(path, encoding="utf-8") as f:
        teks = f.read().upper()
    return sorted(set(re.findall(r"\b[A-Z]{4}\b", teks)))


# ------------------------------------------------------------- data harga
def unduh(kode_list, period, interval, potong=80):
    import yfinance as yf
    hasil = {}
    for i in range(0, len(kode_list), potong):
        batch = [k + ".JK" for k in kode_list[i:i + potong]]
        try:
            df = yf.download(batch, period=period, interval=interval, group_by="ticker",
                             auto_adjust=False, threads=True, progress=False)
        except Exception as e:
            log(f"  gagal unduh batch {i}: {e}")
            continue
        if df is None or df.empty:
            continue
        for t in batch:
            try:
                if isinstance(df.columns, pd.MultiIndex):
                    if t not in df.columns.get_level_values(0):
                        continue
                    sub = df[t]
                else:
                    sub = df
                sub = sub.dropna(subset=["Close"])
                sub = sub[sub["Volume"] > 0]
                if len(sub) >= 30:
                    hasil[t[:-3]] = sub.copy()
            except Exception:
                continue
    return hasil


# -------------------------------------------------------------- indikator
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rsi(close, n=14):
    d = close.diff()
    naik = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    turun = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = naik / turun.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100)


def vwap_hari_ini(df):
    hari = df.index[-1].date()
    d = df[[x.date() == hari for x in df.index]]
    tp = (d["High"] + d["Low"] + d["Close"]) / 3
    return float((tp * d["Volume"]).sum() / d["Volume"].sum())


# ---------------------------------------------------------------- berita
def ambil_berita(cfg, kode_valid):
    """Return {kode: [judul, ...]} dari RSS 24 jam terakhir."""
    hasil = {}
    pola = [re.compile(r"\(([A-Z]{4})\)"),
            re.compile(r"\b(?:saham|emiten|kode)\s+([A-Z]{4})\b", re.I)]
    batas = datetime.now(WIB) - timedelta(hours=24)
    for url in cfg["sumber_berita_rss"]:
        try:
            r = requests.get(url, headers=UA, timeout=15)
            root = ET.fromstring(r.content)
        except Exception:
            continue
        for item in root.iter("item"):
            judul = (item.findtext("title") or "").strip()
            tgl = item.findtext("pubDate")
            try:
                if tgl and parsedate_to_datetime(tgl) < batas:
                    continue
            except Exception:
                pass
            teks = judul + " " + (item.findtext("description") or "")
            ketemu = set()
            for p in pola:
                ketemu.update(m.upper() for m in p.findall(teks))
            for k in ketemu & kode_valid:
                hasil.setdefault(k, [])
                if judul not in hasil[k]:
                    hasil[k].append(judul)
    return hasil


# ------------------------------------------------------- checklist 5 poin
def nilai_saham(kode, df, tf, cfg, info_rame):
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    harga = float(c.iloc[-1])
    poin = []

    # 1. Volume meledak
    rata = float(v.iloc[-21:-1].mean())
    rasio = float(v.iloc[-1]) / rata if rata > 0 else 0
    poin.append((rasio >= cfg["kali_volume"], f"Volume meledak ({rasio:.1f}x rata-rata)"))

    # 2. Tren / kendali pembeli
    e9, e21 = float(ema(c, 9).iloc[-1]), float(ema(c, 21).iloc[-1])
    if tf == "H1":
        vw = vwap_hari_ini(df)
        ok = harga > vw and e9 > e21
        poin.append((ok, f"Di atas VWAP ({rupiah(vw)}) & EMA9 > EMA21"))
    else:
        e50 = float(ema(c, 50).iloc[-1])
        ok = harga > e50 and e9 > e21
        poin.append((ok, f"Di atas EMA50 ({rupiah(e50)}) & EMA9 > EMA21"))

    # 3. Momentum RSI
    r = rsi(c)
    r_now, r_prev = float(r.iloc[-1]), float(r.iloc[-2])
    ok = cfg["rsi_min"] <= r_now <= cfg["rsi_max"] and r_now > r_prev
    poin.append((ok, f"RSI {r_now:.0f} {'naik' if r_now > r_prev else 'turun'} "
                     f"(zona {cfg['rsi_min']}-{cfg['rsi_max']})"))

    # 4. Breakout
    n = cfg["bar_breakout"]
    level = float(h.iloc[-n - 1:-1].max())
    poin.append((harga > level, f"Breakout high {n} bar ({rupiah(level)})"))

    # 5. Katalis / lagi rame
    alasan = info_rame.get(kode, [])
    poin.append((bool(alasan), "Lagi rame: " + ("; ".join(alasan) if alasan else "tidak ada")))

    skor = sum(1 for ok, _ in poin if ok)

    # Rencana trading (patokan, bukan saran)
    sl = bulat_bawah(float(l.iloc[-3:].min())) - fraksi(harga)  # di bawah low 3 bar terakhir
    risiko = harga - sl
    rencana = None
    if risiko > 0:
        harga_t = bulat_bawah(harga)
        rencana = {"entry": harga_t, "sl": sl,
                   "tp1": bulat_atas(harga_t + 1.5 * risiko),
                   "tp2": bulat_atas(harga_t + 3 * risiko)}
    return {"kode": kode, "tf": tf, "skor": skor, "poin": poin, "harga": harga,
            "waktu_bar": df.index[-1], "rencana": rencana}


# --------------------------------------------------------------- telegram
def kirim_telegram(cfg, teks):
    token, chat = cfg["telegram_bot_token"].strip(), str(cfg["telegram_chat_id"]).strip()
    if not token or not chat:
        print("\n----- (Telegram belum diisi, pesan cuma ditampilkan) -----")
        print(re.sub(r"<[^>]+>", "", html.unescape(teks)))
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for bagian in _pecah(teks):
        try:
            r = requests.post(url, data={"chat_id": chat, "text": bagian, "parse_mode": "HTML",
                                         "disable_web_page_preview": True}, timeout=20)
            if not r.ok:
                log(f"Telegram error: {r.text[:200]}")
                return False
        except Exception as e:
            log(f"Telegram gagal: {e}")
            return False
        time.sleep(0.4)
    return True


def _pecah(teks, maks=3900):
    if len(teks) <= maks:
        return [teks]
    hasil, buf = [], ""
    for blok in teks.split("\n\n"):
        if len(buf) + len(blok) + 2 > maks:
            hasil.append(buf)
            buf = ""
        buf += blok + "\n\n"
    if buf.strip():
        hasil.append(buf)
    return hasil


def format_sinyal(s, d1_info, perubahan, nilai_hari):
    kuat = s["skor"] == 5
    judul = "🟢🟢 SINYAL KUAT" if kuat else "🟢 SINYAL HIJAU"
    baris = [f"<b>{judul} ({s['skor']}/5) — {s['kode']} · {s['tf']}</b>",
             f"Harga {rupiah(s['harga'])} ({perubahan:+.1f}% hari ini) · Nilai {miliar(nilai_hari)}"]
    for ok, teks in s["poin"]:
        baris.append(("✅ " if ok else "❌ ") + html.escape(teks))
    if s["tf"] == "H1" and d1_info is not None:
        baris.append(f"📅 D1 skor {d1_info}/5" + (" — searah, konfluensi 🔥" if d1_info >= 4 else ""))
    rp = s["rencana"]
    if rp:
        pct = lambda x: (x / rp["entry"] - 1) * 100
        baris.append(f"🎯 Patokan: entry ~{rupiah(rp['entry'])} | SL {rupiah(rp['sl'])} "
                     f"({pct(rp['sl']):.1f}%) | TP1 {rupiah(rp['tp1'])} ({pct(rp['tp1']):+.1f}%) | "
                     f"TP2 {rupiah(rp['tp2'])} ({pct(rp['tp2']):+.1f}%)")
    fmt = "%d/%m %H:%M" if s["tf"] == "H1" else "%d/%m"
    baris.append(f"<i>Candle {s['waktu_bar']:{fmt}} · data telat ±15 menit, cek Stockbit dulu.</i>")
    return "\n".join(baris)


# ------------------------------------------------------------------ state
def muat_state():
    try:
        with open(FILE_STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def simpan_state(st):
    batas = (datetime.now(WIB) - timedelta(days=5)).isoformat()
    st = {k: v for k, v in st.items() if v >= batas}
    with open(FILE_STATE, "w", encoding="utf-8") as f:
        json.dump(st, f)


# ------------------------------------------------------------------- scan
class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.kode = ambil_daftar_saham()
        self.d1 = {}
        self.d1_waktu = None

    def refresh_d1(self, paksa=False):
        if not paksa and self.d1_waktu and datetime.now(WIB) - self.d1_waktu < timedelta(minutes=30):
            return
        log(f"Unduh data D1 untuk {len(self.kode)} saham ...")
        self.d1 = unduh(self.kode, "1y", "1d")
        self.d1_waktu = datetime.now(WIB)
        log(f"  dapat {len(self.d1)} saham")

    def scan(self):
        cfg = self.cfg
        self.refresh_d1()
        if not self.d1:
            log("Tidak ada data D1. Cek koneksi internet.")
            return []

        # Filter likuid + statistik hari ini
        stat = {}
        for k, df in self.d1.items():
            nilai = df["Close"] * df["Volume"]
            rata_nilai = float(nilai.iloc[-20:].mean())
            harga = float(df["Close"].iloc[-1])
            if rata_nilai >= cfg["nilai_transaksi_min_miliar"] * 1e9 and harga >= cfg["harga_min"]:
                prev = float(df["Close"].iloc[-2])
                stat[k] = {"chg": (harga / prev - 1) * 100, "nilai": float(nilai.iloc[-1])}
        log(f"Saham likuid: {len(stat)}")

        # Siapa yang lagi rame?
        berita = ambil_berita(cfg, set(self.kode))
        top = sorted(stat, key=lambda k: stat[k]["nilai"], reverse=True)[:cfg["top_nilai_dianggap_rame"]]
        info_rame = {}
        for k in stat:
            alasan = []
            if k in top:
                alasan.append(f"top {top.index(k) + 1} nilai transaksi")
            if stat[k]["chg"] >= cfg["naik_persen_dianggap_rame"]:
                alasan.append(f"top gainer {stat[k]['chg']:+.1f}%")
            if k in berita:
                alasan.append("berita: \"" + berita[k][0][:90] + "\"")
            if alasan:
                info_rame[k] = alasan
        log(f"Saham rame: {len(info_rame)} (berita: {len(berita)})")

        hasil = []
        skor_d1 = {}
        if "D1" in cfg["timeframe"] or "H1" in cfg["timeframe"]:
            for k in stat:
                try:
                    s = nilai_saham(k, self.d1[k], "D1", cfg, info_rame)
                    skor_d1[k] = s["skor"]
                    if "D1" in cfg["timeframe"]:
                        hasil.append(s)
                except Exception:
                    continue
        if "H1" in cfg["timeframe"]:
            log(f"Unduh data H1 untuk {len(stat)} saham likuid ...")
            h1 = unduh(sorted(stat), "60d", "1h")
            for k, df in h1.items():
                try:
                    hasil.append(nilai_saham(k, df, "H1", cfg, info_rame))
                except Exception:
                    continue

        self.terakhir = {"likuid": len(stat), "rame": len(info_rame), "berita": len(berita),
                         "kandidat": sorted(hasil, key=lambda s: (s["skor"], stat[s["kode"]]["nilai"]),
                                            reverse=True)[:5]}
        lolos = [s for s in hasil if s["skor"] >= cfg["skor_minimal"]]
        lolos.sort(key=lambda s: (s["skor"], stat[s["kode"]]["nilai"]), reverse=True)
        return [(s, skor_d1.get(s["kode"]), stat[s["kode"]]) for s in lolos]


def jalankan_scan(engine, cfg, ringkasan=False):
    st = muat_state()
    sinyal = engine.scan()
    baru, dilewati = 0, []
    for s, d1skor, stt in sinyal:
        kunci = f"{s['kode']}|{s['tf']}|{s['waktu_bar']:%Y-%m-%d %H}" if s["tf"] == "H1" \
            else f"{s['kode']}|D1|{s['waktu_bar']:%Y-%m-%d}"
        lama = st.get(kunci + "|skor")
        # Kirim kalau belum pernah, atau skornya naik (4 -> 5)
        if lama is not None and int(lama[-1]) >= s["skor"]:
            continue
        if baru >= cfg["maks_sinyal_per_scan"]:
            dilewati.append(f"{s['kode']} {s['tf']} ({s['skor']}/5)")
            st[kunci + "|skor"] = f"{datetime.now(WIB).isoformat()}#{s['skor']}"
            continue
        teks = format_sinyal(s, d1skor, stt["chg"], stt["nilai"])
        kirim_telegram(cfg, teks)
        st[kunci + "|skor"] = f"{datetime.now(WIB).isoformat()}#{s['skor']}"
        baru += 1
    if dilewati:
        kirim_telegram(cfg, "📋 <b>Sinyal lain (belum dirinci):</b> " + ", ".join(dilewati))
    simpan_state(st)
    log(f"Scan selesai: {len(sinyal)} lolos, {baru} sinyal baru dikirim")
    if ringkasan or (cfg.get("kirim_ringkasan_tiap_scan") and baru == 0):
        t = getattr(engine, "terakhir", None) or {}
        baris = [f"🔎 <b>Scan {datetime.now(WIB):%d/%m %H:%M} selesai</b>",
                 f"Saham likuid: {t.get('likuid', 0)} · lagi rame: {t.get('rame', 0)} · "
                 f"masuk berita: {t.get('berita', 0)}",
                 f"Sinyal baru: {baru}"]
        if t.get("kandidat"):
            baris.append("\n<b>Paling dekat ke sinyal:</b>")
            for s in t["kandidat"]:
                belum = [x.split(" (")[0] for ok, x in s["poin"] if not ok]
                baris.append(f"• {s['kode']} {s['tf']} — {s['skor']}/5 "
                             f"(kurang: {html.escape(', '.join(belum)[:80]) or '-'})")
        kirim_telegram(cfg, "\n".join(baris))


def jam_bursa(now):
    if now.weekday() >= 5:
        return False
    menit = now.hour * 60 + now.minute
    tutup = 16 * 60 + 15
    return 8 * 60 + 55 <= menit <= tutup


# ------------------------------------------------------------- perintah
def cari_chat_id(cfg):
    token = cfg["telegram_bot_token"].strip()
    if not token:
        print("Isi dulu telegram_bot_token di config.json")
        return
    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20).json()
    if not r.get("ok"):
        print("Token salah atau tidak valid:", r)
        return
    chats = {}
    for u in r.get("result", []):
        m = u.get("message") or u.get("channel_post") or {}
        c = m.get("chat")
        if c:
            chats[c["id"]] = c.get("first_name") or c.get("title") or c.get("username")
    if not chats:
        print("Belum ada pesan. Buka bot lu di Telegram, klik START / kirim 'halo', lalu jalankan lagi.")
        return
    for cid, nama in chats.items():
        print(f"Chat ID: {cid}  ({nama})")
    print("Salin angka Chat ID itu ke config.json bagian telegram_chat_id")


def main():
    ap = argparse.ArgumentParser(description="Polem Stock Scanner")
    ap.add_argument("--sekali", action="store_true", help="scan sekali lalu selesai")
    ap.add_argument("--paksa", action="store_true", help="scan walau di luar jam bursa")
    ap.add_argument("--cron", action="store_true",
                    help="mode server: scan sekali, lewati kalau di luar jam bursa")
    ap.add_argument("--tes-telegram", action="store_true")
    ap.add_argument("--cari-chat-id", action="store_true")
    a = ap.parse_args()
    cfg = muat_config()

    if a.cari_chat_id:
        return cari_chat_id(cfg)
    if a.tes_telegram:
        ok = kirim_telegram(cfg, "✅ <b>Polem Stock Scanner</b> nyambung ke Telegram lu!")
        print("Berhasil!" if ok else "Gagal, cek token & chat id.")
        return

    if a.cron:
        if not jam_bursa(datetime.now(WIB)) and not a.paksa:
            log("Di luar jam bursa, scan dilewati.")
            return
        return jalankan_scan(Engine(cfg), cfg, ringkasan=a.paksa)

    engine = Engine(cfg)
    if a.sekali:
        return jalankan_scan(engine, cfg, ringkasan=True)

    kirim_telegram(cfg, "🚀 <b>Polem Stock Scanner</b> aktif. Scan tiap "
                        f"{cfg['interval_scan_menit']} menit selama jam bursa.")
    info_tutup = False
    while True:
        now = datetime.now(WIB)
        if jam_bursa(now) or a.paksa:
            info_tutup = False
            try:
                jalankan_scan(engine, cfg)
            except Exception:
                log("Error saat scan:\n" + traceback.format_exc())
            time.sleep(cfg["interval_scan_menit"] * 60)
        else:
            if not info_tutup:
                log("Di luar jam bursa, standby ...")
                info_tutup = True
                engine.d1_waktu = None  # paksa data baru besok pagi
            time.sleep(60)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nDihentikan.")
        sys.exit(0)
