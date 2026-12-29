#pragma once

#include <unordered_map>

#include "sources/ObjectiveFunction/ObjDataAge.h"

namespace DAG_SPACE {

class ObjGlobalTimeDisparity {
 public:
  static const std::string type_trait;

  static double Obj(const DAG_Model &dag_tasks,
                    const TaskSetInfoDerived &tasks_info,
                    const ChainsPermutation &chains_perm,
                    const VariableOD &variable_od,
                    const std::vector<std::vector<int>> &chains_to_analyze);

  static double Obj(const DAG_Model &dag_tasks,
                    const TaskSetInfoDerived &tasks_info,
                    const ChainsPermutation &chains_perm,
                    const Schedule &schedule,
                    const std::vector<std::vector<int>> &chains_to_analyze);

  static std::vector<double> ObjAllSinkInstances(
      const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
      const ChainsPermutation &chains_perm, const VariableOD &variable_od,
      const std::vector<std::vector<int>> &chains_to_analyze);

  static std::vector<double> ObjAllSinkInstances(
      const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
      const ChainsPermutation &chains_perm, const Schedule &schedule,
      const std::vector<std::vector<int>> &chains_to_analyze);

  static std::vector<double> ObjAllChains(
      const DAG_Model &dag_tasks, const TaskSetInfoDerived &tasks_info,
      const ChainsPermutation &chains_perm, const VariableOD &variable_od,
      const std::vector<std::vector<int>> &chains_to_analyze);

  static double Jitter(const DAG_Model &dag_tasks,
                       const TaskSetInfoDerived &tasks_info,
                       const ChainsPermutation &chains_perm,
                       const VariableOD &variable_od,
                       const std::vector<std::vector<int>> &chains_to_analyze);

  static double Jitter(const DAG_Model &dag_tasks,
                       const TaskSetInfoDerived &tasks_info,
                       const ChainsPermutation &chains_perm,
                       const Schedule &schedule,
                       const std::vector<std::vector<int>> &chains_to_analyze);
};

}  // namespace DAG_SPACE
