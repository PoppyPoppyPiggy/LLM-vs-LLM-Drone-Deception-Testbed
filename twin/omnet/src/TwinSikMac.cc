#include "TwinSikMac.h"

#include <algorithm>
#include <cmath>
#include <set>

#include "inet/common/ModuleAccess.h"
#include "inet/mobility/contract/IMobility.h"
#include "inet/common/ProtocolTag_m.h"
#include "inet/common/Simsignals.h"
#include "inet/common/packet/chunk/BytesChunk.h"
#include "inet/common/packet/dissector/ProtocolDissector.h"
#include "inet/common/packet/dissector/ProtocolDissectorRegistry.h"
#include "inet/linklayer/common/InterfaceTag_m.h"
#include "inet/linklayer/common/MacAddressTag_m.h"
#include "inet/networklayer/common/IpProtocolId_m.h"
#include "inet/networklayer/ipv4/Ipv4Header_m.h"
#include "inet/common/checksum/TcpIpChecksum.h"
#include "inet/common/MemoryOutputStream.h"
#include "inet/physicallayer/wireless/common/contract/packetlevel/SignalTag_m.h"
#include "inet/transportlayer/udp/Udp.h"
#include "inet/transportlayer/udp/UdpHeader_m.h"

namespace twin {

using namespace omnetpp;
using namespace inet;
using namespace inet::physicallayer;

const Protocol sikTdm("sikTdm", "SiK TDM", Protocol::LinkLayer);

Define_Module(TwinSikMac);

namespace {

constexpr int MAX_PACKET_LENGTH = 252;          // radio.h:58
constexpr int TRAILER_BYTES = 2;                // struct tdm_trailer, tdm.c:142-150 (no AES)
constexpr int PACKET_OVERHEAD = TRAILER_BYTES + 16;     // tdm.c:157
constexpr int64_t REGULATORY_MAX_WINDOW = ((1000000L / 16) * 4) / 10;   // tdm.c:1173
constexpr int64_t LINK_UPDATE_TICKS = 32768;    // tdm.c:803 (0.5 s)
constexpr int STATISTICS_BYTES = 4;             // struct statistics, radio.h:135-139
constexpr short DELIVER_KIND = 4711;

simtime_t ticks(int64_t n) { return SimTime(n * 16, SIMTIME_US); }

// the Si1000's RSSI register scale as SiK reports it: dBm = RSSI / 1.9 - 127 (the conversion SiK's users apply,
// e.g. MAVProxy and Mission Planner; an assumption, not in the SiK source)
int dbmToRssiRegister(double dbm)
{
    return (int)std::lround(std::clamp((dbm + 127.0) * 1.9, 0.0, 255.0));
}

// the packet's bytes for the SikProtocolDissector (the sniffer reads them as an SDR would)
class SikProtocolDissector : public ProtocolDissector
{
  public:
    virtual void dissect(Packet *packet, const Protocol *protocol, ICallback& callback) const override
    {
        auto header = packet->popAtFront<SikHeader>();
        callback.startProtocolDataUnit(&sikTdm);
        callback.visitChunk(header, &sikTdm);
        if (packet->getDataLength() > b(0)) {
            auto data = packet->popAtFront(packet->getDataLength());
            callback.visitChunk(data, nullptr);
        }
        callback.endProtocolDataUnit(&sikTdm);
    }
};

Register_Protocol_Dissector(&sikTdm, SikProtocolDissector);

}  // namespace

TwinSikMac::Timing TwinSikMac::timing(int airRateKbps, int preambleNibbles, int maxWindowMs, bool hopping)
{
    Timing t;
    t.ticksPerByte = (8 + (8000000L / (airRateKbps * 1000L))) / 16;    // tdm.c:1179
    t.ticksPerByte++;                                                   // tdm.c:1180
    t.packetLatency = (8 + (10 / 2)) * t.ticksPerByte + 13;             // tdm.c:1187 (40-bit preamble at first)
    t.maxDataPacketLength = MAX_PACKET_LENGTH - TRAILER_BYTES;          // tdm.c:1198 (ECC off, parameters.c:62)
    t.silencePeriod = 2 * t.packetLatency;                              // tdm.c:1202
    int64_t w = 3 * (t.packetLatency + t.maxDataPacketLength * t.ticksPerByte);   // tdm.c:1205
    if (w >= REGULATORY_MAX_WINDOW && hopping)                          // tdm.c:1217-1219
        w = REGULATORY_MAX_WINDOW;
    if (w > maxWindowMs * (1000 / 16))                                  // tdm.c:1222-1224 (integer 1000/16)
        w = maxWindowMs * (1000 / 16);
    if (w > 0x1fff)                                                     // tdm.c:1227-1229
        w = 0x1fff;
    t.txWindowWidth = w;                                                // tdm.c:1231
    t.packetLatency += ((preambleNibbles - 10) / 2) * t.ticksPerByte;   // tdm.c:1236
    int64_t i = (t.txWindowWidth - t.packetLatency) / t.ticksPerByte;   // tdm.c:1240-1244
    t.mavMaxXmit = (int)std::min<int64_t>(i, t.maxDataPacketLength);
    return t;
}

TwinSikMac::~TwinSikMac()
{
    cancelAndDelete(tdmTimer);
    cancelAndDelete(linkTimer);
    cancelAndDelete(lineTimer);
    for (auto& e : line)
        delete e.packet;
    for (auto& kv : datagrams)
        delete kv.second.packet;
    for (cOutVector *v : {overflowTimes, txbufVector, rxErrorVector, airtimeVector, queueVector, rxPacketVector,
                          rxPowerVector, rxSnirVector, rxDistanceVector})
        delete v;
}

void TwinSikMac::initialize(int stage)
{
    MacProtocolBase::initialize(stage);
    if (stage == INITSTAGE_LOCAL) {
        airRateKbps = par("airRate");
        serialBytesPerS = par("serialSpeed").intValue() / 10;      // 8N1: ten bits per byte on the serial line
        rxBufferBytes = par("serialInputBuffer");
        txBufferBytes = par("serialOutputBuffer");
        mavlinkFraming = par("mavlinkFraming");
        listenOnly = par("listenOnly");
        phase = par("tdmPhase");
        overflowTimes = new cOutVector("inputOverflow");
        txbufVector = new cOutVector("radioStatusTxbuf");
        rxErrorVector = new cOutVector("rxErrors");
        airtimeVector = new cOutVector("airtime");
        queueVector = new cOutVector("serialInQueued");
        rxPacketVector = new cOutVector("rxPackets");
        rxPowerVector = new cOutVector("rxPowerDbm");
        rxSnirVector = new cOutVector("rxSnirDb");
        rxDistanceVector = new cOutVector("rxDistance");
        injectRadioStatus = par("injectRadioStatus") && mavlinkFraming && !listenOnly;
        noiseReg = dbmToRssiRegister(par("noiseFloorDbm").doubleValue());
        retention = par("retention");
        if (par("ecc").boolValue())
            throw cRuntimeError("TwinSikMac: ECC is not modelled (SiK default ECC=0, parameters.c:62)");
        t = timing(airRateKbps, par("preambleNibbles"), par("maxWindow"), par("hopping"));
        round = 2 * (t.txWindowWidth + t.silencePeriod);
        // where this pair's TDM round starts: each SiK pair keeps its own clock (the slave locks to its master,
        // tdm.c sync_tx_windows), so different pairs are not aligned; both radios of a pair get the same value
        double epochFraction = par("tdmEpochFraction");
        if (epochFraction < 0 || epochFraction >= 1)
            throw cRuntimeError("TwinSikMac: tdmEpochFraction %g is outside [0, 1)", epochFraction);
        epoch = (int64_t)std::llround(epochFraction * round) % round;
        cModule *radioModule = gate("lowerLayerOut")->getPathEndGate()->getOwnerModule();
        radioModule->subscribe(IRadio::transmissionStateChangedSignal, this);
        radio = check_and_cast<IRadio *>(radioModule);
        txQueue = getQueue(gate(upperLayerInGateId));
        tdmTimer = new cMessage("tdm");
        linkTimer = new cMessage("link-update");
        lineTimer = new cMessage("serial-line");
        WATCH(queuedBytes);
        WATCH(txData);
        WATCH(txYield);
        WATCH(delivered);
    }
    else if (stage == INITSTAGE_LINK_LAYER) {
        radio->setRadioMode(IRadio::RADIO_MODE_RECEIVER);
        transmissionState = radio->getTransmissionState();
        if (!listenOnly) {
            scheduleAt(simTime() + ticks(LINK_UPDATE_TICKS), linkTimer);
            scheduleAt(simTime(), tdmTimer);
        }
    }
}

void TwinSikMac::configureNetworkInterface()
{
    MacAddress address = parseMacAddressParameter(par("address"));
    networkInterface->setDatarate(airRateKbps * 1000.0);
    networkInterface->setMacAddress(address);
    networkInterface->setInterfaceToken(address.formInterfaceIdentifier());
    networkInterface->setMtu(par("mtu"));
    // A SiK pair is a transparent serial bridge: bytes written to one radio's serial port come out of its peer's
    // (serial.c serial_write_buf -> tdm.c tdm_serial_loop -> radio_transmit; the receiver's serial_write), with
    // no addressing and no address resolution on the air. The twin carries the autopilot's UDP datagrams over it,
    // so the interface is point-to-point: no ARP. (As a broadcast interface it ran INET's ARP over the air link,
    // cache 120 s, retry 1 s; every expiry held all datagrams of a pair until the reply, and a lost request held
    // them exactly 1 s.)
    networkInterface->setMulticast(true);
    networkInterface->setBroadcast(false);
    networkInterface->setPointToPoint(true);
}

// ---------------------------------------------------------------- TDM clock

int64_t TwinSikMac::nowTicks() const
{
    return simTime().raw() / ticks(1).raw();
}

int64_t TwinSikMac::period(int64_t tk) const
{
    int64_t p = shifted(tk);
    return (p / round) * 4 + stateAt(p % round, t);
}

TwinSikMac::TdmState TwinSikMac::stateAt(int64_t pos, const Timing& t)
{
    if (pos < t.txWindowWidth)
        return TDM_TRANSMIT;
    if (pos < t.txWindowWidth + t.silencePeriod)
        return TDM_SILENCE1;
    if (pos < 2 * t.txWindowWidth + t.silencePeriod)
        return TDM_RECEIVE;
    return TDM_SILENCE2;
}

int64_t TwinSikMac::remainingAt(int64_t pos) const
{
    switch (stateAt(pos, t)) {
        case TDM_TRANSMIT: return t.txWindowWidth - pos;
        case TDM_SILENCE1: return t.txWindowWidth + t.silencePeriod - pos;
        case TDM_RECEIVE: return 2 * t.txWindowWidth + t.silencePeriod - pos;
        default: return round - pos;
    }
}

simtime_t TwinSikMac::nextTransmitWindow(int64_t tk) const
{
    return ticks(tk + (round - position(tk)));
}

void TwinSikMac::wakeAt(simtime_t when)
{
    if (when < simTime())
        when = simTime();
    if (tdmTimer->isScheduled()) {
        if (tdmTimer->getArrivalTime() <= when)
            return;
        cancelEvent(tdmTimer);
    }
    scheduleAt(when, tdmTimer);
}

// ---------------------------------------------------------------- host side: serial input

std::vector<uint8_t> TwinSikMac::airBytes(Packet *packet) const
{
    // only the UDP payload crosses the air: on a real SiK link the flight controller's serial bytes are the MAVLink
    // frames; the IP/UDP headers exist only because the emulated hosts talk UDP
    try {
        auto proto = packet->getTag<PacketProtocolTag>()->getProtocol();
        if (proto == &Protocol::ipv4) {
            auto ip = packet->peekAtFront<Ipv4Header>();
            B total = packet->getDataLength();
            B off = ip->getHeaderLength() + B(8);
            if (ip->getProtocolId() == IP_PROT_UDP && !ip->getMoreFragments() && ip->getFragmentOffset() == 0 &&
                total > off)
                return packet->peekDataAt<BytesChunk>(off, total - off)->getBytes();
        }
        return packet->peekDataAsBytes()->getBytes();
    }
    catch (std::exception& e) {
        return std::vector<uint8_t>((size_t)std::max<int64_t>(1, B(packet->getDataLength()).get()), 0);
    }
}

void TwinSikMac::splitUnits(long id, const std::vector<uint8_t>& air, simtime_t lineStart)
{
    // MAVLink frame boundaries as packet.c finds them (packet.c:127-152, 308-343); other bytes form raw runs.
    // Byte k of the datagram has arrived at lineStart + (k + 1) / serialBytesPerS.
    const size_t n = air.size();
    long rawStart = -1;
    auto at = [&](size_t bytes) { return lineStart + SimTime((double)bytes / serialBytesPerS); };
    auto flushRaw = [&](size_t end) {
        if (rawStart >= 0)
            units.push_back({id, (int)rawStart, (int)(end - rawStart), false, at(rawStart + 1), true, lineStart});
        rawStart = -1;
    };
    size_t i = 0;
    while (i < n) {
        uint8_t c = air[i];
        if ((c == 0xFE || c == 0xFD) && n - i >= 8) {              // MAVLINK10_STX / MAVLINK20_STX; slen >= 8
            int extra = 8;
            if (c == 0xFD) {
                extra += 4;
                if (air[i + 2] & 1)                                 // signed frame
                    extra += 13;
            }
            int len = air[i + 1];
            bool tooBig = len >= 255 - (8 + 4 + 13) || len + (8 + 4 + 13) > t.mavMaxXmit;   // packet.c:324-325
            if (!tooBig && i + len + extra <= n) {
                flushRaw(i);
                units.push_back({id, (int)i, len + extra, true, at(i + len + extra), false, lineStart});
                i += len + extra;
                continue;
            }
        }
        if (rawStart < 0)
            rawStart = (long)i;
        i++;
    }
    flushRaw(n);
}

void TwinSikMac::handleUpperPacket(Packet *packet)
{
    datagramsIn++;
    if (listenOnly) {
        PacketDropDetails details;
        details.setReason(INTERFACE_DOWN);
        emit(packetDroppedSignal, packet, &details);
        delete packet;
        return;
    }
    std::vector<uint8_t> air = airBytes(packet);
    if (air.empty())
        air.push_back(0);
    int n = (int)air.size();
    simtime_t now = simTime();
    // the bytes cross the serial line one after another (the line is busy until the previous datagram's last byte)
    simtime_t start = std::max(now, serialInBusyUntil);
    serialInBusyUntil = start + SimTime((double)n / serialBytesPerS);
    line.push_back({packet, std::move(air), now, serialInBusyUntil, start});
    if (!lineTimer->isScheduled())
        scheduleAt(line.front().start, lineTimer);
}

void TwinSikMac::admit(LineEntry& e)
{
    // the datagram's first byte starts to cross the line: the buffer must take all its bytes. The firmware drops
    // bytes one by one when the ring buffer is full (serial.c:147-148); the twin decides for the whole datagram
    // here, so a datagram that would fit only because the radio sends during its arrival (n / 5760 s) is dropped
    Packet *packet = e.packet;
    int n = (int)e.air.size();
    if (queuedBytes + n > rxBufferBytes - 1) {          // ring buffer keeps one byte free (serial.c BUF_FULL)
        inputOverflow++;                                 // serial.c:147-148 counts serial_rx_overflow
        if (e.air.size() >= 10 && e.air[0] == 0xFD)
            overflowByMsgid[e.air[7] | (e.air[8] << 8) | (e.air[9] << 16)]++;
        overflowTimes->record(1);
        PacketDropDetails details;
        details.setReason(QUEUE_OVERFLOW);
        emit(packetDroppedSignal, packet, &details);
        delete packet;
        return;
    }
    simtime_t now = simTime();
    std::vector<uint8_t> air = std::move(e.air);
    long id = nextDatagram++;
    Datagram& d = datagrams[id];
    if (injectRadioStatus) {            // the datagram's UDP endpoints: if it carries a heartbeat, its sender is
        try {                           // the device on this radio's serial port (checkResponse)
            if (packet->getTag<PacketProtocolTag>()->getProtocol() == &Protocol::ipv4) {
                auto ip = packet->peekAtFront<Ipv4Header>();
                if (ip->getProtocolId() == IP_PROT_UDP && ip->getFragmentOffset() == 0) {
                    auto udp = packet->peekDataAt<UdpHeader>(ip->getHeaderLength());
                    d.udp = true;
                    d.src = ip->getSrcAddress();
                    d.dst = ip->getDestAddress();
                    d.srcPort = udp->getSourcePort();
                    d.dstPort = udp->getDestinationPort();
                }
            }
        }
        catch (std::exception& e) {
        }
    }
    d.packet = packet;
    d.air = std::move(air);
    d.created = e.arrived;
    splitUnits(id, d.air, e.start);
    queuedBytes += n;
    queueVector->record(queuedBytes);
    wakeAt(now);
}

// ---------------------------------------------------------------- transmit side

std::vector<SikSegment> TwinSikMac::nextPacket(int maxXmit)
{
    // packet_get_next (packet.c:222-365) with MAVLink framing: whole frames while they fit (mavlink_frame,
    // packet.c:116-167); other bytes as they come; a packet never mixes a run of other bytes with frames after it
    std::vector<SikSegment> out;
    int used = 0;
    bool lastWasFrame = false;
    while (!units.empty()) {
        Unit& u = units.front();
        if (u.availableAt > simTime())                  // still arriving on the serial line (packet.c:351-356)
            break;
        const Datagram& d = datagrams.at(u.datagram);
        SikSegment s;
        s.datagram = u.datagram;
        s.offset = u.offset;
        s.datagramLength = (int)d.air.size();
        if (mavlinkFraming && u.frame) {
            if (!out.empty() && !lastWasFrame)          // packet.c:344-350
                break;
            if (u.length > maxXmit - used)              // packet.c:143-146
                break;
            s.length = u.length;
            units.pop_front();
            lastWasFrame = true;
        }
        else {
            if (mavlinkFraming && !out.empty() && lastWasFrame)     // mavlink_frame stops at a non-STX byte
                break;
            int avail = u.length;
            if (u.streaming) {                                      // bytes that have arrived (packet.c:363-368)
                int arrived = (int)std::floor((simTime() - u.lineStart).dbl() * serialBytesPerS + 1e-9);
                avail = std::min(u.length, arrived - u.offset);
                if (avail <= 0)
                    break;
                uint8_t c = d.air[u.offset];
                if (avail == 1 && out.empty() && (c == 0xFD || c == 0xFE))   // a lone STX waits (packet.c:311-319)
                    break;
            }
            int k = std::min(avail, maxXmit - used);
            if (k <= 0)
                break;
            s.length = k;
            u.offset += k;
            u.length -= k;
            lastWasFrame = false;
            if (u.length == 0)
                units.pop_front();
        }
        out.push_back(s);
        used += s.length;
        if (used >= maxXmit)
            break;
    }
    return out;
}

void TwinSikMac::tryTransmit()
{
    if (listenOnly)
        return;
    purge();
    if (transmissionState == IRadio::TRANSMISSION_STATE_TRANSMITTING)
        return;                                          // the end of this transmission calls again
    simtime_t now = simTime();
    int64_t tk = nowTicks();
    int64_t pos = position(tk);
    TdmState state = stateAt(pos, t);
    int64_t per = period(tk);
    bool bonus = state == TDM_RECEIVE && bonusPeriod == per;
    if (state != TDM_TRANSMIT && !bonus) {                       // tdm.c:828-833
        wakeAt(nextTransmitWindow(tk));
        return;
    }
    if (yieldPeriod == per) {                                    // tdm.c:840-843
        wakeAt(nextTransmitWindow(tk));
        return;
    }
    if (now < nextTxAllowed) {                                   // tdm.c:845-848
        wakeAt(nextTxAllowed);
        return;
    }
    if (now < ownGuardUntil) {                                   // OWN_PACKET_GUARD (TwinSikMac.h)
        wakeAt(ownGuardUntil);
        return;
    }
    if (radio->getReceptionState() == IRadio::RECEPTION_STATE_RECEIVING) {   // tdm.c:850-857
        nextTxAllowed = now + ticks(t.packetLatency);
        wakeAt(nextTxAllowed);
        return;
    }
    int64_t remaining = remainingAt(pos);
    if (remaining < t.packetLatency) {                           // tdm.c:871-874
        wakeAt(nextTransmitWindow(tk));
        return;
    }
    int64_t room = std::min<int64_t>((remaining - t.packetLatency) / t.ticksPerByte, 255);   // tdm.c:878-882
    if (room < PACKET_OVERHEAD) {                                // tdm.c:883-886
        wakeAt(nextTransmitWindow(tk));
        return;
    }
    int maxXmit = std::min<int>((int)room - (TRAILER_BYTES + 1), t.maxDataPacketLength);    // tdm.c:888, 902-904
    std::vector<SikSegment> segments = nextPacket(maxXmit);
    int len = 0;
    for (auto& s : segments)
        len += s.length;
    if (state == TDM_TRANSMIT && len == 0 && sendStatistics && maxXmit >= STATISTICS_BYTES) {   // tdm.c:940-951
        sendStatistics = false;
        transmit(segments, STATISTICS_BYTES, false, true);
    }
    else {
        if (len == 0)
            yieldPeriod = per;                                   // tdm.c:993-998
        transmit(segments, len, bonus, false);
    }
    nextTxAllowed = now + ticks(t.packetLatency);                // tdm.c:1000-1003
}

void TwinSikMac::transmit(const std::vector<SikSegment>& segments, int payloadLength, bool bonus, bool statistics)
{
    simtime_t now = simTime();
    auto header = makeShared<SikHeader>();
    header->setPayloadLength(statistics ? 0 : payloadLength);
    header->setBonus(bonus);
    header->setStatistics(statistics);
    header->setTransmitter(networkInterface->getMacAddress());
    header->setSenderModuleId(getId());
    header->setSegmentsArraySize(segments.size());
    std::vector<uint8_t> bytes;
    bytes.reserve(payloadLength);
    for (size_t i = 0; i < segments.size(); i++) {
        const SikSegment& s = segments[i];
        header->setSegments(i, s);
        Datagram& d = datagrams.at(s.datagram);
        bytes.insert(bytes.end(), d.air.begin() + s.offset, d.air.begin() + s.offset + s.length);
        if (!statistics && mavlinkFraming)
            checkResponse(d, s.offset, s.length);      // packet.c:157-160: each MAVLink frame put in a packet
        d.sent += s.length;
        if (d.sent >= (int)d.air.size())
            d.doneAt = now;
        queuedBytes -= s.length;
    }
    if (statistics)
        bytes.assign(STATISTICS_BYTES, 0);
    const char *name = statistics ? "sik-stats" : payloadLength == 0 ? "sik-yield" : bonus ? "sik-bonus" : "sik-data";
    auto frame = new Packet(name);
    frame->insertAtFront(header);
    if (!bytes.empty())
        frame->insertAtBack(makeShared<BytesChunk>(bytes));
    frame->addTag<PacketProtocolTag>()->setProtocol(&sikTdm);
    if (statistics)
        txStatistics++;
    else if (payloadLength == 0)
        txYield++;
    else {
        (bonus ? txBonus : txData)++;
        payloadBytesSent += payloadLength;
    }
    radio->setRadioMode(IRadio::RADIO_MODE_TRANSMITTER);
    sendDown(frame);
    maybeReport();
}

// ---------------------------------------------------------------- RADIO_STATUS (SiK mavlink.c)

void TwinSikMac::checkResponse(const Datagram& d, int offset, int length)
{
    // packet.c:81-103: a MAVLink 1 or 2 HEARTBEAT (msgid 0, payload 9 bytes) asks for one report in that version;
    // a protocol-version request (seen_mavlink = 3) is not modelled (ArduPilot does not send it to the radio).
    // The report goes back out of the serial port the heartbeat came in on (mavlink.c MAVLink_report ->
    // serial_write_buf), i.e. to the heartbeat's sender: the endpoint is taken from that datagram only, never
    // from other traffic the twin routes over the link (its own probes).
    if (!injectRadioStatus || length < 10 || !d.udp)
        return;
    const uint8_t *buf = d.air.data() + offset;
    int seen = 0;
    if (buf[1] == 9 && buf[0] == 0xFE && buf[5] == 0)
        seen = 1;
    else if (buf[1] <= 9 && buf[0] == 0xFD && buf[7] == 0 && buf[8] == 0 && buf[9] == 0)
        seen = 2;
    if (seen == 0)
        return;
    seenMavlink = seen;
    localAddr = d.src;
    peerAddr = d.dst;
    localPort = d.srcPort;
    peerPort = d.dstPort;
    haveEndpoint = true;
}

void TwinSikMac::maybeReport()
{
    // tdm.c:663-667: in the serial loop, at a frame boundary of the serial output, MAVLink_report() once per seen
    // heartbeat; mavlink.c: skipped while the output buffer lacks room for the whole report (it stays pending)
    if (!injectRadioStatus || seenMavlink == 0 || !haveEndpoint)
        return;
    simtime_t now = simTime();
    const int size = seenMavlink == 1 ? 9 + 8 : 9 + 12;        // mavlink.c MAVLink_report: payload + framing
    double backlog = std::max(0.0, (serialOutBusyUntil - now).dbl()) * serialBytesPerS;
    int space = txBufferBytes - 1 - (int)std::ceil(backlog - 1e-9);
    if (space < size) {
        radioStatusDeferred++;
        return;
    }
    // serial.c:533-538 serial_read_space(): free space of the serial input buffer, in percent, in 8-byte units
    int freeBytes = std::max(0, rxBufferBytes - queuedBytes);
    int txbuf = (100 * (freeBytes / 8)) / (rxBufferBytes / 8);
    lastTxbuf = txbuf;
    minTxbuf = std::min(minTxbuf, txbuf);
    txbufVector->record(txbuf);
    std::vector<uint8_t> f;
    int payloadAt;
    if (seenMavlink == 1) {
        f = {0xFE, 9, reportSeq++, '3', 'D', 109};               // MAVLINK10_STX, len, seq, sysid '3', compid 'D'
        payloadAt = 6;
    }
    else {
        f = {0xFD, 9, 0, 0, reportSeq++, '3', 'D', 109, 0, 0};  // MAVLINK20_STX, len, flags, seq, '3', 'D', msgid
        payloadAt = 10;
    }
    f.resize(payloadAt + 9 + 2, 0);
    uint16_t rxerrors = (uint16_t)std::min<long>(rxErrors, 0xFFFF), fixed = 0;     // ECC off: nothing corrected
    f[payloadAt + 0] = rxerrors & 0xFF;
    f[payloadAt + 1] = rxerrors >> 8;
    f[payloadAt + 2] = fixed & 0xFF;
    f[payloadAt + 3] = fixed >> 8;
    f[payloadAt + 4] = (uint8_t)lastRssiReg;       // statistics.average_rssi
    f[payloadAt + 5] = (uint8_t)remoteRssiReg;     // remote_statistics.average_rssi (from the peer's stats packets)
    f[payloadAt + 6] = (uint8_t)txbuf;
    f[payloadAt + 7] = (uint8_t)noiseReg;          // statistics.average_noise
    f[payloadAt + 8] = (uint8_t)noiseReg;          // remote_statistics.average_noise (same noise floor)
    // mavlink.c mavlink_crc: X.25 over bytes 1 .. end of payload, then CRC_EXTRA 185 (RADIO_STATUS)
    uint16_t sum = 0xFFFF;
    auto acc = [&](uint8_t b) {
        uint8_t tmp = b ^ (uint8_t)(sum & 0xFF);
        tmp ^= (uint8_t)(tmp << 4);
        sum = (sum >> 8) ^ ((uint16_t)tmp << 8) ^ ((uint16_t)tmp << 3) ^ (tmp >> 4);
    };
    for (int i = 1; i < payloadAt + 9; i++)
        acc(f[i]);
    acc(185);
    f[payloadAt + 9] = sum & 0xFF;
    f[payloadAt + 10] = sum >> 8;
    seenMavlink = 0;
    sendReport(f);
    serialOutBusyUntil = std::max(now, serialOutBusyUntil) + SimTime((double)f.size() / serialBytesPerS);
}

void TwinSikMac::sendReport(const std::vector<uint8_t>& f)
{
    // the report leaves this radio's serial port toward its own host; in the twin that host talks UDP to its peer,
    // so it arrives as a datagram from the peer's address and port (the firmware's udpclient accepts only those)
    auto packet = new Packet("RADIO_STATUS");
    packet->insertAtBack(makeShared<BytesChunk>(f));
    auto udp = makeShared<UdpHeader>();
    udp->setSourcePort(peerPort);
    udp->setDestinationPort(localPort);
    udp->setTotalLengthField(B(8) + B(f.size()));
    udp->setCrcMode(CRC_COMPUTED);
    Udp::insertCrc(&Protocol::ipv4, L3Address(peerAddr), L3Address(localAddr), udp, packet);
    packet->insertAtFront(udp);
    auto ip = makeShared<Ipv4Header>();
    ip->setSrcAddress(peerAddr);
    ip->setDestAddress(localAddr);
    ip->setProtocolId(IP_PROT_UDP);
    ip->setTimeToLive(64);
    ip->setIdentification((uint16_t)(radioStatusSent & 0xFFFF));
    ip->setHeaderLength(IPv4_MIN_HEADER_LENGTH);
    ip->setTotalLengthField(IPv4_MIN_HEADER_LENGTH + B(8) + B(f.size()));
    ip->setCrcMode(CRC_COMPUTED);
    ip->setCrc(0);
    MemoryOutputStream stream;
    Chunk::serialize(stream, ip);
    ip->setCrc(TcpIpChecksum::checksum(stream.getData()));
    packet->insertAtFront(ip);
    packet->addTag<PacketProtocolTag>()->setProtocol(&Protocol::ipv4);
    packet->addTag<DispatchProtocolReq>()->setProtocol(&Protocol::ipv4);
    packet->addTag<InterfaceInd>()->setInterfaceId(networkInterface->getInterfaceId());
    auto mac = packet->addTag<MacAddressInd>();
    mac->setSrcAddress(networkInterface->getMacAddress());
    mac->setDestAddress(networkInterface->getMacAddress());
    packet->setKind(DELIVER_KIND);
    radioStatusSent++;
    scheduleAt(std::max(simTime(), serialOutBusyUntil) + SimTime((double)f.size() / serialBytesPerS), packet);
}

void TwinSikMac::receiveSignal(cComponent *source, simsignal_t signal, intval_t value, cObject *details)
{
    Enter_Method("%s", cComponent::getSignalName(signal));
    if (signal != IRadio::transmissionStateChangedSignal)
        return;
    auto state = static_cast<IRadio::TransmissionState>(value);
    if (transmissionState == IRadio::TRANSMISSION_STATE_TRANSMITTING && state == IRadio::TRANSMISSION_STATE_IDLE) {
        txAirSeconds += (simTime() - txStartedAt).dbl();
        airtimeVector->record((simTime() - txStartedAt).dbl());
        ownGuardUntil = simTime() + OWN_PACKET_GUARD;
        transmissionState = state;
        radio->setRadioMode(IRadio::RADIO_MODE_RECEIVER);
        tryTransmit();
    }
    else {
        if (state == IRadio::TRANSMISSION_STATE_TRANSMITTING)
            txStartedAt = simTime();
        transmissionState = state;
    }
}

void TwinSikMac::purge()
{
    simtime_t now = simTime();
    for (auto it = datagrams.begin(); it != datagrams.end();) {
        if (it->second.doneAt >= 0 && now - it->second.doneAt > retention) {
            delete it->second.packet;
            it = datagrams.erase(it);
        }
        else
            ++it;
    }
}

Packet *TwinSikMac::copyOfDatagram(long id) const
{
    auto it = datagrams.find(id);
    return it == datagrams.end() ? nullptr : it->second.packet->dup();
}

simtime_t TwinSikMac::createdAt(long id) const
{
    auto it = datagrams.find(id);
    return it == datagrams.end() ? SIMTIME_ZERO : it->second.created;
}

// ---------------------------------------------------------------- receive side

void TwinSikMac::handleLowerPacket(Packet *frame)
{
    if (listenOnly) {                   // a receive-only radio: the sniffer took its copy at the radio
        delete frame;
        return;
    }
    if (rxPowerVector->isEnabled()) {   // diagnostics, off unless the vectors are recorded (LiveDiag)
        if (auto power = frame->findTag<SignalPowerInd>())
            rxPowerVector->record(10.0 * std::log10(power->getPower().get() * 1000.0));
        if (auto snir = frame->findTag<SnirInd>())
            rxSnirVector->record(10.0 * std::log10(snir->getMinimumSnir()));
        auto h = frame->peekAtFront<SikHeader>(b(-1), Chunk::PF_ALLOW_INCORRECT);
        auto peer = getSimulation()->getModule(h->getSenderModuleId());
        auto mine = check_and_cast<IMobility *>(getContainingNode(this)->getSubmodule("mobility"));
        if (peer)
            rxDistanceVector->record(mine->getCurrentPosition().distance(
                    check_and_cast<IMobility *>(getContainingNode(peer)->getSubmodule("mobility"))->getCurrentPosition()));
    }
    if (frame->hasBitError()) {         // CRC failure: no ACK, no retransmission; the bytes are gone
        rxErrors++;
        rxErrorVector->record(rxErrors);
        PacketDropDetails details;
        details.setReason(INCORRECTLY_RECEIVED);
        emit(packetDroppedSignal, frame, &details);
        delete frame;
        return;
    }
    if (auto power = frame->findTag<SignalPowerInd>())     // statistics.average_rssi (a last value here)
        lastRssiReg = dbmToRssiRegister(10.0 * std::log10(power->getPower().get() * 1000.0));
    auto header = frame->popAtFront<SikHeader>();
    rxPackets++;
    rxPacketVector->record(rxPackets);
    if (header->getStatistics()) {      // the peer's statistics packet carries its own RSSI (tdm.c:940-951)
        if (auto peer = dynamic_cast<TwinSikMac *>(getSimulation()->getModule(header->getSenderModuleId())))
            remoteRssiReg = peer->rssiRegister();
    }
    nextTxAllowed = simTime();          // tdm.c:687-689: no longer waiting for a preamble
    if (!header->getStatistics()) {     // window != 0: sync_tx_windows (tdm.c:712-719, 356-363)
        int64_t tk = nowTicks();
        TdmState state = stateAt(position(tk), t);
        if (state != TDM_TRANSMIT)
            yieldPeriod = -1;
        bonusPeriod = (state == TDM_RECEIVE && header->getPayloadLength() == 0) ? period(tk) : -1;
        if (header->getPayloadLength() > 0)
            deliver(*header);
    }
    delete frame;
    tryTransmit();
}

void TwinSikMac::deliver(const SikHeader& h)
{
    simtime_t now = simTime();
    int n = h.getPayloadLength();
    RxState& s = rx[h.getSenderModuleId()];
    auto peer = dynamic_cast<TwinSikMac *>(getSimulation()->getModule(h.getSenderModuleId()));
    double backlog = std::max(0.0, (serialOutBusyUntil - now).dbl()) * serialBytesPerS;
    int room = txBufferBytes - 1 - (int)std::ceil(backlog - 1e-9);
    simtime_t start = std::max(now, serialOutBusyUntil);
    if (n > room) {                     // serial.c:366-374 discards what does not fit; tdm.c:778-781 loses framing
        outputOverflow++;
        serialOutBusyUntil = start + SimTime((double)std::max(room, 0) / serialBytesPerS);
        std::set<long> lost;
        for (size_t i = 0; i < h.getSegmentsArraySize(); i++)
            lost.insert(h.getSegments(i).datagram);
        if (s.datagram != -1)
            lost.insert(s.datagram);
        gapLost += lost.size();
        s.datagram = -1;
        return;
    }
    int written = 0;
    for (size_t i = 0; i < h.getSegmentsArraySize(); i++) {
        const SikSegment& seg = h.getSegments(i);
        written += seg.length;
        if (seg.offset == 0) {
            if (s.datagram != -1)       // the rest of the previous datagram never came
                gapLost++;
            s.datagram = seg.datagram;
            s.next = 0;
        }
        if (seg.datagram != s.datagram || seg.offset != s.next) {   // an earlier packet with its bytes was lost
            if (s.datagram != -1 || seg.offset != 0)
                gapLost++;
            s.datagram = -1;
            continue;
        }
        s.next += seg.length;
        if (s.next < seg.datagramLength)
            continue;
        s.datagram = -1;
        Packet *copy = peer ? peer->copyOfDatagram(seg.datagram) : nullptr;
        if (copy == nullptr) {
            missing++;
            continue;
        }
        simtime_t at = start + SimTime((double)written / serialBytesPerS);    // its last byte leaves the serial port
        auto proto = copy->getTag<PacketProtocolTag>()->getProtocol();
        copy->clearTags();
        copy->addTag<PacketProtocolTag>()->setProtocol(proto);
        copy->addTag<DispatchProtocolReq>()->setProtocol(proto);
        copy->addTag<InterfaceInd>()->setInterfaceId(networkInterface->getInterfaceId());
        auto mac = copy->addTag<MacAddressInd>();
        mac->setSrcAddress(h.getTransmitter());
        mac->setDestAddress(networkInterface->getMacAddress());
        copy->setKind(DELIVER_KIND);
        if (delays.size() < 2000000)
            delays.push_back((at - peer->createdAt(seg.datagram)).dbl());
        delivered++;
        scheduleAt(at, copy);
    }
    serialOutBusyUntil = start + SimTime((double)n / serialBytesPerS);
}

void TwinSikMac::handleSelfMessage(cMessage *message)
{
    if (message == tdmTimer) {
        tryTransmit();
        maybeReport();
    }
    else if (message == linkTimer) {
        sendStatistics = true;          // link_update, tdm.c:803-805 and 568
        scheduleAfter(ticks(LINK_UPDATE_TICKS), linkTimer);
        tryTransmit();
    }
    else if (message == lineTimer) {
        while (!line.empty() && line.front().start <= simTime()) {
            LineEntry e = std::move(line.front());
            line.pop_front();
            admit(e);
        }
        if (!line.empty())
            scheduleAt(line.front().start, lineTimer);
    }
    else if (message->getKind() == DELIVER_KIND) {
        auto packet = check_and_cast<Packet *>(message);
        packet->setKind(0);
        sendUp(packet);
    }
    else
        MacProtocolBase::handleSelfMessage(message);
}

// ---------------------------------------------------------------- queue in front (drained at once)

queueing::IPassivePacketSource *TwinSikMac::getProvider(cGate *gate)
{
    return gate->getId() == upperLayerInGateId ? txQueue.get() : nullptr;
}

void TwinSikMac::handleCanPullPacketChanged(cGate *gate)
{
    Enter_Method("handleCanPullPacketChanged");
    while (canDequeuePacket())
        handleUpperPacket(dequeuePacket());
}

void TwinSikMac::handlePullPacketProcessed(Packet *packet, cGate *gate, bool successful)
{
    throw cRuntimeError("TwinSikMac: not supported");
}

void TwinSikMac::finish()
{
    double T = simTime().dbl();
    recordScalar("airRateKbps", airRateKbps);
    recordScalar("txWindowWidthTicks", (double)t.txWindowWidth);
    recordScalar("silencePeriodTicks", (double)t.silencePeriod);
    recordScalar("packetLatencyTicks", (double)t.packetLatency);
    recordScalar("datagramsIn", datagramsIn);
    recordScalar("inputOverflow", inputOverflow);
    recordScalar("txData", txData);
    recordScalar("txBonus", txBonus);
    recordScalar("txYield", txYield);
    recordScalar("txStatistics", txStatistics);
    recordScalar("payloadBytesSent", payloadBytesSent);
    recordScalar("airtimeFraction", T > 0 ? txAirSeconds / T : 0);
    recordScalar("queuedBytesAtEnd", queuedBytes);
    recordScalar("rxPackets", rxPackets);
    recordScalar("rxErrors", rxErrors);
    recordScalar("outputOverflow", outputOverflow);
    recordScalar("gapLost", gapLost);
    recordScalar("missing", missing);
    recordScalar("delivered", delivered);
    recordScalar("radioStatusSent", radioStatusSent);
    recordScalar("radioStatusDeferred", radioStatusDeferred);
    for (auto& [msgid, n] : overflowByMsgid)
        recordScalar(("inputOverflowMsgid" + std::to_string(msgid)).c_str(), n);
    if (radioStatusSent > 0) {
        recordScalar("radioStatusLastTxbuf", lastTxbuf);
        recordScalar("radioStatusMinTxbuf", minTxbuf);
    }
    if (!delays.empty()) {
        std::vector<double> d = delays;
        std::sort(d.begin(), d.end());
        auto q = [&](double p) { return d[std::min(d.size() - 1, (size_t)(p * (d.size() - 1) + 0.5))]; };
        double sum = 0;
        for (double x : d)
            sum += x;
        recordScalar("delayMean", sum / d.size());
        recordScalar("delayP50", q(0.5));
        recordScalar("delayP95", q(0.95));
        recordScalar("delayP99", q(0.99));
        recordScalar("delayMax", d.back());
    }
}

}  // namespace twin
