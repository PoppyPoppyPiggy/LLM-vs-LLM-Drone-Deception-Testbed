// AODV limited to the mesh subnet.
//
// INET 4.5.4's Aodv hooks every datagram: for any destination that is not local and has no AODV route it starts a
// route discovery (ensureRouteForDatagram), and its forward hook casts every matching route to AODV route data. A
// drone node also carries the telemetry radio and its container's link with static routes, so plain Aodv would
// hijack MAVLink to the GCS into a mesh discovery. TwinAodv hands every datagram whose destination is outside the
// mesh prefix straight back to IP (ACCEPT) and runs unchanged AODV for the mesh.
#ifndef TWIN_TWINAODV_H
#define TWIN_TWINAODV_H

#include "inet/routing/aodv/Aodv.h"

namespace twin {

class TwinAodv : public inet::aodv::Aodv
{
  protected:
    inet::Ipv4Address meshPrefix;
    int meshPrefixLength = 24;

    virtual void initialize(int stage) override;
    bool outsideMesh(inet::Packet *datagram) const;

  public:
    virtual Result datagramPreRoutingHook(inet::Packet *datagram) override;
    virtual Result datagramForwardHook(inet::Packet *datagram) override;
    virtual Result datagramLocalOutHook(inet::Packet *datagram) override;
};

/** Forward hook on every swarm node: nothing that entered from the mesh may leave toward a container or the
 *  telemetry side, and nothing from the mesh subnet may be forwarded off it (spec section 2: attacker probes never
 *  leave INET toward a container). Drops are counted; any drop fails the twin's health. */
class TapGuard : public omnetpp::cSimpleModule, public inet::NetfilterBase::HookBase
{
  protected:
    inet::Ipv4Address meshPrefix;
    int meshPrefixLength = 24;
    std::string meshInterface;
    long drops = 0;

    virtual int numInitStages() const override { return inet::NUM_INIT_STAGES; }
    virtual void initialize(int stage) override;
    virtual void handleMessage(omnetpp::cMessage *msg) override { throw omnetpp::cRuntimeError("no messages"); }

  public:
    long getDrops() const { return drops; }
    virtual Result datagramPreRoutingHook(inet::Packet *datagram) override { return ACCEPT; }
    virtual Result datagramForwardHook(inet::Packet *datagram) override;
    virtual Result datagramPostRoutingHook(inet::Packet *datagram) override { return ACCEPT; }
    virtual Result datagramLocalInHook(inet::Packet *datagram) override { return ACCEPT; }
    virtual Result datagramLocalOutHook(inet::Packet *datagram) override { return ACCEPT; }
};

}  // namespace twin

#endif
