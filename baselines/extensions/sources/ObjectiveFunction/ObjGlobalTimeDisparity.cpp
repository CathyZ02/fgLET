#include "sources/ObjectiveFunction/ObjGlobalTimeDisparity.h"

#include <algorithm>
#include <limits>

namespace DAG_SPACE {

const std::string ObjGlobalTimeDisparity::type_trait("GlobalTimeDisparity");

namespace {

std::unordered_map<int, std::vector<std::vector<int>>> GroupChainsBySink(
    const std::vector<std::vector<int>> &chains_to_analyze) {
  std::unordered_map<int, std::vector<std::vector<int>>> chains_by_sink;
  for (const auto &chain : chains_to_analyze) {
    if (chain.empty()) continue;
    chains_by_sink[chain.back()].push_back(chain);
  }
  return chains_by_sink;
}

double DiffOfValues(const std::vector<double> &values) {
  if (values.size() < 2) return 0;
  auto [min_it, max_it] = std::minmax_element(values.begin(), values.end());
  return *max_it - *min_it;
}

}  // namespace

std::vector<double> ObjGlobalTimeDisparity::ObjAllSinkInstances(
    const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
    const ChainsPermutation &chains_perm, const VariableOD &variable_od,
    const std::vector<std::vector<int>> &chains_to_analyze) {
  std::vector<double> all_instances;
  auto chains_by_sink = GroupChainsBySink(chains_to_analyze);
  for (const auto &[sink_task_id, chains] : chains_by_sink) {
    int job_count = tasks_info.hyper_period /
                    tasks_info.GetTask(sink_task_id).period;
    all_instances.reserve(all_instances.size() + job_count);
    for (int job_id = 0; job_id < job_count; job_id++) {
      JobCEC sink_job(sink_task_id, job_id);
      std::vector<double> source_write_times;
      source_write_times.reserve(chains.size());
      for (const auto &chain : chains) {
        JobCEC source_job =
            GetLastReadJob(sink_job, chains_perm, chain, tasks_info);
        source_write_times.push_back(
            GetDeadline(source_job, variable_od, tasks_info));
      }
      all_instances.push_back(DiffOfValues(source_write_times));
    }
  }
  return all_instances;
}

std::vector<double> ObjGlobalTimeDisparity::ObjAllSinkInstances(
    const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
    const ChainsPermutation &chains_perm, const Schedule &schedule,
    const std::vector<std::vector<int>> &chains_to_analyze) {
  std::vector<double> all_instances;
  auto chains_by_sink = GroupChainsBySink(chains_to_analyze);
  for (const auto &[sink_task_id, chains] : chains_by_sink) {
    int job_count = tasks_info.hyper_period /
                    tasks_info.GetTask(sink_task_id).period;
    all_instances.reserve(all_instances.size() + job_count);
    for (int job_id = 0; job_id < job_count; job_id++) {
      JobCEC sink_job(sink_task_id, job_id);
      std::vector<double> source_write_times;
      source_write_times.reserve(chains.size());
      for (const auto &chain : chains) {
        JobCEC source_job =
            GetLastReadJob(sink_job, chains_perm, chain, tasks_info);
        source_write_times.push_back(
            GetFinishTime(source_job, schedule, tasks_info));
      }
      all_instances.push_back(DiffOfValues(source_write_times));
    }
  }
  return all_instances;
}

double ObjGlobalTimeDisparity::Obj(
    const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
    const ChainsPermutation &chains_perm, const VariableOD &variable_od,
    const std::vector<std::vector<int>> &chains_to_analyze) {
  auto instances = ObjAllSinkInstances(dag_tasks, tasks_info, chains_perm,
                                       variable_od, chains_to_analyze);
  if (instances.empty()) return 0;
  return *std::max_element(instances.begin(), instances.end());
}

double ObjGlobalTimeDisparity::Obj(
    const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
    const ChainsPermutation &chains_perm, const Schedule &schedule,
    const std::vector<std::vector<int>> &chains_to_analyze) {
  auto instances = ObjAllSinkInstances(dag_tasks, tasks_info, chains_perm,
                                       schedule, chains_to_analyze);
  if (instances.empty()) return 0;
  return *std::max_element(instances.begin(), instances.end());
}

std::vector<double> ObjGlobalTimeDisparity::ObjAllChains(
    const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
    const ChainsPermutation &chains_perm, const VariableOD &variable_od,
    const std::vector<std::vector<int>> &chains_to_analyze) {
  return ObjAllSinkInstances(dag_tasks, tasks_info, chains_perm, variable_od,
                             chains_to_analyze);
}

double ObjGlobalTimeDisparity::Jitter(
    const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
    const ChainsPermutation &chains_perm, const VariableOD &variable_od,
    const std::vector<std::vector<int>> &chains_to_analyze) {
  auto instances = ObjAllSinkInstances(dag_tasks, tasks_info, chains_perm,
                                       variable_od, chains_to_analyze);
  return JitterOfVector(instances);
}

double ObjGlobalTimeDisparity::Jitter(
    const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
    const ChainsPermutation &chains_perm, const Schedule &schedule,
    const std::vector<std::vector<int>> &chains_to_analyze) {
  auto instances = ObjAllSinkInstances(dag_tasks, tasks_info, chains_perm,
                                       schedule, chains_to_analyze);
  return JitterOfVector(instances);
}

}  // namespace DAG_SPACE
