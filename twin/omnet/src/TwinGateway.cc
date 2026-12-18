#include "TwinGateway.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstring>
#include <sstream>

#include "inet/networklayer/contract/IInterfaceTable.h"
#include "inet/networklayer/ipv4/Ipv4InterfaceData.h"
#include "inet/physicallayer/wireless/common/base/packetlevel/FlatReceiverBase.h"
#include "inet/physicallayer/wireless/common/base/packetlevel/FlatTransmitterBase.h"
#include "inet/physicallayer/wireless/common/contract/packetlevel/IRadio.h"
#include "inet/physicallayer/wireless/common/contract/packetlevel/IRadioMedium.h"
#include "LivePositionMobility.h"
#include "SniffTap.h"
#include "TwinAodv.h"
#include "TwinProbeApp.h"
#include "TwinRealTimeScheduler.h"

namespace twin {

using namespace omnetpp;
using namespace inet;
using namespace inet::physicallayer;

Define_Module(TwinGateway);

static const double M_PER_DEG = 111320.0;   // the projection hdsim/twin/gcs.py uses

TwinGateway::~TwinGateway()
{
    for (auto& p : pending)
        cancelAndDelete(p.second.timeout);
    cancelAndDelete(closeMsg);
    for (auto& c : clients)
        ::close(c.fd);
    if (listenFd >= 0)
        ::close(listenFd);
}

void TwinGateway::initialize(int stage)
{
    if (stage == INITSTAGE_LOCAL) {
        originLat = par("originLat");
        originLon = par("originLon");
        originAlt = par("originAlt");
        lostTimeout = par("lostTimeout");
        positionsMaxAge = par("positionsMaxAge");
        lagBoundMs = par("lagBound").doubleValue() * 1000.0;
        maxSniffFrames = par("maxSniffFrames");
        closeMsg = new cMessage("closeClients");
        WATCH(requests);
        WATCH(answers);
        WATCH(lost);
    }
    else if (stage == INITSTAGE_LAST) {
        collectHosts();
        rts = dynamic_cast<RealTimeScheduler *>(getSimulation()->getScheduler());
        twinRts = dynamic_cast<TwinRealTimeScheduler *>(rts);
        if (twinRts)
            twinRts->setLagBoundMs(lagBoundMs);
        if (rts == nullptr)
            EV_WARN << "TwinGateway: not running under a real-time scheduler; the gateway socket is not opened\n";
        else
            openServer();
    }
}

void TwinGateway::collectHosts()
{
    std::istringstream in(par("hosts").stdstringValue());
    std::string name;
    cModule *network = getSystemModule();
    while (in >> name) {
        Host h;
        h.name = name;
        h.module = network->getSubmodule(name.c_str());
        if (h.module == nullptr)
            throw cRuntimeError("TwinGateway: no node '%s' in the network", name.c_str());
        for (int i = 0; h.module->getSubmodule("app", i) != nullptr; i++)
            if (auto app = dynamic_cast<TwinProbeApp *>(h.module->getSubmodule("app", i)))
                h.app = app;
        if (h.app == nullptr)
            throw cRuntimeError("TwinGateway: node '%s' has no TwinProbeApp", name.c_str());
        h.mobility = dynamic_cast<LivePositionMobility *>(h.module->getSubmodule("mobility"));
        h.sniff = dynamic_cast<SniffTap *>(h.module->getSubmodule("sniff"));
        h.guard = dynamic_cast<TapGuard *>(h.module->getSubmodule("guard"));
        auto ift = check_and_cast<IInterfaceTable *>(h.module->getSubmodule("interfaceTable"));
        std::string meshName = h.module->par("meshInterface").stdstringValue();
        std::string teleName = h.module->par("telemetryInterface").stdstringValue();
        if (!meshName.empty()) {
            h.meshIf = ift->findInterfaceByName(meshName.c_str());
            if (h.meshIf == nullptr)
                throw cRuntimeError("TwinGateway: %s has no interface %s", name.c_str(), meshName.c_str());
            h.meshAddr = h.meshIf->getProtocolData<Ipv4InterfaceData>()->getIPAddress();
            h.meshRadio = h.meshIf->getSubmodule("radio");
        }
        // telemetryInterface: space-separated (the GCS has one radio per drone, each its own SiK pair)
        std::istringstream teleNames(teleName);
        std::string tn;
        while (teleNames >> tn) {
            auto ie = ift->findInterfaceByName(tn.c_str());
            if (ie == nullptr)
                throw cRuntimeError("TwinGateway: %s has no interface %s", name.c_str(), tn.c_str());
            h.teleIfs.push_back(ie);
        }
        if (!h.teleIfs.empty()) {
            h.teleIf = h.teleIfs.front();
            h.teleAddr = h.teleIf->getProtocolData<Ipv4InterfaceData>()->getIPAddress();
        }
        for (int i = 0; i < ift->getNumInterfaces(); i++) {
            auto ie = ift->getInterface(i);
            if (!ie->getMacAddress().isUnspecified())
                macNames[ie->getMacAddress()] = name;
        }
        EV_INFO << "TwinGateway: " << name << " mesh=" << h.meshAddr << " telemetry=" << h.teleAddr << "\n";
        hosts[name] = h;
    }
}

// ---------------------------------------------------------------- socket

static void setNonBlocking(int fd)
{
    int flags = fcntl(fd, F_GETFL, 0);
    fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

void TwinGateway::openServer()
{
    int port = par("port");
    listenFd = ::socket(AF_INET, SOCK_STREAM, 0);
    if (listenFd < 0)
        throw cRuntimeError("TwinGateway: socket(): %s", strerror(errno));
    int one = 1;
    setsockopt(listenFd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    if (inet_pton(AF_INET, par("bindAddress").stringValue(), &addr.sin_addr) != 1)
        throw cRuntimeError("TwinGateway: bad bindAddress");
    if (strcmp(par("bindAddress").stringValue(), "127.0.0.1") != 0)
        throw cRuntimeError("TwinGateway: the gateway listens on 127.0.0.1 only");
    if (bind(listenFd, (sockaddr *)&addr, sizeof(addr)) < 0)
        throw cRuntimeError("TwinGateway: bind(127.0.0.1:%d): %s", port, strerror(errno));
    if (listen(listenFd, 4) < 0)
        throw cRuntimeError("TwinGateway: listen(): %s", strerror(errno));
    setNonBlocking(listenFd);
    rts->addCallback(listenFd, this);
    EV_INFO << "TwinGateway: listening on 127.0.0.1:" << port << "\n";
    std::cout << "TwinGateway: listening on 127.0.0.1:" << port << std::endl;
}

// Returns true whenever anything was read, accepted or scheduled. TwinRealTimeScheduler re-reads the event set
// after every callback anyway; INET's own scheduler re-reads it only on true, so true keeps the gateway correct
// under it as well.
bool TwinGateway::notify(int fd)
{
    Enter_Method_Silent("notify");
    if (fd == listenFd) {
        int c = accept(listenFd, nullptr, nullptr);
        if (c < 0)
            return false;
        setNonBlocking(c);
        int one = 1;
        setsockopt(c, IPPROTO_TCP, 1 /* TCP_NODELAY */, &one, sizeof(one));
        clients.push_back({c, "", false});
        rts->addCallback(c, this);     // appended: the scheduler's loop over callbacks stays valid
        if (twinRts)
            twinRts->resetLag();       // lag counts from this connection (an episode), not from the twin's start-up
        return true;
    }
    for (auto& c : clients) {
        if (c.fd != fd || c.closing)
            continue;
        char buf[65536];
        bool any = false;
        while (true) {
            ssize_t n = ::recv(fd, buf, sizeof(buf), 0);
            if (n > 0) {
                c.buf.append(buf, n);
                any = true;
                continue;
            }
            if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK)) {
                // removed outside the scheduler's loop over callbacks (an erase inside it would shift the entries)
                c.closing = true;
                if (!closeMsg->isScheduled())
                    scheduleAt(simTime(), closeMsg);
                any = true;   // the event set changed: the scheduler must look at it again (see below)
            }
            break;
        }
        size_t nl;
        // copy out first: handlers may append clients (vector reallocation)
        std::vector<std::string> lines;
        while ((nl = c.buf.find('\n')) != std::string::npos) {
            lines.push_back(c.buf.substr(0, nl));
            c.buf.erase(0, nl + 1);
        }
        for (auto& line : lines)
            if (!line.empty())
                handleLine(fd, line);
        return any;
    }
    return false;
}

void TwinGateway::send(int fd, const std::string& json)
{
    std::string line = json + "\n";
    size_t done = 0;
    while (done < line.size()) {
        ssize_t n = ::send(fd, line.data() + done, line.size() - done, MSG_NOSIGNAL);
        if (n > 0) {
            done += n;
            continue;
        }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            pollfd p = {fd, POLLOUT, 0};
            if (poll(&p, 1, 1000) > 0)
                continue;
        }
        EV_WARN << "TwinGateway: could not answer on fd " << fd << "\n";
        return;
    }
    answers++;
}

