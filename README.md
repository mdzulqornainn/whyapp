# Chat P2P dengan Differential Manchester

Aplikasi pembelajaran untuk menunjukkan pengiriman pesan langsung antarbrowser
menggunakan WebRTC DataChannel, framing bit, dan visualisasi Differential
Manchester. Server Python menangani autentikasi, signaling WebRTC, dan
penyimpanan riwayat terenkripsi ke MySQL.

## Tujuan dan kontribusi

Implementasi ini bertujuan menunjukkan bagaimana satu byte teks dapat
direpresentasikan sebagai frame START, DATA, PARITY, END, lalu digambar sebagai
sinyal Differential Manchester. Pengujian perlu membuktikan tiga hal yang
berbeda: pembentukan frame dan dekodenya, keberhasilan pembentukan DataChannel
dan pengiriman pesan langsung antarbrowser, serta tersimpannya dan terbukanya
kembali riwayat pesan. Parity hanya mendeteksi sebagian kesalahan transmisi;
parity bukan fitur keamanan atau pengganti autentikasi AES-GCM.

Differential Manchester dipilih sebagai demonstrasi line coding karena setiap
bit memiliki transisi tengah untuk sinkronisasi clock, sedangkan nilai bit
ditentukan oleh transisi/tidaknya transisi di awal interval; keputusan tidak
bergantung pada level absolut HIGH atau LOW. Implementasi ini memvisualisasikan
encoding tersebut, tetapi **tidak** mengirim gelombang listrik atau level
Manchester melalui Internet. WebRTC mengirim frame bit yang telah dipadatkan
dan dienkripsi.

## Cara kerja singkat

Pesan diubah menjadi byte **Extended ASCII** (tabel Windows-1252, kode 0-255),
satu karakter menjadi satu byte. Huruf seperti `é`, `€`, dan `©` didukung,
tetapi emoji tidak.

Setiap byte dibungkus menjadi satu frame 11 bit:

```text
START | DATA 8 bit | PARITY | END
```

- **START** selalu `1`.
- **DATA** adalah delapan bit satu byte, dari bit paling signifikan.
- **PARITY** memakai *even parity* (jumlah bit `1` pada DATA + PARITY genap).
- **END** adalah kebalikan bit terakhir DATA.

Contoh lengkap untuk karakter `1`:

| Tahap | Nilai |
|---|---|
| Karakter | `1` |
| Byte / HEX | `00110001` / `0x31` |
| START | `1` |
| DATA | `00110001` |
| PARITY | `1` (DATA memiliki 3 bit satu, sehingga PARITY ditambah agar jumlahnya genap) |
| END | `0` (kebalikan bit DATA terakhir, yaitu `1`) |
| Frame | `1 00110001 1 0` = `10011000110` |
| Level awal dan level tiap setengah-bit | `LOW`; `LH LH LH HL LH LH LH LH HL LH LH` |

**Aturan Differential Manchester:** setiap bit selalu memiliki transisi di
tengah. Dengan level awal LOW, bit `0` memiliki transisi tambahan di awal
interval; bit `1` tidak. Contoh di atas dimulai dengan START `1`, jadi tidak
ada transisi awal dan pasangan level tengahnya dimulai LOW→HIGH. Dalam decoder
line-code, transisi tengah menyinkronkan interval dan ada/tidaknya transisi
awal memetakan bit `0`/`1`. Aplikasi ini tidak menerima sampel gelombang:
setelah peer membuka AES-GCM, aplikasi membongkar bitstream frame, lalu
memeriksa START, PARITY, dan END sebelum mengambil delapan bit DATA.

Parity genap tidak mendeteksi semua kesalahan. Contoh frame yang valid untuk
`0x31` adalah `10011000110`. Jika dua bit DATA nol pertama berubah menjadi satu,
hasilnya `11111000110`; jumlah bit berubah dua, parity tetap lolos, dan START
serta END tetap valid. Perubahan bit genap lain juga dapat lolos. Karena itu
frame dipakai untuk pembelajaran encoding, sedangkan integritas pesan nyata
diperiksa oleh tag autentikasi AES-GCM.

## Alur komunikasi

1. **Pensinyalan:** kedua browser terautentikasi membuka Socket.IO. Server
   mempertemukan anggota room dan meneruskan SDP offer/answer serta ICE
   candidate; payload signaling bukan pesan chat.
2. **Pembentukan DataChannel:** browser membuat koneksi WebRTC. ICE mencoba
   jalur langsung menggunakan STUN; TURN dapat dipakai sebagai relay jika
   jalur langsung diblokir. Koneksi peer memakai DTLS.
