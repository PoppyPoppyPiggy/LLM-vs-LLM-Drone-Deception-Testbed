#include "TwinProbeApp.h"

#include "inet/applications/base/ApplicationPacket_m.h"
#include "inet/common/packet/chunk/BytesChunk.h"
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

void TwinProbeApp::sendFrame(uint32_t key, const L3Address& dest, int bytes)
{
    Enter_Method("sendFrame");
    if (bytes < MAV_MIN_FRAME || bytes > MAV_MAX_FRAME) {
        sendLeg(key, dest, bytes);              // no MAVLink frame has this size: a plain sized datagram
        return;
    }
    // MAVLink v2 header (mavlink_helpers.h, mavlink_finalize_message_buffer): STX 0xFD, payload length, incompat
    // and compat flags 0 (unsigned), sequence, system and component id, 24-bit message id. Sizes only: the message
    // id is 0xFFFFFF, no MAVLink message, so nothing that matches a message by id (SiK's heartbeat match in
    // mavlink.c, RADIO_STATUS) ever fires on it; the payload and checksum bytes carry the gateway's key.
    std::vector<uint8_t> head = {0xFD, (uint8_t)(bytes - 12), 0, 0, mavSeq++, 0, 0, 0xFF, 0xFF, 0xFF};
    auto header = makeShared<BytesChunk>(head);
    auto payload = makeShared<ApplicationPacket>();
    payload->setSequenceNumber(key);
    payload->setChunkLength(B(bytes - MAV_HEADER));    // payload + 2 B checksum, at least 4
    auto packet = new Packet("twin-frame");
    packet->insertAtBack(header);
    packet->insertAtBack(payload);
    socket.sendTo(packet, dest, port);
    sent++;
}

void TwinProbeApp::socketDataArrived(UdpSocket *, Packet *packet)
{
    const int flags = Chunk::PF_ALLOW_INCORRECT | Chunk::PF_ALLOW_INCOMPLETE;
    auto payload = dynamicPtrCast<const ApplicationPacket>(packet->peekAtFront(b(-1), flags));
    if (payload == nullptr && packet->getDataLength() >= B(MAV_MIN_FRAME)) {     // a reply's MAVLink frame
        auto head = dynamicPtrCast<const BytesChunk>(packet->peekAtFront(B(MAV_HEADER), flags));
        if (head != nullptr && head->getByte(0) == 0xFD)
            payload = dynamicPtrCast<const ApplicationPacket>(
                    packet->peekDataAt(B(MAV_HEADER), packet->getDataLength() - B(MAV_HEADER), flags));
    }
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
