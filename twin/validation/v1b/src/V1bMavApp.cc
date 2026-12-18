// V1b: sends MAVLink v2 frames as UDP payloads (the bytes a ground station or autopilot writes to a SiK radio's
// serial port), so the twin's SiK MAC frames them as packet.c does. Validation only; not part of the twin.
#include <vector>

#include "inet/common/ModuleAccess.h"
#include "inet/common/TimeTag_m.h"
#include "inet/common/packet/Packet.h"
#include "inet/common/packet/chunk/BytesChunk.h"
#include "inet/networklayer/common/L3AddressResolver.h"
#include "inet/transportlayer/contract/udp/UdpSocket.h"

using namespace omnetpp;
using namespace inet;

namespace v1b {

class V1bMavApp : public cSimpleModule, public UdpSocket::ICallback
{
  protected:
    UdpSocket socket;
    cMessage *timer = nullptr;
    L3Address dest;
    int destPort = 0, frameBytes = 37, count = 0, sent = 0;
    uint8_t seq = 0;
    simtime_t stopTime;

    virtual int numInitStages() const override { return NUM_INIT_STAGES; }
    virtual void initialize(int stage) override
    {
        if (stage == INITSTAGE_LOCAL) {
            frameBytes = par("frameBytes");
            count = par("count");
            destPort = par("destPort");
            stopTime = par("stopTime");
            timer = new cMessage("send");
        }
        else if (stage == INITSTAGE_APPLICATION_LAYER) {
            socket.setOutputGate(gate("socketOut"));
            socket.setCallback(this);
            socket.bind(par("localPort").intValue());
            if (frameBytes != 280 && (frameBytes < 12 || frameBytes - 12 > 255))
                throw cRuntimeError("frameBytes: 12..267, or 280 (signed, payload 255)");
            scheduleAt(par("startTime"), timer);
        }
    }

    std::vector<uint8_t> frame()
    {
        // MAVLink v2: STX, len, incompat flags (bit 0 = signed), compat, seq, sysid, compid, msgid x3, payload,
        // CRC x2, [signature x13]. Payload/CRC/signature bytes are 0x55: never an STX (0xFD/0xFE).
        const bool signed_ = frameBytes == 280;
        const int payload = signed_ ? 255 : frameBytes - 12;
        std::vector<uint8_t> f = {0xFD, (uint8_t)payload, (uint8_t)(signed_ ? 1 : 0), 0, seq++, 1, 1, 22, 0, 0};
        f.insert(f.end(), payload + 2 + (signed_ ? 13 : 0), 0x55);
        return f;
    }

    virtual void handleMessage(cMessage *msg) override
    {
        if (msg == timer) {
            if (dest.isUnspecified())
                dest = L3AddressResolver().resolve(par("destAddress"));
            auto data = makeShared<BytesChunk>(frame());
            data->addTag<CreationTimeTag>()->setCreationTime(simTime());
            auto packet = new Packet("mav", data);
            socket.sendTo(packet, dest, destPort);
            sent++;
            simtime_t next = simTime() + par("sendInterval");
            if ((count <= 0 || sent < count) && (stopTime < 0 || next < stopTime))
                scheduleAt(next, timer);
        }
        else
            socket.processMessage(msg);
    }
    virtual void socketDataArrived(UdpSocket *, Packet *packet) override { delete packet; }
    virtual void socketErrorArrived(UdpSocket *, Indication *indication) override { delete indication; }
    virtual void socketClosed(UdpSocket *) override {}
    virtual void finish() override { recordScalar("framesSent", sent); }

  public:
    virtual ~V1bMavApp() { cancelAndDelete(timer); }
};

Define_Module(V1bMavApp);

}  // namespace v1b