3. **Pengiriman pesan langsung:** browser membentuk frame 11-bit per byte,
   mengenkripsinya dengan AES-256-GCM, lalu mengirim envelope melalui
   DataChannel. Peer membuka dan memvalidasi frame, menampilkan sinyal, lalu
   mengirim receipt untuk pengukuran RTT.
4. **Penyimpanan riwayat:** pengirim mengirim envelope terenkripsi yang sama
   ke server signaling. Server menentukan peer penerima berdasarkan anggota
   room, menyimpan version byte + IV + ciphertext sebagai BLOB, lalu
   mengirimkannya kembali hanya kepada pengirim/penerima saat riwayat diminta.
   Server tidak memiliki kunci dan tidak dapat membuka pesan baru.

Room ID hanya pengenal room dan **bukan kunci**. Pembuat room menghasilkan
kunci acak 256-bit di browser. Bagikan Room ID dan kunci melalui kanal tepercaya
yang berbeda; kunci tidak dikirim lewat signaling, URL, atau database dan
hanya berada di memori halaman. Gunakan HTTPS untuk sesi dan konfigurasi TURN
dengan kredensial berumur pendek. Pengguna yang kehilangan kunci tidak dapat
membuka riwayat terenkripsi; kunci yang sama diperlukan saat kembali ke room.

## Tutorial setup

### Langkah 1 — Siapkan software

