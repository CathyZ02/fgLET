#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
core="$1"
[[ $(uname -m) == aarch64 && $core =~ ^[0-9]+$ ]]
grep -aq 'Orin NX' /proc/device-tree/model
sha256sum -c inputs.sha256
mkdir result
cp inputs.sha256 index.csv demands.csv result/
g++ -O2 -std=c++17 -Wall -Wextra -Werror -I. main.cpp -o replay
snapshot(){
    date -Iseconds
    for f in scaling_min_freq scaling_max_freq scaling_cur_freq scaling_governor; do
        path="/sys/devices/system/cpu/cpu$core/cpufreq/$f"
        if [[ -r "$path" ]]; then echo "$f=$(cat "$path")"; fi
    done
    cut -d' ' -f1-3 /proc/loadavg
}
{
    echo "target=orin"
    echo "arch=$(uname -m)"
    echo "model=$(tr -d '\0' </proc/device-tree/model)"
    echo "cpu=$core"
    echo "timing=paced"
    echo "compiler=$(g++ -dumpfullversion) flags=-O2 -std=c++17 -Wall -Wextra -Werror -I."
    echo "kernel=$(uname -r)"
    echo 'SCHED_OTHER, one pinned worker, unisolated, no cache flush, dynamic frequency unchanged'
    echo 'samples=Pixhawk execution fragments aggregated by task, cyclic, simulated with thread CPU clock'
    echo 'active hyperperiod ranges=[16,46),[46,76),[76,106), four warmup periods each'
    nvpmodel -q || true
    snapshot
} >result/environment.txt
echo 'prefix,origin_ns,policy,peak_rss_kib,stores_B,private_B,pending_B,offsets_B,run_cpu_ns' >result/runs.csv
methods=(defLET 1L-EdgeJob Lyr-EdgeJob)
modes=(periodic gated)
loads=(idle load)
for batch in 0 1 2; do
    for m in 0 1; do
        mode=$(printf '%s' "${modes[$(((m+batch)%2))]}")
        for k in 0 1 2; do
            method="${methods[$(((batch+k)%3))]}"
            for d in 0 1; do
                load="${loads[$(((d+k+m+batch)%2))]}"
                prefix="result/b$batch-$load-$mode-$method"
                taskset -c "$core" ./replay "$method" "$mode" paced "$prefix" "$batch" "$load" >>result/runs.csv
                gzip -n "$prefix"-{reads,jobs}.csv
                echo "$prefix"
            done
        done
    done
    snapshot >>result/environment.txt
done
(cd result && sha256sum environment.txt inputs.sha256 *.csv *.csv.gz > SHA256SUMS)
