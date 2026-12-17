// Passive capture at the attacker's radios (spec section 4, item 4): every frame its radios decode, whoever it is
// addressed to, with the received power and, for UDP, the payload bytes (the swarm's real MAVLink included). The
// attacker's telemetry radio is receive-only, so overhearing never transmits.
#ifndef TWIN_SNIFFTAP_H
#define TWIN_SNIFFTAP_H

#include <deque>
#include <string>
#include <vector>

#include "inet/common/INETDefs.h"
#include "inet/common/packet/Packet.h"

namespace twin {

struct SniffedFrame {
    double t = 0;              // simulation seconds
    std::string medium;        // "mesh" or "telemetry"
    std::string src, dst;      // node names when known, else MAC addresses
    double rssiDbm = 0;
    int length = 0;            // MAC frame bytes
    std::string ipSrc, ipDst, proto;
    int sport = -1, dport = -1;
    std::string hex;           // UDP payload, at most maxPayloadBytes
};

class TwinGateway;

class SniffTap : public omnetpp::cSimpleModule, public omnetpp::cListener
{
  protected:
    struct Source { omnetpp::cModule *radio; std::string medium; bool listenOnly; };
    std::vector<Source> sources;
    std::deque<SniffedFrame> frames;
    size_t maxFrames = 50000;
    int maxPayloadBytes = 300;
    long captured = 0, droppedOld = 0, forbiddenTransmissions = 0;
    TwinGateway *gateway = nullptr;

    virtual int numInitStages() const override { return inet::NUM_INIT_STAGES; }
    virtual void initialize(int stage) override;
    virtual void handleMessage(omnetpp::cMessage *msg) override { throw omnetpp::cRuntimeError("no messages"); }
    virtual void receiveSignal(omnetpp::cComponent *source, omnetpp::simsignal_t signal, omnetpp::cObject *obj,
                               omnetpp::cObject *details) override;
    void capture(inet::Packet *packet, const std::string& medium);

  public:
    const std::deque<SniffedFrame>& getFrames() const { return frames; }
    /** Transmissions on a listen-only radio (must stay 0). */
    long getForbiddenTransmissions() const { return forbiddenTransmissions; }
};

}  // namespace twin

#endif
