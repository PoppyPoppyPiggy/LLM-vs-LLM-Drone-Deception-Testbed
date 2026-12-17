// Real-time scheduler for the swarm twin (spec section 5).
//
// INET's RealTimeScheduler reads the TAP devices and the gateway socket only while it waits for the next event.
// When the simulation falls behind the wall clock it never waits, so frames pile up in the kernel's TAP queues
// (measured on this PC in the earlier OMNeT++ twin, 2026-11-10: 10 of about 200 container frames were read).
// This scheduler drains every readable descriptor at most once per millisecond while behind (the pattern proven in
// Digital_tiwn_by_omnet's DtRealTimeScheduler), and it measures how late each event fires, which the gateway
// reports as the twin's real-time lag (health: p99 must stay under the bound the spec fixes, 5 ms).
#ifndef TWIN_TWINREALTIMESCHEDULER_H
#define TWIN_TWINREALTIMESCHEDULER_H

#include <vector>

#include "inet/common/scheduler/RealTimeScheduler.h"

namespace twin {

class TwinRealTimeScheduler : public inet::RealTimeScheduler
{
  protected:
    static constexpr int64_t POLL_INTERVAL_NS = 1000000;   // 1 ms
    static constexpr int MAX_ROUNDS = 64;
    static constexpr size_t LAG_WINDOW = 8192;               // most recent events kept for the lag percentile

    int64_t lastPollNs = 0;
    uint64_t behindPolls = 0;
    uint64_t behindReads = 0;
    std::vector<int64_t> lags;                               // ring buffer of lateness in ns (0 when on time)
    size_t lagNext = 0;
    int64_t lagMax = 0;
    uint64_t events = 0;

    void drain();
    void recordLag(omnetpp::cEvent *event);
    /** Unlike INET's, never returns before targetTime unless input arrived: INET's returns early when select()
     *  wakes on a descriptor whose callback reads nothing, and the event then runs ahead of the wall clock (the
     *  next advanceSimTime() would move the clock backwards). */
    virtual int receiveUntil(int64_t targetTime) override;

  public:
    virtual void startRun() override;
    virtual omnetpp::cEvent *takeNextEvent() override;
    virtual void endRun() override;

    /** Forget the lag measured so far (the gateway calls it when hdsim connects: start-up is not an episode). */
    void resetLag() { lags.assign(LAG_WINDOW, -1); lagNext = 0; lagMax = 0; }
    /** p99 of event lateness over the last LAG_WINDOW events, in ms (0 before any event). */
    double lagP99Ms() const;
    double lagMaxMs() const { return lagMax / 1e6; }
    uint64_t eventCount() const { return events; }
};

}  // namespace twin

#endif
