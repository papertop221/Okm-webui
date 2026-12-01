#!/data/data/com.termux/files/usr/bin/bash
# OKM WebUI bridge — menjalankan menu Origami Kernel Manager yang ASLI untuk WebUI.
#
# Mode `menu` me-load script OKM yang terpasang ($PREFIX/share/origami-kernel) lalu
# memanggil main_menu milik OKM. Yang diganti hanya lapisan tampilan terminal:
#   fzf / fzy          -> prompt pilihan dikirim ke WebUI, jawaban dibaca balik
#   menu_value_tune    -> prompt angka (min/max/step sama dengan OKM)
#   header, clear, tput, throbber, open_link -> tidak menggambar ke terminal
#   tuner warna layar (tombol panah) -> prompt slider dengan rentang yang sama
# Semua logika menu, urutan opsi, header info, penulisan sysfs, dan database
# tetap kode OKM sendiri.
#
# Pemakaian (dipanggil server.py / okm-web, harus root):
#   bridge.sh detect          deteksi hardware OKM + init database (key=value)
#   bridge.sh dbinfo          status database OKM (key=value)
#   bridge.sh agree           terima disclaimer OKM
#   bridge.sh boot apply|skip jawab "Apply previous settings?" tanpa UI
#   bridge.sh menu            sesi menu interaktif (protokol lewat fd, lihat server.py)
#
# Lisensi: GPL-3.0-or-later (mengikuti Origami Kernel Manager).

[ -z "$PREFIX" ] && PREFIX="/usr"
[ ! -d /usr ] && ANDROID=1

OKM_SHARE="$PREFIX/share/origami-kernel"
CACHE_DIR="${OKM_WEBUI_CACHE:-${TMPDIR:-/tmp}/okm-webui}"
CACHE_FILE="$CACHE_DIR/detect.env"
# Flag yang sama dengan OKM: command2db hanya menyimpan kalau file ini ada.
BOOT_FLAG="/dev/okm-execstoredcmd"

die() {
	echo "$*" >&2
	exit 1
}

[ -f "$OKM_SHARE/init_run.sh" ] || die "Origami Kernel Manager tidak ditemukan di $OKM_SHARE"
[ "$(id -u)" -eq 0 ] || die "bridge harus dijalankan sebagai root"

# ------------------------------------------------------------------ loader
load_core() {
	source "$OKM_SHARE/menu_helper.sh"
	source "$OKM_SHARE/database_util.sh"
	[ -n "$OKM_DB" ] && database_path="$OKM_DB"
	VERSION="v$(cat "$OKM_SHARE/version")"
}

load_detect() {
	if [ -f "$CACHE_FILE" ]; then
		source "$CACHE_FILE"
	else
		source "$OKM_SHARE/init_run.sh" >/dev/null 2>&1
	fi
}

# Urutan sama dengan okm-menu.
load_utils() {
	local u
	for u in cpu/cpu_util gpu/gpu_util dram/dram_util memory/memory_util net/net_util \
		disp/disp_util misc/misc_util battery/battery_util sched/sched_util; do
		[ -f "$OKM_SHARE/utils/$u.sh" ] && source "$OKM_SHARE/utils/$u.sh"
	done
}

# main_menu, show_license, donate ada di $PREFIX/bin/okm-menu. Ambil definisi fungsinya saja
# (tanpa menjalankan bagian atas skrip yang menggambar terminal & meminta input).
load_okm_menu() {
	local src="$PREFIX/bin/okm-menu"
	[ -f "$src" ] || die "okm-menu tidak ditemukan di $PREFIX/bin"
	eval "$(awk '/^[a-zA-Z_][a-zA-Z0-9_]*\(\) *\{/ {f=1} f {print} f && /^}/ {f=0}' "$src")"
	declare -F main_menu >/dev/null || die "main_menu tidak ditemukan di okm-menu"
}

db_init() {
	mkdir -p "$(dirname "$database_path")"
	[ -f "$database_path" ] || create_database
	[[ "$(get_db_version)" != "$VERSION" ]] && update_db_version
}

