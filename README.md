# PyWallet

Wallet crypto desktop (EVM) berbasis Python + PySide6. Non-custodial: kunci wallet dibuat dan disimpan
terenkripsi di komputermu sendiri. Bawaan: **Testnet (Sepolia)**; **Mainnet (Ethereum)** bisa dipilih dari
chip di pojok kanan atas lobi.

## Menjalankan di Windows

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Tes: `python -m pytest -q`. Data aplikasi: `%APPDATA%\PyWallet\` (database `pywallet.db` + folder `avatars`).

## Fitur saat ini (v0.12.0)

> **Opsi Pengembang (v0.12.0):** menu di tab Profil untuk menambah API key opsional: **Blockscout PRO** (riwayat) dan
> **CoinGecko Demo** (harga token kustom; dikirim sebagai parameter `x_cg_demo_api_key`). Kode: `ui/dev_options.py`
> (`ApiKeySection` bisa dipakai ulang untuk layanan lain).

> **Layar, bukan jendela baru (v0.9.0):** Kirim, Terima, Riwayat, Tambah Token, Detail Token, dan API key kini terbuka
> sebagai layar penuh di dalam jendela utama (geser masuk dari kanan, tombol **←** atau **Esc** untuk kembali, menu
> bawah tersembunyi). Kotak kecil (password, ganti nama, konfirmasi hapus) tetap berupa dialog. Kode: `ScreenBase`
> (`ui/dialogs.py`) dan `ScreenHost` + `MainWindow.open_screen` (`ui/main_window.py`).

| Fitur | Keterangan |
|---|---|
| Master password + jeda 5 menit | Lobi terbuka tanpa password jika terakhir aktif < 5 menit lalu; aksi sensitif tetap minta password |
| Buat / impor wallet | Seed 12 kata (wajib verifikasi 3 kata) atau impor seed/private key |
| Ganti nama, hapus, lihat seed/private key | Dari tab Profil (hapus & lihat rahasia wajib master password) |
| **Foto profil kustom** | Pilih gambar dari komputer (PNG/JPG/WebP/BMP/GIF); di-crop persegi dari tengah dan disimpan sebagai salinan 256×256 di folder `avatars` |
| **Total aset USD / IDR / ETH** | Tombol pil di kartu saldo; pilihan diingat. Di testnet nilainya perkiraan dari harga mainnet (semua token ikut dihitung) |
| **Mainnet / Testnet** | Chip di header lobi; pilihan diingat |
| **Logo Ethereum** | Ikon token ETH memakai logo Ethereum |
| Harga pasar | Binance (publik, tanpa API key) + kurs USD→IDR; grafik mini ETH 24 jam |
| Saldo on-chain | RPC publik (failover antar-endpoint) |
| Terima | Alamat + QR code |
| **Riwayat transaksi** | Tombol **Riwayat** di lobi: transaksi keluar dan masuk (koin native + token) wallet aktif, status (menunggu/gagal), token tak dikenal ditandai; klik baris untuk membuka explorer |
| **Kirim** | ETH/koin native dan token ERC-20 (termasuk token kustom): pilih aset, alamat, jumlah (tombol Maks), kecepatan gas Lambat/Normal/Cepat, tinjau, master password, lalu pantau sampai masuk blok |
| Halaman login | Font Poppins (SIL OFL 1.1, lihat `pywallet/assets/fonts/OFL.txt`), latar bercahaya, logo |
| **Tema baru** | Palet abu-abu gelap, teal, biru-teal tua, dan abu pucat; motif kucing/pita/bintang gambar sendiri (bukan gambar karakter mana pun) |
| **Animasi geser** | Berpindah Wallet/Swap/Profil menggeser halaman (280 ms); klik beruntun tidak macet |
| **Hiasan latar** | Pita besar, sketsa kucing, dan bintang kecil beropacity rendah di latar; Telinga kucing kecil gaya coretan pensil hanya di tombol Kirim/Terima/Trade (dan ikon aplikasi). Bisa dimatikan dari Profil (pilihan diingat) |
| **Nilai di testnet** | Saldo Sepolia tetap dinilai USD/IDR/ETH memakai harga mainnet sebagai **perkiraan** (testnet sebenarnya tidak bernilai uang), jadi token seperti USDC ikut dihitung di total. Ada catatan "Perkiraan dari harga mainnet" |

Belum ada: Swap di BNB Chain/PancakeSwap dan rute multi-lompatan, buku alamat, nama ENS, jaringan buatan sendiri.

### Tambah token lewat contract address

Tombol **＋ Token** di lobi: pilih jaringan (Ethereum/Base di mainnet, Sepolia di testnet), tempel contract address,
lalu **Periksa**. Nama, simbol, dan desimal dibaca langsung dari blockchain (`rpc.fetch_token_info`). Sebelum
menambahkan kamu wajib mencentang bahwa alamat sudah dicocokkan dengan sumber resmi; jika simbolnya sama dengan token
bawaan tetapi alamatnya beda, muncul peringatan token palsu. Token kustom tersimpan di database lokal (tabel
`custom_tokens`, skema v3), berlaku untuk semua wallet, dan bertanda "Kustom".

**Harga token kustom** (mainnet saja) diambil dari **CoinGecko menurut contract address**, bukan menurut simbol
(`PriceService.custom_quotes`). Pertama kali, aplikasi mencari **ID koin** CoinGecko dari alamat kontrak dan hanya
menerimanya bila CoinGecko mengakui alamat itu sebagai milik koin tersebut di platform yang sama; ID disimpan di
database (`custom_tokens.coingecko_id`, skema v5). Sesudahnya semua token kustom diperbarui lewat **satu permintaan
gabungan** (`simple/price?ids=...`), sehingga banyak token tidak mengancam batas laju API gratis. Token tiruan
bersimbol sama tetapi beralamat lain tidak diakui CoinGecko, jadi tidak pernah meminjam harga token asli. Token yang
tidak terdaftar atau di testnet tetap tanpa harga. Ketahanan terhadap batas laju API gratis:
- Pencarian ID dibatasi 3 per muat ulang dan berhenti seketika bila kena 429 (istirahat 60 detik). Hanya jawaban
  404 yang dianggap "tidak terdaftar" (diingat 10 menit); 429/timeout tidak pernah dianggap begitu.
- ID koin dan harga terakhir **disimpan di database** segera setelah ditemukan, bahkan bila hasil muat itu sudah
  usang. Jadi setelah login ulang, harga dari database (maks. 24 jam) tetap tampil bila CoinGecko sedang menolak.
- Harga di-cache 1 menit di memori; bila respons gagal atau tidak memuat sebuah token, harga lamanya dipertahankan.

**Hapus / sembunyikan token.** Klik baris token lalu tombol di bawah: token kustom **dihapus** dari daftar, token
bawaan **disembunyikan** (tabel `hidden_tokens`; tidak dihapus dari kode). Koin native (ETH) selalu tampil karena
dipakai untuk biaya gas. Token bawaan yang disembunyikan ditampilkan lagi lewat **＋ Token** dengan memasukkan contract
address-nya (tanpa perlu centang verifikasi, harganya tetap dari Binance seperti semula). Token yang disembunyikan
tidak muncul di lobi maupun pilihan Kirim; saldonya di blockchain tidak berubah.

Klik baris token mana pun untuk melihat **detail**: saldo, jaringan, **contract address** (salin / buka di explorer),
dan tombol hapus untuk token kustom. ETH dijelaskan sebagai koin native yang memang tidak punya contract address.

### Kirim aset

Tombol **Kirim** di lobi (butuh aset bersaldo di mode yang sedang aktif). Alurnya tiga langkah dalam satu layar:
**form** (aset, alamat tujuan, jumlah) -> **tinjau** (ringkasan lengkap, pilihan kecepatan, master password) ->
**status** (hash transaksi, lalu menunggu masuk blok). Rincian teknis ada di `pywallet/tx.py` dan `ui/send_dialog.py`.

Pengaman yang dipasang:
- Master password **selalu** diminta untuk menandatangani (`Vault.sign_transfer`); kunci hanya hidup sesaat di memori
  dan tidak pernah dikembalikan. Penandatanganan ditolak bila kunci tidak cocok dengan alamat wallet.
- Alamat tujuan divalidasi: 40 hex, checksum EIP-55 bila huruf campuran, alamat nol ditolak, tidak boleh sama dengan
  alamat sendiri, token tidak boleh dikirim ke kontrak token itu sendiri; peringatan bila tujuan adalah kontrak.
- Chain ID dari RPC dicocokkan dengan jaringan sebelum menyusun transaksi (RPC yang menjawab jaringan lain ditolak).
- Biaya gas dihitung dari jaringan (EIP-1559 bila tersedia, kalau tidak gasPrice lama). Tampil sebagai **batas atas**;
  biaya sebenarnya biasanya lebih kecil. "Maks" pada koin native mengurangi biaya gas lebih dulu.
- Estimasi biaya lebih tua dari 2 menit diperbarui dulu sebelum menandatangani (nonce dan biaya bisa berubah).
- Di mainnet muncul peringatan tambahan bahwa dana sungguhan tidak bisa ditarik kembali.

Uji dulu di **Testnet (Sepolia)** dengan ETH uji dari faucet. Saldo dimuat ulang otomatis setelah transaksi terkirim.

### Swap (Trade)

Tombol **Trade** di lobi, atau menu **Swap** di navigasi bawah, membuka **tab Swap** (satu deret dengan Wallet dan Profil, ikut animasi geser) yang memanggil kontrak **Uniswap V3** langsung lewat RPC (tanpa API pihak ketiga).
Aktif di **Ethereum, Base** (mainnet, uang sungguhan) dan **Sepolia** (uji coba). DEX lain (mis. PancakeSwap di
BNB Chain) bisa ditambah lewat `DexProvider` di `pywallet/swap.py`.

- Pilih token jual + jumlah, token tujuan (bawaan + kustom), dan slippage (0,5/1/3% atau isi sendiri).
- Kutipan diambil dari beberapa fee tier pool dan dipilih yang terbaik; tampil perkiraan diterima, **minimal diterima**, harga, dan biaya gas.
- Jika token jual butuh izin (approve), aplikasi mengirim izin **sebesar jumlah swap saja**, menunggu konfirmasi, lalu mengirim swap, dengan satu kali password.
- Batas waktu transaksi 20 menit; harga lebih tua dari 45 detik diambil ulang sebelum menandatangani; hasilnya masuk Riwayat.
- **Perbandingan harga pasar (mainnet):** kutipan dibandingkan dengan harga pasar. Selisih >1% diberi catatan; selisih >3% memunculkan peringatan merah dan tombol Tukar baru aktif setelah kamu mencentang konfirmasi. Biaya gas ditampilkan dengan perkiraan dolarnya.
- Token yang menolak izin baru bila izin lama belum nol (USDT di Ethereum) di-reset ke 0 dulu secara otomatis.
- Hanya kolam langsung (belum rute lewat token perantara). Pasangan tanpa kolam langsung, atau Sepolia yang likuiditasnya tipis, akan diberi tahu "tidak ada kolam".

### Riwayat transaksi

Layar **Riwayat** (`ui/history_dialog.py`, logikanya di `pywallet/history.py`) menggabungkan dua sumber:
1. **API explorer** berformat Etherscan (`txlist` dan `tokentx`). Bawaannya instance **Blockscout publik** tiap jaringan
   (`Network.history_api` di `networks.py`), **tanpa API key**. Ethereum dan Base dipilih karena API gratis Etherscan
   tidak lagi mencakup Base; format yang sama bisa dipakai Etherscan jika kelak ingin diganti.
2. **Catatan lokal** (tabel `tx_log`, skema v4): transaksi yang kamu kirim dari aplikasi langsung tampil sebagai
   "Menunggu"; statusnya diperbarui lewat receipt dari RPC saat riwayat dibuka. Jika explorer sedang bermasalah,
   catatan lokal tetap tampil.

Keamanan: respons explorer diperlakukan sebagai input tak tepercaya (setiap bidang divalidasi, karakter kontrol pada
simbol token dibuang). Transfer token bernilai nol disembunyikan karena sering dipakai modus *address poisoning*,
dan token yang tidak ada di daftarmu diberi label "Token tidak dikenal". Hanya 50 transaksi terbaru per jenis dan
per jaringan yang dimuat. Karena API publik tanpa key punya batas laju, permintaan yang ditolak (HTTP 429) dicoba ulang
dua kali dengan jeda, hasil disimpan 45 detik (tombol **Muat ulang** melewatinya), dan bila gagal setelah pernah
berhasil, data lama tetap ditampilkan. Pesan galat menyertakan alasannya.

**API key (opsional, disarankan jika sering kena 429):** tab Profil -> *Opsi Pengembang* -> Blockscout PRO. Daftar gratis di
`dev.blockscout.com` (tanpa kartu kredit); satu key **Blockscout PRO** berlaku untuk Ethereum, Base, dan Sepolia dan
batas lajunya jauh lebih longgar. Key divalidasi (huruf/angka/`_`/`-`), hanya dikirim ke `api.blockscout.com`,
disimpan di database lokal tanpa enkripsi (bukan kunci wallet; tidak bisa menggerakkan dana), dan otomatis
disamarkan di pesan galat. Tanpa key, aplikasi tetap memakai API publik. Tab Profil kini bisa digulir. Jika key ditolak untuk sebuah jaringan (mis. Base, yang tidak lagi termasuk
paket gratis Blockscout PRO), riwayat jaringan itu otomatis dicoba lewat API publik tanpa key. Alamat endpoint belum diuji dari lingkungan pengembangan (tanpa internet); bila ada yang
berubah, cukup ubah `history_api`.

### Daftar token mainnet

Mainnet menampilkan 10 aset meskipun saldonya 0: ETH (Ethereum dan Base), USDT, USDC (Ethereum dan Base), DAI,
WBTC, LINK, UNI, CAKE. Urutan: aset bernilai terbesar di atas, lalu yang lebih kecil, dan saldo 0 menyusul
berurutan abjad. Daftarnya ada di `pywallet/tokens.py`. Saklar `EXTENDED_TOKEN_LIST` di `pywallet/config.py`
(False = hanya ETH). Alamat kontrak harus berformat checksum (diperiksa tes); verifikasi alamat ke sumber
resmi sebelum mengandalkannya untuk dana sungguhan.

### Tema & motif

Warna ada di `pywallet/ui/theme.py` (satu tempat), motif di `pywallet/ui/decor.py`. Semua motif digambar dengan
kode (QPainter), tanpa file gambar. Untuk menonaktifkannya secara bawaan, ubah `ENABLED` di `decor.py`.

## Dokumentasi

Pemula? Mulai dari **`docs/PANDUAN.md`**: peta kode, contoh alur lengkap (ganti foto profil), cara kerja saldo/harga,
dan penjelasan bagaimana Kirim/Swap nanti berinteraksi dengan blockchain.

## Keamanan

- Seed phrase / private key dienkripsi **AES-256-GCM**; kunci diturunkan dari master password dengan **scrypt**
  dan tidak pernah disimpan. Ciphertext terikat ke alamat wallet (AAD).
- Membuat, mengimpor, melihat rahasia, dan menghapus wallet selalu meminta master password (ditegakkan di `vault.py`).
- Foto profil dan preferensi tampilan bukan data sensitif dan tidak dienkripsi. Nama file foto divalidasi agar
  database yang dimodifikasi tidak bisa menunjuk ke file di luar folder `avatars`.
- Aplikasi hanya **membaca** data jaringan (saldo, harga) lewat alamat publik; kunci tidak pernah dikirim keluar.
- **Batasan:** kode belum diaudit; pakai di testnet dulu. Data jaringan memakai endpoint publik gratis yang bisa
  dibatasi lajunya atau berubah. Lupa master password tidak bisa dipulihkan (hapus `pywallet.db`, impor ulang wallet).

## Struktur

```
main.py                    titik masuk
pywallet/
  config.py                konstanta, lokasi data, saklar EXTENDED_TOKEN_LIST
  crypto.py, db.py         enkripsi, SQLite (skema v5: avatar, token kustom, tx_log, hidden_tokens)
  wallet_core.py, vault.py akun EVM, master password, CRUD wallet, preferensi
  avatars.py               impor foto profil
  networks.py, tokens.py   jaringan & token
  tx.py                    Kirim: validasi, gas, susun transaksi, kirim, receipt
  history.py               Riwayat: parser explorer, gabung catatan lokal
  httpclient.py, rpc.py    HTTP/JSON-RPC
  prices.py, portfolio.py  harga Binance, kurs, total aset & pengurutan
  formatting.py            USD, Rupiah, ETH, persen
  assets/                  logo ETH, font Poppins
  ui/                      tema, motif (decor.py), ikon, widget, halaman, dialog, jendela utama
tests/                     core, UI (offscreen), lapisan data (jaringan palsu), foto profil, motif latar, Kirim, riwayat
```

## Rencana

3. ~~Daftar token mainnet yang diperluas dan tambah token via contract address~~ (selesai)
4. ~~Kirim ETH/token (uji di Sepolia)~~ (selesai)
5. ~~Swap lewat kontrak DEX~~ (selesai: Uniswap V3 di Sepolia, Ethereum, Base; PancakeSwap/BNB Chain dan rute multi-lompatan menyusul)
6. Packaging `.exe` dengan PyInstaller
