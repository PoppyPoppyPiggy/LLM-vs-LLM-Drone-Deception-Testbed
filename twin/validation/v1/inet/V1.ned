
import inet.applications.udpapp.UdpEchoApp;
import inet.networklayer.configurator.ipv4.Ipv4NetworkConfigurator;
import inet.node.inet.AdhocHost;
import inet.physicallayer.wireless.ieee80211.packetlevel.Ieee80211ScalarRadioMedium;

// V1 network validation, INET side (spec section 6): the twin's mesh radio between two hosts at a fixed distance,
// the same pair, channel and traffic as twin/validation/v1/v1_hwsim.sh runs on mac80211_hwsim + wmediumd.
// Region tags survive UdpEchoApp's clearTags(), so dataAge of the echoed packet is the one-way delay.
simple V1EchoApp extends UdpEchoApp
{
    @statistic[oneWay](title="one-way delay"; source="dataAge(packetSent)"; unit=s; record=vector; interpolationmode=none);
}

// V1 under load: radio c at (0 m, 10 m) sends Poisson background UDP to b (as v1_hwsim.sh load).
network V1Loaded extends V1Pair
{
    submodules:
        c: AdhocHost { @display("p=200,200"); }
}

network V1Pair
{
    submodules:
        configurator: Ipv4NetworkConfigurator { @display("p=50,50"); }
        radioMedium: Ieee80211ScalarRadioMedium { @display("p=50,120"); }
        a: AdhocHost { @display("p=200,100"); }
        b: AdhocHost { @display("p=400,100"); }
}