void TwinGateway::handleMessage(cMessage *msg)
{
    if (msg == closeMsg) {
        // a delivered event is left with the global soft owner; take it back so the destructor may delete it
        if (msg->getOwner() != this)
            take(msg);
        for (auto it = clients.begin(); it != clients.end();) {
            if (it->closing) {
                rts->removeCallback(it->fd, this);
                ::close(it->fd);
                for (auto& p : pending)
                    if (p.second.fd == it->fd)
                        p.second.fd = -1;
                it = clients.erase(it);
            }
            else
                ++it;
        }
        return;
    }
    // a probe timeout: lost
    for (auto& kv : pending)
        if (kv.second.timeout == msg) {
            finishPending(kv.first, true);
            return;
        }
    throw cRuntimeError("TwinGateway: unexpected message %s", msg->getName());
}

// ---------------------------------------------------------------- protocol

void TwinGateway::handleLine(int fd, const std::string& line)
{
    requests++;
    long id = 0;
    std::string op;
    try {
        JVal m = JParser(line).parse();
        if (m.type != JVal::OBJ)
            throw std::runtime_error("not an object");
        id = (long)m.at("id").num();
        op = m.at("op").str();
        if (op == "probe")
            onProbe(fd, id, m, "delivered");
        else if (op == "reply")
            onProbe(fd, id, m, "arrived");
        else if (op == "scan")
            onScan(fd, id, m);
        else if (op == "sniff")
            onSniff(fd, id, m);
        else if (op == "positions")
            onPositions(fd, id, m);
        else if (op == "health")
            onHealth(fd, id);
        else
            throw std::runtime_error("unknown op '" + op + "'");
    }
    catch (std::exception& e) {
        // out of protocol: recorded (health then fails); the client times out or rejects the answer
        errors.insert(std::string("bad request: ") + e.what());
        EV_WARN << "TwinGateway: bad request: " << e.what() << "\n";
        if (op == "probe" || op == "reply")   // answered as lost; the recorded error fails the next health check
            send(fd, "{\"op\":\"" + std::string(op == "probe" ? "delivered" : "arrived") + "\",\"id\":" +
                         std::to_string(id) + ",\"delay_s\":0,\"hops\":0,\"lost\":true}");
        else
            send(fd, "{\"op\":\"health\",\"id\":" + std::to_string(id) + ",\"ok\":false,\"reason\":" +
                         jstr(std::string("bad request: ") + e.what()) + "}");
    }
}

