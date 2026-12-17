#include "LivePositionMobility.h"

namespace twin {

using namespace omnetpp;
using namespace inet;

Define_Module(LivePositionMobility);

void LivePositionMobility::initialize(int stage)
{
    MovingMobilityBase::initialize(stage);
    if (stage == INITSTAGE_LOCAL) {
        maxExtrapolation = par("maxExtrapolation");
        maxVelocityGap = par("maxVelocityGap");
        stationary = false;
        nextChange = -1;
    }
}

void LivePositionMobility::setInitialPosition()
{
    lastPosition = Coord(par("initialX").doubleValue(), par("initialY").doubleValue(), par("initialZ").doubleValue());
    fixPosition = lastPosition;
    fixVelocity = Coord::ZERO;
    lastVelocity = Coord::ZERO;
}

void LivePositionMobility::move()
{
    if (fixTime < 0) {
        lastVelocity = Coord::ZERO;
        return;
    }
    simtime_t dt = simTime() - fixTime;
    if (dt <= maxExtrapolation) {
        lastPosition = fixPosition + fixVelocity * dt.dbl();
        lastVelocity = fixVelocity;
    }
    else {
        lastPosition = fixPosition + fixVelocity * maxExtrapolation.dbl();
        lastVelocity = Coord::ZERO;
    }
}

void LivePositionMobility::setFix(const Coord& p)
{
    Enter_Method("setFix");
    simtime_t now = simTime();
    if (fixTime >= 0 && now > fixTime && now - fixTime <= maxVelocityGap)
        fixVelocity = (p - fixPosition) / (now - fixTime).dbl();
    else
        fixVelocity = Coord::ZERO;
    fixPosition = p;
    fixTime = now;
    numFixes++;
    lastPosition = p;
    lastVelocity = fixVelocity;
    lastUpdate = now;
    orient();
    emitMobilityStateChangedSignal();
}

}  // namespace twin
