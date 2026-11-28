# Laporan Implementasi dan Pengujian SIMRS UAS

Kelompok 4 · Praktikum Cloud Computing · 27–28 November 2026 WIB

## Ringkasan

Implementasi UAS menjalankan SIMRS dengan autentikasi petugas, load balancer, dua shard PostgreSQL, Redis bersama, dan dua zona simulasi. Stack UAS dipasang sebagai proyek Docker Compose `simrs-uas` pada HTTPS 8443, dengan volume sendiri. Uji mengakses data dan akun sintetis di lingkungan lokal.

Perjalanan pasien lengkap, kesinambungan sesi antarreplika, DR 2.000 dan 10.000 data, serta pemulihan backup telah terverifikasi. Target **10.000 pengguna virtual** dan **20.000 login serentak** masih belum terbukti melalui pengukuran lokal. Angka 10.000 data pada uji DR mengukur integritas data setelah gangguan.

Diagram utama, kontrak API, anggaran kontainer, dan keputusan failover dijelaskan dalam satu [rancangan arsitektur](RANCANGAN_UAS.md). [Konfigurasi Compose UAS](../compose.uas.yml)

![Diagram arsitektur SIMRS dengan Nginx, dua zona aplikasi, PostgreSQL, Redis, failover, dan backup](diagram-arsitektur-uas.png)

## Lingkungan dan alokasi

| Komponen | Konfigurasi yang diuji |
|---|---|
| Host aktual | Windows, Intel Core i7-13620H, 10 core fisik dan 16 logical processor, RAM fisik sekitar 15,71 GiB |
| Mesin virtual Docker | Docker Engine 29.8.0, 16 CPU logis, 8.170.131.456 byte RAM |
| Anggaran rancangan | Maksimum 11,50 CPU dan 6.400 MiB untuk proyek UAS. Pengukuran dilakukan pada host Intel, sedangkan perangkat acuan rancangan adalah Ryzen 5 6 core/12 thread dengan alokasi Docker 7,28 GB. |
| Baseline UAS terverifikasi | 23 container, 10,50 CPU dan 5.824 MiB dalam batas Compose. Terdiri dari 14 container layanan, empat PostgreSQL, dua Redis, Nginx gateway, Nginx frontend, dan HAProxy. |
| Generator k6 lokal | k6 2.4.0 dalam container terpisah dengan kuota 1,5 CPU. Batas RAM 900 MiB pada profil awal dan 1.536 MiB pada uji ulang. Generator dan sistem yang diuji berbagi satu host fisik. Probe mengakses HTTPS pada jaringan privat Docker. |
| Akses lokal | `https://127.0.0.1:8443` dengan sertifikat demo yang dibuat lokal. Basis data, Redis, dan backend berada di jaringan internal. |

Angka batas CPU/RAM adalah limit, sehingga pemakaian aktual berubah mengikuti beban. Proyek praktikum awal juga berada pada mesin ini. Hasil performa bersifat pengukuran laboratorium pada konfigurasi tersebut.

## Implementasi dan alasan pemilihan komponen

| Bagian | Implementasi |
|---|---|
| Frontend dan lima peran | Halaman login, logout, navigasi menurut role, pemilihan episode, serta pengiriman CSRF dan kunci idempotensi. Lima peran meliputi Resepsionis, Dokter, Petugas Apotek, Petugas Rawat Inap, dan Kasir. |
| Login stateless | Flask Auth memverifikasi hash Argon2id. Cookie sesi memiliki `Secure`, `HttpOnly`, dan `SameSite=Lax`. Redis menyimpan sesi 30 menit dan mengonfirmasi penulisan AOF di dua node sebelum mengakui pembuatan atau pencabutan sesi. |
| Pemisahan domain | Flask/Gunicorn menjalankan masing-masing domain dengan limit terpisah. Peran database dan password dibatasi per domain. Browser memanggil API HTTPS. Backend memakai Psycopg 3 untuk SQL berparameter dan connection pool. |
| Sharding | Pasien, rekam medis, dan tagihan tersebar ke dua shard dengan routing NIK atau bit pada ID. Jadwal, Dokter, dan Auth ada di shard 0. Apotek dan Rawat Inap ada di shard 1. ID lintas shard yang besar dikirim sebagai string desimal. |
| Episode Billing | Rekam medis, resep, rawat inap, dan tagihan memakai ID booking. Billing mengecek pasien dan episode dari Jadwal, lalu menghitung biaya di backend. Pembayaran memakai kondisi update atomik, dan mutasi klinis menyimpan kunci idempotensi di transaksi yang sama. |
| Failover | HAProxy menyediakan alamat stabil untuk kedua shard dan Redis. Operator mengisolasi writer lama, mempromosikan standby, mengalihkan rute, dan menyinkronkan kembali pasangan. Marker pada volume menjaga writer lama tetap terisolasi jika container dicoba dinyalakan. |
| Load balancing dan scaling | Nginx membagi request per domain dengan round-robin serta menghindari upstream yang gagal. Replika baru hanya dimasukkan setelah readiness. Operator atau controller menambah replika dalam anggaran dan mengeluarkan replika dari upstream sebelum menghentikannya. |
| Backup dan migrasi | `pg_dump` per database disertai manifest checksum. Restore menggunakan satu instance kelima secara bergantian. Import historis memakai bundle yang divalidasi, pemetaan ID, dan status commit per database. |
| CDN | Opsional dalam rancangan. Frontend lokal dilayani Nginx. Publikasi melalui CDN tidak termasuk eksekusi ini. |

