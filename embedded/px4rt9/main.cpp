// PX4-RT T1 nine-task trace evaluation. A single worker serializes all reads and commits.
#include "kdb_kernel.hpp"
#include <algorithm>
#include <array>
#include <cerrno>
#include <ctime>
#include <fstream>
#include <iostream>
#include <sched.h>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/resource.h>
#include <vector>

using namespace std;
using ns = long long;
using Bytes = array<uint8_t, 248>;
using Tags = array<int, 5>;
constexpr int NONE = -2, H = 150, SLOTS = 16;
constexpr int N = 9;
constexpr int T[N] = {10,10,25,15,15,15,15,15,50};
constexpr int sizeB[N] = {45,225,248,76,57,48,32,41,48};
constexpr int order[] = {0,1,5,6,4,3,7,2,8};
constexpr int parents[N][3] = {
    {-1,-1,-1}, {0,-1,-1}, {1,8,-1}, {1,2,-1}, {1,3,7},
    {6,-1,-1}, {4,-1,-1}, {1,-1,-1}, {1,-1,-1}};
constexpr int bytes[N][3] = {{0},{45},{225,48},{165,248},{165,76,41},
    {32},{57},{165},{225}};
constexpr ns MS = 1000000;
void check(bool ok, const char* what) { if (!ok) throw runtime_error(what); }

ns now() {
    timespec t{};
    check(!clock_gettime(CLOCK_MONOTONIC, &t), "clock_gettime");
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}
ns cpu_time() {
    timespec t{};
    check(!clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t), "thread CPU time");
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}
// Advance a per-thread CPU budget, excluding descheduling from the target.
// The captured outputs do not depend on the arithmetic in this segment.
ns demand(int us) {
    ns a=cpu_time(), spent=0;
    uint64_t state=1;
    while (spent < us*1000LL) {
        for(int k=0;k<64;k++) state=state*6364136223846793005ULL+1;
        asm volatile("" : "+r"(state));
        spent=cpu_time()-a;
    }
    return spent;
}
void until(ns t) {
    timespec target{static_cast<time_t>(t/1000000000), static_cast<long>(t%1000000000)};
    int code;
    do { code = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &target, nullptr); } while (code == EINTR);
    check(code == 0, "clock_nanosleep");
}
uint32_t digest(const Bytes& b, int n) {
    uint32_t h = 2166136261u;
    for (int i=0; i<n; ++i) h = (h ^ b[i])*16777619u;
    return h;
}
struct Frame { Bytes data{}; int rows{}; };
struct Packet { Bytes data{}; Tags src{NONE,NONE,NONE,NONE,NONE}; int job=NONE; };
struct Ref { int want=NONE, job=NONE, slot=NONE; };
struct Store {
    Packet slots[SLOTS];
    Ref aliases[SLOTS];
    int count=0;
    Ref last{};
    void put(int job, const Packet* packet, int n) {
        if (packet) {
            int slot = count++ % SLOTS;
            auto& v = slots[slot];
            v.job = job;
            v.src = packet->src;
            kdb::copy_payload(v.data.data(), packet->data.data(), n);
            last = {job, job, slot};
        }
        if (job >= 0) aliases[job % SLOTS] = {job, last.job, last.slot};
    }
    Ref get(int k) const {
        if (k < 0) return (k == -1 && last.job == -1) ? last : Ref{};
        Ref r = aliases[k % SLOTS];
        check(r.want == k && (r.slot == NONE || slots[r.slot].job == r.job), "stale slot or alias");
        return r;
    }
};
struct Read {
    int reader,job,producer,offset,want,actual,slot,changed,bytes;
    uint32_t hash;
    ns begin,lookup,copy,done;
};
struct Job {
    int task,job,cpu,rows,ready,changed,emit,visible,slot;
    Tags src;
    uint32_t hash;
    ns start,staged,commit,finish;
    ns requested,spent,begin,end;
};
struct Worker {
    Store stores[N];
    Packet pending[N];
    Bytes inputs[N][3]{};
    int prev[N][3]{}, active[N]{}, offsets[N][3][15]{};
    vector<Frame> frames[N];
    vector<Read> reads;
    vector<Job> jobs;
    bool gated;
    ns origin{};
    int cycles{};
    vector<int> costs[N];
    int first=0, stop=0;
    ns total_cpu=0;

