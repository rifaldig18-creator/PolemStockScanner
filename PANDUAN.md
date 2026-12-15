# Polem Stock Scanner — Panduan Setup

Engine ini scan saham IDX di timeframe **D1 dan H1**, nilai pakai checklist 5 poin,
lalu kirim sinyal ke Telegram kalau skornya 4/5 (hijau) atau 5/5 (kuat).

## Checklist 5 poin (4/5 = 🟢 hijau, 5/5 = 🟢🟢 kuat)
1. **📰 Katalis** — saham disebut di berita, masuk narasi yang lagi aktif (misal Haji Isam/Amran, emas, nikel), atau ada aksi korporasi (right issue, buyback, akuisisi, dividen, tender offer, stock split, dll).
2. **🔥 Volume meledak** — volume ≥ 2x rata-rata 20 candle.
3. **💰 Uang masuk** — top 30 nilai transaksi atau naik ≥ 4% hari ini.
4. **🚀 Breakout** — tembus high 20 candle sebelumnya.
5. **📈 Tren timeframe** — di atas VWAP (H1) / EMA50 (D1), EMA9 > EMA21, RSI 50–80.

## Alert yang dikirim ke Telegram
- **🟢 Sinyal hijau/kuat** — checklist + "Kenapa rame" (link berita) + kondisi IHSG + patokan entry/SL/TP.
- **🚨 Radar narasi** — begitu ada berita soal tokoh/grup/tema, langsung dikirim daftar saham terkaitnya + naik/turun hari ini.
- **🏢 Aksi korporasi** — berita right issue, buyback, akuisisi, dividen, RUPSLB, kontrak baru, masuk indeks, UMA/suspensi.
- **🆕 Radar IPO** — berita IPO/calon emiten/penjamin emisi + checklist yang perlu dicek sebelum ikut IPO.
- **🔔 Saham baru tercatat** — kode baru muncul di bursa.
- **🚀 Saham terbang ≥7%** — plus penjelasan kenapa naik (berita/narasi/aksi korporasi) atau "tanpa berita".
- **🕵️ Radar gorengan/bandar** — dicek di SEMUA saham: volume anomali (≥5x), nyaris ARA, akumulasi senyap (volume naik tapi harga masih datar).
- **☀️ Watchlist pagi**, **🌇 Rekap sore**, dan **📰 Radar berita** jam 06:00 & 19:00 WIB.

## Tambah narasi sendiri
Edit `narasi.json` (di GitHub: klik file → ikon pensil). Contoh:
```
"Tokoh X": {"kata": ["tokoh x", "grup x"], "saham": ["AAAA", "BBBB"]}
```

## Batasan (jujur)
- Data gratis: harga telat ±15 menit, jadwal GitHub bisa molor 5–15 menit.
- Broker summary / bandarmologi dan antrian bid-offer TIDAK tersedia gratis. Itu tetap cek manual di Stockbit.
- Berita dibaca dari judul (Google News, CNBC). Kalau judul nggak nyebut kode saham, bisa kelewat.

Filter dasar: rata-rata nilai transaksi ≥ Rp5 miliar dan harga ≥ 60. Semua angka bisa diubah di `config.json`.

## Langkah 1 — Install Python (sekali aja)
1. Download Python dari python.org, install. **Centang "Add Python to PATH"** di layar pertama.
2. Buka folder ini, klik kolom alamat folder, ketik `cmd`, Enter.
3. Ketik: `pip install -r requirements.txt`

## Langkah 2 — Bikin bot Telegram
1. Di Telegram, cari **@BotFather** (yang ada centang biru).
2. Kirim `/newbot`, kasih nama (misal `Polem Scanner`), lalu username yang berakhiran `bot` (misal `polem_scanner_bot`).
3. BotFather kasih **token** (bentuknya `123456789:ABC...`). Jangan disebar ke siapa pun.
4. Buka `config.json`, tempel token di `"telegram_bot_token": "TOKEN_LU"`. Simpan.

## Langkah 3 — Ambil Chat ID
1. Buka bot lu di Telegram, klik **START**, kirim pesan apa aja (misal `halo`).
2. Di cmd ketik: `python scanner.py --cari-chat-id`
3. Salin angka yang muncul ke `"telegram_chat_id"` di `config.json`. Simpan.
4. Tes: `python scanner.py --tes-telegram` → harus ada pesan masuk di Telegram.

