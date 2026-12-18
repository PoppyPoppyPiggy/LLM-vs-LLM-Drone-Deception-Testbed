// Offline stand-in for a flight controller's or ground station's MAVLink stream: UDP datagrams each holding one
// MAVLink 2 frame, one periodic stream per message type ("payloadBytes@hz ..."), random phase. Each frame carries
// its send time in its payload, so the receiving stand-in measures the one-way delay. Offline checks only; the live
// twin carries the firmware's real traffic.
#ifndef TWIN_TWINMAVLOADAPP_H
#define TWIN_TWINMAVLOADAPP_H

#include <map>
#include <vector>

#include "inet/common/INETDefs.h"
#include "inet/networklayer/common/L3Address.h"
#include "inet/transportlayer/contract/udp/UdpSocket.h"

namespace twin {

class TwinMavLoadApp : public omnetpp::cSimpleModule, public inet::UdpSocket::ICallback
{
  protected:
    struct Stream { int payload; double period; };
    inet::UdpSocket socket;
    std::vector<inet::L3Address> dests;
    std::vector<Stream> streams;
    int destPort = 14550, sysid = 1;
    uint8_t seq = 0;
    long sent = 0, received = 0, receivedBytes = 0, notMavlink = 0, radioStatus = 0;
    std::map<std::string, long> receivedFrom;
    std::vector<double> delays;

    virtual int numInitStages() const override { return inet::NUM_INIT_STAGES; }
    virtual void initialize(int stage) override;
    virtual void handleMessage(omnetpp::cMessage *msg) override;
    virtual void finish() override;
    void send(const Stream& s, const inet::L3Address& dest);

    virtual void socketDataArrived(inet::UdpSocket *socket, inet::Packet *packet) override;
    virtual void socketErrorArrived(inet::UdpSocket *socket, inet::Indication *indication) override;
    virtual void socketClosed(inet::UdpSocket *socket) override {}

  public:
    virtual ~TwinMavLoadApp();
};

}  // namespace twin

#endif
