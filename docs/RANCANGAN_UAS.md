# Rancangan Arsitektur dan Pengujian SIMRS untuk UAS

**Status:** rancangan Kelompok 4 telah disetujui untuk implementasi. **Baseline:** branch `main`, commit `4d175d8`. Hasil pelaksanaan dicatat di [laporan UAS](LAPORAN_UAS.md).

SIMRS melayani registrasi, jadwal dan antrean, pemeriksaan, apotek, rawat inap, dan pembayaran. Rancangan menggunakan dua zona simulasi, dua shard PostgreSQL dengan masing-masing satu standby, dan Redis bersama agar sesi dapat dipakai oleh replika aplikasi mana pun. Setiap layanan memiliki batas CPU dan RAM sendiri. Jumlah replika tambahan ditentukan dari hasil ukur.

## 1. Kondisi awal

Versi saat ini memakai HTML/CSS/JavaScript, Nginx, enam layanan Python/Flask di Gunicorn, dan satu instance PostgreSQL 17. Tiap layanan memiliki database logis sendiri. Kode memakai **Psycopg 3** (`import psycopg`, paket `psycopg[binary]`), sementara transkrip menyebut psycopg2. Profil `comparison` menjalankan semua modul dalam satu aplikasi Flask dengan database `db_monolit`. Jalankan profil ini terpisah sebagai pembanding API. Versi saat ini mengembalikan `404` pada halaman `/` monolit, dan akses port host memerlukan jaringan non-internal pada konfigurasi yang diuji. [Compose saat ini](../docker-compose.yml) · [Dependency Python](../services/service-pasien/requirements.txt) · [Kode monolit](../monolit/app_monolit.py)

Uji awal lokal berhasil memuat frontend, memeriksa health keenam layanan, menjalankan CRUD pasien sintetis, dan membuat rekap Billing. Gateway melayani 24 request melalui tiga replika Pasien. Setelah satu replika dihentikan dan resolver diberi waktu tiga detik, 16 request berikutnya berhasil lewat dua replika tersisa. Latihan volume primary/standby saat ini memakai file latihan. Skrip k6 menargetkan 500 dan 1.000 VU, dan repositori belum berisi hasil ukur untuk kapasitas tersebut. [Panduan awal](../README.md) · [Rancangan domain](DDD_DESIGN.md) · [Load test 500 VU](BAB4_LOAD_TEST.md) · [Stress test 1.000 VU](BAB5_STRESS_TEST.md)

## 2. Diagram arsitektur utama