## Pengujian fungsional

Pengujian HTTP memeriksa akses tanpa sesi, password salah, atribut cookie, penolakan role dan CSRF, registrasi kedua shard, pemakaian ulang kunci transaksi, konflik saat isi berubah menggunakan kunci sama, pagination, penolakan penghapusan permanen pasien, dan logout. Pada build final, cookie yang sama dapat dipakai lagi dalam **2,688 detik** setelah replika Auth yang melayani login dihentikan. Pengujian menghidupkan kembali replika tersebut. · [Pemeriksa HTTP](../uas/check_http.py)

Smoke k6 menjalankan satu perjalanan dengan kedua cabang diaktifkan. Alur meliputi registrasi, Dokter, booking dan pemeriksaan, rekam medis, validasi dan penyerahan obat, admisi dan visite, pemulangan, serta tagihan dan pembayaran. Satu perjalanan selesai dan tidak ada alur yang gagal. Uji frontend Playwright pada gateway yang berjalan memverifikasi password salah, login Dokter, menu Billing tersembunyi, sesi bertahan saat refresh, logout, atribut cookie, dan tidak adanya overflow horizontal pada lebar 375 piksel. Pemilihan episode serta presisi ID juga diperiksa dengan API simulasi. [Skenario perjalanan k6](../scripts/uas-journey.js)

### Distribusi request dan scale manual

Probe mengirim 24 request ke health Pasien pada tiap kondisi. Gateway membagi request **12 + 12** pada dua replika, **8 + 8 + 8** pada tiga replika, lalu **12 + 12** setelah scale-in. Semua probe mendapat HTTP 200. Tambahan satu replika Pasien menghasilkan batas agregat **11,05 CPU dan 6.080 MiB**. Pengukuran ini membuktikan distribusi round-robin dan perubahan jumlah replika.

Controller otomatis juga melewati siklus **dua → tiga → dua replika**. Dalam fase pemicu, alat mengamati 2.144 pembacaan HTTP 200. Keputusan scale-out mencatat CPU 98,51% dari kuota dan p95 106 ms. Setelah traffic dihentikan, controller mencatat jendela idle, mengeluarkan satu replika, dan distribusi kembali 12 + 12. Dua uji awal berhasil menambah replika tetapi gagal scale-in karena pembacaan CPU sesaat saat idle. Controller kemudian mengenali jendela tanpa request pengguna dan tanpa error. Pengujian otomatis menggunakan interval dan masa tunggu yang dipersingkat untuk demonstrasi mekanisme. Default tetap 30 detik per interval dan 10 menit sebelum scale-in.

Uji baca membandingkan dataset yang sama pada `GET /api/pasien?limit=100`, dengan 12 klien dan 12 detik per kondisi. Dua replika menyelesaikan **1.530 request**, dengan **127,00 RPS** dan **p95 185,88 ms**. Tiga replika menyelesaikan **1.401 request**, dengan **115,55 RPS** dan **p95 196,28 ms**. Seluruh respons pada kedua kondisi adalah HTTP 200. Satu pembandingan berurutan ini menunjukkan distribusi ke replika tambahan tanpa peningkatan throughput pada profil tersebut.

### Disaster recovery

| Gangguan yang disuntikkan | Data pasien | Pembagian per shard | Data terkonfirmasi hilang | RTO baca | RTO tulis | Hasil |
|---|---:|---|---:|---:|---:|---|
| Primary PostgreSQL shard 0 dihentikan | 2.000 | 1.000 + 1.000 | 0 | 20,062 dtk | 30,687 dtk | Lulus |
| Seluruh grup Zone A dihentikan, termasuk kedua primary PostgreSQL dan Redis A, pada build akhir | 10.000 | 5.000 + 5.000 | 0 | 28,172 dtk | 61,063 dtk | Lulus |

