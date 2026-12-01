#!/data/data/com.termux/files/usr/bin/bash
# OKM WebUI bridge — jembatan antara server web dan library Origami Kernel Manager.
#
# Bridge ini me-load script OKM yang terpasang ($PREFIX/share/origami-kernel),
# memakai deteksi hardware milik OKM (init_run.sh), helper `apply`, dan database
# OKM (~/.okm/okm.db) supaya pengaturan dari WebUI ikut tersimpan di fitur
# "Apply previous settings" milik OKM.
#
# Pemakaian (dipanggil oleh server.py, harus root):
#   bridge.sh detect                          deteksi hardware + init database
#   bridge.sh apply <id|-> <nilai> <path>     tulis node sysfs/procfs via `apply`
#   bridge.sh run <id|-> <risky> <fungsi> <argumen...>
#                                             jalankan fungsi OKM mode -exec
#   bridge.sh db list|apply|clear|del <id>|set <execstoredcmd|risky> <TRUE|FALSE>
#   bridge.sh agree                           terima disclaimer OKM
#   bridge.sh boot <apply|skip>               jawab prompt "Apply previous settings?"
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

# --- validasi input (semua nilai nantinya ikut disimpan & di-eval oleh OKM) ---
valid_id() { [[ $1 == "-" || $1 =~ ^[A-Za-z0-9._-]+$ ]] || die "id tidak valid: $1"; }
valid_word() { [[ $1 =~ ^[A-Za-z0-9._:+-]+$ ]] || die "argumen tidak valid: $1"; }
valid_val() { [[ $1 =~ ^[A-Za-z0-9._:+-]+(\ [A-Za-z0-9._:+-]+)*$ ]] || die "nilai tidak valid: $1"; }
valid_path() {
	[[ $1 =~ ^/(sys|proc)/[A-Za-z0-9._/:+-]+$ && $1 != *..* ]] || die "path tidak valid: $1"
	[ -e "$1" ] || die "node tidak ada: $1"
}
valid_bool() { [[ $1 == TRUE || $1 == FALSE ]] || die "harus TRUE/FALSE: $1"; }

# --- loader ---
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

load_utils() {
	local u
	for u in cpu/cpu_util gpu/gpu_util dram/dram_util memory/memory_util net/net_util \
		disp/disp_util misc/misc_util battery/battery_util sched/sched_util; do
		[ -f "$OKM_SHARE/utils/$u.sh" ] && source "$OKM_SHARE/utils/$u.sh"
	done
}

db_init() {
	mkdir -p "$(dirname "$database_path")"
	[ -f "$database_path" ] || create_database
	[[ "$(get_db_version)" != "$VERSION" ]] && update_db_version
}

kv() { printf '%s=%s\n' "$1" "$(echo "$2" | tr '\n\t' '  ' | sed 's/[[:space:]]*$//')"; }

act_detect() {
	source "$OKM_SHARE/init_run.sh" >/dev/null 2>&1
	mkdir -p "$CACHE_DIR"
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
	kv nr_clusters "${nr_clusters:-1}"
	kv cluster0 "$cluster0"
	kv cluster1 "$cluster1"
	kv cluster2 "$cluster2"
	kv gpu "$gpu"
	kv gpu_node_id "$gpu_node_id"
	kv gpu_devfreq_path "$gpu_devfreq_path"
	kv gpu_mali_path "$gpu_mali_path"
	kv dt2w_path "$dt2w_path"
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
	kv execstoredcmd_risky "$(sql_query "SELECT execstoredcmd_risky FROM tb_info;")"
	kv boot_flag "$([ -f "$BOOT_FLAG" ] && echo 1 || echo 0)"
	kv selinux "$(getenforce 2>/dev/null)"
}

# apply <id|-> <nilai> <path>
act_apply() {
	local id=$1 val=$2 path=$3
	valid_id "$id"
	valid_val "$val"
	valid_path "$path"
	apply "$val" "$path"
	if [ "$id" != "-" ]; then
		command2db "$id" "apply \"$val\" $path" FALSE
	fi
	cat "$path" 2>/dev/null | head -c 4096
}

# run <id|-> <risky> <fungsi> <argumen...>
act_run() {
	local id=$1 risky=$2 func=$3
	shift 3
	valid_id "$id"
	valid_bool "$risky"
	if [[ ! $func =~ ^[a-z0-9_]+$ ]] || ! declare -F "$func" >/dev/null; then
		die "fungsi OKM tidak ada: $func"
	fi
	local a
	for a in "$@"; do valid_word "$a"; done
	"$func" -exec "$@"
	if [ "$id" != "-" ]; then
		command2db "$id" "$func -exec $*" "$risky"
	fi
}

act_db() {
	case $1 in
	list) sqlite3 -separator $'\t' "$database_path" "SELECT id, command, risky FROM tb_storecmd ORDER BY id;" ;;
	apply)
		load_utils
		execstoredcmd
		;;
	clear) sql_query "DELETE FROM tb_storecmd;" ;;
	del)
		[[ $2 =~ ^[A-Za-z0-9._-]+$ ]] || die "id tidak valid"
		sql_query "DELETE FROM tb_storecmd WHERE id='$2';"
		;;
	set)
		valid_bool "$3"
		case $2 in
		execstoredcmd)
			execstoredcmd_db "$3"
			if [ "$3" == TRUE ]; then
				# Sama seperti sesi OKM yang sudah lewat prompt: perubahan berikutnya langsung tersimpan.
				touch "$BOOT_FLAG"
			else
				execstoredcmd_risky_db FALSE
			fi
			;;
		risky)
			[ "$(sql_query "SELECT execstoredcmd FROM tb_info;")" -eq 1 ] || die "Aktifkan 'Apply previous settings' dulu"
			execstoredcmd_risky_db "$3"
			;;
		*) die "opsi tidak dikenal: $2" ;;
		esac
		;;
	*) die "perintah db tidak dikenal: $1" ;;
	esac
}

act_boot() {
	case $1 in
	apply)
		load_utils
		execstoredcmd
		;;
	skip) ;;
	*) die "harus apply/skip" ;;
	esac
	touch "$BOOT_FLAG"
}

cmd=$1
shift
load_core
case $cmd in
detect) act_detect ;;
dbinfo) act_dbinfo ;;
apply)
	load_detect
	act_apply "$@"
	;;
run)
	load_detect
	load_utils
	act_run "$@"
	;;
db)
	load_detect
	act_db "$@"
	;;
agree) accept_risk ;;
boot)
	load_detect
	act_boot "$@"
	;;
*) die "perintah tidak dikenal: $cmd" ;;
esac