kv() { printf '%s=%s\n' "$1" "$(echo "$2" | tr '\n\t' '  ' | sed 's/[[:space:]]*$//')"; }

# Tambal bug OKM v1.2.3 di jalur -exec / penyimpanan perintah (yang dipakai
# "Apply previous settings"). Menu, prompt, dan urutannya tidak diubah sama sekali:
# hanya teks fungsi OKM di memori yang dikoreksi, dan dilewati kalau OKM-nya sudah berubah.
okm_patch() { # <fungsi> <ekspresi sed>
	declare -F "$1" >/dev/null || return 0
	local src new
	src="$(declare -f "$1")"
	new="$(printf '%s\n' "$src" | sed "$2")"
	[ "$src" != "$new" ] && eval "$new"
}

okm_fixes() {
	# Governor/frekuensi per cluster: mode -exec tidak memanggil cpu_cluster_handle,
	# sehingga menulis ke ".../policy/scaling_governor" (path kosong).
	okm_patch cpu_set_gov 's/cluster_selected=\$3;/cluster_selected=$3; cpu_cluster_handle $3;/'
	okm_patch cpu_set_freq 's/cluster_selected=\$3;/cluster_selected=$3; cpu_cluster_handle $3;/'
	# Core control: argumen -exec tertukar (menulis nomor core ke cpu<status>/online).
	okm_patch cpu_core_ctrl 's#apply \$3 /sys/devices/system/cpu/cpu\$2/online#apply $2 /sys/devices/system/cpu/cpu$3/online#'
	# GED boost & game mode menyimpan variabel salah ketik (perintah tersimpan jadi kosong).
	okm_patch mtk_ged_boost 's/\$selceted/$selected/'
	okm_patch mtk_ged_game_mode 's/\$selceted/$selected/'
	# Devfreq custom: komponen tidak ikut disimpan.
	okm_patch devfreq_set_gov 's/\$selected_gov \$selected_devfreq"/$selected_gov $devfreq_selected"/'
	okm_patch devfreq_set_freq 's/-exec \$freq \$max_min"/-exec $freq $max_min $devfreq_selected"/'
	# APU MediaTek: menyimpan variabel yang salah.
	okm_patch mtk_apu_set_freq 's/mtk_apu_set_freq -exec \$selected"/mtk_apu_set_freq -exec $opp_selected"/'
	# Scheduler: -exec menulis ke path relatif (bukan /proc/sys/kernel/...) dan menulis
	# "Enable"/"Disable" apa adanya untuk parameter on/off.
	okm_sched_exec() {
		local v=$2
		case $v in
		Enable) v=1 ;;
		Disable) v=0 ;;
		esac
		apply "$v" "$sys_kernel/$1"
	}
	okm_patch sched_param_tune 's#apply "\$3" "\$2";#okm_sched_exec "$2" "$3";#'
}

# ------------------------------------------------------------------ detect / db
act_detect() {
	source "$OKM_SHARE/init_run.sh" >/dev/null 2>&1
	mkdir -p "$CACHE_DIR"
	# declare -g supaya variabel tetap global walau di-source dari dalam fungsi.
	declare -p soc chipset cores ARCH is_big_little nr_clusters cluster0 cluster1 cluster2 \
		policy_folders gpu gpu_node_id gpu_devfreq_path gpu_mali_path dram_devfreq_path \
		mtk_dram_path mtk_dram_opp_table_path mtk_dram_req_opp_path dt2w_path 2>/dev/null |
		sed -e 's/^declare -\([a-zA-Z]*\) /declare -g\1 /' -e 's/^declare -- /declare -g /' >"$CACHE_FILE"
	db_init

	kv okm_version "$VERSION"
	kv soc "$soc"
	kv chipset "$chipset"
	kv arch "$ARCH"
	kv is_big_little "${is_big_little:-0}"
	kv cluster0 "$cluster0"
	kv cluster1 "$cluster1"
	kv cluster2 "$cluster2"
	kv gpu "$gpu"
	kv gpu_node_id "$gpu_node_id"
	kv gpu_devfreq_path "$gpu_devfreq_path"
	kv kernel "$(uname -r)"
	if [ $ANDROID ]; then
		kv model "$(getprop ro.product.model 2>/dev/null)"
		kv manufacturer "$(getprop ro.product.manufacturer 2>/dev/null)"
		kv android "$(getprop ro.build.version.release 2>/dev/null)"
	fi
	act_dbinfo
}