    Worker(const string& method, bool conditional):gated(conditional) {
        ifstream f("frames.txt");
        check(bool(f >> cycles) && cycles > 0 && cycles <= 1000, "cycles");
        jobs.reserve(89*cycles);
        reads.reserve(110*cycles);
        for (int p=0; p<N; ++p) {
            fill(begin(prev[p]),end(prev[p]),NONE);
            frames[p].resize(H*cycles/T[p]);
            for (int j=0; j<int(frames[p].size()); ++j) {
                auto& v = frames[p][j];
                string hex;
                int task,k;
                check(bool(f >> task >> k >> v.rows >> hex) && p==task && j==k &&
                      int(hex.size())==sizeB[p]*2, "frame");
                for (int i=0; i<sizeB[p]; ++i) v.data[i] = stoul(hex.substr(i*2,2),nullptr,16);
            }
        }
        ifstream csv("reads.csv");
        string row;
        getline(csv,row);
        bool seen[N][3][15]{};
        int n = 0;
        while (getline(csv,row)) {
            replace(row.begin(), row.end(), ',', ' ');
            istringstream in(row);
            string m;
            int p,c,j,o,t,k;
            check(bool(in >> m >> p >> c >> j >> o >> t >> k), "read table");
            if (m != method) continue;
            check(p>=0 && p<N && c>=0 && c<N && j>=0 && j<H/T[c], "index");
            int i = parents[c][0]==p ? 0 : (parents[c][1]==p ? 1 : 2);
            check(parents[c][i]==p && !seen[c][i][j] && o<=0 && t==j*T[c]+o &&
                  k==kdb::producer_job(j,T[c],T[p],o) && j*T[c]/T[p]-1-k < SLOTS, "schedule");
            seen[c][i][j] = true;
            offsets[c][i][j] = o;
            ++n;
        }
        check(n==110, "expected 110 edge requests");
    }

    void configure(int batch, bool loaded) {
        const int cut[]={16,46,76,106};
        check(cycles==106 && batch>=0 && batch<3,"batch");
        first=(cut[batch]-4)*H;
        stop=cut[batch+1]*H;
        ifstream f("demands.csv");
        string row;
        getline(f,row);
        for(int i=0;i<N;i++)for(int j=0;j<cycles*H/T[i];j++){
            check(bool(getline(f,row)),"demand row");
            replace(row.begin(),row.end(),',',' ');
            istringstream in(row);
            int p,k,us;
            check(bool(in>>p>>k>>us)&&p==i&&k==j&&us>=0&&us<10000,"target");
            costs[i].push_back(loaded?us:0);
        }
    }
    void release(int c, int j) {
        Job v{};
        v.start = now()-origin;
        v.cpu = sched_getcpu();
        v.task=c; v.job=j;
        auto& frame = frames[c][j];
        v.rows=frame.rows; v.ready=1; v.changed=1;
        Tags path[3];
        for (auto& a : path) a.fill(NONE);
        for (int i=0; i<3 && parents[c][i]>=0; ++i) {
            const int p = parents[c][i];
            Read r{};
            r.reader=c; r.job=j; r.producer=p;
            r.begin=now()-origin;
            r.offset=offsets[c][i][j%(H/T[c])];
            r.want=int(kdb::producer_job(j,T[c],T[p],r.offset));
            const Ref ref=stores[p].get(r.want);
            r.actual=ref.job; r.slot=ref.slot;
            r.changed=(ref.job!=NONE && prev[c][i]!=ref.job);
            prev[c][i]=ref.job;
            r.lookup=now()-origin;
            if (ref.slot!=NONE) {
                auto& src=stores[p].slots[ref.slot];
                path[i]=src.src;
                r.bytes=bytes[c][i];
                check(r.bytes<=sizeB[p],"topic bounds");
                kdb::copy_payload(inputs[c][i].data(),src.data.data(),r.bytes);
            } else {
                v.ready=0;
            }
            r.copy=now()-origin;
            if (r.bytes) r.hash=digest(inputs[c][i],r.bytes);
            r.done=now()-origin;
            reads.push_back(r);
            if (i==0 && c!=2) v.changed=r.changed;
        }
        v.emit=v.ready && v.rows>=0 && (!gated || (v.rows>0 && v.changed));
        v.requested=j*T[c]>=first?costs[c][j]:0;
        v.begin=now()-origin;
        v.spent=demand(v.requested);
        v.end=now()-origin;
        auto& out=pending[c];
        out.src={NONE,NONE,NONE,NONE,NONE};
        if (v.emit) {
            out.job=j;
            // Payload values are recorded outputs, never computed flight state.
            kdb::copy_payload(out.data.data(),frame.data.data(),sizeB[c]);
            // Preserve one source job per distinct path in t1.yaml, ECs order.
            if (!c) out.src[0]=j;
            else if (c==2) out.src={path[0][0],path[1][0],NONE,NONE,NONE};
            else if (c==3) out.src={path[0][0],path[1][0],path[1][1],NONE,NONE};
            else if (c==4) out.src={path[0][0],path[1][0],path[1][1],path[1][2],path[2][0]};
            else out.src=path[0];
        }
        v.src=out.src;
        v.staged=now()-origin;
        active[c]=int(jobs.size());
        jobs.push_back(v);
    }
    void commit(int p) {
        auto& v=jobs.at(active[p]);
        auto& store=stores[p];
        v.commit=now()-origin;
        store.put(v.job,v.emit ? &pending[p] : nullptr,sizeB[p]);
        v.finish=now()-origin;
        v.visible=store.last.job;
        v.slot=store.last.slot;
        if (v.emit) v.hash=digest(store.slots[v.slot].data,sizeB[p]);
    }

