// The twin's end of a probe or reply (spec section 4a item 8): a UDP packet of the request's size, sent through
// the node's real stack (queues, MAC contention, AODV, the telemetry radio) and consumed here on arrival. It never
// reaches a container: the app lives on the INET node, and containers sit behind it on their own link.
#ifndef TWIN_TWINPROBEAPP_H
#define TWIN_TWINPROBEAPP_H

#include "inet/common/INETDefs.h"
#include "inet/transportlayer/contract/udp/UdpSocket.h"

namespace twin {

class TwinGateway;

class TwinProbeApp : public omnetpp::cSimpleModule, public inet::UdpSocket::ICallback
{
  protected:
    inet::UdpSocket socket;
    int port = 47900;
    int timeToLive = 64;
    TwinGateway *gateway = nullptr;
    long sent = 0, received = 0;
    uint8_t mavSeq = 0;

    virtual int numInitStages() const override { return inet::NUM_INIT_STAGES; }
    virtual void initialize(int stage) override;
    virtual void handleMessage(omnetpp::cMessage *msg) override;

    virtual void socketDataArrived(inet::UdpSocket *socket, inet::Packet *packet) override;
    virtual void socketErrorArrived(inet::UdpSocket *socket, inet::Indication *indication) override;
    virtual void socketClosed(inet::UdpSocket *socket) override {}

  public:
    /** Sends one leg of a probe: `bytes` of payload to `dest`, tagged with the gateway's key. */
    void sendLeg(uint32_t key, const inet::L3Address& dest, int bytes);
    /** Sends one MAVLink frame of a reply: `bytes` (14..267) shaped as a MAVLink v2 frame, so the SiK radio's
     *  serial framing sees it as the flight controller's frame (packet.c); the gateway's key rides in its payload. */
    void sendFrame(uint32_t key, const inet::L3Address& dest, int bytes);
    static const int MAV_HEADER = 10, MAV_MIN_FRAME = 14, MAV_MAX_FRAME = 255 + 12;
    int getTimeToLive() const { return timeToLive; }
};

}  // namespace twin

#endif
