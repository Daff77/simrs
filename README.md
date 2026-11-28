# SIMRS Medis Cloud — Praktikum Cloud Computing

## Menjalankan implementasi UAS

### Pengujian mandiri di Windows

1. Siapkan Docker Desktop, Python 3.10 atau lebih baru, dan OpenSSL. Skrip juga dapat menemukan OpenSSL dari instalasi Git for Windows pada lokasi standarnya.
2. Buka Docker Desktop dan tunggu sampai aktif. Jalankan [`Tes_SIMRS.bat`](Tes_SIMRS.bat) dari folder repositori.
3. Pilih **1** dan tunggu pesan `SIMRS UAS siap`. Browser akan membuka [SIMRS UAS](https://127.0.0.1:8443). Pilih **2** untuk membuka kembali halaman.
4. Pilih **3** untuk menampilkan akun dan kata sandi demo. Sistem membuat kata sandi pada konfigurasi awal dan menyimpannya di `.uas/.env` sebagai `AUTH_DEMO_PASSWORD`. Kelima akun memakai kata sandi demo yang sama.
5. Pilih **4** untuk menjalankan tes HTTP, **5** untuk menjalankan smoke test k6, dan **6** untuk membuka folder hasil. Pilih **0** untuk menutup menu.

#### Login dan hak akses

| Nama pengguna | Yang dapat diperiksa |
|---|---|
| `resepsionis` | Registrasi Pasien dan Booking & Antrean. Menu Billing & Kasir tidak tampil. |
| `dokter` | Rekam Medis dan e-Resep. |
| `apotek` | Katalog Obat dan e-Resep. |
| `rawat_inap` | Admisi & Pemulangan serta Bangsal & Bed. |
| `kasir` | Billing & Kasir dengan tab Tagihan. |

Coba login dengan kata sandi keliru dan pastikan akses ditolak. Setelah login berhasil, klik **Keluar** dan muat ulang halaman untuk memastikan formulir login tampil kembali. Gunakan akun demo dan data pasien sintetis.

#### Membaca hasil tes

- **Tes HTTP.** Menu **4** menampilkan hasil dan menyimpan JSON di `.uas/results/cek-http-*.json`. Cari `"status": "lulus"`. Jika statusnya `gagal`, baca kolom `error`. Tes mencakup login, pembatasan akses, sesi, registrasi pasien, penanganan permintaan ganda, dan logout.
- **Smoke test k6.** Menu **5** menyiapkan jadwal, obat, dan kamar sintetis, lalu menjalankan alur pasien sampai penagihan dengan beban kecil. Ringkasan dan analisis tersimpan di `.uas/results`. Periksa hasil pemeriksaan fungsi, ambang batas k6, dan pesan di terminal sebelum mencatat hasil sebagai lulus.
- **Bukti demo.** Simpan tangkapan layar menu resepsionis dan kasir, status tes HTTP, serta ringkasan k6. Tutup tampilan kata sandi sebelum mengambil tangkapan layar.

#### Jika muncul kendala

| Gejala | Yang perlu diperiksa |
|---|---|
| Docker belum siap | Buka Docker Desktop dan coba kembali setelah Docker aktif. |
| `python` tidak ditemukan | Pastikan Python 3.10+ tersedia melalui `PATH` dengan menjalankan `python --version`. |
| Sertifikat tidak dipercaya | HTTPS lokal memakai sertifikat buatan sendiri. Periksa bahwa alamatnya tepat `https://127.0.0.1:8443`. Jika browser menyatakan peringatan sebelumnya dimatikan, pilih **Turn on warnings** untuk mengaktifkannya kembali. |
| Browser tidak bisa membuka halaman | Jalankan menu **1** dan periksa pesan kesalahan. Dari root repositori, jalankan `python -m uas.ops status` untuk memeriksa status replika. |
| Kata sandi belum tersedia | Selesaikan menu **1**, lalu buka menu **3** kembali. |

### Menjalankan dari terminal

Implementasi UAS memakai proyek Compose `simrs-uas`, port HTTPS 8443, dan volume tersendiri. Jalankan perintah berikut dari direktori repositori dengan Docker Desktop, Python 3.10+, dan OpenSSL tersedia.

```powershell
python -m uas.ops start
python -m uas.ops status
```

Buka `https://127.0.0.1:8443`. Sertifikat buatan sendiri berlaku untuk demo lokal. Akun petugas sintetis adalah `resepsionis`, `dokter`, `apotek`, `rawat_inap`, dan `kasir`. Password demo dibuat otomatis saat pertama kali menjalankan stack dan tersimpan pada `AUTH_DEMO_PASSWORD` di `.uas/.env`.

| Kebutuhan | Perintah |
|---|---|
| Periksa login, hak akses, sesi, sharding, dan idempotensi | `python -m uas.check_http --base https://127.0.0.1:8443 --stop-instance` |
| Siapkan jadwal, obat, dan kamar sintetis untuk k6 | `python -m uas.ops fixtures` |
| Smoke test perjalanan pasien | `python -m uas.perf journey --label smoke-local --smoke` |
| Profil perjalanan penuh | `python -m uas.perf journey --label journey-10000` |
| Profil burst login | `python -m uas.perf login --label login-20000 --vus 20000` |
| Scale-out lalu scale-in manual | `python -m uas.ops scale pasien b 2`, lalu `python -m uas.ops scale pasien b 1` |
| Controller autoscaling | `python -m uas.ops watch` |
| DR 2.000 pasien | `python -m uas.check_dr 2000 shard0 --base https://127.0.0.1:8443 --out .uas/results/dr-2000.json --rejoin` |
| DR 10.000 pasien | `python -m uas.check_dr 10000 zone-a --base https://127.0.0.1:8443 --out .uas/results/dr-10000.json --rejoin` |
| Kehilangan standby saat transaksi berjalan | `python -m uas.check_standby --out .uas/results/standby-unplanned.json` |
| Backup dan restore terverifikasi | `python -m uas.backup create demo-uas`, lalu `python -m uas.backup restore demo-uas` |
| Validasi bundle historis secara offline | `python -m uas.legacy bundle.json --manifest validasi.json` |

Uji DR sengaja menghentikan node di proyek UAS. `rejoin` mengembalikan redundansi dan membiarkan primary yang sudah dipromosikan tetap aktif. Jika promosi terputus, jalankan kembali perintah dan target failover yang sama agar operasi dilanjutkan dari jurnal. Antara drill, gunakan `python -m uas.ops failback shard0` lalu `python -m uas.ops rejoin shard0` untuk mengembalikan shard pertama ke Zone A. Gunakan target `zone-a` untuk mengembalikan seluruh topologi awal setelah drill kedua. Jalankan backup saat mutasi dapat dijeda. Hasil lokal tersedia di `.uas/results` dan arsip database di `.uas/backups`.

Untuk impor historis, siapkan bundle yang disetujui dan gunakan `python -m uas.ops start --legacy-bundle bundle.json` pada proyek UAS kosong. Jalur tersebut menahan mutasi saat memvalidasi dan mengimpor data. Simpan sumber dan manifest selama verifikasi.

Lihat [rancangan yang disetujui](docs/RANCANGAN_UAS.md) dan [laporan implementasi dan pengujian](docs/LAPORAN_UAS.md). Panduan praktikum awal di bawah memakai konfigurasi Compose awal.

Proyek simulasi **Sistem Informasi Manajemen Rumah Sakit (SIMRS)** berbasis Docker. Arsitektur aplikasi terdiri dari Web UI, Nginx API Gateway/Load Balancer, enam microservices, dan PostgreSQL. Setiap microservice menggunakan database PostgreSQL sendiri; database-database tersebut berada dalam satu container PostgreSQL dan satu named volume Compose.

Anggota Kelompok 4: **Yudis, Agra, Qosi, Diaz, Daffa**

> **Penting:** perintah terminal pada panduan ini ditulis untuk **Command Prompt (CMD) Windows**, bukan PowerShell. Buka CMD biasa (bukan terminal PowerShell). Perintah `for %k ...` di bawah ini ditujukan untuk diketik langsung di CMD; jika dimasukkan ke file batch, bentuknya harus `%%k`, tetapi praktikum ini tidak menggunakan file batch atau skrip shell.
>
> Bagian Bab 1 merupakan simulasi volume file yang berdiri sendiri untuk demonstrasi. Ia **tidak** menjadi storage runtime microservices. Aplikasi Compose pada Bab 2–5 menggunakan PostgreSQL dan named volume `simrs_postgres_data`. Jangan hapus volume PostgreSQL jika ingin mempertahankan data aplikasi.

## Daftar isi

- [Prasyarat dan Setup Awal](#prasyarat-dan-setup-awal)
- [Bab 1 — Named Volumes, Availability, dan Disaster Recovery](#bab-1--named-volumes-availability-dan-disaster-recovery)
- [Bab 2 — DDD, Monolit, Microservices, dan Web UI](#bab-2--ddd-monolit-microservices-dan-web-ui)
- [Bab 3 — Compose, API Gateway, Load Balancing, dan Elasticity](#bab-3--compose-api-gateway-load-balancing-dan-elasticity)
- [Bab 4 — Load Test 1–500 VU dengan K6](#bab-4--load-test-1500-vu-dengan-k6)
- [Bab 5 — Stress Test 1.000 VU dan Evaluasi](#bab-5--stress-test-1000-vu-dan-evaluasi)
- [Menghentikan aplikasi](#menghentikan-aplikasi)

## Prasyarat dan Setup Awal

1. Instal **Git for Windows** dan **Docker Desktop**, lalu jalankan Docker Desktop dan tunggu sampai status engine siap.
2. Clone repository kelompok:

   ```cmd
   git clone https://github.com/YudisDzaky/SIMRS-CC.git medis-cloud
   cd medis-cloud
   ```

3. Buat file konfigurasi lokal dari contoh:

   ```cmd
   copy .env.example .env
   notepad .env
   ```

   Ganti `POSTGRES_PASSWORD` dengan password milik kelompok yang aman dan sederhana untuk URL koneksi (huruf dan angka saja disarankan). Jangan membagikan atau meng-commit `.env`.

4. Pastikan Docker dapat diakses dari CMD:

   ```cmd
   docker version
   docker compose version
   ```

   **[SS]** Screenshot hasil `docker version`/`docker compose version` dan Docker Desktop yang sudah berjalan.

## Bab 1 — Named Volumes, Availability, dan Disaster Recovery

Bab ini membuat 12 named volumes simulasi: enam volume `primary` dan enam volume `standby`. Setiap volume dihubungkan ke container Alpine kecil sebagai data file latihan, bukan ke database aplikasi.

### 1.1 Buat volume primary dan standby

Pastikan posisi CMD ada di folder proyek. Perintah `for` di sini diketik langsung di CMD:

```cmd
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker volume create bab1_simrs_%k_primary
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker volume create bab1_simrs_%k_standby
docker volume ls
```

**[SS]** Screenshot daftar 12 volume `bab1_simrs_*`.

### 1.2 Buat container primary dan isi data simulasi

```cmd
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker run -d --name bab1-%k-primary -v bab1_simrs_%k_primary:/data alpine sh -c "while true; do sleep 3600; done"
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker run --rm -v bab1_simrs_%k_primary:/data alpine sh -c "echo Data simulasi %k > /data/%k.txt"
docker ps
```

Container `primary` menjaga mount volume tetap aktif untuk demonstrasi. `echo` menulis satu file data ke masing-masing volume.

**[SS]** Screenshot container primary dan data contoh, misalnya:

```cmd
docker run --rm -v bab1_simrs_pasien_primary:/data alpine cat /data/pasien.txt
```

### 1.3 Availability dan backup antar-container dengan `--volumes-from`

Salin isi setiap volume primary ke volume standby. `--volumes-from` me-mount volume container sumber ke container backup; opsi `-v` menambahkan volume standby tujuan.

```cmd
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker run --rm --volumes-from bab1-%k-primary -v bab1_simrs_%k_standby:/backup alpine sh -c "cp -a /data/. /backup/"
docker run --rm -v bab1_simrs_pasien_standby:/data alpine cat /data/pasien.txt
```

Untuk mensimulasikan primary pasien tidak tersedia, hentikan container primary lalu baca salinan standby:

```cmd
docker stop bab1-pasien-primary
docker run --rm -v bab1_simrs_pasien_standby:/data alpine cat /data/pasien.txt
docker start bab1-pasien-primary
```

Failover pada latihan ini dilakukan manual dengan membaca salinan standby. Container standby tersebut bukan failover otomatis aplikasi SIMRS.

**[SS]** Screenshot container primary berhenti dan file yang sama masih dapat dibaca dari volume standby.

### 1.4 Disaster Recovery: backup, kehilangan, dan restore volume

Pertama buat folder backup di proyek, lalu arsipkan enam volume primary ke file `.tar.gz` di komputer:

```cmd
if not exist backup\bab1 mkdir backup\bab1
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker run --rm -v bab1_simrs_%k_primary:/data -v "%cd%\backup\bab1:/backup" alpine sh -c "tar -czf /backup/bab1_simrs_%k.tar.gz -C /data ."
```

**[SS]** Screenshot file backup:

```cmd
dir backup\bab1
```

Simulasikan container hancur dan volume primary hilang. File arsip di host tetap aman:

```cmd
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker rm -f bab1-%k-primary
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker volume rm bab1_simrs_%k_primary
docker volume ls
```

Restore keenam volume dari arsip, lalu buat lagi container primary:

```cmd
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker volume create bab1_simrs_%k_primary
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker run --rm -v bab1_simrs_%k_primary:/data -v "%cd%\backup\bab1:/backup" alpine sh -c "tar -xzf /backup/bab1_simrs_%k.tar.gz -C /data"
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker run -d --name bab1-%k-primary -v bab1_simrs_%k_primary:/data alpine sh -c "while true; do sleep 3600; done"
docker run --rm -v bab1_simrs_pasien_primary:/data alpine cat /data/pasien.txt
docker ps
```

**[SS]** Screenshot volume/container hasil restore dan data pasien yang terbaca kembali.

> Perintah Bab 1 hanya menghapus volume bernama `bab1_simrs_*_primary`. Jangan mengganti pola tersebut menjadi `docker volume prune` atau `docker compose down -v`; keduanya dapat menghapus data lain.

## Bab 2 — DDD, Monolit, Microservices, dan Web UI

### 2.1 Rancangan domain

Baca pemetaan Bounded Context, Aggregate Root, Entity, Value Object, kepemilikan data, dan komunikasi domain di [`docs/DDD_DESIGN.md`](docs/DDD_DESIGN.md). Domain yang dipisahkan adalah Pasien, Dokter, Jadwal, Apotek, Rawat Inap, dan Billing.

**[SS]** Screenshot tabel Bounded Context dan diagram komunikasi pada dokumen DDD.

### 2.2 Konfigurasi PostgreSQL dan build image

Periksa `.env` sudah dibuat dan Docker Desktop aktif. Bangun image Frontend dan keenam backend:

```cmd
docker compose build
```

Compose menyediakan enam database (`db_pasien`, `db_dokter`, `db_jadwal`, `db_apotek`, `db_rawatinap`, `db_billing`) melalui satu container PostgreSQL. Database baseline monolit, `db_monolit`, dibuat terpisah untuk pembanding. Seluruh database tersebut menggunakan named volume PostgreSQL `simrs_postgres_data`.

**[SS]** Screenshot proses build sukses dan daftar image:

```cmd
docker image ls | findstr /I "simrs/"
```

### 2.3 Jalankan baseline monolitik untuk pembanding

Microservices dan monolit memakai port berbeda: gateway microservices `8080`, monolit pembanding `8081`.

```cmd
docker compose --profile comparison up -d --build
docker compose ps
```

Buka `http://localhost:8081` untuk monolitik dan `http://localhost:8080` untuk arsitektur microservices. Monolit memakai database pembanding `db_monolit`.

**[SS]** Screenshot tampilan monolit dan microservices untuk perbandingan.

Untuk menghentikan hanya monolit setelah demo:

```cmd
docker compose --profile comparison stop monolit
```

## Bab 3 — Compose, API Gateway, Load Balancing, dan Elasticity

### 3.1 Jalankan seluruh arsitektur

```cmd
docker compose up -d --build
docker compose ps
```

Frontend, Nginx Gateway, enam backend, PostgreSQL, dan bootstrap database akan dijalankan. Backend hanya diekspos pada jaringan privat Docker; port publik aplikasi adalah `8080`.

Buka browser di `http://localhost:8080`.

**[SS]** Screenshot `docker compose ps` dan halaman utama SIMRS.

### 3.2 Uji API Gateway dan komunikasi antar-service

CMD memiliki `curl.exe`; gunakan URL dalam tanda kutip:

```cmd
curl.exe -i http://localhost:8080/api/pasien/health
curl.exe -i http://localhost:8080/api/dokter/health
curl.exe -i http://localhost:8080/api/jadwal/health
curl.exe -i http://localhost:8080/api/apotek/health
curl.exe -i http://localhost:8080/api/rawat-inap/health
curl.exe -i http://localhost:8080/api/billing/health
```

Periksa integrasi Billing yang mengambil tarif Dokter, resep Apotek, dan data Rawat Inap melalui jaringan internal:

```cmd
curl.exe -i "http://localhost:8080/api/billing/rekap?pasien_id=1&dokter_id=1"
```

**[SS]** Screenshot satu respons health beserta header `X-Served-By` dan `X-Upstream-Addr`, serta respons rekap billing.

### 3.3 Scale-Out, Round-Robin, dan Scale-In

Skalakan service pasien menjadi tiga container:

```cmd
docker compose up -d --scale service-pasien=3
docker compose ps service-pasien
```

Kirim permintaan berulang dan tampilkan header hostname container yang melayani:

```cmd
for /L %i in (1,1,12) do @curl.exe -sSI http://localhost:8080/api/pasien/health | findstr /I "X-Served-By X-Upstream-Addr"
```

Buka `http://localhost:8080/api/pasien/health` di browser. Untuk membaca header, buka Developer Tools → **Network** → pilih permintaan health → **Headers**. Muat ulang halaman beberapa kali.

**[SS]** Screenshot `docker compose ps service-pasien` dan variasi `X-Served-By`/`X-Upstream-Addr`. Distribusi permintaan bisa berbeda-beda; kumpulan alamat upstream juga mungkin tampil sebagai daftar karena konfigurasi Nginx menggunakan resolver DNS dinamis.

### 3.4 Simulasi failover dan kembalikan skala

Lihat nama container replika:

```cmd
docker compose ps service-pasien
```

Jika container bernama `simrs-service-pasien-2` muncul, hentikan satu replika:

```cmd
docker stop simrs-service-pasien-2
curl.exe -i http://localhost:8080/api/pasien/health
```

Gateway seharusnya tetap dapat melayani permintaan melalui replika yang hidup. Setelah simulasi, pulihkan skala normal:

```cmd
docker compose up -d --scale service-pasien=1
docker compose ps
```

**[SS]** Screenshot respons health tetap sukses setelah satu replika dihentikan.

## Bab 4 — Load Test 1–500 VU dengan K6

Skrip [`scripts/load-test-500vu.js`](scripts/load-test-500vu.js) menguji halaman utama, data baca lima domain, dan menulis pasien uji secara berkala dengan NIK dinamis. Tahap ramping: 1→50 VU/15 detik, 50→200/20 detik, 200→500/30 detik, dan turun ke 0/10 detik. Target SLA yang didefinisikan skrip: p95 < 500 ms dan request gagal < 1%.

> Pengujian menulis pasien yang tersimpan di PostgreSQL. Jalankan hanya pada data praktikum; skrip tidak menghapus pasien uji otomatis. Sebaiknya jalankan kondisi scale-out setelah tes baseline selesai.

Nama jaringan Docker Compose default pada proyek ini adalah `simrs_frontend-net`. Perintah `-v` memakai `%cd%` supaya file skrip dari folder proyek dipasang ke container K6.

### 4.1 Baseline — satu replika pasien

```cmd
docker compose up -d --scale service-pasien=1
docker compose ps
docker run --rm --network simrs_frontend-net -v "%cd%\scripts\load-test-500vu.js:/scripts/load-test-500vu.js:ro" -e BASE_URL=http://nginx-gateway:80 grafana/k6 run /scripts/load-test-500vu.js
```

**[SS]** Screenshot ringkasan K6 yang menunjukkan `http_req_duration`, `http_reqs`, `http_req_failed`, `vus_max`, dan status threshold.

### 4.2 Scale-Out — tiga replika pasien

```cmd
docker compose up -d --scale service-pasien=3
docker compose ps service-pasien
docker run --rm --network simrs_frontend-net -v "%cd%\scripts\load-test-500vu.js:/scripts/load-test-500vu.js:ro" -e BASE_URL=http://nginx-gateway:80 grafana/k6 run /scripts/load-test-500vu.js
```

**[SS]** Screenshot jumlah replika dan ringkasan hasil K6.

### 4.3 Baca hasil

- `http_req_duration`: latensi HTTP; fokus pada p95 dibanding ambang 500 ms.
- `http_reqs`: jumlah total request; nilai per detik adalah RPS.
- `http_req_failed`: persentase request gagal.
- `vus_max`: jumlah VU tertinggi yang tercapai.
- `served_by_requests`: jumlah request yang menerima header `X-Served-By`, diberi label service dan hostname.
- Threshold silang (`✗`) berarti tes selesai tetapi target SLA terkait tidak tercapai. K6 dapat mengembalikan exit code non-zero pada kondisi tersebut; itu bukan berarti Docker gagal berjalan.

Bandingkan kedua hasil pada beban dan durasi yang sama. Tulis metrik aktual ke laporan; jangan menganggap penambahan replika otomatis menjamin SLA.

Kembalikan skala pasien menjadi satu:

```cmd
docker compose up -d --scale service-pasien=1
```

## Bab 5 — Stress Test 1.000 VU dan Evaluasi

Skrip [`scripts/stress-test-1000vu.js`](scripts/stress-test-1000vu.js) meramp 0→300 VU/15 detik, 300→700/20 detik, 700→1.000/30 detik, menahan 1.000/20 detik, lalu turun ke nol/10 detik. Tiap iterasi membaca Pasien, Jadwal, dan resep Apotek tanpa `sleep`; setiap 10 iterasi menulis pasien uji baru ke PostgreSQL.

> **Peringatan:** ini uji beban tinggi dan dapat memperlambat atau menghentikan layanan/komputer. Jalankan hanya di laptop praktikum yang aman, bukan sistem produksi. Pantau Docker Desktop; hentikan K6 dengan Ctrl+C jika host tidak responsif atau penggunaan resource kritis. Hasil uji tulis tetap tersimpan.

Compose membatasi **setiap backend** ke CPU 0,50 dan memori 256 MB. Limit berlaku per container/replika; PostgreSQL, Nginx, frontend, dan generator K6 tidak memakai limit tersebut. `docker stats` CPU % tidak selalu mencapai 100% ketika batas 0,50 CPU membatasi container.

### 5.1 Jendela CMD 1 — monitor resource

Buka CMD pertama di folder proyek dan mulai monitor. Biarkan berjalan selama pengujian; tekan Ctrl+C setelah tes selesai.

```cmd
docker stats --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.NetIO}}"
```

Kolom yang ditampilkan: nama container, CPU, pemakaian/batas memori, dan Network I/O. Container K6 juga terlihat; pastikan generator K6 sendiri tidak menjadi bottleneck.

**[SS]** Screenshot saat beban mendekati atau mencapai 1.000 VU.

### 5.2 Jendela CMD 2 — kondisi A: baseline satu replika

Buka jendela CMD kedua pada direktori proyek yang sama:

```cmd
docker compose up -d --scale service-pasien=1 --scale service-dokter=1 --scale service-jadwal=1 --scale service-apotek=1 --scale service-rawat-inap=1 --scale service-billing=1
docker compose ps
docker run --rm --network simrs_frontend-net -v "%cd%\scripts\stress-test-1000vu.js:/scripts/stress-test-1000vu.js:ro" -e BASE_URL=http://nginx-gateway:80 grafana/k6 run /scripts/stress-test-1000vu.js
```

**[SS]** Screenshot konfigurasi replika baseline, monitor resource, dan ringkasan K6.

### 5.3 Kondisi B: scale-out multi-replika

Setelah tes baseline selesai, jalankan skenario scale-out:

```cmd
docker compose up -d --scale service-pasien=3 --scale service-dokter=2 --scale service-jadwal=2 --scale service-apotek=2 --scale service-rawat-inap=2 --scale service-billing=2
docker compose ps
docker run --rm --network simrs_frontend-net -v "%cd%\scripts\stress-test-1000vu.js:/scripts/stress-test-1000vu.js:ro" -e BASE_URL=http://nginx-gateway:80 grafana/k6 run /scripts/stress-test-1000vu.js
```

Scale-out menambah jumlah container backend, tetapi semua database tetap berada pada satu container PostgreSQL. PostgreSQL, Gateway, host Docker, atau container K6 masih dapat menjadi bottleneck.

**[SS]** Screenshot daftar replika, monitor resource, dan ringkasan hasil K6.

### 5.4 Deteksi crash/OOM dan evaluasi

Periksa container serta log setelah tiap tes:

```cmd
docker compose ps -a
docker compose logs --tail 100 service-pasien service-jadwal postgres nginx-gateway
docker inspect --format "{{.Name}} OOMKilled={{.State.OOMKilled}} ExitCode={{.State.ExitCode}} Status={{.State.Status}} RestartCount={{.RestartCount}}" simrs-service-pasien-1
docker events --since 30m --filter event=oom --filter type=container
```

Ganti nama container pada `docker inspect` sesuai hasil `docker compose ps -a` untuk memeriksa replika lain. `OOMKilled=true` menunjukkan kontainer dihentikan oleh kernel karena penggunaan memori; periksa pula `ExitCode`, `RestartCount`, status, dan log karena restart policy dapat membuat container hidup kembali setelah gagal.

Isi tabel ini dengan **hasil aktual** dari ringkasan K6 dan pemantauan Docker:

| Beban | Replika pasien/dokter/jadwal/apotek/rawat-inap/billing | VUs tercapai | http_reqs (RPS) | p95 / p99 | Gagal (%) | CPU puncak | Memori puncak | OOM/restart | Kesimpulan |
|---|---|---:|---:|---|---:|---|---|---|---|
| 500 VU — baseline | 1/1/1/1/1/1 | | | | | | | | |
| 500 VU — scale-out | 3/1/1/1/1/1 | | | | | | | | |
| 1.000 VU — baseline | 1/1/1/1/1/1 | | | | | | | | |
| 1.000 VU — scale-out | 3/2/2/2/2/2 | | | | | | | | |

`vus_max=1000` hanya menyatakan generator mencapai target VU. Evaluasi keberhasilan dari latensi, RPS, persentase gagal, batas resource, dan crash/OOM. Rekomendasi untuk produksi nyata: load test terpisah dari laptop, observability/metrics terpusat, health checks dan autoscaling terkelola, connection pooling serta tuning PostgreSQL, rate limiting, retry/timeouts yang dibatasi, dan uji ketahanan berulang dengan data terisolasi.

## Menghentikan aplikasi

Setelah semua bab selesai, hentikan container Compose tanpa menghapus named volume:

```cmd
docker compose --profile comparison down
docker compose ps -a
```

Perintah `down` mempertahankan volume `simrs_postgres_data` dan database. Jangan tambahkan `-v` kecuali memang ingin menghapus data PostgreSQL. Container latihan Bab 1 terpisah dari Compose; hapus secara eksplisit jika sudah tidak diperlukan:

```cmd
for %k in (pasien dokter jadwal apotek rawatinap billing) do docker rm -f bab1-%k-primary
```
