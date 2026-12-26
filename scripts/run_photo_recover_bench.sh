#!/usr/bin/env bash
# Moonshot photo-recover: SeedVR2 Recover photo bench on one ROCm card (run under its card lock).
#   run_photo_recover_bench.sh <hip index> <drm card> <out dir> <sweep MP list> [fp16|nofp16]
# A watchdog stops this run (its own python only) when the card's VRAM use passes 13 GiB.
set -uo pipefail
HIP=$1 CARD=$2 OUT=$3 SWEEP=$4 FP16=${5:-fp16}
B=$HOME/scratch/lsr-080-gpu/lowvram/sv2/bundle
PY=$HOME/scratch/lsr-080-gpu/venv/bin/python
S=/mnt/data/srdomains
IN=("$S/test-real/scans/family_photos_1910s-1920s__Family_Photos_0556.jpg"
    "$S/test-real/scans/1951c-topadoat-photographic-cards-james-milton-watson-jr__09_TOPADOAT_1951c_print.jpg"
    "$S/test-real-add/scans/calajhs_001278__calajhs_001278_access.jpg")
export HIP_VISIBLE_DEVICES=$HIP PYTHONPATH=$HOME/scratch/m-photo-recover/lsr/src PYTHONUNBUFFERED=1
cd "$HOME/scratch/m-photo-recover/lsr" || exit 1
mkdir -p "$OUT"
LIMIT=$((13 * 1024 * 1024 * 1024))
run() {
  nice -n 10 "$PY" scripts/bench_seedvr2_photo.py "$@" &
  local pid=$! peak=0
  while kill -0 $pid 2>/dev/null; do
    used=$(cat /sys/class/drm/$CARD/device/mem_info_vram_used)
    [ "$used" -gt "$peak" ] && peak=$used
    if [ "$used" -gt "$LIMIT" ]; then echo "WATCHDOG: VRAM $used > 13 GiB, stopping $pid"; kill $pid; fi
    sleep 1
  done
  wait $pid; echo "exit $? sysfs_peak_vram_gib $(echo "scale=2; $peak/1073741824" | bc)"
}
run --bundle "$B" --device cuda:0 --model-id seedvr2_3b_q4 --out "$OUT/q4" --inputs "${IN[@]}" --runs 3 --sweep "$SWEEP"
if [ "$FP16" = fp16 ]; then
  run --bundle "$B" --device cuda:0 --model-id seedvr2_3b --out "$OUT/fp16" --inputs "${IN[@]}" --runs 1 --no-seams
fi
echo DONE
