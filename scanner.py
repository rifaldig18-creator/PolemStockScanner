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
    "rsi_max": 80,
    "bar_breakout": 20,
    "top_nilai_dianggap_rame": 30,
    "naik_persen_dianggap_rame": 4.0,
    "sumber_berita_rss": ["https://www.cnbcindonesia.com/market/rss"],
    "naik_persen_alert": 7.0,
    "ringkasan_hijau_merah": True,
    "gorengan_kali_volume": 5.0,
    "gorengan_nilai_min_juta": 1000,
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
SAHAM_BARU = set()  # kode yang baru muncul di daftar (baru listing)


def ambil_daftar_saham():
    """Daftar SEMUA saham BEI, digabung dari beberapa sumber, di-cache 7 hari."""
    # 1) file buatan lu sendiri (selalu diprioritaskan)
    if os.path.exists(FILE_DAFTAR):
        kode = _baca_kode(FILE_DAFTAR)
        if kode:
            log(f"Daftar saham dari daftar_saham.txt: {len(kode)} kode")
            return kode
    # 2) cache yang masih segar
    if os.path.exists(FILE_CACHE_IDX):
        umur = time.time() - os.path.getmtime(FILE_CACHE_IDX)
        kode = _baca_kode(FILE_CACHE_IDX)
        if kode and len(kode) > 300 and umur < 7 * 86400:
            log(f"Daftar saham dari cache: {len(kode)} kode")
            return kode
    # 3) ambil dari banyak sumber, lalu digabung
    semua = set()
    for nama, fungsi in (("IDX", _dari_idx), ("Wikipedia", _dari_wikipedia),
                         ("Yahoo", _dari_yahoo)):
        try:
            hasil = fungsi()
            log(f"  sumber {nama}: {len(hasil)} kode")
            semua |= hasil
        except Exception as e:
            log(f"  sumber {nama} gagal: {str(e)[:80]}")
    if len(semua) > 300:
        semua |= set(CADANGAN_SAHAM)
        kode = sorted(semua)
        if os.path.exists(FILE_CACHE_IDX):
            lama = set(_baca_kode(FILE_CACHE_IDX))
            if len(lama) > 300:
                SAHAM_BARU.update(semua - lama)
        with open(FILE_CACHE_IDX, "w", encoding="utf-8") as f:
            f.write("\n".join(kode))
        log(f"Daftar SEMUA saham BEI: {len(kode)} kode")
        return kode
    # 4) cache lama, atau cadangan
    if os.path.exists(FILE_CACHE_IDX):
        kode = _baca_kode(FILE_CACHE_IDX)
        if kode:
            log(f"Daftar saham dari cache lama: {len(kode)} kode")
            return kode
    log(f"Pakai daftar cadangan ({len(CADANGAN_SAHAM)} saham likuid).")
    return sorted(set(CADANGAN_SAHAM))


def _dari_idx():
    url = ("https://www.idx.co.id/primary/StockData/GetSecuritiesStock"
           "?start=0&length=9999&code=&sector=&board=&language=id-id")
    data = requests.get(url, headers=UA, timeout=20).json().get("data", [])
    return {d["Code"].strip().upper() for d in data if d.get("Code")}


def _dari_wikipedia():
    judul = "Daftar_perusahaan_yang_tercatat_di_Bursa_Efek_Indonesia"
    ua = {"User-Agent": "PolemStockScanner/1.0 (personal stock screener)"}
    kode = set()
    raw = requests.get(f"https://id.wikipedia.org/w/index.php?title={judul}&action=raw",
                       headers=ua, timeout=30).text
    kode |= set(re.findall(r"IDX\s*[|:]\s*([A-Z]{4})\b", raw))
    if len(kode) < 300:
        h = requests.get(f"https://id.wikipedia.org/wiki/{judul}", headers=ua, timeout=30).text
        teks = html.unescape(re.sub(r"<[^>]+>", " ", h))
        kode |= set(re.findall(r"IDX\s*:\s*([A-Z]{4})\b", teks))
    return kode


def _dari_yahoo():
    import yfinance as yf
    q = yf.EquityQuery("eq", ["exchange", "JKT"])
    kode, offset = set(), 0
    while offset < 3000:
        r = yf.screen(q, size=250, offset=offset, sortField="intradaymarketcap", sortAsc=False)
        quotes = r.get("quotes", [])
        for x in quotes:
            sym = x.get("symbol", "")
            if sym.endswith(".JK") and len(sym) == 7:
                kode.add(sym[:4])
        if len(quotes) < 250:
            break
        offset += 250
    return kode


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


# ------------------------------------------------------------ kondisi IHSG
def kondisi_ihsg():
    try:
        import yfinance as yf
        df = yf.download(["^JKSE"], period="1y", interval="1d", auto_adjust=False,
                         threads=False, progress=False, group_by="ticker")
        if isinstance(df.columns, pd.MultiIndex):
            df = df["^JKSE"]
        c = df["Close"].dropna()
        harga, prev = float(c.iloc[-1]), float(c.iloc[-2])
        e20, e50 = float(ema(c, 20).iloc[-1]), float(ema(c, 50).iloc[-1])
        if harga > e20 > e50:
            tren = "🟢 tren naik"
        elif harga < e20 < e50:
            tren = "🔴 tren turun"
        else:
            tren = "🟡 sideways"
        return {"harga": harga, "chg": (harga / prev - 1) * 100, "tren": tren}
    except Exception:
        return None


