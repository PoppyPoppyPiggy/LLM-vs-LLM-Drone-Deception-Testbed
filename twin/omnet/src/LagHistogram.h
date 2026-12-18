// Event lateness over a whole episode (spec section 5: the twin's real-time lag p99 must stay under 5 ms).
// A fixed histogram, 10 us bins up to 100 ms and one overflow bin, so the percentile covers every event since the
// last reset at constant memory and cost; the maximum and the count above the bound are kept exactly.
// Plain C++ (no OMNeT++), so tests/hdsim can compile and check it on its own.
#ifndef TWIN_LAGHISTOGRAM_H
#define TWIN_LAGHISTOGRAM_H

#include <algorithm>
#include <cstdint>
#include <vector>

namespace twin {

class LagHistogram
{
  public:
    static constexpr int64_t BIN_NS = 10000;            // 10 us
    static constexpr size_t BINS = 10000;                // 0 .. 100 ms; lateness beyond goes to the overflow bin

    explicit LagHistogram(int64_t boundNs = 5000000) : boundNs(boundNs), bins(BINS + 1, 0) {}

    void reset()
    {
        std::fill(bins.begin(), bins.end(), 0);
        n = over = 0;
        maxNs = 0;
    }
    void setBound(int64_t ns) { boundNs = ns; }
    int64_t bound() const { return boundNs; }

    void add(int64_t lagNs)
    {
        lagNs = std::max<int64_t>(0, lagNs);
        size_t b = (size_t)std::min<int64_t>(lagNs / BIN_NS, (int64_t)BINS);
        bins[b]++;
        n++;
        if (lagNs > boundNs)
            over++;
        maxNs = std::max(maxNs, lagNs);
    }

    uint64_t count() const { return n; }
    uint64_t countOverBound() const { return over; }
    int64_t maxLagNs() const { return maxNs; }

    /** The q-quantile (0..1) of lateness in ns: the upper edge of the bin holding the event of rank
     *  floor(q * (n - 1)), never above the exact maximum; 0 before any event. */
    int64_t quantileNs(double q) const
    {
        if (n == 0)
            return 0;
        uint64_t rank = (uint64_t)(q * (double)(n - 1));
        uint64_t seen = 0;
        for (size_t b = 0; b < bins.size(); b++) {
            seen += bins[b];
            if (seen > rank)
                return b == BINS ? maxNs : std::min(maxNs, (int64_t)(b + 1) * BIN_NS);
        }
        return maxNs;
    }

  private:
    int64_t boundNs;
    std::vector<uint64_t> bins;
    uint64_t n = 0, over = 0;
    int64_t maxNs = 0;
};

}  // namespace twin

#endif