Tiga probe berturut-turut harus bisa membaca kedua shard memakai cookie lama. Checksum pasien, booking, rekam medis, dan tagihan sama sebelum serta sesudah promosi. Pada kehilangan Zone A, probe sempat menerima HTTP 503. Setelah Redis B aktif, cookie lama kembali diterima dan cookie yang sudah dicabut tetap ditolak. Mutasi pada shard yang belum kembali redundan dan percobaan login baru menghasilkan 503. Setelah rejoin, registrasi di kedua shard menghasilkan 201 dan login kembali menghasilkan 200.

Percobaan awal 2.000 data berhenti pada rejoin setelah konfigurasi kredensial Compose berubah saat uji berjalan. Uji ulang lulus dengan konfigurasi lengkap dan marker fencing persisten. Pada pengulangan 10.000 data yang dimulai langsung setelah k6, Auth masih menghasilkan 429 saat menyiapkan sesi uji dan injeksi gangguan belum dimulai. Setelah Auth pulih, pengulangan berikutnya lulus. Pengujian jurnal promosi juga membuktikan operasi yang terputus setelah promosi satu shard dapat dilanjutkan tanpa mempromosikan ulang shard itu. Setelah drill, primary dan Redis dipindahkan kembali ke Zone A dan pasangan disinkronkan kembali. Dua zona berjalan di satu komputer, sehingga hasil ini mengukur kegagalan kelompok container, primary, dan replika pada host praktikum. [Uji jurnal](../uas/test_recovery.py)

