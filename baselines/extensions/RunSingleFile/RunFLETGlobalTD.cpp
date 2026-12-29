#include "FixedWCRTInput.h"
#include <algorithm>
#include <iostream>
#include <limits>
#include <numeric>
#include <set>
#include <sstream>
#include <string>
#include <unordered_set>
#include <vector>

#include "sources/Baseline/JobCommunications.h"
#include "sources/ObjectiveFunction/ObjGlobalTimeDisparity.h"
#include "sources/OptimizeMain.h"

using namespace DAG_SPACE;

namespace {

struct FusionSummary {
  int task_count = 0;
  double min_value = 0;
  double avg_value = 0;
  double max_value = 0;
};

std::vector<std::vector<int>> PrefixChainsEndingAtTask(
    const DAG_Model &dag_tasks, int task_id) {
  std::vector<std::vector<int>> prefixes;
  std::set<std::vector<int>> seen;
  for (const auto &chain : dag_tasks.chains_) {
    for (size_t i = 1; i < chain.size(); i++) {
      if (chain[i] != task_id) continue;
      std::vector<int> prefix(chain.begin(), chain.begin() + i + 1);
      if (seen.insert(prefix).second) prefixes.push_back(prefix);
      break;
    }
  }
  return prefixes;
}

bool IsFusionTask(const DAG_Model &dag_tasks, int task_id) {
  auto itr = dag_tasks.mapPrev.find(task_id);
  return itr != dag_tasks.mapPrev.end() && itr->second.size() > 1;
}

FusionSummary EvaluateFusionSummary(const DAG_Model &dag_tasks,
                                    const VariableOD &variable_od,
                                    bool exclude_sink_tasks) {
  FusionSummary summary;
  if (variable_od.size() == 0) return summary;

  TaskSetInfoDerived tasks_info(dag_tasks.GetTaskSet());
  Schedule schedule_actual = VariableMart2Schedule(tasks_info, variable_od);
  std::unordered_set<int> sink_tasks;
  if (exclude_sink_tasks) {
    auto sinks = dag_tasks.FindSinkTaskIds();
    sink_tasks.insert(sinks.begin(), sinks.end());
  }

  std::vector<double> values;
  for (const auto &task : dag_tasks.GetTaskSet()) {
    int task_id = task.id;
    if (exclude_sink_tasks && sink_tasks.count(task_id)) continue;
    if (!IsFusionTask(dag_tasks, task_id)) continue;

    auto prefixes = PrefixChainsEndingAtTask(dag_tasks, task_id);
    if (prefixes.size() < 2) continue;

    ChainsPermutation chains_perm = GetChainsPermFromVariable(
        dag_tasks, tasks_info, prefixes, ObjGlobalTimeDisparity::type_trait,
        schedule_actual);
    values.push_back(ObjGlobalTimeDisparity::Obj(
        dag_tasks, tasks_info, chains_perm, variable_od, prefixes));
  }

  summary.task_count = static_cast<int>(values.size());
  if (values.empty()) return summary;

  auto minmax = std::minmax_element(values.begin(), values.end());
  summary.min_value = *minmax.first;
  summary.max_value = *minmax.second;
  summary.avg_value =
      std::accumulate(values.begin(), values.end(), 0.0) / values.size();
  return summary;
}

void PrintFusionSummary(const std::string &prefix,
                        const FusionSummary &summary) {
  std::cout << " " << prefix << "_count=" << summary.task_count
            << " " << prefix << "_min=" << summary.min_value
            << " " << prefix << "_avg=" << summary.avg_value
            << " " << prefix << "_max=" << summary.max_value;
}

void PrintVariableOD(const DAG_Model &dag_tasks, const VariableOD &variable_od) {
  if (variable_od.size() == 0) {
    std::cout << " variable_od=none";
    return;
  }
  std::vector<int> task_ids;
  for (const auto &task : dag_tasks.GetTaskSet()) task_ids.push_back(task.id);
  std::sort(task_ids.begin(), task_ids.end());

  std::cout << " variable_od=";
  bool first = true;
  for (int task_id : task_ids) {
    if (!first) std::cout << ",";
    first = false;
    const auto &od = variable_od.at(task_id);
    std::cout << task_id << ":" << od.offset << ":" << od.deadline;
  }
}

void PrintChainPermutation(const ChainsPermutation &chains_perm) {
  if (chains_perm.size() == 0) {
    std::cout << " chain_perm=none";
    return;
  }

  std::vector<Edge> edges = chains_perm.GetEdges();
  std::sort(edges.begin(), edges.end(), [](const Edge &lhs, const Edge &rhs) {
    if (lhs.from_id != rhs.from_id) return lhs.from_id < rhs.from_id;
    return lhs.to_id < rhs.to_id;
  });

  std::cout << " chain_perm=";
  bool first_edge = true;
  for (const Edge &edge : edges) {
    if (!first_edge) std::cout << ";";
    first_edge = false;
    std::cout << edge.from_id << ">" << edge.to_id << ":";

    const auto &perm = *chains_perm[edge];
    std::vector<std::pair<JobCEC, JobCEC>> matches;
    matches.reserve(perm.job_matches_.size());
    for (const auto &match : perm.job_matches_) matches.push_back(match);
    std::sort(matches.begin(), matches.end(),
              [](const auto &lhs, const auto &rhs) {
                if (lhs.first.taskId != rhs.first.taskId)
                  return lhs.first.taskId < rhs.first.taskId;
                if (lhs.first.jobId != rhs.first.jobId)
                  return lhs.first.jobId < rhs.first.jobId;
                if (lhs.second.taskId != rhs.second.taskId)
                  return lhs.second.taskId < rhs.second.taskId;
                return lhs.second.jobId < rhs.second.jobId;
              });

    bool first_match = true;
    for (const auto &[reader_job, writer_job] : matches) {
      if (!first_match) std::cout << ",";
      first_match = false;
      std::cout << reader_job.jobId << ">" << writer_job.jobId;
    }
  }
}

}  // namespace

