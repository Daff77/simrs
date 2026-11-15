# Bab 5 — Stress Test sampai 1.000 VU

Skenario K6 ada di [`scripts/stress-test-1000vu.js`](../scripts/stress-test-1000vu.js). Urutan bebannya adalah 0→300 VU selama 15 detik, 300→700 selama 20 detik, 700→1.000 selama 30 detik, bertahan di 1.000 selama 20 detik, lalu turun ke 0 selama 10 detik. Tidak ada `sleep` di iterasi, sehingga setiap VU mengirim baca pasien, jadwal, dan resep, serta menulis pasien baru setiap 10 iterasi.

> **Peringatan:** jalankan hanya pada environment praktikum lokal yang boleh menerima data uji. Tes membuat baris pasien baru dan membebani seluruh stack serta host Docker; jangan arahkan ke sistem produksi. Hentikan tes dengan Ctrl+C jika host tidak responsif, container terus restart, atau penggunaan resource mendekati batas aman.

## Terminal 1 — monitor resource

Buka PowerShell di direktori proyek sebelum menjalankan tes. Perintah ini menampilkan container, CPU, pemakaian/batas memori, dan Network I/O terus-menerus. Tekan Ctrl+C untuk menghentikan monitor.

```powershell
docker stats --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.NetIO}}"
```

Pantau juga penggunaan host Docker Desktop. Container `grafana/k6` ikut muncul dalam `docker stats`; jika generator K6 kehabisan CPU/RAM, hasil tersebut tidak murni mengukur kapasitas SIMRS.

Dengan limit `cpus: "0.50"`, jangan mengasumsikan tampilan harus tepat 100%: `docker stats` melaporkan pemakaian CPU relatif pada host dan dapat menunjukkan batas sekitar setengah core. CPU throttling/container limit dan latensi yang naik juga menunjukkan saturasi. Untuk eksperimen satu core penuh, ubah limit menjadi `"1.00"` sebelum menjalankan ulang Compose.

## Terminal 2 — kondisi A: baseline satu replika

Jalankan setelah Terminal 1 menampilkan statistik. Perintah Compose membatasi setiap backend ke 0,50 CPU dan 256 MB RAM. Database dan Gateway tidak dibatasi oleh konfigurasi ini.

```powershell
docker compose up -d --scale service-pasien=1 --scale service-dokter=1 --scale service-jadwal=1 --scale service-apotek=1 --scale service-rawat-inap=1 --scale service-billing=1
docker compose ps
docker run --rm --network simrs_frontend-net -v "${PWD}\scripts\stress-test-1000vu.js:/scripts/stress-test-1000vu.js:ro" -e BASE_URL=http://nginx-gateway:80 grafana/k6 run /scripts/stress-test-1000vu.js
```

## Kondisi B: scale-out beberapa backend

Jalankan tes kedua setelah baseline selesai. Tiga replika pasien dan dua replika untuk layanan lain:

```powershell
docker compose up -d --scale service-pasien=3 --scale service-dokter=2 --scale service-jadwal=2 --scale service-apotek=2 --scale service-rawat-inap=2 --scale service-billing=2
docker compose ps
docker run --rm --network simrs_frontend-net -v "${PWD}\scripts\stress-test-1000vu.js:/scripts/stress-test-1000vu.js:ro" -e BASE_URL=http://nginx-gateway:80 grafana/k6 run /scripts/stress-test-1000vu.js
```

Setiap replika memiliki batas CPU/memori yang sama; batas tersebut berlaku per container, bukan total service. Scale-out menambah alokasi total resource yang diminta dari host. PostgreSQL, Gateway, dan generator K6 tetap dapat menjadi bottleneck. Selain itu, semua backend masih menggunakan satu container PostgreSQL dengan database terpisah; memperbanyak backend tidak menskalakan database.

## Memeriksa restart dan OOM

Setelah tes, lihat status dan log:

```powershell
docker compose ps -a
docker compose logs --tail 100 service-pasien service-jadwal postgres nginx-gateway
```

Periksa status OOM dan exit code per container:

```powershell
docker inspect --format "{{.Name}} OOMKilled={{.State.OOMKilled}} ExitCode={{.State.ExitCode}} Status={{.State.Status}}" simrs-service-pasien-1
docker inspect --format "{{.Name}} OOMKilled={{.State.OOMKilled}} ExitCode={{.State.ExitCode}} Status={{.State.Status}}" simrs-service-jadwal-1
docker inspect --format "{{.Name}} RestartCount={{.RestartCount}} OOMKilled={{.State.OOMKilled}} ExitCode={{.State.ExitCode}} Status={{.State.Status}}" simrs-service-pasien-1
docker events --since 30m --filter event=oom --filter type=container
```

Untuk nama replika lain, salin nama persisnya dari `docker compose ps -a`. Container yang masih berjalan biasanya menunjukkan `OOMKilled=false`; gunakan juga status, exit code, `docker compose ps -a`, dan log untuk mendeteksi container yang sempat crash lalu restart.

## Tabel hasil laporan

Catat satu baris per pengujian. `http_req_duration` p95/p99 dan `http_req_failed` berasal dari ringkasan K6; CPU/RAM maksimum dan restart/OOM berasal dari pemantauan Docker.

| Beban | Replika pasien/dokter/jadwal/apotek/rawat-inap/billing | VUs tercapai | http_reqs (RPS) | p95 / p99 | Gagal (%) | CPU puncak | Memori puncak | OOM/restart | Kesimpulan |
|---|---|---:|---:|---|---:|---|---|---|---|
| 500 VU | 1/1/1/1/1/1 | | | | | | | | |
| 500 VU | 3/2/2/2/2/2 | | | | | | | | |
| 1.000 VU | 1/1/1/1/1/1 | | | | | | | | |
| 1.000 VU | 3/2/2/2/2/2 | | | | | | | | |

Bandingkan apakah scale-out menaikkan request rate atau menurunkan p95/error pada beban yang sama. `vus_max` yang mencapai 1.000 hanya membuktikan generator mencapai jumlah VU, bukan berarti sistem memenuhi SLA. Tinjau metrik berlabel `served_by_requests` untuk melihat container yang melayani request.

## Pemulihan

Kembali ke satu replika per service setelah pencatatan:

```powershell
docker compose up -d --scale service-pasien=1 --scale service-dokter=1 --scale service-jadwal=1 --scale service-apotek=1 --scale service-rawat-inap=1 --scale service-billing=1
docker compose ps
```

Data pasien uji hasil POST tetap tersimpan di PostgreSQL; skrip ini tidak menghapus data otomatis.
