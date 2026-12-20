// SiK telemetry radio link layer (spec section 4a item 2): the TDM, framing and buffering of the ArduPilot SiK
// firmware (github.com/ArduPilot/SiK, master dc90d9d, Firmware/radio), on one radio of a SiK pair. The radio below
// (APSK, path loss, noise, frame errors) is INET's; this module decides when and what it sends.
//
//   TDM (tdm.c): two radios alternate transmit windows of tx_window_width ticks (16 us), each followed by a silence
//   of silence_period; no carrier sense, no link-layer ACK, no retransmission. A radio with nothing to send sends a
//   zero-length packet and gives up the rest of its window, which the other radio may then use ("bonus").
//   Framing (packet.c): serial bytes are gathered into packets of at most max_data_packet_length bytes, MAVLink
//   frames kept whole; a frame that does not fit what is left of the window waits for the next window.
//   Buffers (serial.c): a datagram from the host enters the radio's serial input buffer at SERIAL_SPEED and is
//   dropped when the buffer cannot hold it; received bytes leave through the serial output buffer at SERIAL_SPEED,
//   and a packet that does not fit it is lost.
//   RADIO_STATUS (packet.c:81-103, 157-160; tdm.c:663-667; mavlink.c MAVLink_report; serial.c:533-538): when a
//   MAVLink HEARTBEAT from the host goes into a packet, the radio writes one RADIO_STATUS (sysid '3', compid 'D')
//   to its host at the next serial frame boundary: txbuf = free serial input buffer in percent, which ArduPilot
//   uses to slow its streams (GCS_Common.cpp handle_radio_status). In the twin it reaches the host as a UDP
//   datagram from the peer endpoint the host talks to.
//
// What the emulation adds: the hosts exchange IP/UDP datagrams, the radios carry only their payload (the MAVLink
// bytes, as SiK does on a serial line). The receiving MAC delivers the sender's datagram once all of its bytes have
// arrived in order; a datagram with a missing byte is lost, as a MAVLink frame with a gap is.
// Not modelled (stated with the twin): frequency hopping (each pair has a fixed channel), link acquisition (the two
// radios start in sync), the PROTOCOL_VERSION handshake answer (seen_mavlink = 3), RTS/CTS, ECC, AES, LBT. RSSI
// in RADIO_STATUS is the last received packet's (SiK averages it), on the scale dBm = RSSI / 1.9 - 127.
#ifndef TWIN_TWINSIKMAC_H
#define TWIN_TWINSIKMAC_H

#include <cstdint>
#include <deque>
#include <map>
#include <vector>

#include "inet/linklayer/base/MacProtocolBase.h"
#include "inet/linklayer/common/MacAddress.h"
#include "inet/linklayer/contract/IMacProtocol.h"
#include "inet/physicallayer/wireless/common/contract/packetlevel/IRadio.h"
#include "inet/queueing/contract/IActivePacketSink.h"
#include "SikFrame_m.h"

namespace twin {

extern const inet::Protocol sikTdm;

class TwinSikMac : public inet::MacProtocolBase, public inet::IMacProtocol, public inet::queueing::IActivePacketSink
{
  public:
    enum TdmState { TDM_TRANSMIT = 0, TDM_SILENCE1 = 1, TDM_RECEIVE = 2, TDM_SILENCE2 = 3 };   // tdm.c:53

    static constexpr double TICK_S = 16e-6;     // timer2 tick, 16 us (tdm.c:297)

    struct Timing {
        int64_t ticksPerByte = 0, packetLatency = 0, silencePeriod = 0, txWindowWidth = 0;
        int maxDataPacketLength = 0, mavMaxXmit = 0;
    };
    /** The firmware's TDM timing (tdm.c:1176-1244) for an air rate in kbit/s. */
    static Timing timing(int airRateKbps, int preambleNibbles, int maxWindowMs, bool hopping);