void TwinGateway::noteT(const JVal& m)
{
    if (m.has("t") && m.at("t").type == JVal::NUM) {
        offset = simTime().dbl() - m.at("t").num();
        haveOffset = true;
    }
}

TwinGateway::Host& TwinGateway::host(const std::string& name)
{
    auto it = hosts.find(name);
    if (it == hosts.end())
        throw std::runtime_error("unknown node '" + name + "'");    // recorded by handleLine
    return it->second;
}

std::vector<TwinGateway::Leg> TwinGateway::plan(const std::string& src, const std::string& dst)
{
    Host& a = host(src);
    Host& b = host(dst);
    std::vector<Leg> legs;
    if (src == dst)
        return legs;
    if (a.meshIf && b.meshIf)
        legs.push_back({src, dst, true});
    else if (a.teleIf && b.teleIf)
        legs.push_back({src, dst, false});
    else {
        // one end off the mesh (the GCS), the other off the telemetry link (the attacker): through the drone
        // nearest the mesh end, whose companion forwards between its radios
        const Host& meshEnd = a.meshIf ? a : b;
        Coord p = meshEnd.mobility ? meshEnd.mobility->getCurrentPosition() : Coord::ZERO;
        const Host *relay = nullptr;
        double best = INFINITY;
        for (auto& kv : hosts) {
            const Host& h = kv.second;
            if (!h.meshIf || !h.teleIf || !h.mobility)
                continue;
            double d = h.mobility->getCurrentPosition().distance(p);
            if (d < best) {
                best = d;
                relay = &h;
            }
        }
        if (relay == nullptr || !(a.meshIf || a.teleIf) || !(b.meshIf || b.teleIf))
            throw std::runtime_error("no path from " + src + " to " + dst);
        bool aMesh = a.meshIf != nullptr;
        legs.push_back({src, relay->name, aMesh});
        legs.push_back({relay->name, dst, !aMesh});
    }
    return legs;
}

