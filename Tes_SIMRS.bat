@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
    echo Python 3.10 atau lebih baru diperlukan.
    pause
    exit /b 1
)
:menu
echo.
echo SIMRS UAS - Pengujian mandiri
echo 1. Jalankan SIMRS dan buka browser
echo 2. Buka browser
echo 3. Tampilkan password akun demo
echo 4. Jalankan tes login dan hak akses
echo 5. Jalankan smoke test alur pasien
echo 6. Buka folder hasil pengujian
echo 0. Keluar
choice /c 1234560 /n /m "Pilih menu: "
if errorlevel 7 exit /b 0
if errorlevel 6 goto results
if errorlevel 5 goto smoke
if errorlevel 4 goto http
if errorlevel 3 goto password
if errorlevel 2 goto browser

docker info >nul 2>&1
if errorlevel 1 (
    echo Buka Docker Desktop dan tunggu sampai aktif.
    goto menu
)
python -m uas.ops start
if errorlevel 1 goto failed

:browser
start "" "https://127.0.0.1:8443"
goto menu

:password
if not exist ".uas\.env" (
    echo Jalankan menu 1 terlebih dahulu.
    goto menu
)
echo Akun: resepsionis, dokter, apotek, rawat_inap, kasir
for /f "tokens=1,* delims==" %%A in ('findstr /b /c:"AUTH_DEMO_PASSWORD=" ".uas\.env"') do echo Password demo: %%B
pause
cls
goto menu

:http
if not exist ".uas\results" goto prepare
for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss-fff"') do set "stamp=%%T"
set "report=.uas\results\cek-http-%stamp%.json"
python -m uas.check_http --base https://127.0.0.1:8443 > "%report%"
set "test_exit=%errorlevel%"
type "%report%"
echo.
echo Hasil: %report%
if not "%test_exit%"=="0" goto failed
goto menu

:smoke
if not exist ".uas\results" goto prepare
for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss-fff"') do set "stamp=%%T"
python -m uas.ops fixtures
if errorlevel 1 goto failed
python -m uas.perf journey --label "smoke-mandiri-%stamp%" --smoke
if errorlevel 1 goto failed
goto menu

:results
if not exist ".uas\results" goto prepare
start "" "%CD%\.uas\results"
goto menu

:prepare
echo Jalankan menu 1 terlebih dahulu.
goto menu

:failed
echo.
echo Perintah gagal. Periksa pesan di atas.
pause
goto menu