```mermaid
%%{init: {"theme":"base","themeVariables":{"fontFamily":"Arial","fontSize":"15px","lineColor":"#46556b","edgeLabelBackground":"#ffffff","clusterBkg":"#f7f9fc","clusterBorder":"#a9b7c7"},"flowchart":{"wrappingWidth":350,"nodeSpacing":34,"rankSpacing":45,"curve":"linear"}}}%%
flowchart TB
    USERS["Browser SIMRS · HTML, CSS, JavaScript"]
    K6["k6 · mesin penguji di jaringan privat"]
    CDN["CDN opsional · aset statis publik saja"]

    subgraph HOST["Host praktikum · AMD Ryzen 5 · 6 core / 12 logical CPU · RAM 16 GB · Docker 7,28 GB"]
        direction TB
        EDGE["Nginx Gateway · TLS 8443 → 443<br/>Listener internal :8082 · round-robin per layanan<br/>0,25 CPU / 128 MiB"]
        WEB["Frontend Nginx :80<br/>0,15 CPU / 64 MiB"]
        ROUTER["HAProxy · rute state aktif<br/>54320 / 54321 / 6379 · 0,20 CPU / 64 MiB"]
        OPS["Operator dan autoscaler di WSL<br/>Metrik, Docker Compose, fencing dan promosi"]
        BACKUP["Arsip backup kedua shard<br/>Di luar volume database"]

        subgraph ZA["Zone A · aplikasi aktif dan primary awal"]
            direction TB
            APPA["Flask dan Gunicorn · satu container per layanan saat awal<br/>Pasien :5001 · 0,55 CPU / 256 MiB<br/>Dokter :5002 · 0,30 CPU / 160 MiB<br/>Jadwal :5003 · 0,50 CPU / 224 MiB<br/>Apotek :5004 · 0,50 CPU / 224 MiB<br/>Rawat Inap :5005 · 0,40 CPU / 192 MiB<br/>Billing :5006 · 0,55 CPU / 256 MiB<br/>Auth :5007 · 0,65 CPU / 256 MiB"]
            STATEA["PostgreSQL 17 A0 + A1 · primary shard 0 dan 1<br/>:5432 · masing-masing 0,65 CPU / 512 MiB<br/>Redis A :6379 · primary · 0,20 CPU / 192 MiB"]
        end

        subgraph ZB["Zone B · aplikasi aktif dan standby awal"]
            direction TB
            APPB["Flask dan Gunicorn · satu container per layanan saat awal<br/>Pasien :5001 · 0,55 CPU / 256 MiB<br/>Dokter :5002 · 0,30 CPU / 160 MiB<br/>Jadwal :5003 · 0,50 CPU / 224 MiB<br/>Apotek :5004 · 0,50 CPU / 224 MiB<br/>Rawat Inap :5005 · 0,40 CPU / 192 MiB<br/>Billing :5006 · 0,55 CPU / 256 MiB<br/>Auth :5007 · 0,65 CPU / 256 MiB"]
            STATEB["PostgreSQL 17 B0 + B1 · standby shard 0 dan 1<br/>:5432 · masing-masing 0,65 CPU / 512 MiB<br/>Redis B :6379 · replika · 0,20 CPU / 192 MiB"]
        end
    end

    USERS -->|HTTPS| EDGE
    K6 -->|HTTPS privat| EDGE
    USERS -.->|aset berversi| CDN
    CDN -.->|origin aset| EDGE
    EDGE -->|HTML dan aset| WEB
    EDGE -->|API per layanan| ZA
    EDGE -->|API per layanan| ZB
    APPA -->|Psycopg 3 dan sesi| ROUTER
    APPB -->|Psycopg 3 dan sesi| ROUTER
    ROUTER -->|rute awal| STATEA
    ROUTER -.->|setelah promosi| STATEB
    STATEA -->|WAL A0 ke B0 dan A1 ke B1<br/>Replikasi Redis A ke B| STATEB
    STATEA -.->|backup| BACKUP
    STATEB -.->|backup setelah promosi| BACKUP
    OPS -.->|status replika dan scale| EDGE
    OPS -.->|alih rute setelah fencing| ROUTER

    classDef common fill:#eaf0f7,stroke:#60748d,color:#182b40
    classDef nodeA fill:#e7f4f3,stroke:#17756e,color:#123933
    classDef nodeB fill:#edf1fd,stroke:#536eb0,color:#263b65
    classDef outside fill:#ffffff,stroke:#728298,color:#263951
    class EDGE,WEB,ROUTER,OPS,BACKUP common
    class APPA,STATEA nodeA
    class APPB,STATEB nodeB
    class USERS,K6,CDN outside
    style ZA fill:#f0faf9,stroke:#66a39d,color:#123933
    style ZB fill:#f3f6fe,stroke:#8095c5,color:#263b65
```

PostgreSQL mengirim WAL secara terpisah untuk pasangan shard 0 dan shard 1. Redis mengirim perubahan sesi ke Redis B dengan AOF aktif pada kedua instance. Setelah failover, replikasi dibangun kembali dari primary baru. Gateway, frontend, HAProxy, dan kontrol operasional hidup pada host yang sama di luar kelompok container yang dimatikan saat simulasi. Kehilangan host akan mematikan kedua zona dan komponen bersama. Pada cloud, pembuktian kegagalan server fisik membutuhkan host terpisah per zona, ingress redundan, dan backup di luar host.

## 3. CPU, RAM, dan jaringan

Host rancangan memakai AMD Ryzen 5, 6 core fisik, 12 prosesor logis, dan RAM 16 GB. Anggaran Docker 7,28 GB setara sekitar 6.943 MiB jika dibaca dalam satuan desimal. Batas operasional rancangan adalah **6.400 MiB dan 11,50 CPU**, dengan asumsi Docker VM melihat 12 CPU logis. Sebelum implementasi, cocokkan dengan `docker info` dan hitung ulang jika kapasitas VM lebih kecil.

