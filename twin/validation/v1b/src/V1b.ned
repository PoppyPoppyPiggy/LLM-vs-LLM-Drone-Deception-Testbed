package v1b;

import inet.applications.contract.IApp;
import inet.networklayer.configurator.ipv4.Ipv4NetworkConfigurator;
import inet.node.inet.StandardHost;
import inet.physicallayer.wireless.apsk.packetlevel.ApskScalarRadioMedium;

// Sends MAVLink v2 frames as UDP payloads (validation only), or replays a measured telemetry stream.
simple V1bMavApp like IApp
{
    parameters:
        @class(v1b::V1bMavApp);
        string destAddress;
        int destPort;
        int localPort = default(-1);
        int frameBytes = default(37);        // 12..267, or 280 = signed frame with a 255-byte payload
        int count = default(0);              // 0: no limit
        double startTime @unit(s) = default(1s);
        double stopTime @unit(s) = default(-1s);
        volatile double sendInterval @unit(s) = default(1s);   // unused when traceFile is set
        string traceFile = default("");      // "gap_s size" lines: replay a measured telemetry stream
    gates:
        input socketIn;
        output socketOut;
}

// One SiK pair of the twin: two hosts whose only interface is a telemetry radio with TwinSikMac.
network V1bSikPair
{
    submodules:
        configurator: Ipv4NetworkConfigurator { @display("p=50,50"); }
        radioMedium: ApskScalarRadioMedium { @display("p=50,120"); }
        a: StandardHost { @display("p=200,100"); }
        b: StandardHost { @display("p=400,100"); }
}