def teks_ihsg(ih):
    if not ih:
        return ""
    t = f"📊 IHSG {rupiah(ih['harga'])} ({ih['chg']:+.1f}%) · {ih['tren']}"
    if "turun" in ih["tren"]:
        t += " — market lagi lemah, hati-hati"
    return t


# ------------------------------------------------------- radar berita & narasi
# Peta narasi: kata kunci di berita -> saham yang biasanya ikut gerak.
# Bisa ditambah/diubah sendiri lewat file narasi.json (lihat PANDUAN.md).
NARASI_DEFAULT = {
    "Haji Isam / Amran": {"kata": ["haji isam", "jhonlin", "amran"],
                          "saham": ["JARR", "PGUN", "TEBE", "PACK", "BYAN", "FAST", "RANS"]},
    "Prajogo Pangestu": {"kata": ["prajogo", "barito"],
                         "saham": ["BREN", "CUAN", "TPIA", "BRPT", "PTRO", "CDIA"]},
    "Grup Bakrie": {"kata": ["bakrie"],
                    "saham": ["BUMI", "BRMS", "DEWA", "ENRG", "UNSP", "BNBR", "VKTR"]},
    "Happy Hapsoro": {"kata": ["hapsoro", "happy hapsoro"], "saham": ["RAJA", "RATU"]},
    "Aguan / Agung Sedayu": {"kata": ["aguan", "agung sedayu", "pik 2", "pik2"],
                             "saham": ["PANI", "CBDK"]},
    "Boy Thohir / Adaro": {"kata": ["boy thohir", "garibaldi thohir", "adaro", "alamtri"],
                           "saham": ["ADRO", "AADI", "ADMR"]},
    "MNC / Hary Tanoe": {"kata": ["hary tanoe", "mnc group"],
                         "saham": ["MNCN", "BMTR", "BHIT", "KPIG", "IPTV"]},
    "Grup Salim": {"kata": ["grup salim", "anthoni salim"], "saham": ["INDF", "ICBP", "DNET"]},
    "Sinar Mas": {"kata": ["sinar mas", "sinarmas"], "saham": ["INKP", "TKIM", "SMAR", "DSSA"]},
    "Lippo": {"kata": ["lippo", "riady"], "saham": ["LPKR", "LPCK", "SILO", "MLPL"]},
    "Emtek": {"kata": ["emtek", "sariaatmadja"], "saham": ["EMTK", "SCMA", "BUKA"]},
    "Danantara / BUMN": {"kata": ["danantara", "bumn"],
                         "saham": ["BBRI", "BMRI", "BBNI", "BBTN", "TLKM", "PGAS", "PTBA",
                                   "ANTM", "TINS", "SMGR", "JSMR"]},
    "Emas": {"kata": ["harga emas", "emas dunia", "tambang emas"],
             "saham": ["ANTM", "MDKA", "BRMS", "PSAB", "ARCI", "HRTA", "AMMN"]},
    "Nikel / Baterai EV": {"kata": ["nikel", "baterai", "kendaraan listrik", "smelter"],
                           "saham": ["INCO", "NCKL", "MBMA", "ANTM", "VKTR"]},
    "Batubara": {"kata": ["batu bara", "batubara", "newcastle"],
                 "saham": ["ADRO", "PTBA", "ITMG", "BUMI", "HRUM", "INDY", "BYAN"]},
    "Sawit / CPO": {"kata": ["cpo", "sawit", "biodiesel", "b40", "b50"],
                    "saham": ["AALI", "LSIP", "SSMS", "DSNG", "TAPG", "SGRO", "JARR"]},
    "Data center / AI": {"kata": ["data center", "pusat data", "kecerdasan buatan"],
                         "saham": ["DCII", "MTEL", "TLKM", "EMTK"]},
    "Suku bunga BI": {"kata": ["bi rate", "suku bunga acuan", "pemangkasan suku bunga"],
                      "saham": ["BBRI", "BMRI", "BBCA", "BSDE", "CTRA", "PWON", "SMRA"]},
}

AKSI_KORPORASI = {
    "Right issue": ["right issue", "rights issue", "hmetd"],
    "Private placement": ["private placement", "pmthmetd", "tanpa hmetd"],
    "Stock split": ["stock split", "pemecahan saham"],
    "Buyback": ["buyback", "buy back", "pembelian kembali saham"],
    "Dividen": ["dividen"],
    "Akuisisi": ["akuisisi", "mengakuisisi", "diakuisisi", "caplok", "ambil alih", "pengambilalihan"],
    "Tender offer": ["tender offer", "penawaran tender"],
    "Merger": ["merger", "penggabungan usaha"],
    "RUPSLB": ["rupslb", "rups luar biasa"],
    "Kontrak / proyek baru": ["kontrak baru", "proyek baru", "teken kontrak", "kantongi kontrak"],
    "Kinerja melonjak": ["laba melonjak", "laba melesat", "laba naik", "laba bersih naik",
                         "pendapatan melonjak", "kinerja moncer"],
    "Masuk indeks": ["msci", "ftse", "lq45", "idx80", "masuk indeks"],
    "UMA / suspensi": ["unusual market activity", " uma ", "suspensi", "disuspensi", "gembok"],
}

