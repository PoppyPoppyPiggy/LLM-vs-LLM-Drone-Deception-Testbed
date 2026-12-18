package twin;

import inet.node.inet.AdhocHost;
import inet.node.inet.Router;
import inet.node.inet.StandardHost;

// A swarm drone's network side: the companion with both radios, its flight controller's container behind eth0.
// wlan0 = mesh (802.11a ad hoc + AODV), wlan1 = telemetry (APSK radio, SiK TDM link layer: this drone's own SiK
// pair with the GCS);
// IP forwarding between them and eth0.
module TwinDrone extends Router
{
    parameters:
        @display("i=misc/drone");
        string meshInterface = "wlan0";
        string telemetryInterface = "wlan1";
        bool livePosition = true;
        numWlanInterfaces = 2;
        hasUdp = true;
        numApps = 1;
        app[0].typename = "TwinProbeApp";
        mobility.typename = "LivePositionMobility";
        wlan[0].typename = "Ieee80211Interface";
        wlan[0].mgmt.typename = "Ieee80211MgmtAdhoc";
        wlan[0].agent.typename = "";
        wlan[0].radio.radioMediumModule = "meshMedium";
        wlan[1].typename = "WirelessInterface";
        wlan[1].radio.typename = "ApskScalarRadio";
        wlan[1].mac.typename = "TwinSikMac";
        wlan[1].mac.tdmPhase = 1;                          // the pair's GCS radio holds phase 0
        wlan[1].queue.typename = "PacketQueue";            // TwinSikMac drains it into its serial input buffer
        wlan[1].radio.radioMediumModule = "telemetryMedium";
    submodules:
        aodv: TwinAodv {
            parameters:
                interface = "wlan0";
                @display("p=825,226");
        }
        guard: TapGuard {
            parameters:
                meshInterface = "wlan0";
                @display("p=975,226");
        }
    connections:
        aodv.socketOut --> at.in++;
        aodv.socketIn <-- at.out++;
}

// The ground station's network side: one telemetry radio per drone (wlan[i-1] pairs with fc i, each SiK pair on
// its own channel; the generator sets the count, the interface list and the frequencies) and the GCS container
// behind eth0.
module TwinGcs extends Router
{
    parameters:
        @display("i=device/antennatower");
        string meshInterface = "";
        string telemetryInterface = default("wlan0");     // space-separated: every telemetry radio
        bool livePosition = false;
        numWlanInterfaces = default(1);
        hasUdp = true;
        numApps = 1;
        app[0].typename = "TwinProbeApp";
        mobility.typename = "LivePositionMobility";
        wlan[*].typename = "WirelessInterface";
        wlan[*].radio.typename = "ApskScalarRadio";
        wlan[*].mac.typename = "TwinSikMac";
        wlan[*].mac.tdmPhase = 0;
        wlan[*].queue.typename = "PacketQueue";
        wlan[*].radio.radioMediumModule = "telemetryMedium";
}

// The simulated attacker: a mesh radio with AODV (it talks to the swarm only as a mesh peer) and, for the telemetry
// band, one receiver per SiK pair's channel (a wideband SDR capture of the band), wlan[1..N], none with an IP
// address and a listen-only TwinSikMac, so nothing is ever sent on them (SiK has no ACK): it overhears every GCS
// link. SniffTap counts any transmission on them, and one fails the twin's health. (INET 4.5.4's
// initialRadioMode = receiver crashes in the radio medium's cache at initialization, so the MAC's own receiver
// mode is relied on instead.) It forwards nothing. The generator sets the count and SniffTap's radio list.
module TwinAttacker extends AdhocHost
{
    parameters:
        @display("i=device/laptop");
        string meshInterface = "wlan0";
        string telemetryInterface = "";
        bool livePosition = true;
        forwarding = false;
        numWlanInterfaces = default(2);
        hasUdp = true;
        numApps = 1;
        app[0].typename = "TwinProbeApp";
        mobility.typename = "LivePositionMobility";
        wlan[0].typename = "Ieee80211Interface";
        wlan[0].radio.radioMediumModule = "meshMedium";
        wlan[1..].typename = "WirelessInterface";
        wlan[1..].radio.typename = "ApskScalarRadio";
        wlan[1..].mac.typename = "TwinSikMac";
        wlan[1..].mac.listenOnly = true;
        wlan[1..].queue.typename = "PacketQueue";
        wlan[1..].radio.radioMediumModule = "telemetryMedium";
    submodules:
        aodv: TwinAodv {
            parameters:
                interface = "wlan0";
                @display("p=825,226");
        }
        sniff: SniffTap {
            parameters:
                radios = default("mesh=^.wlan[0].radio telemetry=^.wlan[1].radio");
                listenOnly = "telemetry";
                @display("p=975,226");
        }
    connections:
        aodv.socketOut --> at.in++;
        aodv.socketIn <-- at.out++;
}

// A container's stand-in: its eth0 is the container's own lab0, read and written through the TAP
// (ExtUpperEthernetInterface; the pattern proven in Digital_tiwn_by_omnet's RealEndpoint). The INET node adds no
// traffic of its own; its address and MAC are the container's. The offline configuration swaps the interface
// for a simulated one so the network can be checked without containers.
module TwinContainer extends StandardHost
{
    parameters:
        @display("i=device/server2");
        numApps = default(0);
        hasTcp = false;
        hasUdp = default(false);
        eth[*].typename = default("ExtUpperEthernetInterface");
        eth[*].mtu = default(1500B);
}