Tidak perlu nomor HP. Cukup token + Chat ID.

## Langkah 4 — Jalankan
- Dobel-klik **`jalankan.bat`**. Jendelanya biarkan terbuka.
- Engine scan tiap 10 menit, Senin–Jumat jam 08:55–16:15 WIB. Di luar itu dia standby.
- Mau coba sekarang di luar jam bursa: `python scanner.py --sekali`

Biar jalan otomatis tiap nyalain PC: tekan `Win + R`, ketik `shell:startup`, Enter,
lalu taruh **shortcut** `jalankan.bat` di folder itu.

## Daftar semua saham
Engine coba ambil daftar lengkap saham dari situs IDX otomatis. Kalau gagal, dia pakai
~135 saham likuid bawaan. Untuk pakai daftar sendiri (misal watchlist Stockbit), bikin file
`daftar_saham.txt` di folder ini, isi kode saham dipisah spasi atau baris baru. File ini
selalu diprioritaskan.

## Catatan penting
- Data harga gratis dari Yahoo Finance **telat ±10–15 menit**. Selalu cek chart realtime di Stockbit sebelum eksekusi.
- Patokan entry/SL/TP di pesan dihitung otomatis (SL di bawah low 3 candle terakhir, TP 1,5R dan 3R). Itu patokan, bukan saran.
- Sinyal/berita yang sama tidak dikirim dua kali (sinyal dikirim ulang hanya kalau skornya naik dari 4 ke 5).
- Sinyal adalah alat bantu nyaring saham, bukan jaminan naik. Keputusan beli/jual tetap di lu.

---

# Jalan di Server Gratis (GitHub Actions) — tanpa PC nyala

GitHub bakal jalanin engine ini otomatis **tiap 15 menit, Senin–Jumat 09:00–16:45 WIB**.
Lu nggak perlu install Python di PC sama sekali untuk cara ini.

## Langkah 1 — Bikin akun & repo
1. Daftar/login di **github.com**.
2. Klik **+** (kanan atas) → **New repository**. Nama: `polem-stock-scanner`.
3. Pilih **Public** (gratis tanpa batas menit). Token Telegram tetap aman karena disimpan di Secrets, bukan di file.
   Kalau mau **Private**, jatahnya 2.000 menit/bulan: ganti `*/15` jadi `*/30` di file workflow biar nggak kehabisan.
4. Klik **Create repository**.

## Langkah 2 — Upload file
1. Di repo baru, klik **uploading an existing file**.
2. Drag file `scanner.py`, `config.json`, `requirements.txt`, `PANDUAN.md` ke sana. Klik **Commit changes**.
   (Pastikan `telegram_bot_token` di `config.json` KOSONG kalau repo-nya Public.)

## Langkah 3 — Bikin file workflow
1. Klik **Add file → Create new file**.
2. Nama file ketik persis: `.github/workflows/scanner.yml`
3. Buka file `.github/workflows/scanner.yml` dari zip pakai Notepad, copy semua isinya, paste ke GitHub.
4. Klik **Commit changes**.

## Langkah 4 — Simpan token Telegram di Secrets
1. Di repo, buka **Settings → Secrets and variables → Actions → New repository secret**.
2. Bikin secret `TELEGRAM_BOT_TOKEN`, isi token dari BotFather.
3. Bikin secret `TELEGRAM_CHAT_ID`, isi Chat ID lu.
   (Cara dapet Chat ID tanpa Python: buka bot lu, kirim "halo", lalu buka di browser
   `https://api.telegram.org/bot<TOKEN_LU>/getUpdates` — cari angka setelah `"chat":{"id":`.)

## Langkah 5 — Tes
1. Buka tab **Actions** → pilih **Polem Stock Scanner** → **Run workflow**.
2. Tunggu 2–4 menit. Kalau centang hijau dan ada pesan di Telegram, selesai.
   Run manual selalu scan walau di luar jam bursa; jadwal otomatis cuma jalan di jam bursa.

Catatan: jadwal GitHub kadang telat 5–15 menit dari jam yang diset, ditambah data Yahoo yang
telat ±15 menit. Cocok buat nangkep saham rame di H1/D1, bukan buat eksekusi detik-detikan.
