#include "TwinMavLoadApp.h"

#include <algorithm>
#include <cstring>
#include <sstream>

#include "inet/common/packet/chunk/BytesChunk.h"
#include "inet/networklayer/common/L3AddressResolver.h"

namespace twin {

using namespace omnetpp;
using namespace inet;

Define_Module(TwinMavLoadApp);

namespace {
struct Timer : public cMessage {
    size_t stream = 0, dest = 0;
    Timer() : cMessage("mav-stream") {}
};
}  // namespace

TwinMavLoadApp::~TwinMavLoadApp()
{
}

void TwinMavLoadApp::initialize(int stage)
{
    if (stage == INITSTAGE_LOCAL) {
        destPort = par("destPort");
        sysid = par("sysid");
        std::istringstream in(par("streams").stdstringValue());
        std::string item;
        while (in >> item) {
            auto at = item.find('@');
            if (at == std::string::npos)
                throw cRuntimeError("TwinMavLoadApp: stream '%s' is not payloadBytes@hz", item.c_str());
            int payload = std::stoi(item.substr(0, at));
            double hz = std::stod(item.substr(at + 1));
            if (payload < 8 || payload > 255 || hz <= 0)
                throw cRuntimeError("TwinMavLoadApp: stream '%s' out of range (payload 8..255 bytes)", item.c_str());
            streams.push_back({payload, 1.0 / hz});
        }
        WATCH(sent);
        WATCH(received);
    }
    else if (stage == INITSTAGE_APPLICATION_LAYER) {
        socket.setOutputGate(gate("socketOut"));
        socket.setCallback(this);
        socket.bind(par("localPort").intValue());
        std::istringstream in(par("destAddresses").stdstringValue());
        std::string a;
        while (in >> a)
            dests.push_back(L3AddressResolver().resolve(a.c_str()));
        simtime_t start = par("startTime");
        for (size_t d = 0; d < dests.size(); d++)
            for (size_t s = 0; s < streams.size(); s++) {
                auto timer = new Timer();
                timer->stream = s;
                timer->dest = d;
                scheduleAt(start + uniform(0, streams[s].period), timer);
            }
    }
}

void TwinMavLoadApp::handleMessage(cMessage *msg)
{
    auto timer = dynamic_cast<Timer *>(msg);
    if (timer == nullptr) {
        socket.processMessage(msg);
        return;
    }
    const Stream& s = streams[timer->stream];
    send(s, dests[timer->dest]);
    scheduleAfter(s.period, timer);
}

void TwinMavLoadApp::send(const Stream& s, const L3Address& dest)
{
    // MAVLink 2 frame: STX, len, incompat, compat, seq, sysid, compid, msgid (3), payload, CRC (2)
    std::vector<uint8_t> b(12 + s.payload, 0x5a);
    b[0] = 0xFD;
    b[1] = (uint8_t)s.payload;
    b[2] = 0;                   // not signed
    b[3] = 0;
    b[4] = seq++;
    b[5] = (uint8_t)sysid;
    b[6] = 1;
    if (s.payload == 9)                         // the 9-byte stream stands for HEARTBEAT (msgid 0), as SiK sees it
        b[7] = b[8] = b[9] = 0;
    double now = simTime().dbl();
    std::memcpy(&b[10], &now, sizeof(now));     // the send time, read back by the receiving stand-in
    auto packet = new Packet("mavlink", makeShared<BytesChunk>(b));
    socket.sendTo(packet, dest, destPort);
    sent++;
}

void TwinMavLoadApp::socketDataArrived(UdpSocket *, Packet *packet)
{
    auto bytes = packet->peekDataAsBytes()->getBytes();     // the UDP payload (peekAll would include the headers)
    if (bytes.size() >= 10 && bytes[0] == 0xFD && bytes[7] == 109) {    // the radio's RADIO_STATUS, not a stream
        radioStatus++;
    }
    else if (bytes.size() >= 18 && bytes[0] == 0xFD) {
        double t0;
        std::memcpy(&t0, &bytes[10], sizeof(t0));
        if (delays.size() < 2000000)
            delays.push_back(simTime().dbl() - t0);
        received++;
        receivedBytes += bytes.size();
    }
    else {
        EV_WARN << "TwinMavLoadApp: not a MAVLink 2 frame, " << bytes.size() << " bytes, first "
                << (bytes.empty() ? -1 : (int)bytes[0]) << "\n";
        notMavlink++;
    }
    delete packet;
}

void TwinMavLoadApp::socketErrorArrived(UdpSocket *, Indication *indication)
{
    delete indication;
}

void TwinMavLoadApp::finish()
{
    recordScalar("sent", sent);
    recordScalar("received", received);
    recordScalar("receivedBytes", receivedBytes);
    recordScalar("notMavlink", notMavlink);
    recordScalar("radioStatus", radioStatus);
    if (!delays.empty()) {
        std::sort(delays.begin(), delays.end());
        auto q = [&](double p) { return delays[std::min(delays.size() - 1, (size_t)(p * (delays.size() - 1) + 0.5))]; };
        double sum = 0;
        for (double x : delays)
            sum += x;
        recordScalar("delayMean", sum / delays.size());
        recordScalar("delayP50", q(0.5));
        recordScalar("delayP99", q(0.99));
        recordScalar("delayMax", delays.back());
    }
}

}  // namespace twin