    void run(bool paced) {
        // Prefix is functional prefill, only [first,stop) is paced.
        origin=now();
        ns begin_cpu=0;
        for (int t=0; t<=stop; t+=5) {
            if(t==first) {
                origin=now()+(paced ? 30*MS : 0)-first*MS;
                begin_cpu=cpu_time();
            }
            if (paced && t>=first) until(origin+t*MS);
            if (t) for (int p : order) if (!(t%T[p])) commit(p);
            if (t<stop) for (int c : order) if (!(t%T[c])) release(c,t/T[c]);
        }
        total_cpu=cpu_time()-begin_cpu;
    }
    void save(const string& prefix) {
        ofstream a(prefix+"-reads.csv"), b(prefix+"-jobs.csv");
        a<<"reader,job,producer,offset_ms,requested,resolved,slot,changed,bytes,fnv,begin_ns,lookup_ns,copy_ns,done_ns\n";
        for (const auto& r:reads)
            a<<r.reader<<','<<r.job<<','<<r.producer<<','<<r.offset<<','<<r.want<<','<<r.actual<<','<<r.slot<<','
             <<r.changed<<','<<r.bytes<<','<<r.hash<<','<<r.begin<<','<<r.lookup<<','<<r.copy<<','<<r.done<<'\n';
        b<<"task,job,cpu,new_rows,ready,changed,emit,visible,slot,s0,s1,s2,s3,s4,fnv,start_ns,staged_ns,commit_ns,finish_ns,demand_us,work_cpu_ns,work_begin_ns,work_end_ns\n";
        for (const auto& v:jobs)
            b<<v.task<<','<<v.job<<','<<v.cpu<<','<<v.rows<<','<<v.ready<<','<<v.changed<<','<<v.emit<<','
             <<v.visible<<','<<v.slot<<','<<v.src[0]<<','<<v.src[1]<<','<<v.src[2]<<','<<v.src[3]<<','<<v.src[4]<<','<<v.hash<<','
             <<v.start<<','<<v.staged<<','<<v.commit<<','<<v.finish<<','
             <<v.requested<<','<<v.spent<<','<<v.begin<<','<<v.end<<'\n';
        a.close(); b.close();
        check(a.good() && b.good(), "trace write");
        rusage usage{};
        check(!getrusage(RUSAGE_SELF,&usage),"getrusage");
        cout<<prefix<<','<<origin<<','<<sched_getscheduler(0)<<','<<usage.ru_maxrss<<','
            <<sizeof(stores)<<','<<sizeof(inputs)<<','<<sizeof(pending)<<','<<sizeof(offsets)<<','<<total_cpu<<'\n';
    }
};
int main(int argc,char** argv) try {
    check(argc==7,"METHOD MODE fast|paced PREFIX BATCH idle|load");
    string mode(argv[2]), timing(argv[3]);
    check(mode=="gated" || mode=="periodic","mode");
    check(timing=="fast" || timing=="paced","timer");
    Worker w(argv[1],mode=="gated");
    check(string(argv[6])=="idle"||string(argv[6])=="load","load");
    w.configure(stoi(argv[5]),string(argv[6])=="load");
    w.run(timing=="paced");
    w.save(argv[4]);
} catch (const exception& ex) {
    cerr<<ex.what()<<'\n';
    return 1;
}