void TwinGateway::onProbe(int fd, long id, const JVal& m, const std::string& answer)
{
    noteT(m);
    std::string src = m.at("src").str(), dst = m.at("dst").str();
    int bytes = (int)m.at("bytes").num();
    if (bytes <= 0 || bytes > 65535)
        throw std::runtime_error("bytes out of range");
    uint32_t key = nextKey++;
    Pending p;
    p.id = id;
    p.fd = fd;
    p.answer = answer;
    p.legs = plan(src, dst);
    p.bytes = bytes;
    p.t0 = simTime();
    if (answer == "arrived" && m.has("frames")) {
        // a MAVLink reply, one frame per message (hdsim/twin/protocol.py mavlink_frames): sizes only
        const JVal& fr = m.at("frames");
        if (fr.type != JVal::ARR || fr.a.empty() || fr.a.size() > 4096)
            throw std::runtime_error("frames must be a non-empty list of at most 4096 sizes");
        long sum = 0;
        for (auto& v : fr.a) {
            if (v.type != JVal::NUM)
                throw std::runtime_error("frame size is not a number");
            int n = (int)v.num();
            if (n != v.num() || n <= 0 || n > 65535)
                throw std::runtime_error("frame size out of range");
            Pending::Frame f;
            f.bytes = n;
            p.frames.push_back(f);
            sum += n;
        }
        if (sum != bytes)
            throw std::runtime_error("frames do not add up to bytes");
    }
    p.timeout = new cMessage("probeTimeout");
    bool local = p.legs.empty();
    pending[key] = p;
    if (local) {
        if (!p.frames.empty()) {
            Pending& q = pending.at(key);
            for (auto& f : q.frames)
                f.done = f.arrived = true;
            q.framesDone = (int)q.frames.size();
            q.lastArrival = simTime();
        }
        finishPending(key, false);         // src == dst: nothing crosses the network
        return;
    }
    scheduleAt(simTime() + lostTimeout, p.timeout);
    if (p.frames.empty()) {
        startLeg(key);
        return;
    }
    // back to back: every frame reaches the sender's serial input now, in order; the radio's serial input timing,
    // buffer and packing (TwinSikMac) decide what goes on air and when, as on real hardware
    Pending& q = pending.at(key);
    for (size_t i = 0; i < q.frames.size(); i++) {
        uint32_t fk = nextKey++;
        q.frameKeys.push_back(fk);
        frameOf[fk] = {key, i};
    }
    size_t n = q.frames.size();
    for (size_t i = 0; i < n; i++) {
        auto it = pending.find(key);
        if (it == pending.end())
            break;                           // all frames already resolved (no path)
        startFrameLeg(key, i);
    }
}

void TwinGateway::startFrameLeg(uint32_t key, size_t i)
{
    Pending& p = pending.at(key);
    Pending::Frame& f = p.frames[i];
    const Leg& leg = p.legs[f.next];
    Host& from = hosts.at(leg.from);
    Host& to = hosts.at(leg.to);
    L3Address dest = leg.mesh ? to.meshAddr : teleAddrTowards(from, to);
    if (dest.isUnspecified()) {
        frameDone(key, i, false);                  // no telemetry pair joins them: lost, as on air
        return;
    }
    from.app->sendFrame(p.frameKeys[i], dest, f.bytes);
}

