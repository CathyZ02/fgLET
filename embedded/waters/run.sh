#!/bin/bash
# Run once as a normal user with RLIMIT_RTPRIO >= 22, CPU 0-5 online.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
ulimit -c 0
cd "$(dirname "$0")"
[[ $EUID != 0 && $(ulimit -r) -ge 22 ]]
cpu=/sys/devices/system/cpu
[[ $(cat "$cpu/online") == 0-5 ]]
for i in {0..5}; do taskset -c "$i" true; done
mkdir records
snapshot() {
    date -u +%FT%TZ
    uname -mr
    tr -d '\0' </proc/device-tree/model
    echo
    echo "rtprio $(ulimit -r)"
    for path in "$cpu"/{online,present} /proc/sys/kernel/sched_rt_{runtime,period}_us \
        /sys/fs/cgroup/cpuset.cpus.effective "$cpu"/cpufreq/policy*/{affected_cpus,scaling_max_freq,scaling_governor} \
        /sys/class/thermal/thermal_zone0/{type,temp} /proc/loadavg; do
        if [[ -r $path ]]; then echo "$path $(cat "$path")"; fi
    done
    g++ -dumpfullversion
}
# Exactly one matched pair. A baseline deadline miss is a result. A broken
# frame order, missing record, or configuration error aborts the experiment.
for method in let fg; do
    out=records/$method
    mkdir "$out"
    sha256sum run.sh runtime.cpp check.py tasks.txt profiles.txt >"$out/inputs.sha256"
    [[ $(cat "$cpu/online") == 0-5 ]]
    sleep 3
    snapshot >"$out/before.txt"
    sha256sum replay >"$out/binary.txt"
    timeout -k 3 24 ./replay "$method" "$out" | tee "$out/run.txt"
    snapshot >"$out/after.txt"
    gzip -n "$out/jobs.csv" "$out/reads.csv" "$out/frames.csv"
    (cd "$out"; sha256sum *.gz *.csv *.txt inputs.sha256 > SHA256SUMS)
    python3 -I -S -B check.py "$method"
done
cmp records/let/binary.txt records/fg/binary.txt
cmp records/let/inputs.sha256 records/fg/inputs.sha256
