package twin;

import inet.node.inet.AdhocHost;
import inet.node.inet.Router;
import inet.node.inet.StandardHost;

// A swarm drone's network side: the companion with both radios, its flight controller's container behind eth0.
// wlan0 = mesh (802.11a ad hoc + AODV), wlan1 = telemetry (APSK, CSMA/CA); IP forwarding between them and eth0.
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
        wlan[1].mac.typename = "CsmaCaMac";
        wlan[1].queue.typename = "DropTailQueue";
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

// The ground station's network side: telemetry radio (wlan0) and the GCS container behind eth0.
module TwinGcs extends Router
{
    parameters:
        @display("i=device/antennatower");
        string meshInterface = "";
        string telemetryInterface = "wlan0";
        bool livePosition = false;
        numWlanInterfaces = 1;
        hasUdp = true;
        numApps = 1;
        app[0].typename = "TwinProbeApp";
        mobility.typename = "LivePositionMobility";
        wlan[0].typename = "WirelessInterface";
        wlan[0].radio.typename = "ApskScalarRadio";
        wlan[0].mac.typename = "CsmaCaMac";
        wlan[0].queue.typename = "DropTailQueue";
        wlan[0].radio.radioMediumModule = "telemetryMedium";
}

// The simulated attacker: a mesh radio with AODV (it talks to the swarm only as a mesh peer) and a telemetry radio
// with no IP address, so nothing is ever sent on it (no route, no ARP; frames to other stations get no ACK): it
// overhears the GCS link. SniffTap counts any transmission on it, and one fails the twin's health. (INET 4.5.4's
// initialRadioMode = receiver crashes in the radio medium's cache at initialization, so the MAC's own receiver
// mode is relied on instead.) It forwards nothing.
module TwinAttacker extends AdhocHost
{
    parameters:
        @display("i=device/laptop");
        string meshInterface = "wlan0";
        string telemetryInterface = "";
        bool livePosition = true;
        forwarding = false;
        numWlanInterfaces = 2;
        hasUdp = true;
        numApps = 1;
        app[0].typename = "TwinProbeApp";
        mobility.typename = "LivePositionMobility";
        wlan[0].typename = "Ieee80211Interface";
        wlan[0].radio.radioMediumModule = "meshMedium";
        wlan[1].typename = "WirelessInterface";
        wlan[1].radio.typename = "ApskScalarRadio";
        wlan[1].mac.typename = "CsmaCaMac";
        wlan[1].queue.typename = "DropTailQueue";
        wlan[1].radio.radioMediumModule = "telemetryMedium";
    submodules:
        aodv: TwinAodv {
            parameters:
                interface = "wlan0";
                @display("p=825,226");
        }
        sniff: SniffTap {
            parameters:
                radios = "mesh=^.wlan[0].radio telemetry=^.wlan[1].radio";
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