  protected:
    struct Datagram {
        inet::Packet *packet = nullptr;        // the host's IP datagram, as it reached this radio
        std::vector<uint8_t> air;              // its bytes on air (UDP payload, else the whole datagram)
        omnetpp::simtime_t created;
        int sent = 0;                          // air bytes already transmitted
        omnetpp::simtime_t doneAt = -1;        // all bytes transmitted
        bool udp = false;                      // its UDP endpoints (RADIO_STATUS answers the sender of a heartbeat)
        inet::Ipv4Address src, dst;
        int srcPort = -1, dstPort = -1;
    };
    struct Unit {                              // a MAVLink frame (kept whole) or a run of other bytes
        long datagram;
        int offset, length;
        bool frame;
        omnetpp::simtime_t availableAt;        // a frame: its last byte has arrived; a run: its first byte has
        bool streaming = false;                // a run of other bytes: sent as its bytes arrive (packet.c:363-368)
        omnetpp::simtime_t lineStart;          // when the datagram's first byte began to cross the serial line
    };
    struct RxState { long datagram = -1; int next = 0; };
  public:
    int rssiRegister() const { return lastRssiReg; }    // what this radio reports as its own average RSSI
  protected:

    // parameters
    int airRateKbps = 64, serialBytesPerS = 5760, rxBufferBytes = 1850, txBufferBytes = 645, phase = 0;
    bool mavlinkFraming = true, listenOnly = false;
    omnetpp::simtime_t retention;
    Timing t;
    int64_t round = 0;
    int64_t epoch = 0;                  // ticks: this pair's TDM clock offset (tdmEpochFraction of a round)

    inet::physicallayer::IRadio *radio = nullptr;
    inet::physicallayer::IRadio::TransmissionState transmissionState =
            inet::physicallayer::IRadio::TRANSMISSION_STATE_UNDEFINED;
    omnetpp::cMessage *tdmTimer = nullptr, *linkTimer = nullptr;
    // Datagrams waiting for the serial line into this radio: their bytes reach the radio's serial input buffer at
    // the line rate (serialSpeed, 8N1), one datagram after another. A datagram is admitted to the buffer, or
    // overflows it, when its first byte starts to cross; each MAVLink frame in it can be sent once its own last
    // byte has arrived, and other bytes as they arrive (packet.c:308-368). Until its turn on the line a datagram is
    // on the sender's side (its UART), not in the radio's buffer.
    struct LineEntry { inet::Packet *packet; std::vector<uint8_t> air; omnetpp::simtime_t arrived, end, start; };
    std::deque<LineEntry> line;
    omnetpp::cMessage *lineTimer = nullptr;
    void admit(LineEntry& e);

    // sender side
    std::map<long, Datagram> datagrams;
    std::deque<Unit> units;
    long nextDatagram = 0;
    int queuedBytes = 0;
    omnetpp::simtime_t serialInBusyUntil, nextTxAllowed, txStartedAt = -1;
    // A packet may start no earlier than this after the radio's previous one ended. INET places a whole
    // transmission at its start position (ApskScalarTransmitter.cc:47-48: start and end position both read at the
    // start), so when the radio moves toward a receiver during packet n, packet n+1 (sent the instant n ends)
    // arrives up to v x duration / c before n's computed end: ~1.5 ns at 15 m/s over 30 ms, more after a position
    // step. The receiver is still busy with n, so n+1 is never received (smoke_twin6: 39 % of a drone's packets
    // vanished on the way back, none on the way out), and n is hit by n+1 at equal power. Real packets of one
    // transmitter arrive in the order and spacing they were sent; SiK leaves software and synthesizer settling
    // time between them anyway (tdm.c:1000-1003: "The receivers don't cope well with back to back packets").
    // 1 us covers a 300 m position step and is 0.06 bit at 64 kbit/s, so it changes no airtime result.
    static constexpr double OWN_PACKET_GUARD_S = 1e-6;
    const omnetpp::simtime_t OWN_PACKET_GUARD = omnetpp::SimTime(OWN_PACKET_GUARD_S);
    omnetpp::simtime_t ownGuardUntil;
    int64_t yieldPeriod = -1, bonusPeriod = -1;
    bool sendStatistics = false;

    // receiver side
    std::map<int, RxState> rx;                 // per sending MAC
    omnetpp::simtime_t serialOutBusyUntil;