void TwinGateway::frameDone(uint32_t key, size_t i, bool arrived)
{
    Pending& p = pending.at(key);
    Pending::Frame& f = p.frames[i];
    if (f.done)
        return;
    f.done = true;
    f.arrived = arrived;
    if (arrived)
        p.lastArrival = simTime();
    if (++p.framesDone == (int)p.frames.size())
        finishPending(key, false);                 // every frame arrived or was lost: answer now
}

void TwinGateway::startLeg(uint32_t key)
{
    Pending& p = pending.at(key);
    const Leg& leg = p.legs[p.next];
    Host& from = hosts.at(leg.from);
    Host& to = hosts.at(leg.to);
    L3Address dest = leg.mesh ? to.meshAddr : teleAddrTowards(from, to);
    if (dest.isUnspecified()) {
        finishPending(key, true);                  // no telemetry pair joins them: lost, as on air
        return;
    }
    from.app->sendLeg(key, dest, p.bytes);
}

// The address of `to` on a telemetry link `from` also has: each drone shares one SiK pair with the GCS only.
L3Address TwinGateway::teleAddrTowards(const Host& from, const Host& to) const
{
    for (auto fi : from.teleIfs) {
        auto fd = fi->getProtocolData<Ipv4InterfaceData>();
        Ipv4Address mask = fd->getNetmask();
        for (auto ti : to.teleIfs) {
            Ipv4Address ta = ti->getProtocolData<Ipv4InterfaceData>()->getIPAddress();
            if (!ta.isUnspecified() && ta.doAnd(mask) == fd->getIPAddress().doAnd(mask))
                return ta;
        }
    }
    return L3Address();
}

void TwinGateway::legArrived(uint32_t key, cModule *at, int hops)
{
    Enter_Method("legArrived");
    auto fit = frameOf.find(key);
    if (fit != frameOf.end()) {                    // one frame of a MAVLink reply
        uint32_t rk = fit->second.first;
        size_t i = fit->second.second;
        Pending& p = pending.at(rk);              // frameOf entries live exactly as long as their reply
        Pending::Frame& f = p.frames[i];
        if (f.done || f.next >= p.legs.size() || hosts.at(p.legs[f.next].to).module != at)
            return;                               // a duplicate or a stray
        f.hops += hops;
        f.next++;
        if (f.next < p.legs.size())
            startFrameLeg(rk, i);                 // the relay's companion forwards it on its other radio
        else
            frameDone(rk, i, true);
        return;
    }
    auto it = pending.find(key);
    if (it == pending.end())
        return;                                   // late after a timeout: already answered lost
    Pending& p = it->second;
    if (p.next >= p.legs.size() || hosts.at(p.legs[p.next].to).module != at)
        return;                                   // a duplicate or a stray
    p.hops += hops;
    p.next++;
    if (p.next < p.legs.size())
        startLeg(key);                            // the relay's companion forwards it on its other radio
    else
        finishPending(key, false);
}

void TwinGateway::finishPending(uint32_t key, bool isLost)
{
    Pending p = pending.at(key);
    pending.erase(key);
    cancelAndDelete(p.timeout);
    std::string lostFrames;
    if (!p.frames.empty()) {
        // a frame reply: answered when the last frame arrived or at the timeout; delay to the last frame that
        // arrived, hops of the frames that arrived (all cross the same legs), lost only when none arrived
        for (auto fk : p.frameKeys)
            frameOf.erase(fk);
        int arrived = 0, hops = 0;
        for (size_t i = 0; i < p.frames.size(); i++) {
            if (p.frames[i].arrived) {
                arrived++;
                hops = std::max(hops, p.frames[i].hops);
            }
            else
                lostFrames += (lostFrames.empty() ? "" : ",") + std::to_string(i);
        }
        framesSent += (long)p.frames.size();
        framesLost += (long)p.frames.size() - arrived;
        isLost = arrived == 0;
        p.hops = hops;
    }
    double delay = ((p.frames.empty() ? simTime() : p.lastArrival) - p.t0).dbl();
    if (isLost)
        lost++;
    if (p.fd >= 0)
        send(p.fd, "{\"op\":" + jstr(p.answer) + ",\"id\":" + std::to_string(p.id) + ",\"delay_s\":" +
                       jnum(isLost ? lostTimeout.dbl() : delay) + ",\"hops\":" + std::to_string(isLost ? 0 : p.hops) +
                       ",\"lost\":" + (isLost ? "true" : "false") +
                       (p.frames.empty() ? "" : ",\"lost_frames\":[" + lostFrames + "]") + "}");
}

