#pragma once
#include <fstream>
#include <iomanip>
#include <set>
#include <stdexcept>
#include "sources/Optimization/TaskSetPermutation.h"

namespace DAG_SPACE {
// Opt-in sidecar: header/count, then id T C processor priority L, in CSV ticks.
inline void LoadFixedWCRT(DAG_Model &dag, const std::string &path) {
  std::ifstream in(path);
  std::string magic;
  size_t count = 0;
  if (!(in >> magic >> count) || magic != "FIXED_WCRT_V1" ||
      count != dag.tasks.size())
    throw std::invalid_argument("Invalid fixed WCRT header/count");
  std::vector<int> bounds(count, 0);
  std::set<std::pair<int, int>> priorities;
  for (size_t row = 0; row < count; ++row) {
    int id, period, cpu, core, priority, bound;
    if (!(in >> id >> period >> cpu >> core >> priority >> bound) ||
        id < 0 || static_cast<size_t>(id) >= count || bounds[id] != 0)
      throw std::invalid_argument("Invalid/duplicate fixed WCRT task id");
    auto &task = dag.tasks.at(dag.task_id2position_.at(id));
    if (period != task.period || cpu != task.executionTime ||
        core != task.processorId || bound < cpu || bound <= 0 ||
        bound > task.deadline || !priorities.insert({core, priority}).second)
      throw std::invalid_argument("Fixed WCRT deployment/bound mismatch");
    task.priorityType_ = "assigned";
    task.priority_ = priority;
    bounds[id] = bound;
  }
  std::string extra;
  if (in >> extra) throw std::invalid_argument("Extra fixed WCRT rows");
  dag.fixed_wcrt_ = bounds;
  dag.processor2taskset_.clear();
  dag.task_id2task_index_within_processor_.clear();
  dag.CategorizeTaskSet();
  std::cout << "FIXED_WCRT_INPUT bounds=";
  for (size_t id = 0; id < count; ++id)
    std::cout << (id ? "," : "") << id << ":" << bounds[id];
  std::cout << " priorities=";
  for (size_t id = 0; id < count; ++id)
    std::cout << (id ? "," : "") << id << ":" << dag.GetTask(id).priority();
  std::cout << "\n";
  // Integer tick assignments must survive printing (default precision is six).
  std::cout << std::setprecision(17);
}

inline bool FixedWCRTResultValid(const DAG_Model &dag, const VariableOD &od) {
  return ExamSchedulabilityVariable(od, dag, TaskSetInfoDerived(dag.GetTaskSet()));
}
}  // namespace DAG_SPACE
