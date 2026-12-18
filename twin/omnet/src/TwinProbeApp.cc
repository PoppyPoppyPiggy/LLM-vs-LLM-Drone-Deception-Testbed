#include "TwinProbeApp.h"

#include "inet/applications/base/ApplicationPacket_m.h"
#include "inet/networklayer/common/HopLimitTag_m.h"
#include "TwinGateway.h"

namespace twin {

using namespace omnetpp;
using namespace inet;

Define_Module(TwinProbeApp);

void TwinProbeApp::initialize(int stage)
{
    if (stage == INITSTAGE_LOCAL) {
        port = par("port");
        timeToLive = par("timeToLive");
        WATCH(sent);
        WATCH(received);
    }
    else if (stage == INITSTAGE_APPLICATION_LAYER) {
        gateway = check_and_cast<TwinGateway *>(getModuleByPath(par("gatewayModule")));
        socket.setOutputGate(gate("socketOut"));
        socket.setCallback(this);
        socket.bind(port);
        socket.setTimeToLive(timeToLive);
    }
}

void TwinProbeApp::handleMessage(cMessage *msg)
{
    if (socket.belongsToSocket(msg))
        socket.processMessage(msg);
    else
        throw cRuntimeError("TwinProbeApp: unexpected message %s", msg->getName());
}

void TwinProbeApp::sendLeg(uint32_t key, const L3Address& dest, int bytes)
{
    Enter_Method("sendLeg");
    auto payload = makeShared<ApplicationPacket>();
    payload->setSequenceNumber(key);
    payload->setChunkLength(B(std::max(bytes, 4)));   // ApplicationPacket's own field is 4 bytes
    auto packet = new Packet("twin-probe", payload);
    socket.sendTo(packet, dest, port);
    sent++;
}

void TwinProbeApp::socketDataArrived(UdpSocket *, Packet *packet)
{
    auto payload = dynamicPtrCast<const ApplicationPacket>(packet->peekAtFront(b(-1), Chunk::PF_ALLOW_INCORRECT | Chunk::PF_ALLOW_INCOMPLETE));
    if (payload == nullptr || payload->isIncomplete()) {    // not one of the gateway's probe legs
        EV_WARN << "TwinProbeApp: ignored a datagram that is not a probe leg\n";
        delete packet;
        return;
    }
    received++;
    int hopLimit = packet->getTag<HopLimitInd>()->getHopLimit();
    gateway->legArrived(payload->getSequenceNumber(), getParentModule(), timeToLive - hopLimit + 1);
    delete packet;
}

void TwinProbeApp::socketErrorArrived(UdpSocket *, Indication *indication)
{
    EV_WARN << "TwinProbeApp: socket error " << indication->getName() << "\n";
    delete indication;
}

}  // namespace twin
