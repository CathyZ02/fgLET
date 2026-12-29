"""M1-byte 完整连续关系：按字节加权的独立 SMT 预言机。"""
from fractions import Fraction
from math import lcm
import re

from verification.phase02_independent import Frame, Solver, numeral
from verification.phase03_independent import DirectOracle


class ByteOracle:
    """输入采用物理时间、独立闭盒和总量容量；base 实例的 slot 数无语义。"""
    _check = DirectOracle._check
    _target = staticmethod(DirectOracle._target)
    _placements = DirectOracle._placements
    reachable = DirectOracle.reachable
    threshold = DirectOracle.threshold
    extremum = DirectOracle.extremum

    def __init__(self,instance,demands,capacity,timeout_ms=10000):
        if set(demands)!=set(instance['objects']):
            raise ValueError('每个真实对象需要且仅需一个尺寸')
        if isinstance(capacity,(float,bool)) or any(isinstance(x,(float,bool)) for x in demands.values()):
            raise TypeError('容量与大小使用整数、分数或精确字符串')
        cap=Fraction(capacity)
        sizes={o:Fraction(n) for o,n in demands.items()}
        if cap<0 or any(n<=0 for n in sizes.values()):
            raise ValueError('总容量须非负，每个对象大小须为正')
        scale=lcm(cap.denominator,*(v.denominator for v in sizes.values()))
        cap=int(cap*scale)
        weights={o:int(scale*v) for o,v in sizes.items()}
        self.instance=instance
        self.solver=Solver(timeout_ms)
        self.queries=0
        # 沿用已核查的完整时序/不同版本/回收关系。删去随 0-slot 占位模型生成的全部准入等式。
        self.frame=frame=Frame(instance | {'capacity':0},prefix='byte')
        old={f'(= {frame.signature[x]} (< {term} 0))' for x,term in frame.occupancy.items()}
        if len(old)!=len(weights) or sum(expr in old for expr in frame.constraints)!=len(old):
            raise RuntimeError('既有 Frame 的守卫编码已变化，请重新核验接口')
        frame.constraints=[c for c in frame.constraints if c not in old]
        self.writer={s['object']:v for v,s in instance['ops'].items() if s['kind']=='write'}
        ranks={v:i for i,queue in enumerate(instance['cores']) for t in queue for v in instance['tasks'][t]['ops']}
        frame.occupancy={}
        for x,wx in self.writer.items():
            at=frame.begin[wx]
            terms=['0']
            for y,wy in self.writer.items():
                if y==x:
                    continue
                op='<=' if ranks[wy]<ranks[wx] else '<'
                live=f'(and {frame.signature[y]} ({op} {frame.begin[wy]} {at}) (< {at} {frame.free[y]}))'
                terms.append(f'(ite {live} {weights[y]} 0)')
            occupied='(+ '+' '.join(terms)+')' if len(terms)>1 else '0'
            frame.occupancy[x]=occupied
            frame.constraints.append(f'(= {frame.signature[x]} (<= (+ {occupied} {weights[x]}) {cap}))')
        self.frame_sizes={'variables':len(frame.variables),'assertions':len(frame.constraints)}

    def witness_at(self, target, value):
        """返回达到给定物理时刻的完整有理纯计算输入，或返回 unsat/unknown。"""
        frame = self.frame
        condition = f'(= {self._target(frame, target)} {numeral(value)})'
        status = self._check([frame], [condition])
        if status != 'sat':
            return {'status': status}
        class TargetCondition:
            def definitions(self):
                return [*frame.definitions(), f'(assert {condition})']
        solved = self.solver.exact_times(TargetCondition(), {}, list(frame.cost.values())) if frame.cost else {}
        return {'status': 'sat', 'compute': {op: str(solved[var]) for op, var in frame.cost.items()}}

    def replay(self,compute=None):
        ops=self.instance['ops']
        f=self.frame
        values={v:Fraction(ops[v]['wcet']) for v in f.cost}
        for v,n in (compute or {}).items():
            if v not in values or isinstance(n,(float,bool)):
                raise ValueError('计算输入须为已知操作的精确时长')
            values[v]=Fraction(n)
        if any(not Fraction(ops[v]['bcet'])<=t<=Fraction(ops[v]['wcet']) for v,t in values.items()):
            raise ValueError('时长超出盒')
        terms=[f'(= {f.cost[v]} {numeral(t)})' for v,t in values.items()]
        status=self._check([f],terms)
        if status!='sat':
            raise RuntimeError(f'固定输入重放 {status}')
        bits={}
        if f.signature:
            reply=self.solver.evaluate([f],terms,['(check-sat)','(get-value ('+' '.join(f.signature.values())+'))'])
            bits=dict(re.findall(r'\((byte_\d+)\s+(true|false)\)',reply))
            if set(bits)!=set(f.signature.values()):
                raise RuntimeError(f'层查询未返回完整解 {reply[:100]}')
        times=self.solver.exact_times(f,values,[*f.begin.values(),*f.finish.values(),*f.free.values(),f.makespan])
        return {'compute':{v:str(t) for v,t in values.items()},
                'intervals':{v:{'start':str(times[f.begin[v]]),'end':str(times[f.finish[v]])} for v in ops},
                'lifetimes':{x:{'alloc':str(times[f.begin[self.writer[x]]]),'free':str(times[f.free[x]]),
                                'location':'S' if bits[key]=='true' else 'D'} for x,key in f.signature.items()},
                'makespan':str(times[f.makespan])}
