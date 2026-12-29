#include "RunSingleFile/FixedWCRTInput.h"
#include "sources/ObjectiveFunction/ObjSensorFusion.h"
#include "sources/Optimization/TaskSetOptEnumWSkip.h"
#include <cassert>
int main(int argc, char **argv) {
  using namespace DAG_SPACE;
  if (argc != 3) return 2;
  auto dag=ReadDAG_Tasks(argv[1], "orig", 8);
  const int cpu_only=GetResponseTime(dag,6);
  LoadFixedWCRT(dag,argv[2]);
  assert(cpu_only < 100000);
  assert(dag.GetTask(6).executionTime == 4958);
  assert(GetResponseTime(dag,6) == 186101);
  assert(dag.GetTask(6).processorId == 1);
  assert(dag.GetTask(3).priority() > dag.GetTask(6).priority());
  auto copies=ExtractDAGsWithIndependentForks(dag);
  for (const auto &copy:copies) assert(GetResponseTime(copy,6)==186101);
  GlobalVariablesDAGOpt::TIME_LIMIT=1;
  TaskSetOptEnumWSkip opt(dag,dag.chains_,"DataAge");
  assert(opt.rta_[6]==186101);
  opt.best_yet_variable_od_=VariableOD(dag.GetTaskSet());
  assert(opt.ExamSchedulabilityOptSol());
  opt.best_yet_variable_od_[6].deadline=100000;
  assert(!opt.ExamSchedulabilityOptSol());
  opt.best_yet_variable_od_[6].deadline=200000;
  opt.best_yet_variable_od_[6].offset=13900;
  assert(!opt.ExamSchedulabilityOptSol());
  opt.best_yet_variable_od_[6].offset=13899;
  assert(opt.ExamSchedulabilityOptSol());
  dag.fixed_wcrt_.pop_back();
  bool rejected=false;
  try { GetResponseTime(dag,6); } catch(const std::invalid_argument&) { rejected=true; }
  assert(rejected);
  std::cout << "FIXED_WCRT_PROBE_PASS\n";
}
