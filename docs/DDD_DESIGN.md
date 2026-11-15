# Rancangan Domain-Driven Design SIMRS

Dokumen ini memetakan batas domain dan kepemilikan data untuk enam backend SIMRS.
Enam microservice memiliki database PostgreSQL masing-masing; ID dari domain lain
disimpan sebagai referensi eksternal, bukan foreign key lintas database.

## Bounded Context dan model domain

| Bounded Context | Aggregate Root | Entities | Value Objects (contoh) | Data yang dimiliki |
|---|---|---|---|---|
| **Pasien** (`service-pasien`, `db_pasien`) | `Pasien` | `RekamMedis` (terikat pada pasien) | `NIK`, `TanggalLahir`, `Jaminan`, `Alergi`, `TandaVital` | Identitas, jaminan, alergi, dan rekam medis |
| **Dokter** (`service-dokter`, `db_dokter`) | `Dokter` | — | `NomorSTR`, `Spesialisasi`, `Poliklinik`, `TarifKonsultasi`, `StatusPraktik` | Profil dan status praktik dokter |
| **Jadwal** (`service-jadwal`, `db_jadwal`) | `JadwalPraktik` | `Booking/Antrean` | `Hari`, `RentangJam`, `KuotaHarian`, `TanggalKunjungan`, `NomorAntrean` | Jadwal, kuota, booking, dan status antrean |
| **Apotek** (`service-apotek`, `db_apotek`) | `Resep` | `ItemResep`; `Obat` menjadi aggregate root persediaan tersendiri | `KodeObat`, `BentukObat`, `Jumlah`, `Harga`, `AturanMinum`, `Alergi` | Katalog/stok obat, resep, item resep, dan validasi alergi |
| **Rawat Inap** (`service-rawat-inap`, `db_rawatinap`) | `Admisi` dan `Kamar` (aggregate terpisah) | `Visite` (milik admisi) | `KodeKamar`, `KelasKamar`, `TarifMalam`, `PeriodeInap`, `StatusKamar` | Ketersediaan kamar, admisi, visite, lama inap, dan biaya inap |
| **Billing** (`service-billing`, `db_billing`) | `Tagihan` | — | `RincianBiaya`, `Uang`, `MetodePembayaran`, `StatusTagihan` | Tagihan, komponen biaya, pembayaran, dan rekap biaya |

Value Object adalah konsep desain yang perlu dijaga sebagai nilai immutable dan
tervalidasi; implementasi sekarang masih menyimpan sebagian besar sebagai kolom
primitif. Peta ini adalah rancangan domain, bukan klaim bahwa setiap VO sudah
menjadi kelas kode tersendiri.

## Batas kepemilikan dan invariant

- Pasien hanya dapat diubah oleh konteks Pasien. Rekam medis dimiliki lifecycle pasien.
- Dokter mengatur profil, tarif, spesialisasi, dan status praktik; Jadwal menyimpan
  `dokter_id` serta snapshot nama/poliklinik untuk kebutuhan jadwal.
- Jadwal memvalidasi hari/jam, kuota, booking ganda, dan nomor antrean dalam satu
  transaksi database Jadwal.
- Apotek mengelola stok dan resep. Penyerahan resep mengunci resep dan stok terkait
  dalam satu transaksi agar stok tidak berkurang ganda.
- Rawat Inap mengelola kamar dan admisi; satu pasien tidak boleh memiliki lebih
  dari satu admisi berstatus dirawat pada saat yang sama.
- Billing memiliki snapshot pasien dan rincian biaya sendiri. Perubahan tagihan dan
  pembayaran adalah invariant Billing; biaya sumber didapat dari konteks pemiliknya.
- Tidak ada foreign key lintas service/database. Referensi seperti `pasien_id`,
  `dokter_id`, `jadwal_id`, dan `obat_id` diverifikasi melalui API pemilik jika
  diperlukan. Penghapusan atau kegagalan service lain tidak boleh menghapus data
  lokal secara tersembunyi.

## Peta komunikasi antar-domain

```text
Pasien ─────┬────> Jadwal ────> Dokter
            ├────> Apotek ────> validasi alergi/stok
            ├────> Rawat Inap ─> Kamar dan Admisi
            └────> Billing <── Dokter, Apotek, Rawat Inap
```

- Frontend mengakses tiap konteks melalui gateway `/api/<konteks>/...`.
- Jadwal dan Rawat Inap menyimpan ID eksternal dan snapshot informasi yang
  dibutuhkan; integrasi lintas service berlangsung melalui HTTP API, bukan query
  langsung ke database service lain.
- Billing mengorkestrasi rekap dengan meminta tarif Dokter, resep Apotek, dan biaya
  Rawat Inap melalui HTTP API. Jika sumber tidak tersedia, respons rekap menyertakan
  peringatan; tagihan tetap hanya ditulis ke database Billing.
- Untuk perubahan yang perlu propagasi andal, target pengembangan adalah event
  domain melalui outbox (misalnya `PasienDiperbarui`, `BookingDibuat`,
  `ResepDiserahkan`, `AdmisiDitutup`, `TagihanDibayar`). Event bersifat asinkron,
  idempotent, dan tidak menggantikan pemilik data. Broker/outbox belum diterapkan.
- Hindari transaksi terdistribusi sinkron; gunakan retry terbatas, idempotency key,
  kompensasi bisnis, dan rekonsiliasi untuk alur lintas konteks.

## Status terhadap kode saat ini

Kode service sudah dipisah menurut keenam domain dan memakai koneksi/database
PostgreSQL terpisah lewat `DATABASE_URL`. Skema, seed, dan beberapa invariant sudah
ada. Model Value Object, event/outbox, autentikasi antar-service, dan kontrak API
formal masih merupakan pekerjaan lanjutan. `monolit/` adalah baseline pembanding
satu aplikasi untuk demonstrasi sebelum/sesudah, bukan dependency runtime dari
microservices.

## Menjalankan baseline pembanding

Salin `.env.example` menjadi `.env`, lalu ganti password contoh dengan password
URL-safe. Jika memakai volume PostgreSQL yang sudah ada, gunakan password role
yang tersimpan di volume itu; mengubah environment saja tidak mengubah password
role pada volume lama. Untuk menjalankan microservices, gunakan
`docker compose up --build -d`. Untuk menjalankan pembanding monolitik juga,
gunakan `docker compose --profile comparison up --build -d`. Aplikasi monolitik
tersedia di `http://localhost:8081`; gateway
microservices tetap di `http://localhost:8080`. `db_monolit` adalah database
perbandingan terpisah dan tidak dipakai oleh keenam microservice.