void TwinGateway::onScan(int fd, long id, const JVal& m)
{
    noteT(m);
    Host& me = host(m.at("node").str());
    if (me.meshRadio == nullptr || me.mobility == nullptr)
        throw std::runtime_error("node " + me.name + " has no mesh radio");
    auto medium = check_and_cast<IRadioMedium *>(getModuleByPath(par("meshMedium")));
    auto myRadio = check_and_cast<IRadio *>(me.meshRadio);
    auto receiver = dynamic_cast<const FlatReceiverBase *>(myRadio->getReceiver());
    double sensitivityDbm = receiver ? 10.0 * std::log10(receiver->getSensitivity().get() * 1000.0) : -INFINITY;
    mps speed = medium->getPropagation()->getPropagationSpeed();
    Coord p = me.mobility->getCurrentPosition();
    std::vector<std::pair<double, std::string>> heard;
    for (auto& kv : hosts) {
        Host& h = kv.second;
        if (&h == &me || h.meshRadio == nullptr || h.mobility == nullptr)
            continue;
        auto radio = check_and_cast<IRadio *>(h.meshRadio);
        auto tx = dynamic_cast<const FlatTransmitterBase *>(radio->getTransmitter());
        if (tx == nullptr)
            continue;
        double d = h.mobility->getCurrentPosition().distance(p);
        double loss = medium->getPathLoss()->computePathLoss(speed, tx->getCenterFrequency(), inet::m(d));
        double rssi = 10.0 * std::log10(tx->getPower().get() * 1000.0) + 10.0 * std::log10(loss);
        if (rssi >= sensitivityDbm)
            heard.push_back({rssi, h.name});
    }
    std::sort(heard.begin(), heard.end(), [](auto& x, auto& y) { return x.first > y.first; });
    std::string out = "{\"op\":\"bss\",\"id\":" + std::to_string(id) + ",\"bss\":[";
    for (size_t i = 0; i < heard.size(); i++)
        out += std::string(i ? "," : "") + "{\"node\":" + jstr(heard[i].second) + ",\"rssi_dbm\":" +
               jnum(std::round(heard[i].first * 10) / 10) + "}";
    send(fd, out + "]}");
}

void TwinGateway::onSniff(int fd, long id, const JVal& m)
{
    noteT(m);
    Host& me = host(m.at("node").str());
    double since = m.at("since_s").num() + (haveOffset ? offset : 0);
    std::string out = "{\"op\":\"frames\",\"id\":" + std::to_string(id) + ",\"frames\":[";
    int n = 0;
    // hdsim reads one answer per line with asyncio's default 64 KiB line limit: oldest frames first, stopping
    // before the line would pass maxAnswerBytes; the caller asks again from the last frame's t
    const size_t maxAnswerBytes = (size_t)par("maxAnswerBytes").intValue();
    if (me.sniff != nullptr) {
        for (auto& f : me.sniff->getFrames()) {
            if (f.t < since)
                continue;
            if (n >= maxSniffFrames)
                break;
            std::string item = "{\"t\":" + jnum(f.t - (haveOffset ? offset : 0)) +
                   ",\"medium\":" + jstr(f.medium) + ",\"src\":" + jstr(f.src) + ",\"dst\":" + jstr(f.dst) +
                   ",\"rssi_dbm\":" + jnum(std::round(f.rssiDbm * 10) / 10) + ",\"len\":" + std::to_string(f.length) +
                   ",\"proto\":" + jstr(f.proto) + ",\"ip_src\":" + jstr(f.ipSrc) + ",\"ip_dst\":" + jstr(f.ipDst) +
                   ",\"sport\":" + std::to_string(f.sport) + ",\"dport\":" + std::to_string(f.dport) +
                   ",\"hex\":" + jstr(f.hex) + "}";
            if (out.size() + item.size() + 3 > maxAnswerBytes)
                break;
            out += std::string(n++ ? "," : "") + item;
        }
    }
    send(fd, out + "]}");
}

