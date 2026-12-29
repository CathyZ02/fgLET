#include <algorithm>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

// Complete the saved Lyr reads in the unchanged cached Joint model.
// The model's producer-selection groups and topologically ordered Boolean
// flow constraints determine all binary values. Then verify every row in
// a second, independent pass before exporting an indexed dense start.
int main(int argc, char** argv) {
    if (argc != 5) return 2;
    try {
        const std::string model = argv[1], known = argv[2], output = argv[3], proof = argv[4];
        std::ifstream in(model);
        std::string marker, section;
        int n = 0, m = 0;
        std::getline(in, marker);
        if (marker != "FGLET_SPARSE_MILP_V1") throw std::runtime_error("Bad model marker");
        in >> section >> n;
        if (section != "vars" || n < 1) throw std::runtime_error("Bad variable section");
        std::vector<double> lo(n), hi(n), x(n, std::numeric_limits<double>::quiet_NaN());
        std::vector<char> kind(n);
        int z = -1;
        for (int i = 0; i < n; ++i) {
            std::string type, name; double objective;
            in >> lo[i] >> hi[i] >> type >> name >> objective;
            if (!in) throw std::runtime_error("Truncated variables");
            kind[i] = type.at(0);
            if (name == "z") z = i;
        }
        if (z < 0) throw std::runtime_error("Missing TD variable");
        int known_count = 0;
        {
            std::ifstream seeds(known); int i; double v;
            while (seeds >> i >> v) {
                if (i < 0 || i >= n || !std::isfinite(v) || v < lo[i]-1e-7 || v > hi[i]+1e-7)
                    throw std::runtime_error("Invalid fixed seed value");
                if (std::isfinite(x[i])) throw std::runtime_error("Duplicate seed index");
                x[i] = lo[i] = hi[i] = v; ++known_count;
            }
            if (!seeds.eof() || !std::isfinite(x[z])) throw std::runtime_error("Bad seed file");
        }
        in >> section >> m;
        if (section != "constraints" || m < 1) throw std::runtime_error("Bad constraint section");
        std::vector<int> ids, group;
        std::vector<double> coefficients;
        int group_count = 0;
        auto close_group = [&]() {
            if (group.empty()) return;
            int ones = 0, free_count = 0, free_index = -1;
            for (int i : group) {
                if (lo[i] == 1 && hi[i] == 1) ++ones;
                else if (lo[i] != hi[i]) { ++free_count; free_index = i; }
            }
            if (ones == 1) {
                for (int i : group) if (lo[i] != hi[i]) lo[i] = hi[i] = 0;
            } else if (ones == 0 && free_count == 1) lo[free_index] = hi[free_index] = 1;
            else throw std::runtime_error("Producer group is not uniquely determined by the saved read offsets");
            group.clear(); ++group_count;
        };
        auto tighten = [&](bool negate, double rhs) {
            long double minimum = 0;
            for (size_t j = 0; j < ids.size(); ++j) {
                const long double a = negate ? -coefficients[j] : coefficients[j];
                minimum += a * (a >= 0 ? lo[ids[j]] : hi[ids[j]]);
            }
            for (size_t j = 0; j < ids.size(); ++j) {
                int i = ids[j];
                if (lo[i] == hi[i]) continue;
                const long double a = negate ? -coefficients[j] : coefficients[j];
                if (a == 0) continue;
                const long double own = a * (a >= 0 ? lo[i] : hi[i]);
                double value = static_cast<double>((rhs - (minimum-own))/a);
                if (kind[i] == 'B' || kind[i] == 'I')
                    value = a > 0 ? std::floor(value+1e-9) : std::ceil(value-1e-9);
                if (a > 0) hi[i] = std::min(hi[i], value);
                else lo[i] = std::max(lo[i], value);
                if (lo[i] > hi[i] + 1e-7)
                    throw std::runtime_error("Seed propagation contradicts variable bounds at index " + std::to_string(i));
            }
        };
        for (int row = 0; row < m; ++row) {
            char sense; double rhs; int nnz;
            in >> sense >> rhs >> nnz;
            ids.resize(nnz); coefficients.resize(nnz);
            for (int j = 0; j < nnz; ++j) {
                in >> ids[j] >> coefficients[j];
                if (!in || ids[j] < 0 || ids[j] >= n) throw std::runtime_error("Bad constraint term");
            }
            bool producer_group = sense == 'E' && rhs == 1 && nnz > 0;
            for (int i : ids) producer_group = producer_group && i < z && kind[i] == 'B';
            bool group_gate = false;
            if (!group.empty() && nnz == 2 && sense == 'L') {
                int i = ids[0], j = ids[1];
                if (kind[i] != 'B') std::swap(i,j);
                group_gate = kind[i]=='B' && kind[j]=='I' && j<z && i>=group.front() && i<=group.back();
            }
            if (!group.empty() && !group_gate) close_group();
            if (producer_group) group = ids;
            if (sense == 'L' || sense == 'E') tighten(false, rhs);
            if (sense == 'G' || sense == 'E') tighten(true, -rhs);
            if (row % 5000000 == 0) std::cerr << "propagating " << row << '/' << m << '\n';
        }
        close_group();
        int binaries = 0, unknown = 0, sink_continuous = 0;
        for (int i = 0; i < n; ++i) {
            if (kind[i] == 'B') {
                ++binaries;
                if (lo[i] != hi[i]) { ++unknown; continue; }
                x[i] = lo[i];
            } else if (!std::isfinite(x[i])) {
                if (kind[i] != 'C' || i < z) throw std::runtime_error("Unexpected unfixed read variable");
                x[i] = sink_continuous++ % 2 == 0 ? hi[i] : lo[i];
            }
        }
        if (unknown) throw std::runtime_error("Unresolved binary variables: " + std::to_string(unknown));
        std::cerr << "complete start; independently verifying cached rows\n";
        in.close(); in.open(model);
        std::getline(in, marker); in >> section >> n;
        int bad_bounds = 0, bad_integer = 0, bad_rows = 0;
        for (int i = 0; i < n; ++i) {
            double lb,ub,obj; std::string type,name;
            in >> lb >> ub >> type >> name >> obj;
            if (!std::isfinite(x[i]) || x[i] < lb-1e-7 || x[i] > ub+1e-7) ++bad_bounds;
            if (kind[i]!='C' && std::fabs(x[i]-std::round(x[i]))>1e-9) ++bad_integer;
        }
        in >> section >> m;
        double worst = 0;
        for (int row = 0; row < m; ++row) {
            char sense; double rhs; int nnz; long double lhs = 0;
            in >> sense >> rhs >> nnz;
            for (int j = 0; j < nnz; ++j) { int i; double a; in >> i >> a; lhs += static_cast<long double>(a)*x[i]; }
            if (!in) throw std::runtime_error("Truncated validation input");
            double v = sense=='L' ? std::max(0.0,static_cast<double>(lhs-rhs)) :
                       sense=='G' ? std::max(0.0,static_cast<double>(rhs-lhs)) : std::fabs(static_cast<double>(lhs-rhs));
            worst = std::max(worst,v); if (v > 1e-7) ++bad_rows;
            if (row % 5000000 == 0) std::cerr << "validating " << row << '/' << m << '\n';
        }
        const bool valid = !bad_bounds && !bad_integer && !bad_rows;
        std::ofstream report(proof);
        report << std::setprecision(17) << "{\"valid\":" << (valid?"true":"false")
               << ",\"variables\":" << n << ",\"constraints\":" << m
               << ",\"fixed_read_and_auxiliary_values\":" << known_count
               << ",\"producer_groups\":" << group_count << ",\"binary_variables\":" << binaries
               << ",\"bound_violations\":" << bad_bounds << ",\"integer_violations\":" << bad_integer
               << ",\"constraint_violations\":" << bad_rows << ",\"max_constraint_violation\":" << worst
               << ",\"seed_td_ms\":" << x[z] << "}\n";
        report.close();
        if (!valid) return 3;
        std::ofstream dense(output,std::ios::binary);
        dense << "FGLET_DENSE_START_V1\n" << n << '\n';
        dense.write(reinterpret_cast<const char*>(x.data()),sizeof(double)*x.size());
        if (!dense) throw std::runtime_error("Failed dense start export");
        return 0;
    } catch (const std::exception& e) { std::cerr << e.what() << '\n'; return 4; }
}