KATA_IPO = ["ipo", "penawaran umum perdana", "bookbuilding", "book building",
            "pencatatan perdana", "listing perdana", "calon emiten", "e-ipo", "penjamin emisi"]

KATA_PASAR = ["saham", "emiten", "ihsg", "bursa", "tbk", "ipo", "dividen", "investor"]

QUERY_BERITA_DEFAULT = [
    "saham", "IHSG hari ini", "emiten", "saham melesat", "saham ARA",
    "aksi korporasi emiten", "right issue saham", "akuisisi emiten", "buyback saham",
    "keterbukaan informasi BEI", "IPO saham BEI", "jadwal IPO saham", "penjamin emisi IPO",
    "saham konglomerat",
]


def muat_narasi():
    narasi = {k: dict(v) for k, v in NARASI_DEFAULT.items()}
    path = os.path.join(FOLDER, "narasi.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                for nama, isi in json.load(f).items():
                    if isinstance(isi, dict) and isi.get("kata"):
                        narasi[nama] = {"kata": [x.lower() for x in isi["kata"]],
                                        "saham": [x.upper() for x in isi.get("saham", [])]}
        except Exception as e:
            log(f"narasi.json tidak terbaca: {e}")
    return narasi


def _url_gnews(q):
    from urllib.parse import quote_plus
    return (f"https://news.google.com/rss/search?q={quote_plus(q + ' when:1d')}"
            "&hl=id&gl=ID&ceid=ID:id")


def radar_berita(cfg, kode_valid, narasi):
    """Ambil berita 24 jam terakhir dari banyak sumber, lalu tandai:
    saham yang disebut, narasi yang aktif, aksi korporasi, dan berita IPO."""
    urls = list(cfg.get("sumber_berita_rss", []))
    urls += [_url_gnews(q) for q in cfg.get("query_berita", QUERY_BERITA_DEFAULT)]
    urls += [_url_gnews("saham " + isi["kata"][0]) for isi in narasi.values()]
    batas = datetime.now(WIB) - timedelta(hours=24)
    items, dilihat = [], set()
    for url in dict.fromkeys(urls):
        try:
            r = requests.get(url, headers=UA, timeout=15)
            root = ET.fromstring(r.content)
        except Exception:
            continue
        for it in root.iter("item"):
            judul = html.unescape((it.findtext("title") or "").strip())
            kunci = re.sub(r"\W+", "", judul.lower())[:120]
            if not judul or kunci in dilihat:
                continue
            tgl = it.findtext("pubDate")
            try:
                if tgl and parsedate_to_datetime(tgl) < batas:
                    continue
            except Exception:
                pass
            dilihat.add(kunci)
            items.append(_analisa_judul(judul, it.findtext("link") or "", kode_valid, narasi))
        time.sleep(0.2)

    per_kode, per_narasi = {}, {}
    for it in items:
        for k in it["kode"]:
            per_kode.setdefault(k, []).append(it)
        for n in it["narasi"]:
            per_narasi.setdefault(n, []).append(it)
    return {"items": items, "per_kode": per_kode, "per_narasi": per_narasi,
            "ipo": [it for it in items if it["ipo"]]}


def _analisa_judul(judul, link, kode_valid, narasi):
    low = " " + judul.lower() + " "
    kode = set(re.findall(r"\(([A-Z]{4})\)", judul))
    if any(k in low for k in KATA_PASAR):
        kode |= set(re.findall(r"\b([A-Z]{4})\b", judul))
    kode &= kode_valid
    nar = {n for n, isi in narasi.items() if any(k in low for k in isi["kata"])}
    aksi = {a for a, kata in AKSI_KORPORASI.items() if any(k in low for k in kata)} if kode else set()
    ipo = any(k in low for k in KATA_IPO)
    return {"judul": judul, "link": link, "kode": kode, "narasi": nar, "aksi": aksi, "ipo": ipo}


def katalis_saham(kode, radar, narasi):
    """Alasan berita/narasi untuk satu saham (list teks pendek)."""
    if not radar:
        return []
    alasan = []
    berita = radar["per_kode"].get(kode, [])
    aksi = sorted({a for it in berita for a in it["aksi"]})
    if aksi:
        alasan.append("aksi korporasi: " + ", ".join(aksi))
    for n, isi in narasi.items():
        if kode in isi["saham"] and radar["per_narasi"].get(n):
            alasan.append(f"narasi {n}")
    if berita:
        alasan.append(f"{len(berita)} berita: \"{berita[0]['judul'][:80]}\"")
    return alasan


def link_berita(items, maks=3):
    out = []
    for it in items[:maks]:
        j = html.escape(it["judul"][:110])
        out.append(f"• <a href=\"{html.escape(it['link'])}\">{j}</a>" if it["link"] else f"• {j}")
    return out


# ------------------------------------------------------- checklist 5 poin
def nilai_saham(kode, df, tf, cfg, info_rame, katalis):
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    harga = float(c.iloc[-1])
    poin = []

    # 1. Katalis: berita / narasi / aksi korporasi
    poin.append((bool(katalis), "📰 Katalis: " + ("; ".join(katalis) if katalis else "tidak ada")))

    # 2. Volume meledak
    rata = float(v.iloc[-21:-1].mean())
    rasio = float(v.iloc[-1]) / rata if rata > 0 else 0
    poin.append((rasio >= cfg["kali_volume"], f"🔥 Volume meledak ({rasio:.1f}x rata-rata)"))

    # 3. Uang masuk: top nilai transaksi / top gainer
    alasan = info_rame.get(kode, [])
    poin.append((bool(alasan), "💰 Uang masuk: " + ("; ".join(alasan) if alasan else "belum")))

    # 4. Momentum harga: breakout
    n = cfg["bar_breakout"]
    level = float(h.iloc[-n - 1:-1].max())
    poin.append((harga > level, f"🚀 Breakout high {n} candle ({rupiah(level)})"))

    # 5. Tren & RSI di timeframe ini
    e9, e21 = float(ema(c, 9).iloc[-1]), float(ema(c, 21).iloc[-1])
    if tf == "H1":
        acuan, nama_acuan = vwap_hari_ini(df), "VWAP"
    else:
        acuan, nama_acuan = float(ema(c, 50).iloc[-1]), "EMA50"
    r = rsi(c)
    r_now, r_prev = float(r.iloc[-1]), float(r.iloc[-2])
    ok = harga > acuan and e9 > e21 and cfg["rsi_min"] <= r_now <= cfg["rsi_max"]
    poin.append((ok, f"📈 Tren {tf}: di atas {nama_acuan} ({rupiah(acuan)}), "
                     f"EMA9{'>' if e9 > e21 else '<'}EMA21, RSI {r_now:.0f}"))

    skor = sum(1 for ok, _ in poin if ok)

    # Rencana trading (patokan, bukan saran)
    sl = bulat_bawah(float(l.iloc[-3:].min())) - fraksi(harga)  # di bawah low 3 candle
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


def format_sinyal(s, d1_info, perubahan, nilai_hari, ihsg=None, berita=None):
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
    if berita:
        baris.append("🗞 <b>Kenapa rame:</b>")
        baris += link_berita(berita, 2)
    if ihsg:
        baris.append(teks_ihsg(ihsg))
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
        self.narasi = muat_narasi()
        self.radar = None
        self.d1 = {}
        self.d1_waktu = None
        self.info = {}

    def jalankan_radar(self):
        log("Radar berita, narasi, aksi korporasi & IPO ...")
        self.radar = radar_berita(self.cfg, set(self.kode), self.narasi)
        r = self.radar
        log(f"  {len(r['items'])} berita · {len(r['per_kode'])} saham disebut · "
            f"{len(r['per_narasi'])} narasi aktif · {len(r['ipo'])} berita IPO")

    def harga(self, kode_list):
        """{kode: {harga, chg, nilai}} — pakai data D1 kalau ada, kalau belum unduh singkat."""
        kurang = [k for k in kode_list if k not in self.info]
        if kurang:
            for k, df in unduh(kurang, "1mo", "1d").items():
                self._isi_info(k, df)
        return {k: self.info[k] for k in kode_list if k in self.info}

    def _isi_info(self, k, df):
        try:
            c = df["Close"]
            self.info[k] = {"harga": float(c.iloc[-1]), "chg": (float(c.iloc[-1]) / float(c.iloc[-2]) - 1) * 100,
                            "nilai": float(c.iloc[-1] * df["Volume"].iloc[-1])}
        except Exception:
            pass

    def refresh_d1(self, paksa=False):
        if not paksa and self.d1_waktu and datetime.now(WIB) - self.d1_waktu < timedelta(minutes=30):
            return
        log(f"Unduh data D1 untuk {len(self.kode)} saham ...")
        self.d1 = unduh(self.kode, "1y", "1d")
        self.d1_waktu = datetime.now(WIB)
        for k, df in self.d1.items():
            self._isi_info(k, df)
        log(f"  dapat {len(self.d1)} saham")

    def scan(self):
        cfg = self.cfg
        self.refresh_d1()
        self.ihsg = kondisi_ihsg()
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

        # Uang masuk: top nilai transaksi & top gainer
        if self.radar is None:
            self.jalankan_radar()
        top = sorted(stat, key=lambda k: stat[k]["nilai"], reverse=True)[:cfg["top_nilai_dianggap_rame"]]
        info_rame = {}
        for k in stat:
            alasan = []
            if k in top:
                alasan.append(f"top {top.index(k) + 1} nilai transaksi")
            if stat[k]["chg"] >= cfg["naik_persen_dianggap_rame"]:
                alasan.append(f"top gainer {stat[k]['chg']:+.1f}%")
            if alasan:
                info_rame[k] = alasan
        katalis = {k: katalis_saham(k, self.radar, self.narasi) for k in stat}
        log(f"Uang masuk: {len(info_rame)} saham · ada katalis: {sum(1 for v in katalis.values() if v)}")

        hasil, hasil_d1 = [], []
        skor_d1 = {}
        if "D1" in cfg["timeframe"] or "H1" in cfg["timeframe"]:
            for k in stat:
                try:
                    s = nilai_saham(k, self.d1[k], "D1", cfg, info_rame, katalis[k])
                    skor_d1[k] = s["skor"]
                    hasil_d1.append(s)
                    if "D1" in cfg["timeframe"]:
                        hasil.append(s)
                except Exception:
                    continue
        if "H1" in cfg["timeframe"]:
            log(f"Unduh data H1 untuk {len(stat)} saham likuid ...")
            h1 = unduh(sorted(stat), "60d", "1h")
            for k, df in h1.items():
                try:
                    hasil.append(nilai_saham(k, df, "H1", cfg, info_rame, katalis.get(k, [])))
                except Exception:
                    continue

        self.hasil_d1 = sorted(hasil_d1, key=lambda s: (s["skor"], stat[s["kode"]]["nilai"]),
                               reverse=True)
        self.stat = stat
        self.terakhir = {"likuid": len(stat), "rame": len(info_rame), "berita": len(self.radar["per_kode"]),
                         "kandidat": sorted(hasil, key=lambda s: (s["skor"], stat[s["kode"]]["nilai"]),
                                            reverse=True)[:5]}
        lolos = [s for s in hasil if s["skor"] >= cfg["skor_minimal"]]
        lolos.sort(key=lambda s: (s["skor"], stat[s["kode"]]["nilai"]), reverse=True)
        return [(s, skor_d1.get(s["kode"]), stat[s["kode"]]) for s in lolos]


def jalankan_scan(engine, cfg, ringkasan=False):
    st = muat_state()
    engine.jalankan_radar()
    sinyal = engine.scan()
    kirim_alert_berita(engine, cfg, st)
    kirim_saham_terbang(engine, cfg, st)
    kirim_radar_gorengan(engine, cfg, st)
    pagi = datetime.now(WIB).hour < 10 and f"PAGI|{datetime.now(WIB):%Y-%m-%d}" not in st
    kirim_ringkasan_hijau_merah(engine, cfg, st, semua=pagi or ringkasan)
    baru, dilewati = 0, []
    for s, d1skor, stt in sinyal:
        kunci = f"{s['kode']}|{s['tf']}|{s['waktu_bar']:%Y-%m-%d %H}" if s["tf"] == "H1" \
            else f"{s['kode']}|D1|{s['waktu_bar']:%Y-%m-%d}"
        lama = st.get(kunci + "|skor")
        # Kirim kalau belum pernah, atau skornya naik (4 -> 5)
        if lama is not None and int(lama.split("#")[1]) >= s["skor"]:
            continue
        if baru >= cfg["maks_sinyal_per_scan"]:
            dilewati.append(f"{s['kode']} {s['tf']} ({s['skor']}/5)")
            st[kunci + "|skor"] = f"{datetime.now(WIB).isoformat()}#{s['skor']}#{s['harga']:.0f}"
            continue
        teks = format_sinyal(s, d1skor, stt["chg"], stt["nilai"], getattr(engine, "ihsg", None),
                             (engine.radar or {}).get("per_kode", {}).get(s["kode"]))
        kirim_telegram(cfg, teks)
        st[kunci + "|skor"] = f"{datetime.now(WIB).isoformat()}#{s['skor']}#{s['harga']:.0f}"
        baru += 1
    if dilewati:
        kirim_telegram(cfg, "📋 <b>Sinyal lain (belum dirinci):</b> " + ", ".join(dilewati))
    now = datetime.now(WIB)
    hari = f"{now:%Y-%m-%d}"
    if now.weekday() < 5 and now.hour < 10 and f"PAGI|{hari}" not in st:
        kirim_watchlist_pagi(engine, cfg)
        st[f"PAGI|{hari}"] = now.isoformat()
    if now.weekday() < 5 and (now.hour, now.minute) >= (15, 50) and f"SORE|{hari}" not in st:
        kirim_rekap_sore(engine, cfg, st, hari)
        st[f"SORE|{hari}"] = now.isoformat()
    simpan_state(st)
    log(f"Scan selesai: {len(sinyal)} lolos, {baru} sinyal baru dikirim")
    if ringkasan or (cfg.get("kirim_ringkasan_tiap_scan") and baru == 0):
        t = getattr(engine, "terakhir", None) or {}
        baris = [f"🔎 <b>Scan {datetime.now(WIB):%d/%m %H:%M} selesai</b>",
                 f"Saham likuid: {t.get('likuid', 0)} · lagi rame: {t.get('rame', 0)} · "
                 f"disebut di berita: {t.get('berita', 0)}",
                 f"Sinyal baru: {baru}"]
        if t.get("kandidat"):
            baris.append("\n<b>Paling dekat ke sinyal:</b>")
            for s in t["kandidat"]:
                belum = [x.split(" (")[0] for ok, x in s["poin"] if not ok]
                baris.append(f"• {s['kode']} {s['tf']} — {s['skor']}/5 "
                             f"(kurang: {html.escape(', '.join(belum)[:80]) or '-'})")
        kirim_telegram(cfg, "\n".join(baris))


def _baris_saham(kode, info, tanda=""):
    if kode not in info:
        return f"• {kode}{tanda}"
    x = info[kode]
    ikon = "🟢" if x["chg"] > 0 else ("🔴" if x["chg"] < 0 else "⚪")
    return f"{ikon} <b>{kode}</b> {rupiah(x['harga'])} ({x['chg']:+.1f}%) · {miliar(x['nilai'])}{tanda}"


def kirim_alert_berita(engine, cfg, st):
    """Alert langsung: narasi yang lagi aktif, aksi korporasi, IPO, saham baru listing."""
    r = engine.radar
    if not r:
        return
    sekarang = datetime.now(WIB).isoformat()

    def baru(item):
        k = "B|" + re.sub(r"\W+", "", item["judul"].lower())[:80]
        if k in st:
            return False
        st[k] = sekarang
        return True

    # 1) Radar narasi
    for nama, items in r["per_narasi"].items():
        segar = [it for it in items if baru(dict(it, judul="N" + nama + it["judul"]))]
        if not segar:
            continue
        saham = engine.narasi[nama]["saham"]
        info = engine.harga(saham)
        urut = sorted(saham, key=lambda k: info.get(k, {}).get("chg", -99), reverse=True)
        teks = [f"🚨 <b>RADAR NARASI: {html.escape(nama)}</b>",
                f"{len(items)} berita 24 jam terakhir ({len(segar)} baru):"]
        teks += link_berita(segar, 3)
        teks.append("\n<b>Saham terkait:</b>")
        teks += [_baris_saham(k, info) for k in urut]
        teks.append("<i>Narasi bisa sudah 'priced in'. Cek chart & antrian di Stockbit.</i>")
        kirim_telegram(cfg, "\n".join(teks))

    # 2) Aksi korporasi
    aksi = [it for it in r["items"] if it["aksi"] and baru(dict(it, judul="A" + it["judul"]))]
    if aksi:
        kode = sorted({k for it in aksi for k in it["kode"]})
        info = engine.harga(kode)
        teks = ["🏢 <b>AKSI KORPORASI / BERITA EMITEN</b>"]
        for it in aksi[:10]:
            teks.append(f"\n<b>{', '.join(sorted(it['kode']))}</b> — {', '.join(sorted(it['aksi']))}")
            teks += link_berita([it], 1)
            teks += [_baris_saham(k, info) for k in sorted(it["kode"])]
        kirim_telegram(cfg, "\n".join(teks))

    # 3) IPO
    ipo = [it for it in r["ipo"] if baru(dict(it, judul="I" + it["judul"]))]
    if ipo:
        teks = ["🆕 <b>RADAR IPO</b> — berita IPO / calon emiten 24 jam terakhir:"]
        teks += link_berita(ipo, 8)
        teks.append("\n<b>Cek sebelum ikut IPO:</b> prospektus & jadwal di e-ipo.co.id · siapa penjamin "
                    "emisi (rekam jejak IPO sebelumnya) · pemegang saham & direksi · dana IPO dipakai "
                    "untuk apa · valuasi (PER/PBV) vs emiten sejenis · jumlah saham beredar (free float).")
        kirim_telegram(cfg, "\n".join(teks))

    # 4) Kode saham baru muncul di bursa
    baru_listing = sorted(k for k in SAHAM_BARU if f"LIST|{k}" not in st)
    if baru_listing:
        info = engine.harga(baru_listing)
        teks = ["🔔 <b>SAHAM BARU TERCATAT DI BURSA</b>"]
        for k in baru_listing:
            teks.append(_baris_saham(k, info))
            teks += link_berita(r["per_kode"].get(k, []), 2)
            st[f"LIST|{k}"] = sekarang
        kirim_telegram(cfg, "\n".join(teks))


def kirim_saham_terbang(engine, cfg, st):
    """Saham naik tinggi hari ini: kirim + jelaskan kenapa (berita/narasi/aksi korporasi)."""
    batas = cfg.get("naik_persen_alert", 7.0)
    hari = f"{datetime.now(WIB):%Y-%m-%d}"
    terbang = [(k, x) for k, x in engine.info.items()
               if x["chg"] >= batas and x["nilai"] >= 1e9 and f"TERBANG|{k}|{hari}" not in st]
    if not terbang:
        return
    terbang.sort(key=lambda kx: kx[1]["chg"], reverse=True)
    teks = [f"🚀 <b>SAHAM TERBANG ≥{batas:.0f}% HARI INI</b> — kenapa naik?"]
    for k, x in terbang[:12]:
        st[f"TERBANG|{k}|{hari}"] = datetime.now(WIB).isoformat()
        alasan = katalis_saham(k, engine.radar, engine.narasi)
        teks.append("\n" + _baris_saham(k, engine.info))
        if alasan:
            teks.append("   ↳ " + html.escape("; ".join(alasan)))
            teks += link_berita((engine.radar or {}).get("per_kode", {}).get(k, []), 1)
        else:
            teks.append("   ↳ belum ketemu berita — bisa teknikal/bandar, waspada gorengan")
    kirim_telegram(cfg, "\n".join(teks))


def batas_ara(harga_kemarin):
    """Batas auto reject atas BEI (persen)."""
    if harga_kemarin <= 200:
        return 35.0
    if harga_kemarin <= 5000:
        return 25.0
    return 20.0


def kirim_radar_gorengan(engine, cfg, st):
    """Cek SEMUA saham (termasuk yang kecil): volume anomali, nyaris ARA, akumulasi senyap."""
    hari = f"{datetime.now(WIB):%Y-%m-%d}"
    min_nilai = cfg.get("gorengan_nilai_min_juta", 1000) * 1e6
    kali = cfg.get("gorengan_kali_volume", 5.0)
    temuan = []
    for k, df in engine.d1.items():
        try:
            c, v = df["Close"], df["Volume"]
            if len(c) < 30:
                continue
            harga, kemarin = float(c.iloc[-1]), float(c.iloc[-2])
            chg = (harga / kemarin - 1) * 100
            nilai = harga * float(v.iloc[-1])
            rata = float(v.iloc[-21:-1].mean())
            rasio = float(v.iloc[-1]) / rata if rata > 0 else 0
            tanda = []
            ara = batas_ara(kemarin)
            if chg >= 0.8 * ara and nilai >= min_nilai / 2:
                tanda.append(f"nyaris/kena ARA (batas {ara:.0f}%)")
            if rasio >= kali and chg >= 2 and nilai >= min_nilai:
                tanda.append(f"volume anomali {rasio:.0f}x")
            v5, c5 = v.iloc[-5:], c.iloc[-5:]
            rata_lama = float(v.iloc[-25:-5].mean())
            rentang = (float(c5.max()) / float(c5.min()) - 1) * 100
            chg5 = (harga / float(c.iloc[-6]) - 1) * 100
            if (rata_lama > 0 and float(v5.mean()) >= 2 * rata_lama and rentang <= 6
                    and -2 <= chg5 <= 4 and float((c5 * v5).mean()) >= min_nilai):
                tanda.append(f"akumulasi senyap (vol 5 hari {float(v5.mean()) / rata_lama:.1f}x, harga datar)")
            if tanda and f"GOR|{k}|{hari}" not in st:
                temuan.append((k, chg, rasio, tanda))
        except Exception:
            continue
    if not temuan:
        return
    temuan.sort(key=lambda t: (t[1], t[2]), reverse=True)
    teks = ["🕵️ <b>RADAR GORENGAN / BANDAR</b> — gerakan nggak biasa:"]
    for k, chg, rasio, tanda in temuan[:12]:
        st[f"GOR|{k}|{hari}"] = datetime.now(WIB).isoformat()
        teks.append("\n" + _baris_saham(k, engine.info))
        teks.append("   ↳ " + "; ".join(tanda))
        alasan = katalis_saham(k, engine.radar, engine.narasi)
        teks.append("   ↳ " + (html.escape("; ".join(alasan)) if alasan else "tanpa berita — murni gerakan pasar/bandar"))
    teks.append("\n<i>Gorengan bisa naik cepat & turun lebih cepat. Cek broker summary & antrian "
                "di Stockbit, pakai SL ketat, jangan all-in.</i>")
    kirim_telegram(cfg, "\n".join(teks))


KATA_POSITIF = ["naik", "melesat", "melonjak", "menguat", "terbang", "meroket", "rekor", "ara",
                "hijau", "rebound", "borong", "net buy", "diburu", "cuan", "laba", "untung",
                "tumbuh", "ekspansi", "upgrade", "target harga", "rekomendasi beli", "buy"]
KATA_NEGATIF = ["turun", "anjlok", "merosot", "melemah", "ambles", "ambrol", "terjun", "rontok",
                "arb", "merah", "koreksi", "rugi", "boncos", "net sell", "dilepas", "lepas saham",
                "jual saham", "divestasi", "gugatan", "digugat", "pailit", "pkpu", "gagal bayar",
                "default", "delisting", "suspensi", "disuspensi", "uma", "downgrade",
                "sell on news", "tekanan", "diperiksa", "tersangka", "kasus"]
AKSI_POSITIF = {"Buyback", "Dividen", "Akuisisi", "Tender offer", "Kontrak / proyek baru",
                "Kinerja melonjak", "Masuk indeks", "Stock split"}
AKSI_NEGATIF = {"UMA / suspensi"}


def _skor_judul(judul, aksi):
    low = " " + re.sub(r"[^a-z0-9 ]", " ", judul.lower()) + " "
    skor = sum(1 for k in KATA_POSITIF if f" {k} " in low or (len(k) > 4 and k in low))
    skor -= sum(1 for k in KATA_NEGATIF if f" {k} " in low or (len(k) > 4 and k in low))
    skor += len(aksi & AKSI_POSITIF) - 2 * len(aksi & AKSI_NEGATIF)
    return skor


def kirim_ringkasan_hijau_merah(engine, cfg, st, semua=False):
    """Ringkasan pendek setelah alert: saham bagus (hijau) & saham jelek (merah) dipisah.
    semua=True: pakai semua berita 24 jam; False: cuma saham yang ada berita baru."""
    r = engine.radar
    if not r or not cfg.get("ringkasan_hijau_merah", True):
        return
    sekarang = datetime.now(WIB).isoformat()
    kandidat = {}  # kode -> {"skor", "alasan": [...]}

    def tambah(kode, skor, alasan):
        x = kandidat.setdefault(kode, {"skor": 0, "alasan": []})
        x["skor"] += skor
        if alasan and alasan not in x["alasan"]:
            x["alasan"].append(alasan)

    ada_baru = False
    for it in r["items"]:
        kunci = "D|" + re.sub(r"\W+", "", it["judul"].lower())[:80]
        baru = kunci not in st
        if baru:
            st[kunci] = sekarang
            ada_baru = ada_baru or bool(it["kode"] or it["narasi"])
        if not (baru or semua):
            continue
        skor = _skor_judul(it["judul"], it["aksi"])
        alasan = ", ".join(sorted(it["aksi"])) or re.sub(r"\s+-\s+[^-]+$", "", it["judul"])[:55]
        for k in it["kode"]:
            tambah(k, skor, alasan)
        for n in it["narasi"]:
            for k in engine.narasi[n]["saham"]:
                tambah(k, 0, f"narasi {n}")
    if not kandidat or not (ada_baru or semua):
        return

    info = engine.harga(sorted(kandidat))
    hijau, merah = [], []
    for k, x in kandidat.items():
        chg = info.get(k, {}).get("chg")
        total = x["skor"]
        if chg is not None:
            total += (2 if chg >= 5 else 1) if chg >= 1 else ((-2 if chg <= -5 else -1) if chg <= -1 else 0)
        if total > 0:
            hijau.append((k, total, chg, x["alasan"]))
        elif total < 0:
            merah.append((k, total, chg, x["alasan"]))

    def baris(k, chg, alasan, ikon):
        harga = f" {rupiah(info[k]['harga'])} ({chg:+.1f}%)" if k in info else ""
        return f"{ikon} <b>{k}</b>{harga} — {html.escape('; '.join(alasan[:2]))[:90]}"

    jam = f"{datetime.now(WIB):%d/%m %H:%M}"
    if hijau:
        hijau.sort(key=lambda t: (t[1], t[2] or 0), reverse=True)
        teks = [f"🟢🟢 <b>RINGKASAN HIJAU</b> · {jam}", "Saham dengan berita/narasi positif:"]
        teks += [baris(k, c, a, "🟢") for k, _, c, a in hijau[:15]]
        kirim_telegram(cfg, "\n".join(teks))
    if merah:
        merah.sort(key=lambda t: (t[1], t[2] or 0))
        teks = [f"🔴🔴 <b>RINGKASAN MERAH</b> · {jam}", "Saham dengan berita negatif / lagi ditekan — hati-hati:"]
        teks += [baris(k, c, a, "🔴") for k, _, c, a in merah[:15]]
        kirim_telegram(cfg, "\n".join(teks))


def jalankan_radar_saja(engine, cfg, ringkasan=False):
    """Mode di luar jam bursa: cuma radar berita/narasi/aksi korporasi/IPO."""
    st = muat_state()
    engine.jalankan_radar()
    kirim_alert_berita(engine, cfg, st)
    kirim_ringkasan_hijau_merah(engine, cfg, st, semua=True)
    simpan_state(st)
    if ringkasan:
        r = engine.radar
        teks = [f"📰 <b>Radar berita {datetime.now(WIB):%d/%m %H:%M}</b>",
                f"{len(r['items'])} berita · {len(r['per_kode'])} saham disebut · "
                f"narasi aktif: {', '.join(r['per_narasi']) or '-'}"]
        top = sorted(r["per_kode"].items(), key=lambda kv: len(kv[1]), reverse=True)[:8]
        if top:
            teks.append("\n<b>Paling sering disebut:</b>")
            for k, items in top:
                teks.append(f"• <b>{k}</b> ({len(items)} berita) — {html.escape(items[0]['judul'][:80])}")
        kirim_telegram(cfg, "\n".join(teks))
    log("Radar selesai.")


def kirim_watchlist_pagi(engine, cfg):
    kandidat = [s for s in getattr(engine, "hasil_d1", []) if s["skor"] >= 3][:10]
    baris = [f"☀️ <b>Watchlist pagi {datetime.now(WIB):%d/%m}</b>"]
    if getattr(engine, "ihsg", None):
        baris.append(teks_ihsg(engine.ihsg))
    if not kandidat:
        baris.append("Belum ada saham dengan skor D1 ≥ 3/5. Tunggu sinyal H1.")
    else:
        baris.append("Saham yang setup harian-nya paling bagus, pantau buat entry:")
        for s in kandidat:
            belum = [x.split(" (")[0] for ok, x in s["poin"] if not ok]
            baris.append(f"• <b>{s['kode']}</b> {rupiah(s['harga'])} — {s['skor']}/5"
                         + (f" (kurang: {html.escape(', '.join(belum))[:70]})" if belum else " ✅ lengkap"))
    kirim_telegram(cfg, "\n".join(baris))


def kirim_rekap_sore(engine, cfg, st, hari):
    data = []
    for k, v in st.items():
        if not k.endswith("|skor") or not v.startswith(hari):
            continue
        bag = v.split("#")
        if len(bag) < 3:
            continue
        kode, tf = k.split("|")[0], k.split("|")[1]
        df = engine.d1.get(kode)
        if df is None:
            continue
        awal, akhir = float(bag[2]), float(df["Close"].iloc[-1])
        data.append((kode, tf, int(bag[1]), awal, akhir, round((akhir / awal - 1) * 100, 1)))
    baris = [f"🌇 <b>Rekap sinyal {datetime.now(WIB):%d/%m}</b>"]
    if getattr(engine, "ihsg", None):
        baris.append(teks_ihsg(engine.ihsg))
    if not data:
        baris.append("Hari ini tidak ada sinyal.")
    else:
        naik = sum(1 for d in data if d[5] > 0)
        baris.append(f"{len(data)} sinyal · {naik} naik · {len(data) - naik} turun/flat")
        for kode, tf, skor, awal, akhir, pct in sorted(data, key=lambda d: d[5], reverse=True)[:20]:
            ikon = "🟢" if pct > 0 else ("🔴" if pct < 0 else "⚪")
            baris.append(f"{ikon} {kode} {tf} ({skor}/5): {rupiah(awal)} → {rupiah(akhir)} ({pct:+.1f}%)")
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
            log("Di luar jam bursa: jalankan radar berita saja.")
            return jalankan_radar_saja(Engine(cfg), cfg)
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