| Container atau layanan | Jumlah dasar | CPU per container | RAM per container | Dasar alokasi |
|---|---:|---:|---:|---|
| Pasien | 2 | 0,55 | 256 MiB | Registrasi, daftar, dan rekam medis |
| Dokter | 2 | 0,30 | 160 MiB | Dominan baca profil, status, dan tarif |
| Jadwal | 2 | 0,50 | 224 MiB | Antrean dan transaksi kuota |
| Apotek | 2 | 0,50 | 224 MiB | Resep, validasi, dan transaksi stok |
| Rawat Inap | 2 | 0,40 | 192 MiB | Admisi, kamar, visite, dan pemulangan |
| Billing | 2 | 0,55 | 256 MiB | Agregasi lintas layanan dan tulis tagihan |
| Auth | 2 | 0,65 | 256 MiB | Verifikasi hash password dan penulisan sesi |
| PostgreSQL A0, A1, B0, B1 | 4 | 0,65 | 512 MiB | Penulisan dan replikasi. Standby mendapat limit yang sama untuk promosi |
| Redis A dan B | 2 | 0,20 | 192 MiB | Sesi, replikasi, dan ruang untuk AOF |
| Nginx Gateway | 1 | 0,25 | 128 MiB | TLS, routing, pembatasan request, dan akses log |
| Frontend Nginx | 1 | 0,15 | 64 MiB | File statis |
| HAProxy | 1 | 0,20 | 64 MiB | Proxy TCP untuk dua shard dan Redis |
| **Total dasar** | **23** | **10,50 total** | **5.824 MiB total** | Ruang untuk 1,00 CPU dan 576 MiB di bawah batas operasional |

