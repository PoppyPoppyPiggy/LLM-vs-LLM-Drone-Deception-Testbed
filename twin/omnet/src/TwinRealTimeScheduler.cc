#include "TwinRealTimeScheduler.h"

#include <algorithm>
#include <cstdint>
#include <iostream>

namespace twin {

using namespace omnetpp;

Register_Class(TwinRealTimeScheduler);

void TwinRealTimeScheduler::startRun()
{
    inet::RealTimeScheduler::startRun();
    lastPollNs = 0;
    behindPolls = behindReads = 0;
    lags.assign(LAG_WINDOW, -1);
    lagNext = 0;
    lagMax = 0;
    events = 0;
}

void TwinRealTimeScheduler::drain()
{
    behindPolls++;
    for (int i = 0; i < MAX_ROUNDS; i++) {
        // zero-timeout select: only readable descriptors are notified (device fds block on a plain read)
        if (!receiveWithTimeout(0))
            break;
        behindReads++;
    }
}

void TwinRealTimeScheduler::recordLag(cEvent *event)
{
    if (event == nullptr)
        return;
    int64_t target = baseTime + event->getArrivalTime().inUnit(SIMTIME_NS);
    int64_t lag = std::max<int64_t>(0, opp_get_monotonic_clock_nsecs() - target);
    lags[lagNext] = lag;
    lagNext = (lagNext + 1) % LAG_WINDOW;
    lagMax = std::max(lagMax, lag);
    events++;
}

int TwinRealTimeScheduler::receiveUntil(int64_t targetTime)
{
    static const int64_t SLICE_NS = 100000000;    // 100 ms: the UI is polled at least this often
    while (true) {
        int64_t remaining = targetTime - opp_get_monotonic_clock_nsecs();
        if (remaining <= 0)
            return 0;
        if (receiveWithTimeout(std::min(remaining, SLICE_NS)))
            return 1;
        if (getEnvir()->idle())
            return -1;
    }
}

// Replaces INET's, which, when a callback reports input, takes the new first event at once even if its time is
// still ahead of the wall clock. The simulation clock then runs ahead of real time, the next advanceSimTime()
// (min(wall clock, first event)) sets it back, and anything sent then lands before events already executed
// ("Cannot record data with an earlier timestamp"). Here an event runs only once the wall clock has reached it,
// so the simulation clock never passes real time and never goes backwards.
cEvent *TwinRealTimeScheduler::takeNextEvent()
{
    while (true) {
        cEvent *first = sim->getFES()->peekFirst();
        int64_t target = first ? baseTime + first->getArrivalTime().inUnit(SIMTIME_NS) : INT64_MAX;
        int64_t now = opp_get_monotonic_clock_nsecs();
        if (now >= target) {
            if (now - lastPollNs >= POLL_INTERVAL_NS) {   // behind: read what is waiting anyway, at most once per ms
                lastPollNs = now;
                drain();
                if (sim->getFES()->peekFirst() != first)
                    continue;                             // input added an earlier event: look again
            }
            cEvent *event = sim->getFES()->removeFirst();
            recordLag(event);
            return event;
        }
        if (receiveUntil(target) == -1)
            return nullptr;                               // interrupted by the user interface
    }
}

double TwinRealTimeScheduler::lagP99Ms() const
{
    std::vector<int64_t> v;
    v.reserve(LAG_WINDOW);
    for (int64_t x : lags)
        if (x >= 0)
            v.push_back(x);
    if (v.empty())
        return 0;
    size_t k = (size_t)(0.99 * (v.size() - 1));
    std::nth_element(v.begin(), v.begin() + k, v.end());
    return v[k] / 1e6;
}

void TwinRealTimeScheduler::endRun()
{
    std::cout << "TwinRealTimeScheduler: events " << events << ", lag p99 " << lagP99Ms() << " ms, max "
              << lagMaxMs() << " ms; behind-polls " << behindPolls << " (" << behindReads << " with input)"
              << std::endl;
    inet::RealTimeScheduler::endRun();
}

}  // namespace twin
