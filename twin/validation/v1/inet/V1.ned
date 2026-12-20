
import inet.networklayer.configurator.ipv4.Ipv4NetworkConfigurator;
import inet.node.inet.AdhocHost;
import inet.physicallayer.wireless.ieee80211.packetlevel.Ieee80211ScalarRadioMedium;

// V1 network validation, INET side (spec section 6): the twin's mesh radio between two hosts at a fixed distance,
// the same pair, channel, positions and traffic as twin/validation/v1/v1_hwsim.sh runs on mac80211_hwsim + wmediumd.
// b records the one-way delay of a's UDP probes (UdpSink endToEndDelay = dataAge), as echo.py recv does on hwsim;
// nothing is echoed back on either side.
network V1Pair
{
    submodules:
        configurator: Ipv4NetworkConfigurator { @display("p=50,50"); }
        radioMedium: Ieee80211ScalarRadioMedium { @display("p=50,120"); }
        a: AdhocHost { @display("p=400,100"); }
        b: AdhocHost { @display("p=200,100"); }
}

// V1 under load: the 8 other drones of the swarm at their measured formation offsets send Poisson background UDP
// to b (as v1_hwsim.sh load).
network V1Loaded extends V1Pair
{
    submodules:
        s[8]: AdhocHost { @display("p=200,200,row,60"); }
}