int main(int argc, char **argv) {
  if (argc < 2) {
    std::cerr << "Usage: RunFLETGlobalTD.run <csv_path> [bf|wskip|std] "
                 "[priority] [chain_num] [time_limit_sec] [cplex_threads] "
                 "[sink_da_bound] [fixed_wcrt_file]\n";
    return 2;
  }

  const std::string csv_path = argv[1];
  const std::string method = argc >= 3 ? argv[2] : "wskip";
  const std::string priority = argc >= 4 ? argv[3] : GlobalVariablesDAGOpt::priorityMode;
  const int chain_num = argc >= 5 ? std::stoi(argv[4]) : GlobalVariablesDAGOpt::CHAIN_NUMBER;
  if (argc >= 6) {
    GlobalVariablesDAGOpt::TIME_LIMIT = std::stoi(argv[5]);
  }
  if (argc >= 7) {
    GlobalVariablesDAGOpt::CPLEX_THREADS = std::stoi(argv[6]);
  }
  if (argc >= 8) {
    GlobalVariablesDAGOpt::GLOBAL_TD_DATA_AGE_BOUND = std::stod(argv[7]);
  }

  DAG_Model dag_tasks = ReadDAG_Tasks(csv_path, priority, chain_num);
  if (argc >= 9) {
    try { LoadFixedWCRT(dag_tasks, argv[8]); }
    catch (const std::exception &err) {
      std::cerr << err.what() << "\n";
      return 2;
    }
  }
  ScheduleResult res;
  if (method == "bf") {
    res = PerformTOM_OPT_BF<ObjGlobalTimeDisparity>(dag_tasks);
  } else if (method == "std") {
    res = PerformStandardLETAnalysis<ObjGlobalTimeDisparity>(dag_tasks);
  } else if (method == "wskip") {
    res = PerformTOM_OPT_EnumW_Skip<ObjGlobalTimeDisparity>(dag_tasks);
  } else {
    std::cerr << "Unknown method: " << method << "\n";
    return 2;
  }

  if (!dag_tasks.fixed_wcrt_.empty())
    res.schedulable_ = res.schedulable_ && FixedWCRTResultValid(dag_tasks, res.variable_opt_);

  FusionSummary fusion_summary =
      EvaluateFusionSummary(dag_tasks, res.variable_opt_, false);
  FusionSummary inner_fusion_summary =
      EvaluateFusionSummary(dag_tasks, res.variable_opt_, true);

  std::cout << "FLET_GLOBAL_TD_RESULT"
            << " method=" << method
            << " schedulable=" << (res.schedulable_ ? 1 : 0)
            << " obj=" << res.obj_
            << " jitter=" << res.jitter_
            << " time_sec=" << res.timeTaken_
            << " threads=" << GlobalVariablesDAGOpt::CPLEX_THREADS
            << " sink_da_bound="
            << GlobalVariablesDAGOpt::GLOBAL_TD_DATA_AGE_BOUND;
  PrintFusionSummary("fusion", fusion_summary);
  PrintFusionSummary("inner_fusion", inner_fusion_summary);
  PrintVariableOD(dag_tasks, res.variable_opt_);
  PrintChainPermutation(res.chain_opt_);
  std::cout << "\n";
  return res.schedulable_ ? 0 : 1;
}
