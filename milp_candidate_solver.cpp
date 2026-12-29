#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <sys/types.h>
#include <unistd.h>
#include <vector>

struct Candidate {
    int value;
    double max_td;
    double avg_td;
};

static std::string shell_quote(const std::string &s) {
    std::string out = "'";
    for (char ch : s) {
        if (ch == '\'') {
            out += "'\\''";
        } else {
            out += ch;
        }
    }
    out += "'";
    return out;
}

static std::string trim_newline(std::string s) {
    while (!s.empty() && (s.back() == '\n' || s.back() == '\r')) {
        s.pop_back();
    }
    return s;
}

static std::string command_output(const std::string &cmd) {
    std::string result;
    FILE *pipe = popen(cmd.c_str(), "r");
    if (!pipe) {
        return result;
    }
    char buffer[256];
    while (fgets(buffer, sizeof(buffer), pipe) != nullptr) {
        result += buffer;
    }
    pclose(pipe);
    return trim_newline(result);
}

static std::string find_solver(int argc, char **argv) {
    if (argc >= 3) {
        return argv[2];
    }
    const char *env_solver = std::getenv("FGLET_MILP_SOLVER");
    if (env_solver != nullptr && std::string(env_solver).size() > 0) {
        return env_solver;
    }
    std::string lp_solve = command_output("command -v lp_solve 2>/dev/null");
    if (!lp_solve.empty()) {
        return lp_solve;
    }
    return command_output("command -v cbc 2>/dev/null");
}

static double objective_score(const Candidate &candidate) {
    return candidate.max_td * 10000.0 + candidate.avg_td;
}

static bool write_lp(const std::filesystem::path &lp_path, const std::vector<Candidate> &candidates) {
    std::ofstream lp(lp_path);
    if (!lp) {
        return false;
    }

    lp << "min:";
    for (size_t i = 0; i < candidates.size(); ++i) {
        double coeff = objective_score(candidates[i]);
        if (i > 0) {
            lp << " +";
        }
        lp << " " << coeff << " y" << i;
    }
    lp << ";\n";

    lp << " choose:";
    for (size_t i = 0; i < candidates.size(); ++i) {
        if (i > 0) {
            lp << " +";
        }
        lp << " y" << i;
    }
    lp << " = 1;\n";

    lp << "bin ";
    for (size_t i = 0; i < candidates.size(); ++i) {
        if (i > 0) {
            lp << ", ";
        }
        lp << "y" << i;
    }
    lp << ";\n";
    return true;
}

static bool parse_solution_index(const std::filesystem::path &sol_path, int &best_index) {
    std::ifstream sol(sol_path);
    if (!sol) {
        return false;
    }

    std::string line;
    while (std::getline(sol, line)) {
        std::stringstream ss(line);
        std::vector<std::string> tokens;
        std::string token;
        while (ss >> token) {
            tokens.push_back(token);
        }
        for (size_t i = 0; i + 1 < tokens.size(); ++i) {
            const std::string &name = tokens[i];
            if (name.size() < 2 || name[0] != 'y') {
                continue;
            }
            bool all_digits = true;
            for (size_t k = 1; k < name.size(); ++k) {
                all_digits = all_digits && std::isdigit(static_cast<unsigned char>(name[k]));
            }
            if (!all_digits) {
                continue;
            }

            char *end = nullptr;
            double value = std::strtod(tokens[i + 1].c_str(), &end);
            if (end == tokens[i + 1].c_str()) {
                continue;
            }
            if (value > 0.5) {
                best_index = std::stoi(name.substr(1));
                return true;
            }
        }
    }
    return false;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        std::cerr << "usage: milp_candidate_solver <input-file> [solver]\n";
        return 2;
    }

    std::ifstream input(argv[1]);
    if (!input) {
        std::cerr << "failed to open input file\n";
        return 2;
    }

    std::string header;
    input >> header;
    if (header != "FGLET_MILP_CANDIDATE_V1") {
        std::cerr << "invalid input header\n";
        return 2;
    }

    size_t count = 0;
    input >> count;
    if (!input || count == 0) {
        std::cerr << "invalid candidate count\n";
        return 2;
    }

    std::vector<Candidate> candidates;
    candidates.reserve(count);
    for (size_t i = 0; i < count; ++i) {
        Candidate candidate{};
        input >> candidate.value >> candidate.max_td >> candidate.avg_td;
        if (!input) {
            std::cerr << "invalid candidate row\n";
            return 2;
        }
        candidates.push_back(candidate);
    }

    std::string solver = find_solver(argc, argv);
    if (solver.empty()) {
        std::cerr << "no MILP solver found\n";
        return 3;
    }

    auto tmp_dir = std::filesystem::temp_directory_path();
    std::string stem = "fglet_milp_" + std::to_string(static_cast<long long>(getpid()));
    auto lp_path = tmp_dir / (stem + ".lp");
    auto sol_path = tmp_dir / (stem + ".sol");

    if (!write_lp(lp_path, candidates)) {
        std::cerr << "failed to write LP file\n";
        return 3;
    }

    std::string solver_name = std::filesystem::path(solver).filename().string();
    std::string cmd;
    if (solver_name.find("lp_solve") != std::string::npos) {
        cmd = shell_quote(solver) + " -S2 " + shell_quote(lp_path.string()) +
              " > " + shell_quote(sol_path.string()) + " 2>/dev/null";
    } else {
        cmd = shell_quote(solver) + " " + shell_quote(lp_path.string()) +
              " solve solu " + shell_quote(sol_path.string()) +
              " >/dev/null 2>&1";
    }
    int rc = std::system(cmd.c_str());
    if (rc != 0) {
        std::filesystem::remove(lp_path);
        std::filesystem::remove(sol_path);
        std::cerr << "solver command failed\n";
        return 3;
    }

    int best_index = -1;
    if (!parse_solution_index(sol_path, best_index) ||
        best_index < 0 ||
        best_index >= static_cast<int>(candidates.size())) {
        std::filesystem::remove(lp_path);
        std::filesystem::remove(sol_path);
        std::cerr << "failed to parse solver solution\n";
        return 3;
    }

    const Candidate &best = candidates[best_index];
    std::cout << "status optimal\n";
    std::cout << "solver " << solver << "\n";
    std::cout << "best_index " << best_index << "\n";
    std::cout << "best_value " << best.value << "\n";
    std::cout << "objective " << objective_score(best) << "\n";

    std::filesystem::remove(lp_path);
    std::filesystem::remove(sol_path);
    return 0;
}