Pada penghentian mendadak standby shard 1, pembacaan tetap menghasilkan HTTP 200 dalam **11,51 ms**, sementara empat mutasi yang sedang menunggu konfirmasi replikasi menerima HTTP 503 dalam **7,02–7,08 detik**. Setelah standby kembali sinkron, percobaan ulang dengan empat kunci idempotensi yang sama menghasilkan HTTP 201 dan tepat satu baris per kunci. Uji awal mengalami timeout klien, sehingga batas waktu konfirmasi diperkuat dengan pembatalan Psycopg dari sisi klien. Operasi dengan konfirmasi belum pasti tidak dikembalikan sebagai sukses. Setelah perubahan tersebut, smoke test enam layanan kembali lulus. · [Psycopg cancel_safe](https://www.psycopg.org/psycopg3/docs/api/connections.html#psycopg.Connection.cancel_safe)

### Backup dan restore

Backup dua shard menghasilkan **sembilan file dump** dalam **21,562 detik**. Restore bertahap pada satu PostgreSQL kelima selesai dalam **34,859 detik**. SHA-256 file dump lolos pemeriksaan. Jumlah dan SHA-256 isi **32 tabel dengan 77.476 baris** cocok pada kesembilan database. Setelah pengujian, instance restore dihentikan. Percobaan pertama sempat membaca socket server sementara saat bootstrap. Pemeriksaan startup melalui healthcheck TCP memperbaiki kondisi tersebut dan uji ulang lulus. Arsip dibuat di direktori host yang terpisah dari volume PostgreSQL.

## Pengujian performa

### Perjalanan pasien

Profil penuh menetapkan 100 → 500 → 1.000 → 2.500 → 5.000 → 10.000 VU, ramp dua menit dan plateau lima menit per tingkat, jeda 30–60 detik, serta grace period 12 menit. Perjalanan memilih cabang apotek sekitar 50% dan rawat inap sekitar 10%. Profil lokal untuk mencari batas generator mempertahankan jeda 30–60 detik dengan ramp dan plateau dipersingkat. Pada batas 900 MiB, Docker menandai generator **OOMKilled** dengan exit 137 sebelum ada sampel transaksi klinis. Pada batas 1.536 MiB, VU tertinggi yang tercatat adalah **1.000** sebelum generator kembali OOM. Metrik parsial memuat 1.959 perjalanan mulai tanpa ringkasan akhir, 505 HTTP klinis berhasil dan 35 HTTP klinis 503. Fase penyiapan sesi mencatat 664 HTTP 429 dan 261 request tanpa respons HTTP.

Kalibrasi **10 → 30 VU** memakai ramp 5 detik, plateau 15 detik, dan jeda 0–1 detik untuk menghasilkan lebih banyak transaksi dalam waktu singkat. Dari 221 perjalanan yang dimulai, **188 selesai (85,07%)**, di bawah target 95%. K6 mengirim 2.748 request, rata-rata **58,35 request/detik**. p95 keseluruhan **301,03 ms**, p99 **1.289,02 ms**, dan tingkat HTTP gagal **1,20%**. Seluruh 33 HTTP gagal pada profil ini adalah 429 dari penyiapan Auth.

| Layanan | Request baca | p95 baca | Request tulis atau login | p95 tulis atau login | HTTP gagal |
|---|---:|---:|---:|---:|---:|
| Pasien | 199 | 82,55 ms | 392 | 150,56 ms | 0 |
| Dokter | 199 | 87,30 ms | — | — | 0 |
| Jadwal | 199 | 55,95 ms | 586 | 124,66 ms | 0 |
| Apotek | 94 | 60,65 ms | 282 | 201,08 ms | 0 |
| Rawat Inap | 14 | 182,88 ms | 56 | 100,07 ms | 0 |
| Billing | 188 | 183,40 ms | 376 | 204,14 ms | 0 |
| Auth, fase penyiapan sesi | — | — | 156 | 1.652,53 ms | 33 |

Pada delapan sampel resource, puncak CPU Auth mencapai 48,17% dari satu CPU host atau 74,1% dari kuota per replika. PostgreSQL shard 0 mencapai 15,78% CPU dengan maksimum 27 koneksi, shard 1 mencapai 12,63% dengan maksimum 22 koneksi. Tidak ada lock wait, tunggu commit sinkron, atau lag replikasi yang tertangkap dalam sampel. Log gateway mencatat seluruh 33 respons 429 kalibrasi berasal dari upstream Auth. Pada profil ini batas yang teramati ada di kapasitas penyiapan sesi Auth. Sampel PostgreSQL tidak menunjukkan kejenuhan pada beban ini.

Uji diagnostik 30 VU berikutnya memakai sesi petugas yang sudah disiapkan. Dari 244 perjalanan, **223 selesai (91,39%)**. Ada 3.165 request, **65,95 request/detik**, p95 **106,53 ms**, p99 **212,17 ms**, dan **21 HTTP 503** pada transaksi klinis. Jadwal menyumbang 15 kegagalan pada booking, awal pemeriksaan, dan penyelesaian, dengan tingkat gagal **1,58%**. K6 mengembalikan exit 99 karena Jadwal melampaui ambang 1%. Uji diagnostik kedua memakai build dengan pembatasan penulisan untuk menyisakan koneksi baca. Kedua profil mengisolasi sumber kegagalan yang berbeda, sementara perbandingan throughput antarkeduanya dipengaruhi perubahan build dan profil sesi.

### Stress login

Pada profil **500 percobaan serentak**, 500 request mulai dalam **98 ms**. Hasilnya **49 HTTP 200**, **451 HTTP 429**, tanpa HTTP 5xx atau timeout. p95 latensi kelompok burst **6.070,30 ms**. Satu cookie yang diperiksa dari sampel tetap sah. Tiga rangkaian probe dengan sesi lama dan login baru kembali berhasil pada **22,17 detik** sejak awal burst. Log gateway memisahkan 429 burst menjadi 229 pembatasan pada gateway dan 222 dari upstream Auth.

Percobaan 20.000 VU pada 900 MiB dan uji ulang pada 1.536 MiB berakhir dengan exit 137. Docker mencatat **OOMKilled=true** dan nol request burst dimulai pada kedua percobaan yang menyimpan status container. Hasil ini mengidentifikasi batas generator pada konfigurasi uji lokal.

Uji tambahan membatasi konkurensi menjadi 128 VU dengan antrean total 20.000 percobaan. Dalam batas waktu skenario, **9.633 percobaan** sempat dimulai, dengan **851** mulai pada detik pertama. Hasilnya **1.900 HTTP 200**, **7.712 HTTP 429**, **21 timeout**, dan **0 HTTP 5xx**. Sebelas cookie yang disampel semuanya sah. p95 **8.030,50 ms**. Uji bertahap ini berakhir sebelum mencapai jumlah percobaan yang ditetapkan.

## Cakupan yang masih terbuka

- Backend menegakkan peran petugas, CSRF, dan perlindungan penghapusan permanen pasien. Pembatasan rekam medis per penugasan dokter belum diterapkan. Lingkungan uji menggunakan akun dan data sintetis.
- Billing memvalidasi episode dan menolak tagihan jika resep belum diserahkan atau rawat inap masih aktif. Penutupan satu episode secara konsisten saat ada mutasi yang berjalan bersamaan di layanan berbeda belum diverifikasi.
- Validasi migrasi historis sudah diuji secara luring dengan bundle sintetis 12 tabel. Aplikasi import tersedia untuk target UAS kosong dalam mode pemeliharaan. Impor ke database aktif belum diuji.
- Kehilangan seluruh host dan pemulihan dari salinan backup di luar host belum disimulasikan. CDN publik berada di luar pelaksanaan lokal.

## Cara mengulang pengujian

Gunakan langkah dalam [README](../README.md). Perintah pemeriksaan fungsional menggunakan akun sintetis yang dibuat saat bootstrap. Kata sandi tidak dicantumkan dalam laporan. Dataset performa dapat dibuat ulang dengan `python -m uas.ops fixtures`. Rekam limit dan versi image sebelum mengulang tes, gunakan snapshot data yang sama untuk pembandingan baseline dan scale-out, serta simpan berkas ringkasan k6 dan data titik mentah di `.uas/results`. [Bukti ringkas dan hash berkas sumber](BUKTI_UAS.json)
