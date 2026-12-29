#include <ilcplex/ilocplex.h>

#include <chrono>
#include <atomic>
#include <thread>
#include <cstdio>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

ILOSTLBEGIN

static std::string json_escape(const char *value) {
    if (value == nullptr) {
        return "";
    }
    std::string out;
    for (const char *p = value; *p != '\0'; ++p) {
        switch (*p) {
            case '\\': out += "\\\\"; break;
            case '"': out += "\\\""; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default: out += *p; break;
        }
    }
    return out;
}

static const char *algorithm_status_name(IloAlgorithm::Status status) {
    switch (status) {
        case IloAlgorithm::Unknown: return "Unknown";
        case IloAlgorithm::Feasible: return "Feasible";
        case IloAlgorithm::Optimal: return "Optimal";
        case IloAlgorithm::Infeasible: return "Infeasible";
        case IloAlgorithm::Unbounded: return "Unbounded";
        case IloAlgorithm::InfeasibleOrUnbounded: return "InfeasibleOrUnbounded";
        case IloAlgorithm::Error: return "Error";
        case IloAlgorithm::Bounded: return "Bounded";
        default: return "Other";
    }
}

static bool file_has_sparse_marker(const char *path) {
    std::ifstream in(path);
    std::string marker;
    in >> marker;
    return marker == "FGLET_SPARSE_MILP_V1";
}

static void import_sparse_model(
    IloEnv &env,
    IloModel &model,
    const char *path,
    IloNumVarArray &variables,
    IloObjective &model_objective
) {
    std::ifstream in(path);
    if (!in) {
        throw std::runtime_error("failed to open sparse MILP file");
    }

    std::string marker;
    in >> marker;
    if (marker != "FGLET_SPARSE_MILP_V1") {
        throw std::runtime_error("invalid sparse MILP marker");
    }

    std::string section;
    int variable_count = 0;
    in >> section >> variable_count;
    if (section != "vars" || variable_count < 0) {
        throw std::runtime_error("invalid sparse MILP vars section");
    }

    IloExpr objective(env);
    for (int i = 0; i < variable_count; ++i) {
        double lb = 0.0;
        double ub = 0.0;
        double obj = 0.0;
        std::string type;
        std::string name;
        in >> lb >> ub >> type >> name >> obj;
        if (!in) {
            throw std::runtime_error("failed to read sparse MILP variable");
        }

        IloNumVar::Type var_type = ILOFLOAT;
        if (type == "I") {
            var_type = ILOINT;
        } else if (type == "B") {
            var_type = ILOBOOL;
            lb = 0.0;
            ub = 1.0;
        } else if (type != "C") {
            throw std::runtime_error("unknown sparse MILP variable type: " + type);
        }

        IloNumVar var(env, lb, ub, var_type);
        if (name != "-") {
            var.setName(name.c_str());
        }
        variables.add(var);
        if (obj != 0.0) {
            objective += obj * var;
        }
    }
    model_objective = IloMinimize(env, objective);
    model.add(model_objective);
    objective.end();

    int constraint_count = 0;
    in >> section >> constraint_count;
    if (section != "constraints" || constraint_count < 0) {
        throw std::runtime_error("invalid sparse MILP constraints section");
    }

    for (int i = 0; i < constraint_count; ++i) {
        std::string sense;
        double rhs = 0.0;
        int nnz = 0;
        in >> sense >> rhs >> nnz;
        if (!in || nnz < 0) {
            throw std::runtime_error("failed to read sparse MILP constraint header");
        }

        IloExpr expr(env);
        for (int j = 0; j < nnz; ++j) {
            int idx = -1;
            double coef = 0.0;
            in >> idx >> coef;
            if (!in || idx < 0 || idx >= variable_count) {
                expr.end();
                throw std::runtime_error("invalid sparse MILP constraint term");
            }
            if (coef != 0.0) {
                expr += coef * variables[idx];
            }
        }

        if (sense == "L") {
            model.add(expr <= rhs);
        } else if (sense == "G") {
            model.add(expr >= rhs);
        } else if (sense == "E") {
            model.add(expr == rhs);
        } else {
            expr.end();
            throw std::runtime_error("unknown sparse MILP constraint sense: " + sense);
        }
        expr.end();
    }
}