Menambah satu replika Pasien dan satu Dokter sebagai contoh menghasilkan total **11,35 CPU dan 6.240 MiB**. Pemilihan layanan menunggu metrik. Promosi database memakai container standby yang sudah dihitung. Bootstrap dan backup berjalan di container yang sudah dibatasi. k6 beban besar berjalan di mesin penguji terpisah. Profil monolit dijalankan terpisah dari stack UAS dan mendapat batas sendiri. [Batas resource Compose](https://docs.docker.com/reference/compose-file/deploy/#resources)

| Jalur | Nama DNS, port, atau alamat |
|---|---|
| Browser atau k6 ke gateway | Demo lokal `https://localhost:8443` dengan port host `127.0.0.1:8443` ke `nginx-gateway:443`. Untuk k6 terpisah, bind ke IP privat host yang dicatat pada lembar uji dan izinkan hanya subnet penguji. |
| Gateway ke frontend dan backend | `frontend-web:80`. Nama Compose `service-<domain>-a` dan `service-<domain>-b` mengelompokkan replika dengan port 5001–5007 sesuai tabel API. Gateway memakai grup upstream per layanan dan mendapatkan daftar IP replika sehat dari controller. |
| Billing ke layanan sumber | Listener gateway internal `nginx-gateway:8082` meneruskan rute pengambilan biaya ke Dokter, Apotek, dan Rawat Inap melalui grup upstream yang sama. Gunakan kredensial antarlayanan dengan izin baca terbatas untuk rute tersebut. |
| Backend ke state | `state-router:54320` untuk shard 0, `state-router:54321` untuk shard 1, dan `state-router:6379` untuk Redis aktif. Target PostgreSQL `pg-a0`, `pg-a1`, `pg-b0`, `pg-b1` mendengarkan di 5432. Target Redis `redis-a` dan `redis-b` di 6379. |
| Segmentasi | `frontend-net` menghubungkan gateway dan frontend. `app-a-net` dan `app-b-net` merupakan jaringan internal untuk gateway, aplikasi zona masing-masing, dan state-router. `state-net` menghubungkan state-router, PostgreSQL, dan Redis. Port layanan, listener billing internal, dan state tidak dipublikasikan ke host. |

IP container ditetapkan Docker dan bisa berubah saat container dibuat ulang. Kontrak koneksi memakai nama DNS dan port. Catat IP host privat, subnet penguji, dan hasil resolusi DNS tiap replika ketika mendemonstrasikan sistem. Browser hanya mengirim HTTPS ke API. Backend memvalidasi izin, lalu menjalankan SQL berparameter dengan Psycopg. Kredensial berasal dari konfigurasi rahasia container. [Jaringan Compose](https://docs.docker.com/compose/how-tos/networking/) · [Parameter SQL Psycopg](https://www.psycopg.org/psycopg3/docs/basic/params.html)

## 4. Kepemilikan data, sharding, dan pemulihan

| Data | Penempatan dan alasan |
|---|---|
| Pasien, rekam medis, tagihan, pembayaran | Terbagi di shard 0/1 menurut pasien. Transaksi lokal data yang dimiliki tiap layanan tetap berada di satu shard. |
| Akun, Dokter, Jadwal, Booking | Shard 0. Kuota dan nomor antrean dikendalikan dari database yang sama dengan jadwal terkait. |
| Katalog, resep dan stok, kamar, admisi dan visite | Shard 1. Penyerahan resep tetap satu transaksi dengan pengurangan stok. Kamar dan admisi dikunci dalam transaksi yang sama. |

Registrasi menormalkan NIK menjadi string 16 digit dan mempertahankan nol di depan. Satu bit dari SHA-256 atas NIK ternormalisasi menentukan shard. NIK yang sama selalu menuju shard yang sama sehingga constraint lokal bisa mencegah duplikasi. NIK tetap selama demonstrasi. Koreksi identitas yang memindahkan shard memerlukan migrasi administratif. ID Pasien, Rekam Medis, dan Tagihan membawa bit shard pada nilai `BIGINT` (`2 × local_sequence + shard`), sehingga alamat penyimpanan dapat ditentukan dari ID. API mengirim ID tersebut sebagai string desimal untuk menjaga presisi JavaScript. Daftar global menggabungkan hasil dari dua query terbatas dengan pagination stabil. Migrasi baseline memetakan ID lama ke ID baru dan memperbarui referensi lintas layanan. Sebelum membuka penulisan, periksa rute setiap ID, jumlah per shard, kesetaraan gabungan dengan sumber, duplikasi, dan relasi episode. Scale-out aplikasi mempertahankan rute data dan jumlah shard.

Tiap layanan memakai kredensial dan schema atau database sesuai kepemilikannya. Alur lintas layanan memakai `encounter_id` dari booking sebagai pengikat satu episode perawatan. Rekam medis, resep, admisi, dan tagihan menyimpan referensi episode. Billing menggunakan snapshot tarif dan biaya episode tersebut serta menolak finalisasi ketika sumber wajib belum lengkap. Setiap mutasi dalam alur uji memakai kunci idempotensi yang disimpan bersama transaksi lokal, termasuk pembuatan tagihan, pemulangan, dan pembayaran. Operator menjalankan migrasi skema berversi sebelum worker menerima traffic.

PostgreSQL A0 mereplikasi hanya ke B0, dan A1 hanya ke B1. Gunakan streaming WAL fisik dengan satu standby sinkron bernama per pasangan dan `synchronous_commit=on`. Commit yang sudah diakui tersimpan di primary dan standby. Ukur waktu tunggu commit, I/O, dan lag per pasangan. Untuk baseline, mulai dari satu worker Gunicorn dengan empat thread per replika, pool maksimum tiga koneksi per database per worker, `shared_buffers=96MB`, `work_mem=2MB`, dan `max_connections=80` per instance. Lima layanan memakai shard 0; dengan dua replika per layanan, batas awalnya 30 koneksi aplikasi. Shard 1 memulai dengan 24 koneksi maksimum dari empat layanan. Naikkan pool setelah memeriksa antrean, penggunaan koneksi, dan kapasitas PostgreSQL. [Streaming dan commit sinkron PostgreSQL 17](https://www.postgresql.org/docs/17/warm-standby.html#SYNCHRONOUS-REPLICATION) · [Pool Psycopg](https://www.psycopg.org/psycopg3/docs/advanced/pool.html)

**Alih layanan.** Operator mengisolasi primary lama dari jaringan penulisan dan memastikan ia tidak dapat bangkit kembali sebagai writer. Periksa keadaan standby, promosikan pasangan yang tepat, alihkan rute HAProxy, dan kosongkan koneksi aplikasi yang usang. Gunakan pemeriksaan role PostgreSQL selain status TCP. Untuk kegagalan Zone A, langkah berlaku pada kedua shard dan Redis B dipromosikan. Aktifkan mode terdegradasi agar layanan yang masih punya dependensi siap tetap dapat melayani baca dan sesi lama. Gateway dan backend mengembalikan `503` terkontrol pada mutasi yang kehilangan redundansi. Reaktivasi tulis membutuhkan Zone A pulih atau node pengganti. Masukkan node lama lewat reseed atau rewind tervalidasi sebagai standby. Buka kembali mutasi setelah pasangan sinkron dan satu penulisan uji terkonfirmasi.

**Bukti DR.** Jalankan dua ronde dengan 2.000 dan 10.000 pasien sintetis, tersebar pada kedua shard dan terhubung ke rekam medis serta tagihan. Simpan daftar ID, checksum, dan rekaman commit yang terkonfirmasi sampai gangguan disuntikkan. Catat waktu gangguan. Setiap lima detik, kirim satu rangkaian probe yang membaca data di kedua shard menggunakan cookie lama dan memvalidasi akun melalui `/api/auth/me`. RTO baca berakhir setelah tiga rangkaian berturut-turut berhasil. Sesudah promosi, periksa himpunan ID, jumlah baris, relasi episode, dan checksum. Target usulan **0 transaksi terkonfirmasi hilang** pada kehilangan satu primary atau satu zona simulasi, dengan **RTO baca ≤120 detik**. Catat bukti mutasi ditahan selama mode terdegradasi dan ukur RTO tulis sampai mutasi uji pertama berhasil setelah proteksi pulih. Rekonsiliasi request yang timeout memakai kunci idempotensi. Ulangi untuk satu primary, seluruh Zone A, dan kehilangan standby.

**Backup.** Cadangkan database kedua shard dari primary aktif sebagai satu set dengan manifest, penanda waktu, dan checksum. Bekukan penulisan lintas layanan selama mengambil set agar referensi episode konsisten. Simpan arsip di luar volume database, dengan salinan luar host untuk skenario kehilangan host. Uji restore dengan maksimum satu instance PostgreSQL kelima secara bergantian per shard. Simpan manifest hasil restore tiap shard sebelum memakai instance itu kembali dan cocokkan referensi lintas shard. Instance restore memakai 0,65 CPU dan 512 MiB. Jalankan pada topologi dasar tanpa replika ekstra sehingga totalnya **11,15 CPU dan 6.336 MiB**. Ukur durasi, checksum, dan titik pemulihan backup. Backup luar host mencakup PostgreSQL. Kehilangan seluruh host memerlukan login baru.

## 5. Sesi stateless, load balancing, dan scaling

Auth memverifikasi password dengan Argon2id, membatasi verifikasi password menjadi dua sekaligus per replika pada pengaturan awal, dan menerbitkan ID sesi acak melalui cookie `Secure`, `HttpOnly`, dan `SameSite=Lax`. Redis menyimpan hash ID sesi beserta akun dan role dengan TTL tetap 30 menit. Semua replika memvalidasi sesi melalui Redis. Resepsionis mengurus registrasi dan jadwal, dokter mengisi rekam medis, petugas apotek menyerahkan obat, petugas rawat mengurus admisi, dan kasir memproses tagihan. Backend menolak akses di luar peran dan cakupan pasien yang diizinkan, serta melindungi aksi berbasis cookie dengan CSRF. Log memakai request ID dan identitas replika, tanpa mencantumkan NIK, password, atau token. [Penyimpanan password OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)

Gunakan Redis 7.2 atau versi kompatibel yang masih didukung dengan AOF pada kedua node, limit data awal 64 MiB, dan kebijakan `noeviction`. Pembuatan dan penghapusan sesi dikonfirmasi setelah `WAITAOF 1 1 2000` pada koneksi yang sama mengakui AOF lokal dan satu replika. Bila konfirmasi gagal, login tidak menerbitkan cookie valid, dan logout tidak dilaporkan berhasil. Saat Zone A hilang, operator mengisolasi Redis lama, mempromosikan Redis B dan mengalihkan rute. Sesi yang sudah dikonfirmasi dan belum kedaluwarsa ditargetkan tetap berlaku setelah pengalihan. Login dan logout yang memerlukan pengakuan kedua salinan ditahan selama Redis tinggal satu salinan. [Replikasi Redis](https://redis.io/docs/latest/operate/oss_and_stack/management/replication/) · [WAITAOF](https://redis.io/docs/latest/commands/waitaof/)

Uji sesi lintas replika aplikasi secara terpisah. Login pada replika pertama dan catat `X-Served-By`. Hentikan replika itu, lalu ulangi `GET /api/auth/me` dan satu endpoint yang dilindungi menggunakan cookie yang sama. Pastikan hasilnya `200`, akun tetap sama, dan identitas upstream berubah. Pada uji kehilangan Zone A, ukur jeda sampai cookie lama bisa dipakai kembali dan periksa bahwa sesi yang sudah dicabut tetap ditolak.

Nginx memakai round-robin per layanan dengan bobot sama pada baseline. Health memeriksa proses hidup. Readiness juga memeriksa dependensi yang diperlukan untuk melayani request. Controller mencocokkan ID container dan IP jaringan dengan hasil readiness, memvalidasi perubahan konfigurasi Nginx, lalu memuat ulang gateway secara graceful. Dalam mode terdegradasi, readiness menilai kemampuan baca dan validasi sesi. Gateway menghindari upstream yang berulang kali gagal dan membatasi retry otomatis pada pembacaan yang aman. Jika satu replika melayani request yang lebih lama, bandingkan `least_conn` dengan round-robin pada beban yang sama. Pilih berdasarkan p95 dan sebaran request. Session affinity tidak diperlukan karena sesi berada di Redis. [Upstream Nginx](https://nginx.org/en/docs/http/ngx_http_upstream_module.html)

| Tahap | Mekanisme dan bukti |
|---|---|
| Scale-out manual | Jalankan dua replika dan buktikan distribusi ke dua ID upstream serta sesi lintas replika. Hitung request per upstream sebelum perubahan, setelah readiness, dan setelah penghentian satu replika. Ambil baseline dengan snapshot data dan jumlah replika tetap, lalu tambah satu replika pada layanan yang terukur jenuh. Bandingkan p95, throughput, dan error pada beban identik. |
| Autoscaling | Controller di WSL membaca log gateway, readiness, dan `docker stats`. Usulan awal memakai interval 30 detik. Pertimbangkan +1 setelah tiga interval dengan CPU ≥70% dari kuota dan p95 melampaui target. Lewati scale-out bila DB, Redis, atau pool menjadi bottleneck, atau anggaran agregat tidak cukup. Catat alasan keputusan dan zona yang menerima replika. Ubah jumlah replika satu layanan per langkah melalui Compose. |
| Scale-in | Kurangi satu replika di atas baseline ketika p95 di bawah target dan CPU <35% selama 10 menit. Interval tanpa request pengguna juga dapat dihitung sebagai beban rendah jika tidak ada error. Probe health dan readiness tidak dihitung sebagai request pengguna. Tambahkan tahap beban rendah 12 menit pada uji autoscaling. Beri jeda dua menit antarperubahan. Keluarkan ID replika yang akan dihentikan dari upstream, tunggu request berjalan selesai dalam batas waktu, lalu turunkan jumlah replika. Pertahankan satu replika per zona sehat dalam mode normal. |

## 6. Kontrak API dan skenario k6

Pertahankan prefix layanan yang sudah ada. Kontrak UAS menambahkan Auth, pengikatan episode, pagination, idempotensi, dan penegakan izin.

| Layanan | Port | Endpoint dan pemeriksaan utama |
|---|---:|---|
| Auth | 5007 | **Baru** `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/logout`. Periksa cookie valid, perpindahan replika, dan pencabutan sesi. |
| Pasien | 5001 | `POST /api/pasien`, `GET /api/pasien/{id}`, `POST /api/pasien/rekam-medis`. Periksa pasien tersimpan, shard dan ID konsisten, serta diagnosis terikat episode. |
| Dokter | 5002 | `GET /api/dokter`, `GET /api/dokter/{id}`. Periksa dokter aktif serta tarif kunjungan. |
| Jadwal | 5003 | `GET /api/jadwal/{id}/sisa`, `POST /api/jadwal/booking`, `PATCH /api/jadwal/booking/{id}/status`. Periksa tanggal, kuota, nomor antrean, dan status akhir. |
| Apotek | 5004 | `GET /api/apotek/obat`, `POST /api/apotek/validasi-alergi`, `POST /api/apotek/resep`, `POST /api/apotek/resep/{id}/serahkan`. Periksa alergi dan perubahan stok satu kali. |
| Rawat Inap | 5005 | `GET /api/rawat-inap/kamar?status=Tersedia`, `POST /api/rawat-inap/admisi`, `POST /api/rawat-inap/admisi/{id}/visite`, `POST /api/rawat-inap/admisi/{id}/checkout`. Periksa admisi aktif, biaya, dan pelepasan kamar. |
| Billing | 5006 | `GET /api/billing/rekap` dengan parameter baru `encounter_id`, `POST /api/billing/tagihan`, `POST /api/billing/tagihan/{id}/bayar`. Periksa jumlah per episode dan pembayaran satu kali. |

**Perjalanan pasien.** VU memakai akun uji yang sesuai peran petugas. Alur mendaftarkan pasien, memilih dokter dan membuat janji, memanggil antrean untuk pemeriksaan, lalu mencatat diagnosis. Setelah itu, 50% pasien mengambil obat dan 10% menjalani rawat inap. Seed tetap menentukan kedua cabang, dan satu pasien bisa menempuh keduanya. Rawat inap meliputi visite dan pemulangan dengan durasi klinis sintetis. Semua jalur melanjutkan ke rekap, pembayaran, dan status pelayanan selesai. Beri jeda acak 30–60 detik antartahap bisnis. Ukur latensi hanya pada request HTTP. Pada awal perjalanan, dapatkan sesi jika cookie peran belum ada atau sisa TTL kurang dari 12 menit. Batasi laju penyiapan sesi dan tandai metriknya secara terpisah dari transaksi klinis. Gunakan ID fixture yang unik per run dan sediakan kuota jadwal, stok, serta kamar sesuai jumlah perjalanan dan tingkat konkurensi. Catat konflik bisnis yang sengaja diuji terpisah dari error sistem.

| Skenario | Profil dan kriteria |
|---|---|
| Isolasi per layanan | Validasi satu alur, lalu uji tiap domain menggunakan endpoint pada tabel. Ambil baseline baca dan tulis. Layanan pendukung memakai fixture yang sama. Identifikasi titik antre pada aplikasi, DB, atau dependensi. |
| Perjalanan pasien hingga 10.000 VU | Naik bertahap 100 → 500 → 1.000 → 2.500 → 5.000 → 10.000 VU. Beri dua menit untuk tiap kenaikan dan lima menit per plateau. Bandingkan baseline dan scale-out pada snapshot data dan seed yang sama. Usulan ambang per layanan mencakup p95 baca <500 ms, p95 tulis <1.500 ms, dan gagal tak terduga <1%. Hentikan awal perjalanan baru di akhir plateau terakhir dan beri 12 menit agar ≥95% alur yang sudah dimulai selesai. Rekam VU aktif, throughput, dan alur selesai. Kelompokkan request menurut tahap layanan dan plateau saat request dimulai. |
| Burst 20.000 login | Pengukuran kapasitas, dengan satu percobaan per akun sintetis tanpa retry. Sinkronkan waktu mulai pengirim di jaringan privat dan targetkan 20.000 request dalam satu detik. Laporkan jumlah yang benar-benar mulai dalam jendela satu detik tersibuk, lebar burst aktual, `200/429/5xx`, timeout, p95, dan cookie yang dapat dipakai. Catat konfigurasi rate limit. Ukur waktu dari burst hingga tiga probe berjarak lima detik kembali lulus, memakai sesi lama serta login baru. Sahkan ambang 429, 5xx, dan waktu pulih dengan dosen jika pengukuran ini dinilai sebagai uji kelulusan. |
| Ketahanan | Ukur sesi dan transaksi pada penghentian satu replika, scale-in, kehilangan satu primary PostgreSQL, dan kehilangan Zone A. Gunakan pola probe serta pemeriksaan data pada Bagian 4. |

Jalankan load besar dengan data sintetis pada jaringan privat. Pantau CPU, memori, jaringan, dan error generator agar batas generator dapat dibedakan dari batas SIMRS. Pantau TLS dan 429 di gateway. Pisahkan waktu verifikasi password dari waktu tunggu Redis. Catat RPS, p95/p99, 4xx/5xx, throttling CPU, RAM, restart/OOM, waktu tunggu pool, durasi pemakaian koneksi, waktu query, koneksi aktif, lock, transaksi, dan WAL lag. Nginx mencatat ID serta waktu upstream. Pasangkan metrik aplikasi dan database memakai request ID dan timestamp pada log yang relevan. CPU aplikasi mendekati kuota dengan waktu tunggu database rendah mendukung uji scale-out. Pool dan lock database yang meningkat saat CPU aplikasi masih rendah mengarahkan pemeriksaan ke query, indeks, atau sebaran shard. Tetapkan titik jenuh dari pelanggaran ambang yang berulang dan catat tingkat beban pertama yang gagal. [Panduan k6 untuk beban besar](https://grafana.com/docs/k6/latest/testing-guides/running-large-tests/) · [Statistik PostgreSQL 17](https://www.postgresql.org/docs/17/monitoring-stats.html)

## 7. Pilihan teknologi dan CDN

| Teknologi | Peran, alasan pemilihan, dan keterbatasan |
|---|---|
| HTML, CSS, JavaScript | Menyajikan UI yang tersedia. JavaScript memanggil API dengan `fetch`. Aset sederhana mudah didistribusikan. Izin dan validasi tetap di server. |
| Python, Flask, Gunicorn | Python menjalankan aturan domain. Flask memetakan route dan memproses JSON. Gunicorn menjalankan worker WSGI. Sesuaikan worker, thread, dan koneksi bersama-sama untuk menghindari saturasi. |
| Psycopg 3 dan PostgreSQL 17 | Psycopg menangani parameter SQL, transaksi dan pool. PostgreSQL menyediakan locking, constraint, WAL, dan standby. Aplikasi dan operator mengelola rute shard serta konsistensi lintas layanan. |
| Nginx dan HAProxy | Nginx menangani HTTPS, aset, dan distribusi HTTP. HAProxy mempertahankan endpoint TCP saat state berpindah. Operator mengendalikan promosi dan alih rute. Keduanya berada pada host bersama selama simulasi. |
| Redis | Menyimpan sesi ber-TTL untuk semua replika. AOF dan replika membantu pemulihan. Pengakuan durabel menambah latensi login/logout dan Redis menjadi dependensi verifikasi sesi. |
| Docker dan Compose | Menetapkan image, batas resource, jaringan, volume, dan replika pada satu host. Controller eksternal menjalankan scaling berbasis metrik. |
| k6 | Menjalankan alur HTTP bertahap, burst login, dan pengukuran per endpoint. Baca VU bersama throughput dan ukuran jendela burst aktual. |

CDN bersifat opsional sampai cakupannya disahkan. Gunakan hanya untuk CSS, JS, ikon, dan gambar publik dengan nama file ber-hash. Arahkan CDN ke origin aset dan layani HTML dari gateway. Autentikasi, API, dan respons yang memuat data klinis atau cookie dilayani langsung dari aplikasi. Jika CDN masuk cakupan, demonstrasikan cache hit dan ukur perubahan latensi aset secara terpisah dari latensi API.

## 8. Keputusan desain dan bukti UAS

Rancangan menetapkan **dua shard plus dua standby** di bawah batas lima instance, **alih layanan state manual dengan pemulihan baca lebih dulu**, dan dua profil berbeda untuk **10.000 VU perjalanan pasien** serta **burst 20.000 percobaan login**. CDN merupakan komponen opsional untuk aset publik. Mode pemulihan menahan mutasi ketika hanya satu salinan state tersisa untuk mempertahankan kebijakan durabilitas.

Urutan implementasi dimulai dari jaringan dan anggaran Compose, Auth dan Redis, sharding dan migrasi, replikasi dan restore, scale manual, autoscaler, lalu k6. Untuk setiap demonstrasi, lampirkan konfigurasi aktual, identitas build, IP penguji dan port, jumlah replika, log, hasil ukur, serta putusan lulus atau gagal. Tunjukkan sebaran request antar-replika, cookie yang tetap berlaku setelah replika aplikasi berhenti, checksum data sebelum dan setelah promosi serta restore, dan kurva performa sampai titik yang berhasil diukur.