act_dbinfo() {
	kv db_path "$database_path"
	kv risk "$(risk_acceptence)"
	kv execstoredcmd "$(sql_query "SELECT execstoredcmd FROM tb_info;")"
	kv boot_flag "$([ -f "$BOOT_FLAG" ] && echo 1 || echo 0)"
	kv selinux "$(getenforce 2>/dev/null)"
}

act_boot() {
	case $1 in
	apply)
		load_utils
		okm_fixes
		execstoredcmd
		;;
	skip) ;;
	*) die "harus apply/skip" ;;
	esac
	touch "$BOOT_FLAG"
}

# ------------------------------------------------------------------ menu session
# Protokol: setiap prompt ditulis ke fd $OKM_PFD sebagai blok
#   @@PROMPT / key=value per baris / @@END
# lalu jawaban (satu baris) dibaca dari fd $OKM_AFD. Baris kosong = batal (seperti ESC).

okm_stack() {
	local i out=""
	for ((i = ${#FUNCNAME[@]} - 1; i >= 0; i--)); do
		case ${FUNCNAME[$i]} in
		main | source | act_menu | okm_* | fzf | fzy | fzf_select | fzf_select_n | fzy_select) ;;
		*) out+="${FUNCNAME[$i]} " ;;
		esac
	done
	echo "${out% }"
}

okm_emit() {
	local out=$'@@PROMPT\n' l
	for l in "$@"; do out+="${l//$'\n'/ }"$'\n'; done
	for l in "${header_info[@]}"; do out+="info=${l//$'\n'/ }"$'\n'; done
	out+=$'@@END\n'
	printf '%s' "$out" 1>&"$OKM_PFD" 2>/dev/null || okm_abort
}

# Server/WebUI hilang: hentikan seluruh sesi. Jangan pernah meneruskan jawaban kosong
# ke OKM, karena beberapa menu menjalankan cabang `*)` untuk pilihan kosong.
okm_abort() { kill -KILL 0; }

okm_answer() {
	local a
	IFS= read -r a <&"$OKM_AFD" || okm_abort
	printf '%s' "$a"
}

# Pengganti fzf/fzy: opsi dari stdin, sama seperti binary aslinya.
okm_select() {
	local style=$1 prompt=$2 select1=$3 opts=() line ans
	while IFS= read -r line || [ -n "$line" ]; do opts+=("$line"); done
	if [ "$select1" = 1 ] && [ ${#opts[@]} -eq 1 ]; then
		printf '%s\n' "${opts[0]}"
		return 0
	fi
	local lines=("type=select" "style=$style" "prompt=$prompt" "title=$OKM_TITLE" "stack=$(okm_stack)")
	for line in "${opts[@]}"; do lines+=("opt=$line"); done
	okm_emit "${lines[@]}"
	ans=$(okm_answer)
	[ -z "$ans" ] && return 130
	printf '%s\n' "$ans"
}

okm_fields() { # <judul> <keterangan> "Label|nilai|min|max"...  -> jawaban "v1 v2 ..." atau kosong
	local header_info=()
	local lines=("type=fields" "title=$1" "prompt=$2" "stack=$(okm_stack)") f
	shift 2
	for f in "$@"; do lines+=("field=$f"); done
	okm_emit "${lines[@]}"
	okm_answer
}

okm_in_range() { [[ $1 =~ ^-?[0-9]+$ ]] && (($1 >= $2 && $1 <= $3)); }

okm_overrides() {
	fzf() {
		local p="" s1=0
		while [ $# -gt 0 ]; do
			case $1 in
			--prompt) p=$2 && shift ;;
			--prompt=*) p=${1#*=} ;;
			--select-1 | -1) s1=1 ;;
			esac
			shift
		done
		okm_select fzf "$p" $s1
	}
	fzy() {
		local p=""
		while [ $# -gt 0 ]; do
			case $1 in
			-p | --prompt) p=$2 && shift ;;
			-l | --lines) shift ;;
			esac
			shift
		done
		okm_select fzy "$p" 0
	}

	# Tuner angka OKM (↑ ↓) -> satu prompt angka dengan batas yang sama.
	menu_value_tune() {
		local desc first rest cur ans
		desc="$(echo -e "$1")"
		first="${desc%%$'\n'*}"
		rest=""
		[[ $desc == *$'\n'* ]] && rest="${desc#*$'\n'}"
		number=$(cat "$2" 2>/dev/null)
		cur=$number
		local lines=("type=value" "title=$OKM_TITLE" "prompt=$first" "desc=$rest" "path=$2"
			"max=$3" "min=$4" "step=$5" "current=$cur" "stack=$(okm_stack)")
		okm_emit "${lines[@]}"
		ans=$(okm_answer)
		if [ -n "$ans" ] && { okm_in_range "$ans" "$4" "$3" || [ "$ans" = "$cur" ]; }; then
			number=$ans
			apply "$number" "$2"
		fi
	}

	header() { OKM_TITLE="$1"; }
	clear() { :; }
	tput() { :; }
	start_throbber() { :; }
	stop_throbber() { :; }
	open_link() { echo "[*] Link: $1"; }
	donate() {
		open_link https://saweria.co/Rem01Gaming
		open_link https://www.buymeacoffee.com/Rem01Gaming
	}

	# Prompt "Apply previous settings? [Y/n]" saat OKM pertama dibuka setelah boot.
	init_execstoredcmd() {
		header_info=()
		[ $ANDROID ] && header_info+=(
			"[] DEVICE: $(getprop ro.product.model)"
			"[] MANUFACTURER: $VENDOR"
			"[] SELINUX: $(getenforce)"
			"[] ANDROID VERSION: $ANDROID_VER"
		)
		header_info+=(
			"[] CPU: $chipset"
			"[] GPU: $gpu"
			"[] KERNEL VERSION: $(uname -r)"
			"[] UPTIME: $(uptime -p)"
			"[] ENTROPY: $ENTROPY"
		)
		header "Main Menu"
		local input
		input=$(printf 'Y\nn\n' | fzy -p "Apply previous settings? [Y/n]: ")
		case $input in
		[Yy]*)
			echo "Applying settings..."
			execstoredcmd
			;;
		esac
	}

	# Kalibrasi warna: OKM memakai loop tombol panah; di sini jadi slider, rentang sama.
	mtk_videox_livedisplay() {
		local node=/sys/devices/platform/mtk_disp_mgr.0/rgb R G B ans
		while true; do
			read -r R G B <"$node"
			ans=$(okm_fields "MTK Videox Livedisplay" "Display color control for Mediatek devices" \
				"Red|$R|1|2000" "Green|$G|1|2000" "Blue|$B|1|2000")
			[ -z "$ans" ] && break
			set -- $ans
			if okm_in_range "$1" 1 2000 && okm_in_range "$2" 1 2000 && okm_in_range "$3" 1 2000; then
				echo "$1 $2 $3" >"$node" 2>/dev/null
			fi
		done
	}

	qcom_kcal() {
		local k=/sys/devices/platform/kcal_ctrl.0 R G B ans
		while true; do
			read -r R G B <"$k/kcal"
			ans=$(okm_fields "Kcal color control" "Display color control for Snapdragon devices" \
				"Red|$R|1|256" "Green|$G|1|256" "Blue|$B|1|256" \
				"Invert|$(cat $k/kcal_invert)|0|1" "Saturation|$(cat $k/kcal_sat)|224|383" \
				"Hue|$(cat $k/kcal_hue)|0|1536" "Val|$(cat $k/kcal_val)|128|383" \
				"Contrast|$(cat $k/kcal_cont)|128|383")
			[ -z "$ans" ] && break
			set -- $ans
			okm_in_range "$1" 1 256 && okm_in_range "$2" 1 256 && okm_in_range "$3" 1 256 &&
				echo "$1 $2 $3" >"$k/kcal" 2>/dev/null
			okm_in_range "$4" 0 1 && echo "$4" >"$k/kcal_invert"
			okm_in_range "$5" 224 383 && echo "$5" >"$k/kcal_sat"
			okm_in_range "$6" 0 1536 && echo "$6" >"$k/kcal_hue"
			okm_in_range "$7" 128 383 && echo "$7" >"$k/kcal_val"
			okm_in_range "$8" 128 383 && echo "$8" >"$k/kcal_cont"
		done
	}

	# Sama dengan disp_menu OKM; `[ -f .../kcal]` di versi asli kurang spasi sehingga KCAL tidak pernah terbuka.
	disp_menu() {
		if [[ $soc == Mediatek ]] && [ -f /sys/devices/platform/mtk_disp_mgr.0/rgb ]; then
			mtk_videox_livedisplay
		elif [[ $soc == Qualcomm ]] && [ -f /sys/devices/platform/kcal_ctrl.0/kcal ]; then
			qcom_kcal
		else
			echo -e "\033[38;5;196merror:\033[0m Your device/kernel combination doesn't support display color settings"
		fi
	}
}

