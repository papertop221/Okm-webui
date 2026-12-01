# OKM WebUI

WebUI simpel untuk [Origami Kernel Manager](https://github.com/Rem01Gaming/origami_kernel_manager) (OKM) di Termux. Buka di browser HP, atur kernel pakai tombol dan dropdown, tanpa menu fzf.

Cocok kalau kamu sering menyetel CPU, GPU, memori, dan jaringan dari HP root, tapi lebih nyaman dengan layar sentuh daripada menu terminal. Frekuensi dan beban tiap core tampil langsung, dan semua perubahan ikut tersimpan di database OKM.

WebUI ini tidak menggantikan OKM. Dia memakai script OKM yang sudah terpasang: deteksi hardware dari `init_run.sh`, helper `apply`, fungsi-fungsi `-exec`, dan database `~/.okm/okm.db`. Jadi pengaturan dari WebUI dan dari `okm` di terminal saling nyambung.

## Syarat

- HP sudah di-root (Magisk / KernelSU / APatch)
- Termux (versi F-Droid atau GitHub)
- Origami Kernel Manager v1.2.x sudah terpasang
- `python` dan `sqlite` (installer akan memasangnya kalau belum ada)

## Pasang

```bash
pkg install git
git clone https://github.com/papertop221/Okm-webui
cd Okm-webui
bash install.sh
okm-web
```

Untuk update di perangkat lain: `git pull && bash install.sh`.

`okm-web` akan minta akses root, menjalankan server di `127.0.0.1:8686`, lalu membuka browser otomatis. Biarkan Termux tetap terbuka selama memakai WebUI. Berhenti dengan `Ctrl+C`.

Kalau browser tidak terbuka sendiri, salin link yang tercetak di Termux (bentuknya `http://127.0.0.1:8686/#t=TOKEN`).

## Isi tiap tab

| Tab | Isi |
|---|---|
| Ringkas | Frekuensi dan beban per core (live), suhu CPU, GPU, RAM, baterai, info perangkat |
| CPU | Governor, frekuensi max/min per cluster, core online/offline, fitur MediaTek (sched boost, CCI mode, power mode) |
| GPU | Governor & frekuensi max/min (devfreq, MediaTek GED, `/sys/kernel/gpu`), kunci frekuensi MediaTek, toggle GED |
| Memori | Swappiness, VFS cache pressure, dirty ratio, min free kbytes, Simple LMK, bersihkan cache |
| Lainnya | I/O scheduler, TCP congestion, ECN, Fast Open, SACK, SELinux, thermal governor, DT2W |
| Tersimpan | Fitur *Apply previous settings* OKM, daftar perintah tersimpan, terapkan / hapus |

Opsi yang tidak didukung kernel-mu otomatis disembunyikan.

## Menyimpan pengaturan setelah reboot

OKM hanya menyimpan perubahan kalau fitur **Apply previous settings** aktif. Nyalakan di tab **Tersimpan**. Setelah itu:

- Setiap perubahan dari WebUI masuk ke database OKM, dengan ID yang sama seperti versi CLI (`cpu.big.governor`, `vm.swappiness`, dst). Perubahan dari WebUI menimpa perubahan CLI untuk pengaturan yang sama, begitu juga sebaliknya.
- Setelah reboot, WebUI menampilkan banner "Terapkan pengaturan dari sesi sebelumnya?", sama seperti prompt di `okm`.

Supaya otomatis saat boot, pasang **Termux:Boot**, lalu buat `~/.termux/boot/okm.sh`:

```sh
#!/data/data/com.termux/files/usr/bin/sh
sleep 30
okm-web apply
```

Berikan izin root permanen ke Termux di Magisk/KernelSU supaya tidak muncul prompt saat boot.

## Perintah

```
okm-web               jalankan WebUI
okm-web --port 9000   pakai port lain
okm-web --lan         bisa dibuka dari PC/HP lain di Wi-Fi yang sama
okm-web --no-open     jangan buka browser otomatis
okm-web apply         terapkan pengaturan tersimpan lalu keluar
okm-web token         tampilkan link + token
```

Database OKM dicari otomatis di `~/.okm/okm.db` (juga `~/.suroot/.okm/okm.db` untuk pengguna `tsu`). Kalau OKM-mu menyimpan di tempat lain: `OKM_DB=/path/okm.db okm-web`.

## Keamanan

- Server hanya mendengarkan `127.0.0.1` kecuali pakai `--lan`.
- Semua API butuh token acak (tersimpan di `~/.okm/webui_token`, mode 600). Token ada di bagian `#` link, jadi tidak ikut terkirim ke server lain lewat referrer.
- Setiap nilai divalidasi dulu (harus ada di daftar governor/frekuensi kernel, atau dalam rentang angka OKM), dan path dibatasi ke `/sys` dan `/proc`.
- Disclaimer OKM ("I AGREE") tetap wajib sebelum bisa mengubah apa pun.

Dengan `--lan`, siapa pun di jaringan yang tahu tokennya bisa mengubah kernel HP-mu. Pakai hanya di jaringan sendiri.

## Belum ada di WebUI

Fitur berikut tetap lewat `okm` di terminal: kontrol DRAM, kalibrasi warna layar, charging controller / idle charging, offset voltase CPU, PPM policy MediaTek, parameter scheduler, APU MediaTek, dan GPU Adreno lama (kgsl), OMAP, Tegra, Tensor.

## Catatan teknis

Beberapa fungsi `-exec` OKM v1.2.3 punya bug kalau dipanggil di luar menu (contoh: governor per cluster menulis ke path kosong, argumen `cpu_core_ctrl -exec` tertukar, `mtk_ged_boost` menyimpan nilai kosong). Untuk itu, WebUI menulis CPU governor/frekuensi/core online langsung lewat `apply` milik OKM dan menyimpan perintahnya dalam bentuk `apply "nilai" /path`, yang tetap dijalankan dengan benar oleh *Apply previous settings* OKM.

## Hapus

```bash
bash install.sh --uninstall
```

Database dan pengaturan OKM tidak disentuh.

## Kredit

- **[Origami Kernel Manager](https://github.com/Rem01Gaming/origami_kernel_manager)** oleh [Rem01Gaming](https://github.com/Rem01Gaming). Semua logika tuning kernel, deteksi hardware, dan database berasal dari OKM; WebUI ini hanya lapisan antarmuka di atasnya. Kalau OKM berguna buatmu, dukung developernya lewat [Saweria](https://saweria.co/Rem01Gaming) atau [Buy Me a Coffee](https://www.buymeacoffee.com/Rem01Gaming).
- WebUI dibuat oleh [papertop221](https://github.com/papertop221) dengan bantuan [Claude](https://claude.ai) (Anthropic).
- Proyek ini tidak berafiliasi resmi dengan Rem01Gaming.

## Lisensi

GPL-3.0-or-later, mengikuti Origami Kernel Manager. Lihat [LICENSE](LICENSE).
