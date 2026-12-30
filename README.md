# magic-mouse-driver

Driver userspace untuk Apple Magic Mouse di Linux, supaya terasa seperti di
macOS:

- **Scroll halus** vertikal dan horizontal (satu jari), dengan akselerasi dan
  momentum — konten tetap meluncur setelah jari diangkat; sentuh lagi untuk
  berhenti.
- **Swipe dua jari kiri/kanan** untuk pindah workspace, seperti tiga jari di
  touchpad.
- **Ketuk dua kali** — satu jari untuk zoom di sekitar kursor (smart zoom), dua
  jari untuk menampilkan semua jendela (seperti Mission Control).
- **Penolakan sentuhan palsu** — genggaman di sisi mouse, jari yang diam, dan
  sentuhan saat klik/drag tidak terbaca sebagai scroll.

Driver-nya tanpa dependensi (hanya Python bawaan), tanpa modul kernel, tanpa
root. Ada aplikasi **Magic Mouse** (GTK 4 / libadwaita) untuk mengatur semua
opsi tanpa mengedit file. Diuji pada Ubuntu 24.04 (GNOME 46, Wayland) dengan
Magic Mouse 2 via Bluetooth; paket .deb juga diuji terpasang di Debian 12.

Situs: <https://xfrends.github.io/magic-mouse-driver/>
([English](https://xfrends.github.io/magic-mouse-driver/en/))

## Pasang dengan .deb (Ubuntu & Debian)

Cara paling mudah. Unduh `magic-mouse-driver_<versi>_all.deb` dari halaman
[Releases](https://github.com/xfrends/magic-mouse-driver/releases), lalu:

```bash
sudo apt install ./magic-mouse-driver_*_all.deb
systemctl --user daemon-reload && systemctl --user start magic-mouse-driver
```

Paket ini:

- memasang driver di `/usr/lib/magic-mouse-driver/` dan menyalakan *systemd
  user service* untuk setiap user saat login,
- memasang udev rule yang memberi user yang sedang login akses ke
  `/dev/uinput` dan ke Magic Mouse — **tidak perlu grup `input` dan tidak perlu
  logout**,
- menambahkan aplikasi **Magic Mouse** ke menu aplikasi.

Saat memperbarui, service yang sedang berjalan dimulai ulang otomatis.

Butuh Ubuntu 24.04+ atau Debian 12+ (Python 3.11, libadwaita 1.2). Jika
sebelumnya memasang dari source, jalankan `./uninstall.sh` dari folder itu dulu:
unit di `~/.config/systemd/user` menimpa unit dari paket.

Hapus dengan `sudo apt remove magic-mouse-driver`; config di
`~/.config/magic-mouse-driver/` dibiarkan.

Membuat paketnya sendiri dari source: `./packaging/build-deb.sh` (hasilnya di
`dist/`).

## Pasang dari source

### 1. Prasyarat

| Kebutuhan | Cara cek |
| --- | --- |
| Python 3.11+ | `python3 --version` |
| Magic Mouse sudah di-pair lewat Bluetooth | Settings → Bluetooth |
| Modul kernel `hid-magicmouse` aktif (bawaan Ubuntu) | `lsmod \| grep hid_magicmouse` |
| systemd user session (bawaan Ubuntu desktop) | `systemctl --user status` |

Mouse yang didukung: Magic Mouse 1, Magic Mouse 2, dan Magic Mouse USB-C.

### 2. Izin akses device (sekali saja)

Driver membaca `/dev/input/event*` dan menulis ke `/dev/uinput`. Cek dulu:

```bash
id -nG | grep -qw input && echo "grup input: OK"
ls -l /dev/uinput        # harus: crw-rw---- root input
```

Jika salah satunya belum sesuai:

```bash
sudo usermod -aG input "$USER"
echo 'KERNEL=="uinput", GROUP="input", MODE="0660"' | sudo tee /etc/udev/rules.d/99-uinput.rules
sudo udevadm control --reload && sudo udevadm trigger /dev/uinput
```

lalu **logout dan login lagi** supaya keanggotaan grup berlaku.

### 3. Pasang

```bash
git clone git@github.com:xfrends/magic-mouse-driver.git
cd magic-mouse-driver
./install.sh
```

`install.sh` akan:

- memasang *systemd user service* `magic-mouse-driver` yang menunjuk ke folder
  ini (jadi **jangan pindahkan/hapus foldernya**; kalau dipindah, jalankan
  `./install.sh` lagi),
- menyalakannya sekarang dan otomatis setiap login,
- menyalin config default ke `~/.config/magic-mouse-driver/config.toml`
  (config yang sudah ada tidak ditimpa),
- menambahkan aplikasi **Magic Mouse** ke menu aplikasi (butuh
  `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`).

### 4. Verifikasi

```bash
systemctl --user is-active magic-mouse-driver     # -> active
journalctl --user -u magic-mouse-driver -n 5      # -> "INFO using /dev/input/eventN"
```

Lalu coba: scroll satu jari naik/turun dan kiri/kanan, flick lalu angkat jari,
dan swipe dua jari ke samping untuk pindah workspace.

### 5. Arah scroll

Arah mengikuti **Settings → Mouse & Touchpad → Mouse → Natural Scrolling**.
Aktifkan untuk arah seperti macOS. Atau lewat terminal:

```bash
gsettings set org.gnome.desktop.peripherals.mouse natural-scroll true
```

### Update

```bash
git pull && systemctl --user restart magic-mouse-driver
```

### Uninstall

```bash
./uninstall.sh
```

Mouse langsung kembali memakai driver kernel biasa. Config di
`~/.config/magic-mouse-driver/` dibiarkan.

## Konfigurasi

Buka **Magic Mouse** dari menu aplikasi (atau `magic-mouse-settings` jika
memakai .deb). Setiap perubahan langsung disimpan dan diterapkan ke driver.
Di **Pengaturan lanjutan → Driver** ada status mouse, tombol nyala/mati dan mulai ulang, serta
log terakhir.

Atau edit sendiri `~/.config/magic-mouse-driver/config.toml` — semua opsi beserta
penjelasannya ada di [`config.example.toml`](config.example.toml) — lalu:

```bash
systemctl --user reload magic-mouse-driver
```

Yang paling sering diubah:

| Opsi | Efek |
| --- | --- |
| `speed` | Kecepatan dasar scroll |
| `acceleration`, `max_acceleration` | Seberapa agresif gerakan cepat dilipatgandakan |
| `inertia_time` | Lama luncuran momentum (0.2 pendek, 0.5 panjang) |
| `inertia = false` | Matikan momentum |
| `invert_x`, `invert_y` | Balik arah per sumbu |
| `swipe_left`, `swipe_right` | Kombinasi tombol yang dikirim saat swipe dua jari |
| `double_tap_one`, `double_tap_two` | Aksi ketuk dua kali dengan satu atau dua jari; `""` = mati |
| `double_tap_gap` | Jeda terlama di antara dua ketukan (detik) |
| `zoom_timeout` | Zoom kembali normal setelah mouse tidak dipakai selama ini (detik); `0` = tidak otomatis |
| `swipe_distance` | Kepekaan swipe (lebih kecil = lebih peka) |
| `swipe = false` | Matikan swipe (dua jari ke samping jadi scroll biasa) |
| `zone_left`, `zone_right` | Area permukaan yang boleh memulai scroll; di luar itu dianggap genggaman |
| `motion_block` | Naikkan jika scroll sering tertolak saat mouse bergerak |

Aksi swipe default adalah shortcut workspace GNOME (`super+pagedown` /
`super+pageup`). Untuk desktop lain, ganti dengan shortcut yang sesuai, mis.
`"ctrl+alt+right"`.

## Perangkat lain (kontrol lewat jaringan)

Pakai Magic Mouse dan keyboard dari komputer utama (Linux) di komputer lain di
jaringan yang sama: dorong kursor ke tepi layar, dan kursornya muncul di sana.
Klik, scroll halus dengan momentum, swipe, dan mengetik ikut pindah. Tujuannya
bisa Linux atau Windows.

**1. Siapkan komputer tujuan**

- Linux: pasang .deb yang sama, buka **Magic Mouse → Perangkat**, lalu nyalakan
  **Izinkan komputer ini dikontrol**.
- Windows: jalankan `magic-mouse-receiver.exe` dari Releases dan izinkan di
  firewall untuk jaringan privat. Kontrol aktif selama jendelanya terbuka.

**2. Hubungkan**

1. Di komputer utama, buka **Magic Mouse → Perangkat**. Komputer tujuan muncul
   sendiri; tekan **Hubungkan**. Kalau tidak muncul, isi alamat IP-nya.
2. Pastikan kode 6 digit di kedua layar **sama**, lalu setujui di keduanya.
3. Pilih apakah keyboard ikut diizinkan atau hanya mouse.

**3. Berpindah**

- Di **Susunan layar**, letakkan tiap komputer di kiri, kanan, atas atau bawah
  (klik atau seret), satu komputer per sisi. Dorong kursor ke tepi itu untuk
  pindah, dan dorong balik dari sana untuk kembali. Kursor tidak pindah selama tombol mouse ditahan.
- **Ctrl+Alt+Shift+Esc selalu kembali ke komputer utama**, kalau akses keyboard
  diizinkan. Koneksi yang putus atau tidak menjawab selama 3 detik juga
  mengembalikan kontrol.
- Opsional: shortcut (`super+ctrl+m`), swipe dua jari (pilih **Pindah
  perangkat**), tombol **Kontrol**, atau `magic-mouse-driver ctl
  next|local|status` di terminal.

Dari source: `sudo apt install python3-cryptography`, lalu `./install.sh` di
kedua komputer. Setelah memperbarui, perbarui juga di komputer satunya; versi
0.4 tidak bisa terhubung dengan versi sebelumnya, dan tepi atas dan bawah butuh
versi 0.5 di keduanya.

### Keamanan

- Koneksi memakai TLS 1.3 dengan sertifikat di kedua sisi. Hanya sertifikat yang
  disimpan saat pairing yang diterima, dan pairing berlaku satu arah.
- Kode pairing melindungi dari penyadap di tengah jaringan. Kalau kodenya
  berbeda, batalkan.
- **Akses keyboard baru aktif setelah kamu mengizinkannya** di halaman
  **Perangkat** (diminta password admin sekali). Izin ini berlaku untuk
  semua program yang dijalankan user yang sedang login, jadi program-program itu
  bisa membaca semua ketikan, termasuk password. Tanpa izin ini hanya mouse yang
  ikut pindah. Cabut lewat **Cabut izin**; menghapus paket juga mencabutnya.
  Pemasangan dari source memakai grup `input`, yang dampaknya sama.
- Perangkat yang di-pair bisa mengetik apa pun di tujuan. Hapus pairing yang
  tidak dipakai lagi; koneksi yang sedang berjalan ikut terputus.
- **Izinkan komputer ini dikontrol** mati secara default. Selama menyala, nama
  komputer terlihat oleh perangkat lain di jaringan yang sama dan permintaan
  baru bisa muncul di layar. Tidak ada yang tersambung tanpa persetujuanmu.
- Port, hanya selama izin itu menyala: TCP 24810 (kontrol), serta TCP dan UDP
  24811 (pencarian dan pairing).

### Batasan

- Windows: jendela yang berjalan sebagai administrator dan layar UAC tidak bisa
  dikontrol. Untuk natural scrolling, nyalakan **Balik arah scroll**.
- Tepi layar butuh XWayland (bawaan GNOME). Kalau dock yang selalu
  tampil menghalangi tepi itu, pakai sisi lain atau sembunyi otomatis.
- Tepi yang ditempati perangkat menangkap kursor di piksel terluarnya. Di tepi
  atas, klik top bar sedikit di bawah ujung layar.
- Tidak ada berbagi clipboard.

## Troubleshooting

| Gejala | Yang dicek |
| --- | --- |
| Service gagal start dengan `PermissionError` | .deb: cabut-pasang mouse atau login ulang; dari source: langkah 2 (izin), lalu logout/login |
| Log terus tanpa `using /dev/input/eventN` | Mouse belum tersambung, atau `hid_magicmouse` tidak termuat |
| Scroll tidak terasa beda | `systemctl --user is-active magic-mouse-driver`; aplikasi lama hanya menerima notch utuh |
| Swipe tidak memindahkan workspace | `journalctl --user -u magic-mouse-driver -f` sambil swipe: jika muncul `swipe left -> …` berarti terdeteksi dan shortcut-nya yang perlu disesuaikan; jika tidak muncul, kecilkan `swipe_distance` |
| Scroll di dekat tepi tidak terbaca | Perlebar `zone_left` / `zone_right` |
| Mouse terasa aneh | `systemctl --user stop magic-mouse-driver` mengembalikan ke driver kernel |

Mengamati tanpa mengambil alih mouse (membandingkan hasil driver dengan scroll
kernel):

```bash
systemctl --user stop magic-mouse-driver
./magicmouse_driver.py --dry-run
```

## Cara kerja

```
Magic Mouse ──Bluetooth──> kernel hid-magicmouse ──> /dev/input/eventN
                                                          │ (di-grab)
                                              magicmouse_driver.py
                                                          │
                              /dev/uinput ──> mouse virtual + keyboard virtual
                                                          │
                                                  libinput / GNOME
```

Modul kernel `hid-magicmouse` mengekspos data sentuhan mentah permukaan mouse,
tetapi scroll bawaannya kasar dan tanpa momentum. Driver ini:

1. meng-*grab* device asli, sehingga desktop tidak lagi melihat scroll kernel;
2. meneruskan gerakan pointer dan klik apa adanya;
3. menghitung scroll sendiri dari posisi jari dan mengirimnya sebagai
   *high-resolution wheel event* (`REL_WHEEL_HI_RES` / `REL_HWHEEL_HI_RES`,
   1 unit = 1/120 notch) lewat mouse virtual;
4. mengirim kombinasi tombol lewat keyboard virtual saat swipe dua jari dan ketuk dua kali.

Jika driver berhenti atau crash, grab otomatis lepas dan mouse kembali memakai
driver kernel. Saat mouse tidur/terputus, driver menunggu dan menyambung lagi
sendiri.

## Pengembangan

```
magicmouse_driver.py     driver (satu file)
magicmouse_settings.py   aplikasi pengaturan (GTK 4 / libadwaita)
magicmouse_settings_remote.py  halaman "Perangkat"
magicmouse_remote.py     protokol, pairing, koneksi (Linux dan Windows)
magicmouse_switch.py     perpindahan perangkat dan grab keyboard
magicmouse_edge.py       mendeteksi kursor di tepi layar (lewat XWayland)
magicmouse_ask.py        jendela persetujuan di komputer tujuan
magicmouse_receiver.py   receiver di perangkat tujuan (Linux dan Windows)
config.example.toml      semua opsi + default
systemd/                 template unit user service
packaging/               udev rule, .desktop, ikon, skrip build .deb
install.sh, uninstall.sh
tests/                   unit test logika gesture dan penulisan config
```

Rilis: naikkan `__version__` di `magicmouse_driver.py`, lalu push tag
`v<versi>`; GitHub Actions membangun .deb dan receiver Windows
(.exe), lalu mengunggahnya ke Releases.

```bash
python3 -m unittest discover -s tests
```

Logika gesture ada di kelas `ScrollEngine` (murni, tanpa I/O) sehingga bisa
diuji dengan data sentuhan sintetis.

## Batasan

- Kehalusan akhir bergantung aplikasi: yang mendukung high-resolution wheel
  (GTK4, Firefox, Chromium/Electron di Wayland) terasa halus; aplikasi lama
  hanya menerima notch utuh.
- Laju laporan Bluetooth mouse ~90 Hz; itu batas hardware untuk gerakan pointer.
- Swipe mengirim shortcut sekali per gesture; animasinya tidak mengikuti jari
  1:1 seperti di touchpad.
- Awal scroll horizontal ditahan ~80 ms untuk membedakannya dari swipe.
- Ketuk dua kali memakai shortcut GNOME (kaca pembesar dan Overview). Zoom-nya
  memperbesar layar, bukan satu elemen halaman seperti di macOS, dan kembali
  normal sendiri setelah mouse tidak dipakai 5 detik (`zoom_timeout`), saat mouse
  terputus, atau saat driver berhenti. Ini hanya berlaku di komputer utama; di
  komputer lain, ketuk dua kali lagi untuk kembali. Saat mengontrol
  Windows, dua jari membuka Task View dan zoom tidak tersedia.

## Lisensi

Open source dengan [Apache License 2.0](LICENSE): bebas dipakai, diubah, di-fork, dan
didistribusikan ulang, termasuk untuk keperluan komersial.

**Kredit wajib disertakan.** Jika kamu mem-fork proyek ini atau membangunnya ulang dengan nama atau
branding baru, kamu harus mempertahankan atribusi di [NOTICE](NOTICE) dan menampilkannya di versimu
(file NOTICE, README/dokumentasi, atau layar "About"/kredit), misalnya:

> Based on magic-mouse-driver by Frendi Triarista (https://frendi.web.id)

Copyright 2026 Frendi Triarista ([frendi.web.id](https://frendi.web.id)).