struct MultiObjectiveStage {
    int priority = -1;
    int cplex_status = -1;
    IloAlgorithm::Status status = IloAlgorithm::Unknown;
    double objective = std::numeric_limits<double>::quiet_NaN();
    double best_bound = std::numeric_limits<double>::quiet_NaN();
    double time_sec = std::numeric_limits<double>::quiet_NaN();
    IloInt64 node_count = -1;
};

static void write_json_number(double value) {
    if (std::isfinite(value) && std::fabs(value) < CPX_INFBOUND) std::cout << value;
    else std::cout << "null";
}

static bool time_limit_status(int status) {
    return status == 11 || status == 25 || status == 33 || status == 39 ||
           status == 107 || status == 108 || status == 131 || status == 132;
}

// Replace a weighted linear objective by true lexicographic optimization:
// primary TD z, then the original objective with its z term removed.
static IloNumVar install_td_lex_objective(
    IloEnv &env, IloModel &model, IloObjective &objective,
    const IloNumVarArray &variables
) {
    IloNumVar td;
    for (IloInt i = 0; i < variables.getSize(); ++i) {
        const char *name = variables[i].getName();
        if (name != nullptr && std::string(name) == "z") td = variables[i];
    }
    if (td.getImpl() == nullptr) {
        throw std::runtime_error("--lex-td requires a variable named z");
    }
    if (objective.getSense() != IloObjective::Minimize) {
        throw std::runtime_error("--lex-td requires a minimization model");
    }
    IloExpr original(env);
    original += objective.getExpr();
    IloExpr secondary(env);
    for (IloExpr::LinearIterator it = original.getLinearIterator(); it.ok(); ++it) {
        if (it.getVar().getId() != td.getId()) {
            secondary += it.getCoef() * it.getVar();
        }
    }
    IloNumExprArray objectives(env);
    objectives.add(td);
    objectives.add(secondary);
    IloNumArray weights(env, 2, 1.0, 1.0);
    IloIntArray priorities(env, 2, 2, 1);
    IloNumArray abs_tols(env, 2, 0.0, 0.0);
    IloNumArray rel_tols(env, 2, 0.0, 0.0);
    model.remove(objective);
    objective = IloMinimize(env, IloStaticLex(
        env, objectives, weights, priorities, abs_tols, rel_tols));
    model.add(objective);
    original.end();
    secondary.end();
    return td;
}


