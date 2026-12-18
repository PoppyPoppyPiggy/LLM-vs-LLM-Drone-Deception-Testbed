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
#include "LagHistogram.h"

namespace twin {

class TwinRealTimeScheduler : public inet::RealTimeScheduler
{
  protected:
    static constexpr int64_t POLL_INTERVAL_NS = 1000000;   // 1 ms
    static constexpr int MAX_ROUNDS = 64;
    int64_t lastPollNs = 0;
    uint64_t behindPolls = 0;
    uint64_t behindReads = 0;
    LagHistogram lags;                                       // lateness of every event since the last reset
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

    /** Forget the lag measured so far (the gateway calls it on each new connection: an episode starts with its
     *  client's connection; start-up and earlier episodes are not part of it). */
    void resetLag() { lags.reset(); }
    void setLagBoundMs(double ms) { lags.setBound((int64_t)(ms * 1e6)); }
    /** p99 of event lateness over every event since the last reset (the whole episode), in ms; 0 before any. */
    double lagP99Ms() const { return lags.quantileNs(0.99) / 1e6; }
    double lagMaxMs() const { return lags.maxLagNs() / 1e6; }
    uint64_t lagCount() const { return lags.count(); }
    uint64_t lagOverBound() const { return lags.countOverBound(); }
    uint64_t eventCount() const { return events; }
};

}  // namespace twin

#endif