Coord TwinGateway::toLocal(double lat, double lon, double alt) const
{
    double x = (lon - originLon) * M_PER_DEG * std::cos(originLat * M_PI / 180.0);
    double y = (lat - originLat) * M_PER_DEG;
    return Coord(x, y, alt - originAlt);
}

void TwinGateway::onPositions(int fd, long id, const JVal& m)
{
    noteT(m);
    const JVal& nodes = m.at("nodes");
    if (nodes.type != JVal::OBJ)
        throw std::runtime_error("nodes must be an object");
    for (auto& kv : nodes.o) {
        auto it = hosts.find(kv.first);
        if (it == hosts.end() || it->second.mobility == nullptr) {
            errors.insert("unknown node '" + kv.first + "' in positions");
            continue;
        }
        const JVal& v = kv.second;
        if (v.type != JVal::ARR || v.a.size() != 3)
            throw std::runtime_error("position of " + kv.first + " is not [lat, lon, alt]");
        it->second.mobility->setFix(toLocal(v.a[0].num(), v.a[1].num(), v.a[2].num()));
    }
    send(fd, "{\"op\":\"ok\",\"id\":" + std::to_string(id) + "}");
}

double TwinGateway::positionsAge(bool& never) const
{
    never = false;
    double age = 0;
    for (auto& kv : hosts) {
        const Host& h = kv.second;
        if (h.mobility == nullptr || !h.module->par("livePosition").boolValue())
            continue;
        if (h.mobility->getFixTime() < 0) {
            never = true;
            continue;
        }
        age = std::max(age, (simTime() - h.mobility->getFixTime()).dbl());
    }
    return age;
}

void TwinGateway::onHealth(int fd, long id)
{
    std::vector<std::string> reasons;
    double lag = twinRts ? twinRts->lagP99Ms() : NAN;
    if (twinRts == nullptr)
        reasons.push_back("not running under TwinRealTimeScheduler");
    else if (lag > lagBoundMs)
        reasons.push_back("real-time lag p99 " + jnum(lag) + " ms > " + jnum(lagBoundMs) + " ms");
    long drops = 0;
    for (auto& kv : hosts)
        if (kv.second.guard)
            drops += kv.second.guard->getDrops();
    if (drops > 0)
        reasons.push_back("TapGuard dropped " + std::to_string(drops) + " mesh datagrams toward a container");
    long forbidden = 0;
    for (auto& kv : hosts)
        if (kv.second.sniff)
            forbidden += kv.second.sniff->getForbiddenTransmissions();
    if (forbidden > 0)
        reasons.push_back(std::to_string(forbidden) + " transmissions on a listen-only radio");
    bool never = false;
    double age = positionsAge(never);
    if (never)
        reasons.push_back("no positions received for some nodes");
    else if (age > positionsMaxAge.dbl())
        reasons.push_back("positions " + jnum(age) + " s old");
    for (auto& e : errors)
        reasons.push_back(e);
    std::string reason;
    for (size_t i = 0; i < reasons.size(); i++)
        reason += (i ? "; " : "") + reasons[i];
    std::string out = "{\"op\":\"health\",\"id\":" + std::to_string(id) + ",\"ok\":" +
                      (reasons.empty() ? "true" : "false") + ",\"reason\":" + jstr(reason);
    if (twinRts)
        out += ",\"rt_lag_p99_ms\":" + jnum(lag) + ",\"rt_lag_max_ms\":" + jnum(twinRts->lagMaxMs()) +
               ",\"rt_lag_over_bound\":" + std::to_string(twinRts->lagOverBound()) +
               ",\"rt_lag_events\":" + std::to_string(twinRts->lagCount());
    if (!never)
        out += ",\"mirror_age_s\":" + jnum(age);
    send(fd, out + "}");
}

std::string TwinGateway::nameOfMac(const MacAddress& mac) const
{
    auto it = macNames.find(mac);
    return it != macNames.end() ? it->second : mac.str();
}

void TwinGateway::finish()
{
    recordScalar("requests", requests);
    recordScalar("answers", answers);
    recordScalar("lost", lost);
    recordScalar("replyFrames", framesSent);
    recordScalar("replyFramesLost", framesLost);
}

}  // namespace twin
