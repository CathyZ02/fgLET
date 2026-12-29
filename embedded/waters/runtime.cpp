// WATERS: matched ordinary LET vs historical reads, synthetic jobs and real copies.
// One POSIX communications thread per CPU. All graph construction is offline.
// Build: g++ -std=c++17 -O3 -Wall -Wextra -pthread runtime.cpp -o replay
#include <algorithm>
#include <array>
#include <atomic>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <sched.h>
#include <semaphore.h>
#include <string>
#include <thread>
#include <time.h>
#include <unistd.h>
#include <vector>
using namespace std;
using ns = long long;
using Bytes = vector<unsigned char>;
constexpr int H=13200000, N=9, CORES=6, HP=22, DEPTH=32;
constexpr int sources[N][6]={{},{0,2},{},{1,2},{},{},{},{0,2,3,4,5,6},{7}};
constexpr int counts[N]={0,2,0,2,0,0,0,6,1};
bool fg, dry;
void check(bool ok,const char* why){
    if(!ok){cerr<<"failed: "<<why<<" (errno="<<errno<<")\n"; abort();}
}
ns now(clockid_t id=CLOCK_MONOTONIC){
    timespec t{}; check(!clock_gettime(id,&t),"clock");return t.tv_sec*1000000000LL+t.tv_nsec;
}
ns cpu(){return now(CLOCK_THREAD_CPUTIME_ID);}
void until(ns target){
    timespec t{time_t(target/1000000000),long(target%1000000000)}; int e;
    do {e=clock_nanosleep(CLOCK_MONOTONIC,TIMER_ABSTIME,&t,nullptr);}while(e==EINTR);
    check(!e,"timer");
}
ns consume(int us){
    uint64_t state=31; ns begin=cpu(), elapsed;
    do {
        for(int k=0;k<128;k++)state=state*6364136223846793005ULL+1;
        asm volatile("" : "+r"(state));
        elapsed=cpu()-begin;
    }while(elapsed<1000LL*us);
    return elapsed;
}
int mod(int x,int n){return (x%n+n)%n;}
int floordiv(int x,int y){return (x-mod(x,y))/y;}
struct Token {
    sem_t sem;
    Token(){check(!sem_init(&sem,0,0),"sem_init");}
    Token(const Token&)=delete;
    ~Token(){sem_destroy(&sem);}
    void give(){check(!sem_post(&sem),"signal");}
    void take(){
        int rc;
        do{rc=sem_wait(&sem);}while(rc&&errno==EINTR);
        check(!rc,"wait");
    }
};
// A dependency is between frame phases, never between a reader and a worker.
// It is satisfied even when the producer missed a deadline.
struct Phase {
    vector<unique_ptr<Token>> incoming;
    vector<Token*> outgoing;
    void after(Phase& earlier){
        incoming.emplace_back(make_unique<Token>());
        earlier.outgoing.push_back(incoming.back().get());
    }
    void enter(){for(auto &t:incoming)t->take();}
    void finish(){for(auto t:outgoing)t->give();}
};
struct Edge {
    int bytes,T,D;
    vector<int> offsets,table;
    void load(istream& in){
        int n,k;in>>bytes>>T>>D>>n>>k;
        check(in.good()&&n>0&&k>0,"edge");
        offsets.resize(n);table.resize(k);
        for(int& x:offsets)in>>x;
        for(int& x:table)in>>x;
        check(in.good(),"edge profile");
    }
    int index(int j)const{return table[mod(j,table.size())];}
};
struct Slot {
    int tag=-1000000;
    bool valid=false;
    Bytes data;
};
struct Read {
    int p=0,want=0,slot=0,actual=0,marker=0,valid=0,bytes=0;
    ns begin=0,end=0;
};
struct Job {
    int i=0,j=0,slot=255,stored=0,read_bytes=0,write_bytes=0,invalid=0;
    ns release=0,deadline=0,read_start=0,read_end=0,read_cpu=0,notify_cpu=0,signal=0;
    ns start=0,compute=0,write_start=0,write_end=0,write_cpu=0;
    atomic<ns> done{0};
    array<Read,6> req{};
};
struct Task {
    int core,prio,T,A,D,C,S;
    Edge input[6],output;
    unique_ptr<Job[]> jobs;
    vector<Slot> slots;
    array<array<Bytes,6>,DEPTH> inbox;
    Bytes payload; // immutable, synthetic, no race with a late worker
    atomic<int> retired{0};
    Token signal;
} tasks[N];
struct Frame {
    int time_us=0;
    vector<Job*> writes,reads;
    Phase output,input;
    ns wake=0,writes_done=0,reads_done=0,end=0,prewrite=0,preread=0;
};
array<map<int,Frame>,CORES> agenda;
atomic<int> parked{0};
atomic<ns> base{0};
ns stamp(){return now()-base.load(memory_order_relaxed);}
struct Sample { int core,policy,priority; };
struct ThreadLog {Sample first,last; ns runtime=0;};
ThreadLog workers[N],handlers[CORES];
Sample sample(int core,int prio){
    if(dry)return {-1,-1,-1};
    cpu_set_t mask;
    CPU_ZERO(&mask);
    sched_param p{};
    check(!sched_getaffinity(0,sizeof mask,&mask)&&CPU_COUNT(&mask)==1&&
          CPU_ISSET(core,&mask)&&!sched_getparam(0,&p),"affinity");
    Sample s{sched_getcpu(),sched_getscheduler(0),p.sched_priority};
    check(s.core==core&&s.policy==SCHED_FIFO&&s.priority==prio,"policy");
    return s;
}
void rendezvous(int core,int prio,ThreadLog& log){
    if(!dry){
        cpu_set_t set; CPU_ZERO(&set);CPU_SET(core,&set);
        check(!sched_setaffinity(0,sizeof(set),&set),"pin");
        sched_param p{}; p.sched_priority=prio;
        check(!sched_setscheduler(0,SCHED_FIFO,&p),"fifo");
    }
    log.first=sample(core,prio);
    ++parked;
    while(!base.load())usleep(1000);
}
void fill(Slot& s,Task& t,int i,int j,bool valid){
    // Preserve identical payload traffic on failure. An invalid record is
    // a traceable placeholder, never a successful publication.
    memcpy(s.data.data(),t.payload.data(),t.output.bytes);
    memcpy(s.data.data(),&j,sizeof j);
    if(i==0)memcpy(s.data.data()+1500000,&j,sizeof j);
    s.tag=j; s.valid=valid;
    asm volatile("" ::: "memory");
}
void publish(Job& z){
    Task& t=tasks[z.i];
    z.write_start=stamp();
    ns a=cpu();
    ns done=z.done.load(memory_order_acquire);
    bool ok=done!=0 && done<=z.deadline;
    int k=fg?t.output.index(z.j):0;
    // Even versions without a logical consumer get a full-sized write.
    z.slot=(k==255)?int(t.slots.size())-1:k;
    fill(t.slots[z.slot],t,z.i,z.j,ok);
    z.stored=ok?1:-1;
    z.write_cpu=cpu()-a;
    z.write_end=stamp();
}
void retrieve(Job& z){
    Task& t=tasks[z.i];
    z.read_start=stamp();
    if(counts[z.i]){
        check(dry||z.j-t.retired.load(memory_order_acquire)<DEPTH,"input snapshot backlog");
        auto& inbox=t.inbox[z.j%DEPTH];
        ns a=cpu();
        for(int k=0;k<counts[z.i];k++){
            Read& r=z.req[k];
            Edge& e=t.input[k];
            r.begin=stamp();
            // LET uses just slot zero. Its reference tag was set offline for checking.
            if(fg){
                r.want=floordiv(z.j*t.T+e.offsets[z.j%e.offsets.size()]-e.D,e.T);
                r.slot=e.index(r.want);
            }
            Slot& s=tasks[r.p].slots[r.slot];
            r.actual=s.tag;
            r.valid=s.valid;
            int offset=(z.i==7 && r.p==0)?1500000:0;
            memcpy(inbox[k].data(),s.data.data()+offset,e.bytes);
            memcpy(&r.marker,inbox[k].data(),sizeof r.marker);
            asm volatile("" ::: "memory");
            z.invalid+=!r.valid;
            r.end=stamp();
        }
        z.read_cpu=cpu()-a;
    }
    z.read_end=stamp();
}
void handler(int c){
    auto& log=handlers[c];
    rendezvous(c,HP,log);
    ns before=cpu();
    for(auto& pair:agenda[c]){
        Frame& f=pair.second;
        if(!dry)until(base.load()+1000LL*f.time_us);
        f.wake=stamp();
        f.output.enter();
        f.prewrite=stamp()-f.wake;
        for(auto z:f.writes)publish(*z);
        f.writes_done=stamp();
        f.output.finish();
        ns a=stamp();
        f.input.enter();
        f.preread=stamp()-a;
        for(auto z:f.reads)retrieve(*z);
        f.reads_done=stamp();
        f.input.finish();
        for(auto z:f.reads){
            ns b=cpu();
            z->signal=stamp();
            tasks[z->i].signal.give();
            z->notify_cpu=cpu()-b;
        }
        f.end=stamp();
    }
    log.runtime=cpu()-before;
    log.last=sample(c,HP);
}
void worker(int i){
    Task& t=tasks[i];
    auto& log=workers[i];
    rendezvous(t.core,t.prio,log);
    ns before=cpu();
    for(int j=0;j<H/t.T;j++){
        Job& z=t.jobs[j];
        t.signal.take();
        z.start=stamp();
        // Jobs with missing input execute the same synthetic demand to keep
        // the arrival process and offered load fixed. They remain flagged.
        if(!dry){
            if(t.S){
                z.compute=consume(t.C/2);
                until(now()+1000LL*t.S);
                z.compute+=consume(t.C-t.C/2);
            }else z.compute=consume(t.C);
        }
        z.done.store(stamp(),memory_order_release);
        t.retired.store(j+1,memory_order_release);
    }
    log.runtime=cpu()-before;
    log.last=sample(t.core,t.prio);
}

