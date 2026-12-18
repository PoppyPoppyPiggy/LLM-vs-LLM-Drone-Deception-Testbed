package twin;

import inet.applications.contract.IApp;
import inet.linklayer.base.MacProtocolBase;
import inet.linklayer.contract.IMacProtocol;
import inet.mobility.base.MovingMobilityBase;
import inet.physicallayer.wireless.common.contract.packetlevel.IPathLoss;
import inet.routing.aodv.Aodv;

// Live positions from hdsim's mirror (drones) and hdsim (attacker); dead reckoning between fixes.
simple LivePositionMobility extends MovingMobilityBase
{
    parameters:
        @class(twin::LivePositionMobility);
        double initialX @unit(m) = default(0m);
        double initialY @unit(m) = default(0m);
        double initialZ @unit(m) = default(0m);
        double maxExtrapolation @unit(s) = default(1s);   // dead reckoning stops after this long without a fix
        double maxVelocityGap @unit(s) = default(3s);     // fixes further apart than this give no velocity
}

// Log-distance path loss with Nakagami-m fading (Yanmaz et al., IEEE INFOCOM 2013, 802.11a ch. 48 air-to-air).
module LogDistanceNakagami like IPathLoss
{
    parameters:
        @class(twin::LogDistanceNakagami);
        @display("i=block/control");
        double referenceLoss @unit(dB) = default(46.4dB);  // PL(d0)
        double referenceDistance @unit(m) = default(1m);    // d0
        double alpha = default(2.03);                       // path loss exponent
        double shapeFactor = default(4.05);                 // Nakagami m; 1 = Rayleigh; <= 0 = no fading
}

// AODV for the mesh subnet only; everything else goes to IP's static routes untouched.
simple TwinAodv extends Aodv
{
    parameters:
        @class(twin::TwinAodv);
        string meshPrefix = default("10.40.0.0");
        int meshPrefixLength = default(24);
}

// Nothing that came from the mesh is forwarded toward a container or the telemetry side.
simple TapGuard
{
    parameters:
        @class(twin::TapGuard);
        @display("i=block/filter");
        string meshPrefix = default("10.40.0.0");
        int meshPrefixLength = default(24);
        string meshInterface = default("wlan0");
        string networkProtocolModule = default("^.ipv4.ip");
        string interfaceTableModule = default("^.interfaceTable");
}

// Sends and consumes the gateway's sized probe/reply packets.
simple TwinProbeApp like IApp
{
    parameters:
        @class(twin::TwinProbeApp);
        @display("i=block/app");
        int port = default(47900);
        int timeToLive = default(64);
        string gatewayModule = default("^.^.gateway");
    gates:
        input socketIn @labels(UdpCommand/up);
        output socketOut @labels(UdpCommand/down);
}

// Records every frame the listed radios decode ("medium=path ...").
simple SniffTap
{
    parameters:
        @class(twin::SniffTap);
        @display("i=block/sink");
        string radios;
        string listenOnly = default("");               // media on which the node must never transmit
        int maxFrames = default(50000);
        int maxPayloadBytes = default(300);
        string gatewayModule = default("^.^.gateway");
}

// hdsim's gateway: JSON lines on 127.0.0.1:port (hdsim/twin/protocol.py).
simple TwinGateway
{
    parameters:
        @class(twin::TwinGateway);
        @display("i=block/dispatch");
        int port = default(47800);
        string bindAddress = default("127.0.0.1");
        string hosts;                                  // INET node names that answer probes (gcs fc1 .. atk)
        double originLat;                              // deg: the twin's local origin (the swarm's home)
        double originLon;
        double originAlt @unit(m);                     // AMSL; z = alt - originAlt
        string meshMedium = default("meshMedium");
        double lostTimeout @unit(s) = default(6s);     // under the client's 10 s
        double positionsMaxAge @unit(s) = default(2s);
        double lagBound @unit(s) = default(5ms);       // spec section 5: real-time lag p99 must stay under 5 ms
        int maxSniffFrames = default(500);
        int maxAnswerBytes = default(60000);           // one answer line stays under asyncio's 64 KiB limit
}

// SiK telemetry radio link layer (ArduPilot/SiK master dc90d9d, Firmware/radio): TDM windows, MAVLink framing,
// serial buffers; no ACK, no retransmission. Defaults are SiK's; radio.ini sets and cites each value.
simple TwinSikMac extends MacProtocolBase like IMacProtocol
{
    parameters:
        @class(twin::TwinSikMac);
        @display("i=block/rxtx");
        string address @mutable = default("auto");
        int mtu @unit(B) = default(1500B);
        int airRate = default(64);                    // AIR_SPEED, kbit/s (parameters.c:59)
        int serialSpeed = default(57600);             // SERIAL_SPEED 57 = 57600 baud (parameters.c:58)
        bool ecc = default(false);                    // ECC (parameters.c:62); true is not modelled
        bool mavlinkFraming = default(true);          // MAVLINK (parameters.c:63)
        int maxWindow = default(131);                 // MAX_WINDOW, ms (parameters.c:72)
        int preambleNibbles = default(16);            // radio_443x.c:857
        bool hopping = default(true);                 // NUM_CHANNELS > 1: the 0.4 s regulatory cap applies
        int serialInputBuffer = default(1850);        // RX_BUFF_MAX, bytes (serial.c:61)
        int serialOutputBuffer = default(645);        // TX_BUFF_MAX, bytes (serial.c:62)
        int tdmPhase = default(0);                    // 0 or 1: which half of the TDM round is this radio's window
        double tdmEpochFraction = default(0);         // [0, 1): where this pair's TDM round starts; pairs differ
        bool listenOnly = default(false);             // a receive-only radio (the attacker's capture)
        bool injectRadioStatus = default(false);      // RADIO_STATUS to the host on each HEARTBEAT (mavlink.c)
        double noiseFloorDbm = default(-118);         // the noise RADIO_STATUS reports (radio.ini backgroundNoise)
        double retention @unit(s) = default(5s);      // bookkeeping: how long sent datagrams stay for the receiver
}

// Offline stand-in for a MAVLink stream (one MAVLink 2 frame per UDP datagram, one periodic stream per type).
simple TwinMavLoadApp like IApp
{
    parameters:
        @class(twin::TwinMavLoadApp);
        @display("i=block/app");
        int localPort = default(14550);
        string destAddresses = default("");           // space-separated; empty: receive only
        int destPort = default(14550);
        string streams = default("");                 // "payloadBytes@hz ..."
        int sysid = default(1);
        double startTime @unit(s) = default(2s);
    gates:
        input socketIn @labels(UdpCommand/up);
        output socketOut @labels(UdpCommand/down);
}
