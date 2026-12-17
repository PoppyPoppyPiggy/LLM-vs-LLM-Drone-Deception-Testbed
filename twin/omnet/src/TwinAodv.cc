#include "TwinAodv.h"

#include "inet/common/ModuleAccess.h"
#include "inet/linklayer/common/InterfaceTag_m.h"
#include "inet/networklayer/common/L3Tools.h"
#include "inet/networklayer/contract/IInterfaceTable.h"

namespace twin {

using namespace omnetpp;
using namespace inet;

Define_Module(TwinAodv);
Define_Module(TapGuard);

static bool inPrefix(const L3Address& a, const Ipv4Address& prefix, int len)
{
    if (a.getType() != L3Address::IPv4)
        return false;
    return a.toIpv4().prefixMatches(prefix, len);
}

void TwinAodv::initialize(int stage)
{
    if (stage == INITSTAGE_LOCAL) {
        meshPrefix = Ipv4Address(par("meshPrefix").stringValue());
        meshPrefixLength = par("meshPrefixLength");
    }
    aodv::Aodv::initialize(stage);
}

bool TwinAodv::outsideMesh(Packet *datagram) const
{
    const auto& header = getNetworkProtocolHeader(datagram);
    const L3Address& dest = header->getDestinationAddress();
    if (dest.isBroadcast() || dest.isMulticast())
        return false;          // AODV's own control traffic: unchanged
    return !inPrefix(dest, meshPrefix, meshPrefixLength);
}

INetfilter::IHook::Result TwinAodv::datagramPreRoutingHook(Packet *datagram)
{
    if (outsideMesh(datagram))
        return ACCEPT;
    return aodv::Aodv::datagramPreRoutingHook(datagram);
}

INetfilter::IHook::Result TwinAodv::datagramForwardHook(Packet *datagram)
{
    if (outsideMesh(datagram))
        return ACCEPT;
    return aodv::Aodv::datagramForwardHook(datagram);
}

INetfilter::IHook::Result TwinAodv::datagramLocalOutHook(Packet *datagram)
{
    if (outsideMesh(datagram))
        return ACCEPT;
    return aodv::Aodv::datagramLocalOutHook(datagram);
}

void TapGuard::initialize(int stage)
{
    if (stage == INITSTAGE_LOCAL) {
        meshPrefix = Ipv4Address(par("meshPrefix").stringValue());
        meshPrefixLength = par("meshPrefixLength");
        meshInterface = par("meshInterface").stdstringValue();
        WATCH(drops);
    }
    else if (stage == INITSTAGE_NETWORK_LAYER) {
        auto netfilter = getModuleFromPar<INetfilter>(par("networkProtocolModule"), this);
        netfilter->registerHook(-10, this);     // before AODV (priority 0)
    }
}

INetfilter::IHook::Result TapGuard::datagramForwardHook(Packet *datagram)
{
    Enter_Method("datagramForwardHook");
    const auto& header = getNetworkProtocolHeader(datagram);
    const L3Address& src = header->getSourceAddress();
    const L3Address& dest = header->getDestinationAddress();
    if (dest.isBroadcast() || dest.isMulticast() || inPrefix(dest, meshPrefix, meshPrefixLength))
        return ACCEPT;                          // stays on the mesh
    bool fromMeshIf = false;
    if (auto ind = datagram->findTag<InterfaceInd>()) {
        auto ift = getModuleFromPar<IInterfaceTable>(par("interfaceTableModule"), this);
        if (auto ie = ift->getInterfaceById(ind->getInterfaceId()))
            fromMeshIf = meshInterface == ie->getInterfaceName();
    }
    if (fromMeshIf || inPrefix(src, meshPrefix, meshPrefixLength)) {
        drops++;
        EV_WARN << "TapGuard: dropped " << src << " -> " << dest << " (mesh traffic toward a container/telemetry)\n";
        return DROP;
    }
    return ACCEPT;
}

}  // namespace twin
