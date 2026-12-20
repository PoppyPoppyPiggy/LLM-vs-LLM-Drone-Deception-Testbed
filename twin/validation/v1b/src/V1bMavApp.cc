// V1b: sends MAVLink v2 frames as UDP payloads (the bytes a ground station or autopilot writes to a SiK radio's
// serial port), so the twin's SiK MAC frames them as packet.c does. Validation only; not part of the twin.
// With traceFile set, it replays a measured telemetry stream instead ("gap_s size" lines, telemetry_trace.py):
// each line's frame is sent its gap after the previous one; the trace wraps around at its end.
#include <fstream>
#include <sstream>
#include <utility>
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
    std::vector<std::pair<double, int>> trace;   // (gap s, frame bytes)
    size_t pos = 0;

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
            std::string tf = par("traceFile").stdstringValue();
            if (!tf.empty()) {
                std::ifstream in(tf);
                if (!in)
                    throw cRuntimeError("cannot open traceFile %s", tf.c_str());
                std::string line;
                while (std::getline(in, line)) {
                    if (line.empty() || line[0] == '#')
                        continue;
                    std::istringstream ls(line);
                    double gap; int n;
                    if (ls >> gap >> n)
                        trace.emplace_back(gap, n);
                }
                if (trace.size() < 2)
                    throw cRuntimeError("traceFile %s: fewer than 2 datagrams", tf.c_str());
            }
            for (int n : trace.empty() ? std::vector<int>{frameBytes} : sizes())
                if (n != 280 && (n < 12 || n - 12 > 255))
                    throw cRuntimeError("frame bytes %d: 12..267, or 280 (signed, payload 255)", n);
            scheduleAt(par("startTime"), timer);
        }
    }

    std::vector<int> sizes() const
    {
        std::vector<int> v;
        for (auto& e : trace)
            v.push_back(e.second);
        return v;
    }

    std::vector<uint8_t> frame(int frameBytes)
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
            int n = trace.empty() ? frameBytes : trace[pos].second;
            auto data = makeShared<BytesChunk>(frame(n));
            data->addTag<CreationTimeTag>()->setCreationTime(simTime());
            auto packet = new Packet("mav", data);
            socket.sendTo(packet, dest, destPort);
            sent++;
            simtime_t next;
            if (trace.empty())
                next = simTime() + par("sendInterval");
            else {
                pos = (pos + 1) % trace.size();
                next = simTime() + (pos == 0 ? trace[1].first : trace[pos].first);
            }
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
