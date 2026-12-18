#include "SniffTap.h"

#include <cmath>
#include <sstream>

#include "inet/common/ProtocolTag_m.h"
#include "inet/common/Simsignals.h"
#include "inet/common/packet/chunk/BytesChunk.h"
#include "inet/common/packet/dissector/PacketDissector.h"
#include "inet/common/packet/dissector/ProtocolDissectorRegistry.h"
#include "inet/common/packet/serializer/ChunkSerializer.h"
#include "inet/linklayer/csmaca/CsmaCaMacHeader_m.h"
#include "inet/linklayer/ieee80211/mac/Ieee80211Frame_m.h"
#include "inet/networklayer/ipv4/Ipv4Header_m.h"
#include "inet/physicallayer/wireless/common/contract/packetlevel/IRadio.h"
#include "inet/physicallayer/wireless/common/contract/packetlevel/SignalTag_m.h"
#include "inet/transportlayer/udp/UdpHeader_m.h"
#include "TwinGateway.h"
#include "TwinSikMac.h"

namespace twin {

using namespace omnetpp;
using namespace inet;

Define_Module(SniffTap);

namespace {

class Collector : public PacketDissector::ICallback
{
  public:
    SniffedFrame& f;
    MacAddress tx, rx;
    bool seenUdp = false, havePayload = false, sik = false;
    Ptr<const Chunk> payload;

    explicit Collector(SniffedFrame& frame) : f(frame) {}
    virtual bool shouldDissectProtocolDataUnit(const Protocol *) override { return true; }
    virtual void startProtocolDataUnit(const Protocol *) override {}
    virtual void endProtocolDataUnit(const Protocol *) override {}
    virtual void markIncorrect() override {}
    virtual void visitChunk(const Ptr<const Chunk>& chunk, const Protocol *protocol) override
    {
        if (auto h = dynamicPtrCast<const ieee80211::Ieee80211TwoAddressHeader>(chunk)) {
            tx = h->getTransmitterAddress();
            rx = h->getReceiverAddress();
        }
        else if (auto h = dynamicPtrCast<const ieee80211::Ieee80211OneAddressHeader>(chunk)) {
            rx = h->getReceiverAddress();
        }
        else if (auto h = dynamicPtrCast<const CsmaCaMacHeader>(chunk)) {
            tx = h->getTransmitterAddress();
            rx = h->getReceiverAddress();
        }
        else if (auto h = dynamicPtrCast<const SikHeader>(chunk)) {
            // a SiK packet carries no addresses and no IP: what a receiver hears is the serial bytes (MAVLink)
            tx = h->getTransmitter();
            sik = true;
            f.proto = "sik";
        }
        else if (sik && !havePayload) {
            payload = chunk;
            havePayload = true;
        }
        else if (auto h = dynamicPtrCast<const Ipv4Header>(chunk)) {
            f.ipSrc = h->getSrcAddress().str();
            f.ipDst = h->getDestAddress().str();
            f.proto = "ip";
        }
        else if (auto h = dynamicPtrCast<const UdpHeader>(chunk)) {
            f.sport = h->getSrcPort();
            f.dport = h->getDestPort();
            f.proto = "udp";
            seenUdp = true;
        }
        else if (seenUdp && !havePayload) {
            payload = chunk;
            havePayload = true;
        }
    }
};

std::string toHex(const std::vector<uint8_t>& bytes, size_t limit)
{
    static const char *digits = "0123456789abcdef";
    std::string out;
    size_t n = std::min(limit, bytes.size());
    out.reserve(2 * n);
    for (size_t i = 0; i < n; i++) {
        out += digits[bytes[i] >> 4];
        out += digits[bytes[i] & 15];
    }
    return out;
}

}  // namespace

void SniffTap::initialize(int stage)
{
    if (stage == INITSTAGE_LOCAL) {
        maxFrames = par("maxFrames").intValue();
        maxPayloadBytes = par("maxPayloadBytes");
        WATCH(captured);
        WATCH(droppedOld);
    }
    else if (stage == INITSTAGE_LAST) {
        gateway = check_and_cast<TwinGateway *>(getModuleByPath(par("gatewayModule")));
        std::string listenOnly = " " + par("listenOnly").stdstringValue() + " ";
        // "medium=path medium=path": radios to listen on
        std::istringstream in(par("radios").stdstringValue());
        std::string item;
        while (in >> item) {
            auto eq = item.find('=');
            if (eq == std::string::npos)
                throw cRuntimeError("SniffTap: radios entry '%s' is not medium=path", item.c_str());
            cModule *radio = getModuleByPath(item.substr(eq + 1).c_str());
            std::string medium = item.substr(0, eq);
            radio->subscribe(packetSentToUpperSignal, this);
            bool only = listenOnly.find(" " + medium + " ") != std::string::npos;
            if (only)
                radio->subscribe(transmissionStartedSignal, this);
            sources.push_back({radio, medium, only});
        }
        WATCH(forbiddenTransmissions);
    }
}

void SniffTap::receiveSignal(cComponent *source, simsignal_t signal, cObject *obj, cObject *details)
{
    Enter_Method("receiveSignal");
    for (auto& s : sources) {
        if (s.radio != source)
            continue;
        if (signal == packetSentToUpperSignal)
            capture(check_and_cast<Packet *>(obj), s.medium);
        else if (signal == transmissionStartedSignal && s.listenOnly) {
            forbiddenTransmissions++;
            EV_WARN << "SniffTap: transmission on listen-only radio " << s.medium << "\n";
        }
        return;
    }
}

void SniffTap::capture(Packet *packet, const std::string& medium)
{
    SniffedFrame f;
    f.t = simTime().dbl();
    f.medium = medium;
    f.length = (int)packet->getByteLength();
    f.proto = "mac";
    if (auto power = packet->findTag<SignalPowerInd>())
        f.rssiDbm = 10.0 * std::log10(power->getPower().get() * 1000.0);
    else
        f.rssiDbm = NAN;
    Collector collector(f);
    auto protocolTag = packet->findTag<PacketProtocolTag>();
    if (protocolTag != nullptr) {
        Packet *copy = packet->dup();      // the frame goes on to the MAC unchanged
        try {
            PacketDissector dissector(ProtocolDissectorRegistry::getInstance(), collector);
            dissector.dissectPacket(copy, protocolTag->getProtocol());
        }
        catch (std::exception& e) {
            EV_WARN << "SniffTap: could not dissect frame: " << e.what() << "\n";
        }
        delete copy;
    }
    f.src = collector.tx.isUnspecified() ? "" : gateway->nameOfMac(collector.tx);   // ACKs carry no transmitter
    f.dst = collector.sik ? "" : collector.rx.isBroadcast() ? "broadcast" : gateway->nameOfMac(collector.rx);
    if (collector.havePayload && collector.payload != nullptr) {
        try {
            if (auto bytes = dynamicPtrCast<const BytesChunk>(collector.payload))
                f.hex = toHex(bytes->getBytes(), maxPayloadBytes);
            else {
                MemoryOutputStream stream;
                Chunk::serialize(stream, collector.payload);
                f.hex = toHex(stream.getData(), maxPayloadBytes);
            }
        }
        catch (std::exception& e) {
            f.hex = "";       // a simulated chunk without a serializer: size only
        }
    }
    frames.push_back(std::move(f));
    captured++;
    while (frames.size() > maxFrames) {
        frames.pop_front();
        droppedOld++;
    }
}

}  // namespace twin
