#include <ilcplex/ilocplex.h>

#include <chrono>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string>

ILOSTLBEGIN

static std::string json_escape(const char *value) {
    if (value == nullptr) return "";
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

static const char *status_name(IloAlgorithm::Status status) {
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

static void import_sparse_model(
    IloEnv &env,
    IloModel &model,
    const char *path,
    IloNumVarArray &variables
) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("failed to open sparse MILP file");

    std::string marker;
    in >> marker;
    if (marker != "FGLET_SPARSE_MILP_V1") {
        throw std::runtime_error("invalid sparse MILP marker");
    }

    std::string section;
    int variable_count = 0;
    in >> section >> variable_count;
    if (section != "vars" || variable_count < 0) {
        throw std::runtime_error("invalid vars section");
    }

    IloExpr objective(env);
    for (int i = 0; i < variable_count; ++i) {
        double lb = 0.0;
        double ub = 0.0;
        double obj = 0.0;
        std::string type;
        std::string name;
        in >> lb >> ub >> type >> name >> obj;
        if (!in) throw std::runtime_error("failed to read variable");

        IloNumVar::Type variable_type = ILOFLOAT;
        if (type == "I") variable_type = ILOINT;
        else if (type == "B") {
            variable_type = ILOBOOL;
            lb = 0.0;
            ub = 1.0;
        } else if (type != "C") {
            throw std::runtime_error("unknown variable type: " + type);
        }

        IloNumVar variable(env, lb, ub, variable_type);
        if (name != "-") variable.setName(name.c_str());
        variables.add(variable);
        if (obj != 0.0) objective += obj * variable;
    }
    model.add(IloMinimize(env, objective));
    objective.end();

    int constraint_count = 0;
    in >> section >> constraint_count;
    if (section != "constraints" || constraint_count < 0) {
        throw std::runtime_error("invalid constraints section");
    }

    for (int i = 0; i < constraint_count; ++i) {
        std::string sense;
        double rhs = 0.0;
        int nonzeros = 0;
        in >> sense >> rhs >> nonzeros;
        if (!in || nonzeros < 0) {
            throw std::runtime_error("failed to read constraint header");
        }
        IloExpr expression(env);
        for (int j = 0; j < nonzeros; ++j) {
            int index = -1;
            double coefficient = 0.0;
            in >> index >> coefficient;
            if (!in || index < 0 || index >= variable_count) {
                expression.end();
                throw std::runtime_error("invalid constraint term");
            }
            if (coefficient != 0.0) expression += coefficient * variables[index];
        }
        if (sense == "L") model.add(expression <= rhs);
        else if (sense == "G") model.add(expression >= rhs);
        else if (sense == "E") model.add(expression == rhs);
        else {
            expression.end();
            throw std::runtime_error("unknown constraint sense: " + sense);
        }
        expression.end();
    }
}

int main(int argc, char **argv) {
    if (argc < 4) {
        std::cerr << "usage: jsa_p02_cplex_solver <model-file> <timeout-sec> <threads>\n";
        return 2;
    }

    const char *model_path = argv[1];
    const double timeout_sec = std::atof(argv[2]);
    const int threads = std::atoi(argv[3]);
    IloEnv env;
    try {
        IloModel model(env);
        IloNumVarArray variables(env);
        import_sparse_model(env, model, model_path, variables);

        IloCplex cplex(model);
        cplex.setOut(env.getNullStream());
        cplex.setWarning(env.getNullStream());
        if (timeout_sec > 0.0) {
            cplex.setParam(IloCplex::Param::TimeLimit, timeout_sec);
        }
        cplex.setParam(IloCplex::Param::Threads, threads);

        const auto started = std::chrono::steady_clock::now();
        const bool solved = cplex.solve();
        const double solve_time = std::chrono::duration<double>(
            std::chrono::steady_clock::now() - started
        ).count();
        const IloAlgorithm::Status status = cplex.getStatus();
        const int cplex_status = cplex.getCplexStatus();

        std::cout << std::setprecision(17) << "{";
        std::cout << "\"solver\":\"cplex_cpp_p02\",";
        std::cout << "\"solved\":" << (solved ? "true" : "false") << ",";
        std::cout << "\"status\":\"" << status_name(status) << "\",";
        std::cout << "\"cplex_status\":" << cplex_status << ",";
        std::cout << "\"threads\":" << threads << ",";
        std::cout << "\"timeout_sec\":" << timeout_sec << ",";
        std::cout << "\"solve_time_sec\":" << solve_time;

        if (solved) {
            std::cout << ",\"objective\":" << cplex.getObjValue();
            try {
                std::cout << ",\"best_bound\":" << cplex.getBestObjValue();
                std::cout << ",\"mip_relative_gap\":" << cplex.getMIPRelativeGap();
            } catch (IloException &) {
                // A feasible solution is still usable when bound statistics are unavailable.
            }
            std::cout << ",\"values\":{";
            bool first = true;
            for (IloInt i = 0; i < variables.getSize(); ++i) {
                const char *name = variables[i].getName();
                if (name == nullptr || name[0] == '\0') continue;
                if (!first) std::cout << ",";
                first = false;
                double value = cplex.getValue(variables[i]);
                if (std::fabs(value) < 1e-9) value = 0.0;
                std::cout << "\"" << json_escape(name) << "\":" << value;
            }
            std::cout << "}";
        }
        std::cout << "}\n";
        env.end();
        return solved ? 0 : 1;
    } catch (IloException &exception) {
        std::cerr << "CPLEX exception: " << exception << "\n";
        env.end();
        return 3;
    } catch (std::exception &exception) {
        std::cerr << "std exception: " << exception.what() << "\n";
        env.end();
        return 3;
    }
}