| Software | Keterangan |
|---|---|
| [Python 3.10+](https://www.python.org/downloads/) | Saat instalasi di Windows, centang **Add python.exe to PATH** |
| [Laragon](https://laragon.org/) | Menyediakan MySQL, HeidiSQL, dan phpMyAdmin |
| Browser modern | Chrome, Edge, atau Firefox (mendukung WebRTC) |

Cek Python dari terminal:

```bash
python --version
```

### Langkah 2 — Ambil source code

```bash
git clone <url-repository> whyapp
cd whyapp
```

Atau salin folder proyek, lalu buka terminal di folder tersebut.

### Langkah 3 — Buat virtual environment dan install library

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Jika PowerShell menolak menjalankan script aktivasi, jalankan sekali:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

Windows (Command Prompt):

```bat
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
```

Linux / macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Library yang terpasang: `aiohttp`, `python-socketio`, `aiomysql`, dan `bcrypt`.

### Langkah 4 — Siapkan database MySQL

1. Buka Laragon, lalu klik **Start All** sampai MySQL berjalan.
2. Klik **Database** untuk membuka HeidiSQL (atau buka phpMyAdmin).
3. Buka file [database.sql](database.sql), lalu jalankan seluruh isinya
   (HeidiSQL: **File → Run SQL file...**, phpMyAdmin: tab **Import** atau **SQL**).

Script tersebut membuat database `whyapp` dan tabel `pengguna`, `room`,
`app_session`, serta `chat`. Tidak ada akun atau password dummy.

### Langkah 5 — Buat akun database khusus

Jalankan sebagai administrator MySQL setelah `database.sql`. Ganti password
dengan nilai acak yang unik; jangan gunakan atau commit contoh ini:

```sql
CREATE USER 'whyapp_app'@'127.0.0.1' IDENTIFIED BY 'GANTI_DENGAN_PASSWORD_UNIK';
GRANT SELECT, INSERT ON whyapp.pengguna TO 'whyapp_app'@'127.0.0.1';
GRANT INSERT ON whyapp.room TO 'whyapp_app'@'127.0.0.1';
GRANT SELECT, INSERT ON whyapp.chat TO 'whyapp_app'@'127.0.0.1';
GRANT SELECT, INSERT, DELETE ON whyapp.app_session TO 'whyapp_app'@'127.0.0.1';
```

Akun aplikasi tidak memiliki hak UPDATE, CREATE, ALTER, atau GRANT. Hak
DELETE dibatasi hanya ke tabel sesi. Perubahan schema dijalankan manual oleh
administrator, bukan saat aplikasi mulai.

### Langkah 6 — Atur environment

Windows PowerShell:

```powershell
$env:MYSQL_HOST = "127.0.0.1"
$env:MYSQL_PORT = "3306"
$env:MYSQL_DATABASE = "whyapp"
$env:MYSQL_USER = "whyapp_app"
$env:MYSQL_PASSWORD = "password-unik-yang-anda-buat"
$env:PORT = "3001"
$env:CORS_ORIGINS = "http://localhost:3001,http://127.0.0.1:3001"
# Aktifkan saat aplikasi berada di belakang HTTPS:
$env:COOKIE_SECURE = "1"
# Opsional: TURN server dengan kredensial berumur pendek.
$env:TURN_URLS = "turn:turn.example.net:3478?transport=udp,turns:turn.example.net:5349?transport=tcp"
$env:TURN_USERNAME = "username-berumur-pendek"
$env:TURN_CREDENTIAL = "credential-berumur-pendek"
```

Linux / macOS:

```bash
export MYSQL_USER="whyapp_app"
export MYSQL_PASSWORD="password-unik-yang-anda-buat"
export CORS_ORIGINS="https://chat.example.com"
export COOKIE_SECURE="1"
export TURN_URLS="turn:turn.example.net:3478?transport=udp,turns:turn.example.net:5349?transport=tcp"
export TURN_USERNAME="username-berumur-pendek"
export TURN_CREDENTIAL="credential-berumur-pendek"
```

`MYSQL_PASSWORD` wajib diisi dan akun `root` ditolak. Kredensial TURN yang
dikirim ke browser dapat dilihat pengguna yang login, jadi gunakan kredensial
sementara/terbatas, bukan password administrator TURN permanen. `COOKIE_SECURE`
harus aktif di HTTPS; jangan aktifkan saat pengembangan HTTP lokal.

### Langkah 7 — Jalankan aplikasi

```bash
python app.py
```

Jika berhasil, muncul tulisan:

```text
Server berjalan di http://localhost:3001
```

Buka <http://localhost:3001> di browser. Cek status server di
<http://localhost:3001/health>.

### Langkah 8 — Coba chat dengan dua browser

1. Buka <http://localhost:3001> di dua browser/perangkat dan daftarkan akun
   berbeda pada masing-masing browser.
2. Pada browser pertama, pilih **Buat Room ID**. Bagikan Room ID dan kunci
   enkripsi 43 karakter kepada browser kedua melalui kanal tepercaya yang
   berbeda.
3. Browser pertama masuk ke room. Browser kedua memasukkan Room ID dan kunci.
4. Catat perubahan status Signaling, ICE, Peer, dan DataChannel; tunggu hingga
   DataChannel terbuka.
5. Kirim beberapa pesan termasuk `1`, `é`, `€`, dan pesan panjang. Pastikan
   peer menerima gambar sinyal dan dapat menampilkan teks.
6. Pada browser kedua, muat ulang halaman, masukkan lagi ID dan kunci, lalu
   pastikan riwayat yang sama dapat dibuka.
7. Catat tabel dan grafik **Pengukuran sesi** di room untuk kedua browser.

Satu room maksimal berisi dua orang.

### Langkah 9 — Migrasi database lama

Sebelum menjalankan versi ini pada database lama, backup database dan jalankan
perintah berikut sebagai administrator MySQL. BLOB menyimpan ciphertext baru
dan masih menampung frame bit ASCII lama:

```sql
CREATE TABLE IF NOT EXISTS app_session (
    token_hash CHAR(64) PRIMARY KEY,
    user_id CHAR(36) NOT NULL,
    expires_at DATETIME NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_session_pengguna FOREIGN KEY (user_id)
        REFERENCES pengguna(user_id) ON DELETE CASCADE ON UPDATE CASCADE,
    INDEX idx_session_expiry (expires_at)
);
ALTER TABLE chat MODIFY COLUMN pesan BLOB NOT NULL;
```

Kolom penerima perlu ada di database lama. Jika belum ada, tambahkan secara
manual sebagai administrator:

```sql
ALTER TABLE chat ADD COLUMN penerima_id CHAR(36) NULL AFTER user_id;
ALTER TABLE chat ADD CONSTRAINT fk_chat_penerima FOREIGN KEY (penerima_id)
    REFERENCES pengguna(user_id) ON DELETE SET NULL ON UPDATE CASCADE;
```

Jangan jalankan perintah `ALTER TABLE` berulang jika kolom atau constraint
tersebut sudah ada. Baris riwayat lama tidak terenkripsi dan tetap dapat
ditampilkan; hanya pesan baru yang memakai AES-GCM.

`migrate_pesan.py` bersifat opsional untuk mengubah format level Differential
Manchester lama menjadi frame bit. Jalankan hanya setelah backup, menggunakan
kredensial migrasi sementara dengan hak `SELECT` dan `UPDATE` pada `chat`;
akun runtime `whyapp_app` memang tidak diberi hak `UPDATE`.

## Riwayat dan efisiensi penyimpanan

Kolom `chat.pesan` menyimpan record BLOB terenkripsi: 1 byte versi, 4 byte
jumlah frame, IV 12 byte, ciphertext, dan tag autentikasi GCM 16 byte. Sebelum
AES-GCM, 11 bit frame dipadatkan menjadi bitstream; data hasil packing memiliki
`ceil(11n/8)` byte untuk pesan `n` karakter. Ukuran record adalah
`33 + ceil(11n/8)` byte, tidak termasuk overhead row dan index MySQL.

| Panjang pesan | Frame teks tanpa enkripsi | Record BLOB AES-GCM terkemas |
|---:|---:|---:|
| 1 karakter | 11 byte | 35 byte |
| 100 karakter | 1.100 byte | 171 byte |
| 1.000 karakter | 11.000 byte | 1.408 byte |
| 5.955 karakter (batas aplikasi) | 65.505 byte | 8.222 byte |

Format BLOB lebih kecil untuk data baru dan tidak menyimpan plaintext. Jumlah
frame ikut diautentikasi sebagai *additional authenticated data* AES-GCM.
Batas aplikasi 5.955 karakter dipertahankan agar ukuran visualisasi sinyal
tetap terkendali; batas BLOB bukan batas yang dicapai oleh aplikasi. Riwayat
lama berisi frame teks yang tidak terenkripsi dan tetap dapat dibaca demi
kompatibilitas sampai dihapus atau dimigrasikan secara terencana.

Server menetapkan `penerima_id` dari peer aktif, dan memberikan maksimal 100
pesan terakhir hanya kepada pengirim atau penerima yang terautentikasi. Server
menyimpan ciphertext baru; pemilik kunci dapat memuat dan membuka riwayatnya
setelah memasukkan ulang kunci room.

## Pengukuran dan prosedur pengujian

Panel **Pengukuran sesi** di room adalah hasil runtime aktual dari browser itu:
waktu signaling, waktu hingga DataChannel terbuka, jumlah pesan terkirim dan
receipt diterima, pesan yang tersimpan, jumlah riwayat, waktu pengambilan
riwayat sisi browser dan sisi server, serta grafik durasinya. RTT diukur dari
pengiriman sampai receipt kembali, bukan latensi satu arah karena jam kedua
browser tidak disinkronkan.

Untuk pengujian aplikasi ujung-ke-ujung:

1. Catat tanggal/waktu, versi browser dan OS, versi Python, topologi jaringan,
   jenis NAT/firewall, serta konfigurasi STUN/TURN.
2. Jalankan dua akun di dua browser/perangkat berbeda; gunakan room dan kunci
   acak yang dibagikan dengan aman.
3. Uji satu kondisi jaringan langsung, lalu ulangi dengan jaringan berbeda
   (misalnya Wi-Fi rumah dan hotspot seluler). Untuk kondisi NAT simetris atau
   firewall yang memblokir UDP, aktifkan TURN dan verifikasi ICE memilih relay.
4. Kirim setidaknya 20 pesan dengan panjang 1, 100, dan 1.000 karakter pada
   setiap kondisi. Catat waktu DataChannel, RTT, pesan terkirim/receipt, dan
   waktu pemuatan riwayat dari panel di kedua browser.
5. Hitung keberhasilan sebagai receipt diterima ÷ pesan dikirim × 100%.
   Laporkan data setiap kondisi secara terpisah; jangan menyamakan uji fungsi
   encoding dengan uji aplikasi/browser.

Pengujian fungsi lokal dapat dijalankan terpisah:

```powershell
python -m unittest discover -s tests -v
node --check static\app.js
```

Tabel/grafik sesi dibuat dari pengukuran browser secara langsung dan berubah
sesuai hasil koneksi saat itu; simpan nilai dari kedua browser beserta kondisi
jaringan sebagai bukti pengujian. Pengujian unit frame tidak membuktikan
koneksi langsung WebRTC, keberhasilan pengiriman antarpengguna, atau operasi
TURN.

**Status validasi repository (15 Desember 2026):** pada Windows dengan Python
3.13.7 dan Node.js 24.21.0, 10 pengujian unit berhasil, syntax check JavaScript
lulus, dan helper frame/packing/AES-GCM berhasil diuji memakai Web Crypto di
Node. Ini bukan uji browser atau jaringan langsung. Uji aplikasi dua browser,
pengambilan riwayat dengan database, dan uji NAT/TURN belum dijalankan karena
MySQL lokal tidak tersedia di lingkungan validasi. Karena itu belum ada angka
koneksi/RTT/keberhasilan aktual yang dapat dilaporkan; jangan mengisi atau
mengklaim angka sebelum mengumpulkannya dari panel runtime.

## Keamanan dan keterbatasan

- AES-GCM menggunakan kunci AES-256 acak dari CSPRNG browser, IV acak 96-bit
  yang baru untuk setiap pesan, dan tag autentikasi 128-bit. Kunci tidak
  berasal dari Room ID. Pengguna bertukar kunci melalui kanal tepercaya lain;
  aplikasi tidak memiliki mekanisme pembagian kunci otomatis atau pemulihan
  kunci.
- Jika IV, ciphertext, frame count, atau tag diubah, autentikasi AES-GCM gagal.
  Jangan menggunakan ulang IV dengan kunci yang sama.
- Parity genap hanya mendeteksi jumlah perubahan bit ganjil pada bit yang
  dilindungi; beberapa perubahan dua bit lolos. Parity tidak memberi
  kerahasiaan, autentikasi, atau integritas kriptografis.
- Tombol **Terjemahkan** meminta password akun sebelum menampilkan teks.
  Pemeriksaan ini hanya gerbang tampilan, bukan perlindungan kriptografis;
  kerahasiaan pesan baru bergantung pada AES-GCM dan kunci room.
- Cookie sesi disimpan dalam tabel `app_session` sebagai hash token acak,
  berlaku tujuh hari, dan dihapus saat logout. Cookie `HttpOnly`, `SameSite=Lax`,
  serta `Secure` ketika HTTPS atau `COOKIE_SECURE=1`. Percobaan login dibatasi
  5 kali/15 menit per alamat IP, pendaftaran 3 kali/15 menit, dan verifikasi
  password 10 kali/15 menit; limiter ini tersimpan di memori satu proses,
  sehingga produksi multi-instance perlu limiter bersama dan perlindungan
  tambahan di reverse proxy.
- CORS dan Socket.IO hanya menerima origin yang tercantum di `CORS_ORIGINS`.
  Jangan gunakan wildcard.
- TURN harus dikonfigurasi untuk jaringan yang memerlukan relay. Tanpa TURN,
  ICE/STUN tidak menjamin koneksi pada semua NAT/firewall.
- Aplikasi ini contoh pembelajaran; jalankan di HTTPS, atur kredensial TURN
  sementara, backup database, dan tinjau konfigurasi sebelum penggunaan
  produksi.

## Endpoint API

| Method | Endpoint | Keterangan |
|---|---|---|
| `POST` | `/api/register` | Membuat akun, dibatasi per IP |
| `POST` | `/api/login` | Login dan membuat sesi |
| `POST` | `/api/logout` | Menghapus sesi persisten |
| `GET` | `/api/me` | Memeriksa sesi aktif |
| `POST` | `/api/verify-password` | Memeriksa password sebelum teks ditampilkan (perlu login) |
| `POST` | `/api/rooms` | Membuat Room ID (perlu login) |
| `GET` | `/api/ice-config` | Mengambil konfigurasi ICE (perlu login) |
| `GET` | `/health` | Memeriksa status server |

## Struktur folder

```text
app.py                 server Python, autentikasi, signaling, sesi, riwayat
migrate_pesan.py       migrasi data pesan dari format lama
database.sql           schema MySQL tanpa akun/password dummy
requirements.txt       daftar library Python
static/index.html      halaman HTML awal
static/style.css       tampilan aplikasi
static/app.js          UI, AES-GCM, WebRTC, frame dan visualisasi sinyal
```

## Masalah umum

| Gejala | Penyebab dan solusi |
|---|---|
| `Can't connect to MySQL server` | Pastikan MySQL hidup dan `MYSQL_HOST`/`MYSQL_PORT` benar |
| `MYSQL_USER`/password ditolak | Buat akun `whyapp_app` dengan grant terbatas dan set `MYSQL_PASSWORD` |
| `Unknown database 'whyapp'` | Jalankan [database.sql](database.sql) sebagai administrator |
| `ModuleNotFoundError` | Aktifkan virtual environment dan install `requirements.txt` |
| Port 3001 sudah dipakai | Jalankan dengan port lain, misalnya `$env:PORT = "3002"` |
| CORS 403 | Tambahkan origin yang tepat ke `CORS_ORIGINS`, termasuk skema dan port |
| Status DataChannel tidak pernah `open` | Periksa ICE candidate/firewall; konfigurasi TURN dan coba lagi |
| AES-GCM gagal membuka pesan | Pastikan kedua browser memakai kunci yang sama; Room ID bukan kunci |
| Room sudah penuh | Maksimal dua pengguna; buat room baru |
