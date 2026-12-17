// Mobility fed by live positions (spec section 4, item 4): the mirror's drone positions and hdsim's attacker
// position arrive through the gateway's `positions` message. Between fixes the node moves on at the velocity
// of its last two fixes (dead reckoning), for at most maxExtrapolation, then holds; a fix always wins over the
// extrapolation. The radio medium reads the position at every transmission, so path loss follows the swarm.
#ifndef TWIN_LIVEPOSITIONMOBILITY_H
#define TWIN_LIVEPOSITIONMOBILITY_H

#include "inet/mobility/base/MovingMobilityBase.h"

namespace twin {

class LivePositionMobility : public inet::MovingMobilityBase
{
  protected:
    inet::Coord fixPosition;
    inet::Coord fixVelocity;
    omnetpp::simtime_t fixTime = -1;
    omnetpp::simtime_t maxExtrapolation;
    omnetpp::simtime_t maxVelocityGap;
    long numFixes = 0;

    virtual void initialize(int stage) override;
    virtual void setInitialPosition() override;
    virtual void move() override;

  public:
    /** A new fix at the current simulation time (local metres, z up). */
    void setFix(const inet::Coord& p);
    omnetpp::simtime_t getFixTime() const { return fixTime; }
    long getNumFixes() const { return numFixes; }
};

}  // namespace twin

#endif