Frame& at(int c,int us){
    auto& f=agenda[c][us];
    f.time_us=us;
    return f;
}
void prepare(){
    ifstream input("tasks.txt"), profiles("profiles.txt");
    for(int i=0;i<N;i++){
        int id;
        Task& t=tasks[i];
        input>>id>>t.core>>t.prio>>t.T>>t.A>>t.D>>t.C>>t.S;
        check(input.good()&&id==i&&t.A>=0&&t.A<t.D&&t.D==t.T&&
              t.prio<HP&&t.core>=0&&t.core<CORES&&t.C>0&&H%t.T==0,"matched timing");
        int num;
        profiles>>id>>num;
        check(profiles.good()&&id==i&&num==counts[i],"profile header");
        for(int k=0;k<num;k++)t.input[k].load(profiles);
        t.output.load(profiles);
    }
    int reads=0,writes=0,njobs=0;
    for(int i=0;i<N;i++){
        Task& t=tasks[i];
        check(t.output.T==t.T&&t.output.D==t.D,"window");
        int nj=H/t.T;
        njobs+=nj;
        t.jobs=make_unique<Job[]>(nj);
        if(t.output.bytes){
            int used=0;
            for(int s:t.output.table)if(s!=255)used=max(used,s+1);
            t.slots.resize(fg?used+1:1);
            t.payload.assign(t.output.bytes,0x30);
            for(auto& s:t.slots)s.data.resize(t.output.bytes);
            for(int j=-nj;j<0;j++){
                int slot=fg?t.output.index(j):0;
                if(slot!=255)fill(t.slots[slot],t,i,j,true);
            }
        }
        for(auto& in:t.inbox)
            for(int k=0;k<counts[i];k++)in[k].assign(t.input[k].bytes,0);
        for(int j=0;j<nj;j++){
            Job& z=t.jobs[j];z.i=i;z.j=j;
            int r=j*t.T+t.A,d=j*t.T+t.D;
            z.release=1000LL*r;
            z.deadline=1000LL*d;
            at(t.core,r).reads.push_back(&z);
            if(t.output.bytes){
                z.write_bytes=t.output.bytes;
                at(t.core,d).writes.push_back(&z);
                ++writes;
            }
        }
    }
    // Same causality graph for both runs. A read at r is ordered between
    // adjacent physical outputs D <= r < Dnext. Thus a delayed reader cannot
    // race the next writer, even with a single shared variable. All arcs
    // advance (logical time,write-before-read); no global six-core barrier.
    for(int i=0;i<N;i++){
        Task& t=tasks[i];
        for(int j=0;j<H/t.T;j++){
            Job& z=t.jobs[j];
            int r=j*t.T+t.A;
            auto& frame=at(t.core,r);
            for(int k=0;k<counts[i];k++){
                Read& read=z.req[k];
                read.p=sources[i][k];
                Task& p=tasks[read.p];
                Edge& e=t.input[k];
                if(j==0)check(p.core!=t.core&&e.table==p.output.table&&e.D==p.D&&
                    e.T==p.T&&e.bytes+(i==7&&k==0?1500000:0)<=p.output.bytes,"edge identity");
                int last=floordiv(r-p.D,p.T);
                int version=fg?floordiv(j*t.T+e.offsets[j%e.offsets.size()]-e.D,e.T):last;
                int slot=fg?e.index(version):0;
                check(version<=last&&slot!=255&&(version>=0||p.slots[slot].tag==version),"history");
                if(fg)for(int v=version+1;v<=last;v++)
                    check(p.output.index(v)!=slot,"premature reuse");
                if(!fg)read.want=last;
                read.bytes=e.bytes;
                z.read_bytes+=e.bytes;
                if(last>=0)
                    frame.input.after(at(p.core,last*p.T+p.D).output);
                if(last+1<H/p.T)
                    at(p.core,(last+1)*p.T+p.D).output.after(frame.input);
                ++reads;
            }
        }
    }
    int frames=0;
    for(auto& a:agenda){
        frames+=a.size();
        for(auto& item:a)check(!item.second.writes.empty()||!item.second.reads.empty(),"empty frame");
    }
    check(njobs==6819&&reads==9746&&writes==4179&&frames>0,"coverage");
}
void report(const string& dir){
    ofstream jobs,reads,frames,threads;
    if(!dry){
        jobs.open(dir+"/jobs.csv");
        reads.open(dir+"/reads.csv");
        frames.open(dir+"/frames.csv");
        threads.open(dir+"/threads.csv");
        jobs<<"i,j,release,deadline,read_start,read_end,read_cpu,notify_cpu,start,compute_cpu,done,slot,stored,write_start,write_end,write_cpu,read_bytes,write_bytes,invalid,signal\n";
        reads<<"i,j,p,want,slot,actual,marker,valid,bytes,begin,end\n";
        frames<<"core,time,wake,writes_done,reads_done,end,nwrite,nread,prewrite_ns,preread_ns\n";
        threads<<"i,role,core,policy,priority,end_core,end_policy,end_priority,cpu_ns\n";
        auto threadrow=[&](int i,string role,const ThreadLog& t){
            auto a=t.first,b=t.last;
            threads<<i<<','<<role<<','<<a.core<<','<<a.policy<<','<<a.priority<<','
                   <<b.core<<','<<b.policy<<','<<b.priority<<','<<t.runtime<<'\n';
        };
        for(int i=0;i<N;i++)threadrow(i,"worker",workers[i]);
        for(int c=0;c<CORES;c++){
            threadrow(c,"io",handlers[c]);
            for(auto& item:agenda[c]){
                Frame& f=item.second;
                frames<<c<<','<<f.time_us*1000LL<<','<<f.wake<<','<<f.writes_done<<','
                      <<f.reads_done<<','<<f.end<<','<<f.writes.size()<<','<<f.reads.size()<<','
                      <<f.prewrite<<','<<f.preread<<'\n';
            }
        }
    }
    int late=0,wfail=0,wrong=0,invalid=0;
    ns rb=0,wb=0;
    for(int i=0;i<N;i++){
        Task& t=tasks[i];
        for(int j=0;j<H/t.T;j++){
            Job& z=t.jobs[j];
            auto done=z.done.load();
            late+=done>z.deadline; wfail+=z.stored<0; invalid+=z.invalid;
            rb+=z.read_bytes;wb+=z.write_bytes;
            if(!dry)jobs<<i<<','<<j<<','<<z.release<<','<<z.deadline<<','<<z.read_start<<','<<z.read_end
                <<','<<z.read_cpu<<','<<z.notify_cpu<<','<<z.start<<','<<z.compute<<','<<done<<','<<z.slot
                <<','<<z.stored<<','<<z.write_start<<','<<z.write_end<<','<<z.write_cpu<<','<<z.read_bytes
                <<','<<z.write_bytes<<','<<z.invalid<<','<<z.signal<<'\n';
            for(int k=0;k<counts[i];k++){
                Read& r=z.req[k];
                bool valid=r.want<0||tasks[r.p].jobs[r.want].stored==1;
                wrong+=(r.actual!=r.want||r.marker!=r.want||r.valid!=valid);
                if(!dry)reads<<i<<','<<j<<','<<r.p<<','<<r.want<<','<<r.slot<<','<<r.actual<<','
                     <<r.marker<<','<<r.valid<<','<<r.bytes<<','<<r.begin<<','<<r.end<<'\n';
            }
        }
    }
    if(!dry)check(jobs.flush().good()&&reads.flush().good()&&threads.flush().good()&&frames.flush().good(),"log");
    cout<<(fg?"fg":"let")<<" 6819 jobs 9746 reads 4179 writes bytes="<<rb<<'+'<<wb<<" tag_errors="<<wrong;
    if(!dry)cout<<" late="<<late<<" failed_publications="<<wfail<<" invalid_inputs="<<invalid;
    else cout<<" graph test (no clocks or simulated load)";
    cout<<endl;
    check(!wrong&&rb==1184958280&&wb==866730200,"coverage or tag");
}
int main(int argc,char** argv){
    check(argc==3,"replay let|fg test|record_directory");
    fg=string(argv[1])=="fg";
    check(fg||string(argv[1])=="let","mode");
    dry=string(argv[2])=="test";
    check(dry||geteuid()!=0,"ordinary user required");
    prepare();
    vector<thread> team;
    for(int i=0;i<N;i++)team.emplace_back(worker,i);
    for(int c=0;c<CORES;c++)team.emplace_back(handler,c);
    while(parked.load()!=int(team.size()))usleep(1000);
    base.store(now()+(dry?0:250000000));
    for(auto& th:team)th.join();
    report(argv[2]);
}