    // RADIO_STATUS toward this radio's serial port (SiK mavlink.c MAVLink_report): the emulated hosts talk UDP, so
    // the report goes to the endpoint whose datagrams this radio carries, as if from the far end it talks to
    bool injectRadioStatus = false;
    int seenMavlink = 0;                       // packet.c:73, set by check_response (packet.c:81-103)
    uint8_t reportSeq = 0;
    bool haveEndpoint = false;
    inet::Ipv4Address localAddr, peerAddr;     // the local host (its datagrams come in from above) and its peer
    int localPort = 0, peerPort = 0;
    int lastRssiReg = 0, remoteRssiReg = 0, noiseReg = 0;
    long radioStatusSent = 0, radioStatusDeferred = 0;
    int lastTxbuf = -1, minTxbuf = 101;
    std::map<int, long> overflowByMsgid;       // diagnostics: which MAVLink messages the input buffer dropped
    // created in initialize(), so they are registered under this module's path (a member cOutVector is registered
    // while the parent module is being built, under the parent's path); owned and deleted by the module
    omnetpp::cOutVector *overflowTimes = nullptr, *txbufVector = nullptr;
    // diagnostics (vectors are off unless enabled): CRC errors (running count), airtime of each transmission,
    // serial input buffer fill after each datagram
    omnetpp::cOutVector *rxErrorVector = nullptr, *airtimeVector = nullptr, *queueVector = nullptr,
            *rxPacketVector = nullptr;
    // per received frame, good or not: its power (dBm), its minimum SNIR (dB) and the sender's distance (m)
    omnetpp::cOutVector *rxPowerVector = nullptr, *rxSnirVector = nullptr, *rxDistanceVector = nullptr;
    void checkResponse(const Datagram& d, int offset, int length);
    void maybeReport();
    void sendReport(const std::vector<uint8_t>& frame);

    // counters (scalars at the end)
    long datagramsIn = 0, inputOverflow = 0, txData = 0, txBonus = 0, txYield = 0, txStatistics = 0;
    long rxPackets = 0, rxErrors = 0, outputOverflow = 0, gapLost = 0, delivered = 0, missing = 0;
    double txAirSeconds = 0, payloadBytesSent = 0;
    std::vector<double> delays;

    virtual int numInitStages() const override { return inet::NUM_INIT_STAGES; }
    virtual void initialize(int stage) override;
    virtual void finish() override;
    virtual void configureNetworkInterface() override;

    virtual void handleUpperPacket(inet::Packet *packet) override;
    virtual void handleLowerPacket(inet::Packet *packet) override;
    virtual void handleSelfMessage(omnetpp::cMessage *message) override;
    virtual void receiveSignal(omnetpp::cComponent *source, omnetpp::simsignal_t signal, omnetpp::intval_t value,
                               omnetpp::cObject *details) override;

    // TDM clock: both radios of a pair share it; phase 1 is half a round later (the other radio's view)
    int64_t nowTicks() const;
    int64_t shifted(int64_t ticks) const { return ticks + epoch + phase * (t.txWindowWidth + t.silencePeriod); }
    int64_t position(int64_t ticks) const { return shifted(ticks) % round; }
    int64_t period(int64_t ticks) const;
    static TdmState stateAt(int64_t pos, const Timing& t);
    int64_t remainingAt(int64_t pos) const;
    omnetpp::simtime_t nextTransmitWindow(int64_t ticks) const;

    std::vector<uint8_t> airBytes(inet::Packet *packet) const;
    void splitUnits(long id, const std::vector<uint8_t>& air, omnetpp::simtime_t availableAt);
    std::vector<SikSegment> nextPacket(int maxXmit);
    void tryTransmit();
    void wakeAt(omnetpp::simtime_t when);
    void transmit(const std::vector<SikSegment>& segments, int payloadLength, bool bonus, bool statistics);
    void purge();
    void deliver(const SikHeader& header);

  public:
    TwinSikMac() {}
    virtual ~TwinSikMac();
    /** A copy of a datagram this MAC sent (nullptr once forgotten). */
    inet::Packet *copyOfDatagram(long id) const;
    omnetpp::simtime_t createdAt(long id) const;

    // IActivePacketSink
    virtual inet::queueing::IPassivePacketSource *getProvider(omnetpp::cGate *gate) override;
    virtual void handleCanPullPacketChanged(omnetpp::cGate *gate) override;
    virtual void handlePullPacketProcessed(inet::Packet *packet, omnetpp::cGate *gate, bool successful) override;
};

}  // namespace twin

#endif