// Private experiment extension: asynchronous cooperative cancellation.
class StopWatcher {
    std::atomic<bool> done;
    std::thread thread;
public:
    StopWatcher(IloCplex::Aborter aborter) : done(false) {
        const char *p = std::getenv("FGLET_STOP_FILE");
        if (p && p[0]) {
            std::string path(p);
            thread = std::thread([this, aborter, path]() mutable {
                while (!done.load()) {
                    if (std::ifstream(path).good()) { aborter.abort(); break; }
                    std::this_thread::sleep_for(std::chrono::milliseconds(200));
                }
            });
        }
    }
    void finish() { done.store(true); if (thread.joinable()) thread.join(); }
    ~StopWatcher() { finish(); }
};
static void progress(const char *stage) {
    const char *p = std::getenv("FGLET_SOLVER_STAGE_FILE");
    if (!p) return;
    std::string tmp = std::string(p) + ".tmp";
    { std::ofstream f(tmp); f << stage << "\n"; }
    std::rename(tmp.c_str(), p);
}
int main(int argc, char **argv) {
    if (argc < 4) {
        std::cerr << "usage: cp_milp_cplex_solver <model-file> <timeout-sec> <threads> [--lex-td] [--mip-start <file>]\n";
        return 2;
    }

    const char *model_path = argv[1];
    double timeout_sec = std::atof(argv[2]);
    int threads = std::atoi(argv[3]);
    bool lex_td = false;
    const char *mip_start_path = nullptr;
    const char *dense_start_path = nullptr;
    for (int i = 4; i < argc; ++i) {
        if (std::string(argv[i]) == "--lex-td") lex_td = true;
        else if (std::string(argv[i]) == "--mip-start" && i + 1 < argc) {
            mip_start_path = argv[++i];
        } else if (std::string(argv[i]) == "--dense-start" && i + 1 < argc) {
            dense_start_path = argv[++i];
        } else {
            std::cerr << "unknown argument: " << argv[i] << "\n";
            return 2;
        }
    }

    IloEnv env;
    try {
        IloModel model(env);
        IloObjective objective(env);
        IloNumVarArray variables(env);
        IloRangeArray ranges(env);

        IloCplex cplex(env);
        IloCplex::Aborter aborter(env);
        cplex.use(aborter);
        StopWatcher watcher(aborter);
        progress("importing-model");
        // Route optional diagnostics away from the machine-readable JSON stdout.
        std::ofstream log_file;
        const char *log_path = std::getenv("FGLET_CPLEX_LOG_PATH");
        if (log_path != nullptr && log_path[0] != '\0') {
            log_file.open(log_path);
            if (!log_file) {
                throw std::runtime_error("failed to open FGLET_CPLEX_LOG_PATH");
            }
            cplex.setOut(log_file);
            cplex.setWarning(log_file);
            cplex.setParam(IloCplex::Param::MultiObjective::Display, 2);
            cplex.setParam(IloCplex::Param::MIP::Display, 2);
        } else {
            cplex.setOut(env.getNullStream());
            cplex.setWarning(env.getNullStream());
        }
        if (file_has_sparse_marker(model_path)) {
            import_sparse_model(env, model, model_path, variables, objective);
        } else {
            cplex.importModel(model, model_path, objective, variables, ranges);
        }
        IloNumVar td_variable;
        if (lex_td) td_variable = install_td_lex_objective(env, model, objective, variables);
        cplex.extract(model);
        if (timeout_sec > 0) cplex.setParam(IloCplex::Param::TimeLimit, timeout_sec);
        cplex.setParam(IloCplex::Param::Threads, threads);
        int mip_start_count = 0;
        if (mip_start_path != nullptr) {
            cplex.readMIPStarts(mip_start_path);
            mip_start_count = cplex.getNMIPStarts();
        }

        if (dense_start_path != nullptr) {
            progress("loading-verified-lyr-start");
            std::ifstream dense(dense_start_path, std::ios::binary);
            std::string marker, size_text;
            std::getline(dense, marker); std::getline(dense, size_text);
            if (marker != "FGLET_DENSE_START_V1" || std::stoll(size_text) != variables.getSize())
                throw std::runtime_error("Dense MIP start identity mismatch");
            std::vector<double> values(variables.getSize());
            dense.read(reinterpret_cast<char*>(values.data()), sizeof(double)*values.size());
            if (!dense || dense.peek() != std::char_traits<char>::eof())
                throw std::runtime_error("Truncated or oversized dense MIP start");
            IloNumArray start_values(env, variables.getSize());
            for (IloInt i=0; i<variables.getSize(); ++i) {
                if (!std::isfinite(values[i])) throw std::runtime_error("Nonfinite MIP start value");
                start_values[i] = values[i];
            }
            cplex.addMIPStart(variables, start_values, IloCplex::MIPStartCheckFeas);
            mip_start_count = cplex.getNMIPStarts();
            start_values.end();
        }
        const auto solve_start = std::chrono::steady_clock::now();
        progress("optimizing");
        bool solved = cplex.solve();
        watcher.finish();
        progress("exporting-solution");
        const double solve_time_sec = std::chrono::duration<double>(
            std::chrono::steady_clock::now() - solve_start).count();
        IloAlgorithm::Status status = cplex.getStatus();
        solved = solved || status == IloAlgorithm::Feasible || status == IloAlgorithm::Optimal;
        const char *prefix = std::getenv("FGLET_SOLUTION_PREFIX");
        if (solved && prefix) {
            cplex.writeSolution((std::string(prefix) + ".sol").c_str());
            try { cplex.writeMIPStarts((std::string(prefix) + ".mst").c_str()); } catch (IloException &) {}
        }
        int cplex_status = cplex.getCplexStatus();
        // An interrupted solve may have a bound but no incumbent. Optional
        // queries must not turn a usable solver result into an exception.
        double best_bound = std::numeric_limits<double>::quiet_NaN();
        double relative_mip_gap = std::numeric_limits<double>::quiet_NaN();
        IloInt64 node_count = -1;
        std::vector<MultiObjectiveStage> stages;
        bool timed_out = time_limit_status(cplex_status);
        if (lex_td) {
            const int count = cplex.getMultiObjNsolves();
            node_count = 0;
            for (int i = 0; i < count; ++i) {
                MultiObjectiveStage stage;
                try { stage.priority = cplex.getMultiObjInfo(IloCplex::MultiObjPriority, i); } catch (IloException &) {}
                try { stage.status = cplex.getMultiObjSubStatus(i); } catch (IloException &) {}
                try { stage.cplex_status = cplex.getMultiObjSubCplexStatus(i); } catch (IloException &) {}
                try { stage.objective = cplex.getMultiObjInfo(IloCplex::MultiObjObjValue, i); } catch (IloException &) {}
                try { stage.best_bound = cplex.getMultiObjInfo(IloCplex::MultiObjBestObjValue, i); } catch (IloException &) {}
                try { stage.time_sec = cplex.getMultiObjInfo(IloCplex::MultiObjTime, i); } catch (IloException &) {}
                try { stage.node_count = cplex.getMultiObjInfo(IloCplex::MultiObjNnodes, i); } catch (IloException &) {}
                if (stage.status != IloAlgorithm::Feasible && stage.status != IloAlgorithm::Optimal) {
                    stage.objective = std::numeric_limits<double>::quiet_NaN();
                }
                if (stage.status == IloAlgorithm::Infeasible ||
                    stage.status == IloAlgorithm::Unbounded ||
                    stage.status == IloAlgorithm::InfeasibleOrUnbounded ||
                    std::fabs(stage.best_bound) >= CPX_INFBOUND) {
                    stage.best_bound = std::numeric_limits<double>::quiet_NaN();
                }
                if (stage.node_count >= 0) node_count += stage.node_count;
                timed_out = timed_out || time_limit_status(stage.cplex_status);
                stages.push_back(stage);
            }
            // The global limit can stop multi-objective optimization before a
            // subproblem starts, so there may be no subproblem timeout status.
            if (cplex_status == IloCplex::MultiObjStopped &&
                timeout_sec > 0 && solve_time_sec + 1e-6 >= timeout_sec) timed_out = true;
            if (!stages.empty()) {
                best_bound = stages[0].best_bound;
                if (std::isfinite(best_bound) && std::isfinite(stages[0].objective)) {
                    relative_mip_gap = std::fabs(stages[0].objective - best_bound) /
                        (1e-10 + std::fabs(stages[0].objective));
                }
            }
        } else if (cplex.isMIP()) {
            try { best_bound = cplex.getBestObjValue(); } catch (IloException &) {}
            if (solved) {
                try { relative_mip_gap = cplex.getMIPRelativeGap(); } catch (IloException &) {}
            }
            try { node_count = cplex.getNnodes64(); } catch (IloException &) {}
        } else {
            if (solved && status == IloAlgorithm::Optimal) best_bound = cplex.getObjValue();
            node_count = 0;
        }
        if (log_file.is_open()) {
            log_file.flush();
        }

        std::cout << std::setprecision(17);
        std::cout << "{";
        std::cout << "\"solver\":\"cplex_cpp\",";
        const char *stop_file = std::getenv("FGLET_STOP_FILE");
        std::cout << "\"user_stop_requested\":" <<
            ((stop_file && std::ifstream(stop_file).good()) ? "true" : "false") << ",";
        std::cout << "\"solved\":" << (solved ? "true" : "false") << ",";
        std::cout << "\"status\":\"" << algorithm_status_name(status) << "\",";
        std::cout << "\"cplex_status\":" << cplex_status << ",";
        std::cout << "\"threads\":" << threads << ",";
        std::cout << "\"timeout_sec\":" << timeout_sec;
        std::cout << ",\"solve_time_sec\":" << solve_time_sec;
        std::cout << ",\"timed_out\":" << (timed_out ? "true" : "false");
        std::cout << ",\"best_bound\":";
        write_json_number(best_bound);
        std::cout << ",\"relative_mip_gap\":";
        write_json_number(relative_mip_gap);
        std::cout << ",\"node_count\":";
        if (node_count >= 0) std::cout << node_count;
        else std::cout << "null";
        if (log_file.is_open()) {
            std::cout << ",\"log_path\":\"" << json_escape(log_path) << "\"";
        }

        if (mip_start_path != nullptr || dense_start_path != nullptr) {
            std::cout << ",\"mip_start_path\":\"" << json_escape(mip_start_path ? mip_start_path : dense_start_path) << "\"";
            std::cout << ",\"mip_start_count\":" << mip_start_count;
        }
        if (lex_td) {
            std::cout << ",\"objective_mode\":\"lexicographic_td\"";
            std::cout << ",\"multi_objective_stages\":[";
            for (size_t i = 0; i < stages.size(); ++i) {
                const MultiObjectiveStage &stage = stages[i];
                if (i != 0) std::cout << ",";
                std::cout << "{\"priority\":" << stage.priority;
                std::cout << ",\"status\":\"" << algorithm_status_name(stage.status) << "\"";
                std::cout << ",\"cplex_status\":" << stage.cplex_status;
                std::cout << ",\"objective\":"; write_json_number(stage.objective);
                std::cout << ",\"best_bound\":"; write_json_number(stage.best_bound);
                std::cout << ",\"time_sec\":"; write_json_number(stage.time_sec);
                std::cout << ",\"node_count\":";
                if (stage.node_count >= 0) std::cout << stage.node_count;
                else std::cout << "null";
                std::cout << "}";
            }
            std::cout << "]";
        }
        if (solved) {
            std::cout << ",\"objective\":" <<
                (lex_td ? cplex.getValue(td_variable) : cplex.getObjValue());
            std::cout << ",\"values\":{";
            bool first = true;
            for (IloInt i = 0; i < variables.getSize(); ++i) {
                const char *name = variables[i].getName();
                if (name == nullptr || name[0] == '\0') {
                    continue;
                }
                if (!first) {
                    std::cout << ",";
                }
                first = false;
                double value = cplex.getValue(variables[i]);
                if (std::fabs(value) < 1e-9) {
                    value = 0.0;
                }
                std::cout << "\"" << json_escape(name) << "\":" << value;
            }
            std::cout << "}";
        }
        std::cout << "}\n";
        env.end();
        return solved ? 0 : 1;
    } catch (IloException &exc) {
        std::cerr << "CPLEX exception: " << exc << "\n";
        env.end();
        return 3;
    } catch (std::exception &exc) {
        std::cerr << "std exception: " << exc.what() << "\n";
        env.end();
        return 3;
    } catch (...) {
        std::cerr << "unknown exception\n";
        env.end();
        return 3;
    }
}
