#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace kdb {

// Adapted from runtime_cost/benchmark.cpp:37-45, 55-70. See README.md.
// Inputs use the same unit, positive periods, D=T and zero phases.
// The read instant and job arithmetic must fit in signed long long.
inline long long producer_job(long long reader_job, long long reader_T,
                              long long producer_T, long long read_offset) {
    const long long read = reader_job * reader_T + read_offset;
    // A publication at read is visible. C++ division truncates toward zero.
    return read / producer_T - (read % producer_T < 0) - 1;
}

// The caller owns the slot lifetime and synchronizes non-overlapping buffers.
inline void copy_payload(std::uint8_t* dst, const std::uint8_t* src, std::size_t count) {
    if (count != 0) {
        std::memcpy(dst, src, count);
    }
}

}  // namespace kdb
