# OKM WebUI

WebUI untuk [Origami Kernel Manager](https://github.com/Rem01Gaming/origami_kernel_manager) (OKM) di Termux. Semua menu OKM tampil di browser HP, persis sama dengan versi terminal, tapi dioperasikan dengan ketukan, bukan fzf dan tombol panah.

Yang tampil bukan tiruan menu. WebUI menjalankan `main_menu` OKM yang terpasang di Termux-mu, lalu hanya mengganti lapisan tampilannya: pilihan fzf/fzy jadi daftar tombol, tuner angka (↑ ↓) jadi kolom angka dengan − / +, dan tuner warna layar jadi slider. Karena itu setiap menu, sub-opsi, urutan, header info, pesan, dan penyimpanan ke database sama dengan `okm`, dan ikut berubah otomatis kalau OKM di-update.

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

Untuk update: `git pull && bash install.sh`.

`okm-web` akan minta akses root, menjalankan server di `127.0.0.1:8686`, lalu membuka browser otomatis. Biarkan Termux tetap terbuka selama memakai WebUI. Berhenti dengan `Ctrl+C`.

Kalau browser tidak terbuka sendiri, salin link yang tercetak di Termux (bentuknya `http://127.0.0.1:8686/#t=TOKEN`).

## Isi

**Menu OKM:** semua menu asli OKM, termasuk:

| Menu | Contoh sub-opsi |
|---|---|
| CPU control | Set Governor, **Governor parameter** (semua parameter governor), Set max/min freq, CPU Core control, Mediatek PPM / CCI / Power mode / Sched Boost, CPU Voltage offset, CPU Bus Control |
| GPU control | Sesuai GPU-mu: devfreq, Mediatek gpufreq/gpufreqv2 + GED, Adreno kgsl, Tegra, Tensor, OMAP, Simple GPU Algorithm, Adreno Idler |
| DRAM control | Mediatek DVFSRC atau devfreq DRAM |
| Memory settings | Drop cache, swappiness, min/extra free kbytes, VFS cache pressure, dirty ratio, laptop mode, Simple LMK |
| Scheduler settings | Semua parameter `/proc/sys/kernel/sched_*` |
| Networking settings | TCP congestion, SYN cookies, ECN, Fast Open, SACK, timestamps, BPF JIT harden |
| Miscellaneous settings | I/O scheduler, thermal governor, devfreq custom, SELinux, DT2W, touchpanel, fitur Mediatek |
| Charging controller | Tes charging switch, idle charging |
| Display color calibration | Mediatek Videox Livedisplay / Snapdragon KCAL |
| OKM Settings | Apply previous settings, Allow risky execution, Clear database |

Menu yang tidak didukung kernel-mu disembunyikan atau menampilkan pesan error yang sama seperti di terminal. Tombol ← kembali satu langkah, tombol rumah ke Main Menu. Daftar yang panjang (misalnya Scheduler) punya kolom cari seperti mengetik di fzf. Aksi yang lama (misalnya tes charging switch) menampilkan output OKM secara live.

**Monitor:** frekuensi dan beban tiap core, suhu CPU, GPU, RAM, dan baterai, diperbarui tiap 2 detik.

## Menyimpan pengaturan setelah reboot

Sama seperti OKM: aktifkan **OKM Settings → Apply previous settings**. Setelah reboot, saat WebUI pertama dibuka akan muncul prompt OKM "Apply previous settings? [Y/n]".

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
okm-web apply         terapkan pengaturan tersimpan OKM lalu keluar
okm-web token         tampilkan link + token
```

Database OKM dicari otomatis di `~/.okm/okm.db` (juga `~/.suroot/.okm/okm.db` untuk pengguna `tsu`). Kalau OKM-mu menyimpan di tempat lain: `OKM_DB=/path/okm.db okm-web`.

## Keamanan

- Server hanya mendengarkan `127.0.0.1` kecuali pakai `--lan`.
- Semua API butuh token acak (tersimpan di `~/.okm/webui_token`, mode 600). Token ada di bagian `#` link, jadi tidak ikut terkirim ke situs lain lewat referrer.
- Browser hanya bisa mengirim pilihan yang memang ada di menu OKM saat itu, atau angka dalam rentang yang ditetapkan OKM.
- Disclaimer OKM ("I AGREE") tetap wajib sebelum menu bisa dibuka.

Dengan `--lan`, siapa pun di jaringan yang tahu tokennya bisa mengubah kernel HP-mu. Pakai hanya di jaringan sendiri.

## Cara kerja

`bridge.sh menu` me-load script OKM persis seperti `okm-menu` (deteksi hardware, database, semua utils, `main_menu`), lalu mengganti fungsi tampilan berikut dengan versi yang mengirim prompt ke server lewat pipa:

| Di terminal | Di WebUI |
|---|---|
| `fzf` / `fzy` | daftar tombol (opsi, urutan, dan teks prompt sama) |
| `menu_value_tune` (↑ ↓) | kolom angka, batas min/max/step sama |
| `header`, `clear`, `tput`, throbber | header kartu di atas |
| tuner warna layar (← → ↑ ↓) | slider, rentang sama |
| `open_link` (Donate, Telegram) | link di pesan |

`server.py` menjaga satu sesi OKM tetap hidup dan meneruskan jawaban dari browser. Tombol ← membuka ulang sesi lalu memutar ulang navigasi sampai langkah sebelumnya, tanpa menjalankan ulang aksi.

### Bug OKM yang ditambal

Beberapa fungsi OKM v1.2.3 menyimpan perintah yang salah ke database, sehingga *Apply previous settings* tidak mengembalikan pengaturan dengan benar. WebUI mengoreksi kode fungsi itu di memori saja (file OKM tidak diubah, dan menunya tetap sama):

- Governor / frekuensi per cluster: mode `-exec` lupa memilih cluster, sehingga menulis ke path kosong.
- CPU Core control: argumen `-exec` tertukar, sehingga menulis nomor core ke file yang salah.
- GED boost & GED game mode: salah ketik variabel, sehingga perintah tersimpan kosong.
- Devfreq custom: nama komponen tidak ikut disimpan.
- APU Mediatek: menyimpan variabel yang salah.
- Scheduler settings: mode `-exec` menulis ke path relatif (bukan `/proc/sys/kernel/...`) dan menulis kata `Enable`/`Disable` untuk parameter on/off.
- Display color calibration: KCAL Snapdragon tidak pernah terbuka karena salah tulis `[ -f ... ]`.

## Hapus

```bash
bash install.sh --uninstall
```

Database dan pengaturan OKM tidak disentuh.

## Kredit

- **[Origami Kernel Manager](https://github.com/Rem01Gaming/origami_kernel_manager)** oleh [Rem01Gaming](https://github.com/Rem01Gaming). Semua menu, logika tuning kernel, deteksi hardware, dan database berasal dari OKM; WebUI ini hanya lapisan antarmuka di atasnya. Kalau OKM berguna buatmu, dukung developernya lewat [Saweria](https://saweria.co/Rem01Gaming) atau [Buy Me a Coffee](https://www.buymeacoffee.com/Rem01Gaming).
- WebUI dibuat oleh [papertop221](https://github.com/papertop221) dengan bantuan [Claude](https://claude.ai) (Anthropic).
- Proyek ini tidak berafiliasi resmi dengan Rem01Gaming.

## Lisensi

GPL-3.0-or-later, mengikuti Origami Kernel Manager. Lihat [LICENSE](LICENSE).