act_menu() {
	[[ $OKM_WEBUI_PFD =~ ^[0-9]+$ && $OKM_WEBUI_AFD =~ ^[0-9]+$ ]] || die "dipanggil tanpa fd protokol"
	exec {OKM_PFD}>&"$OKM_WEBUI_PFD" {OKM_AFD}<&"$OKM_WEBUI_AFD"
	eval "exec $OKM_WEBUI_PFD>&- $OKM_WEBUI_AFD<&-"
	# Pesan OKM "Hit enter to back to main menu" memakai `read -r -s && return`;
	# stdin berisi Enter tanpa henti supaya alurnya sama seperti user menekan Enter.
	exec 0< <(yes '')

	# Sama dengan pembuka okm-menu, tanpa bagian yang menggambar terminal.
	load_detect
	source "$OKM_SHARE/settings.sh"
	load_utils
	okm_fixes
	load_okm_menu
	LINE=200
	ENTROPY="$(cat /proc/sys/kernel/random/entropy_avail)/$(cat /proc/sys/kernel/random/poolsize) ($(($(cat /proc/sys/kernel/random/entropy_avail) * 100 / $(cat /proc/sys/kernel/random/poolsize)))% available)"
	if [ $ANDROID ]; then
		ANDROID_VER=$(getprop ro.build.version.release)
		VENDOR=$(getprop "ro.product.manufacturer")
	fi
	db_init
	[ "$(risk_acceptence)" -eq 1 ] || die "Disclaimer OKM belum disetujui"
	okm_overrides

	if [ ! -f "$BOOT_FLAG" ] && [ "$(sql_query "SELECT execstoredcmd FROM tb_info;")" -eq 1 ]; then
		init_execstoredcmd
		touch "$BOOT_FLAG"
	fi

	main_menu
}

# Jangan biarkan path relatif (bug OKM) menulis file ke folder tempat okm-web dijalankan.
cd / || exit 1

cmd=$1
shift
load_core
case $cmd in
detect) act_detect ;;
dbinfo) act_dbinfo ;;
agree) accept_risk ;;
boot)
	load_detect
	act_boot "$@"
	;;
menu) act_menu ;;
*) die "perintah tidak dikenal: $cmd" ;;
esac
