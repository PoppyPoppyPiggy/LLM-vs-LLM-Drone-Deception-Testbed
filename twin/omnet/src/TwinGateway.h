// hdsim's door into the network twin: the JSON-lines protocol of hdsim/twin/protocol.py over TCP (127.0.0.1).
//
// The socket is read by the real-time scheduler's descriptor callbacks, so a request is handled at the wall-clock
// time it arrives. probe/reply: a sized UDP packet crosses the network from one node's TwinProbeApp to the other's
// (mesh with AODV, or the telemetry radio, or mesh then telemetry through the drone nearest the off-swarm end, as the
// drones' companions forward between their radios, spec 4a item 2); the answer gives the one-way delay, hop count and
// loss. A reply with "frames" (a MAVLink reply, one size per message) sends each frame as its own datagram, back to
// back at the sender's serial input, and answers once every frame arrived or at the timeout: delay to the last frame
// that arrived, "lost_frames" the indices that never did, lost only when none arrived. scan: received power of every mesh node at the scanning node (transmitter power, the mesh medium's path loss
// and fading). sniff: frames the node's SniffTap decoded. positions: live positions for LivePositionMobility.
// health: real-time lag, position freshness, TapGuard drops, protocol errors.
#ifndef TWIN_TWINGATEWAY_H
#define TWIN_TWINGATEWAY_H

#include <map>
#include <set>
#include <string>
#include <vector>

#include "inet/common/INETDefs.h"
#include "inet/common/geometry/common/Coord.h"
#include "inet/common/scheduler/RealTimeScheduler.h"
#include "inet/linklayer/common/MacAddress.h"
#include "inet/networklayer/common/L3Address.h"
#include "Json.h"

namespace inet { class NetworkInterface; }

namespace twin {

class TwinProbeApp;
class LivePositionMobility;
class SniffTap;
class TapGuard;
class TwinRealTimeScheduler;

class TwinGateway : public omnetpp::cSimpleModule, public inet::RealTimeScheduler::ICallback
{
  protected:
    struct Host {
        std::string name;
        omnetpp::cModule *module = nullptr;
        TwinProbeApp *app = nullptr;
        LivePositionMobility *mobility = nullptr;
        SniffTap *sniff = nullptr;
        TapGuard *guard = nullptr;
        inet::NetworkInterface *meshIf = nullptr, *teleIf = nullptr;   // teleIf: the first telemetry radio
        inet::L3Address meshAddr, teleAddr;
        std::vector<inet::NetworkInterface *> teleIfs;               // all of them (the GCS: one per drone)
        omnetpp::cModule *meshRadio = nullptr;
    };
    struct Leg { std::string from, to; bool mesh; };
    struct Pending {
        long id = 0;
        int fd = -1;
        std::string answer;        // "delivered" or "arrived"
        std::vector<Leg> legs;
        size_t next = 0;           // leg in flight
        int bytes = 0, hops = 0;
        omnetpp::simtime_t t0;
        omnetpp::cMessage *timeout = nullptr;
        // a reply in MAVLink frames (request "frames"): each frame is its own datagram and crosses the legs alone
        struct Frame { int bytes = 0; size_t next = 0; int hops = 0; bool done = false, arrived = false; };
        std::vector<Frame> frames;
        std::vector<uint32_t> frameKeys;
        int framesDone = 0;
        omnetpp::simtime_t lastArrival;
    };
    struct Client { int fd; std::string buf; bool closing = false; };

    std::map<std::string, Host> hosts;
    std::map<inet::MacAddress, std::string> macNames;
    std::map<uint32_t, Pending> pending;
    std::map<uint32_t, std::pair<uint32_t, size_t>> frameOf;   // a frame's key -> (its reply's key, frame index)
    uint32_t nextKey = 1;
    std::vector<Client> clients;
    int listenFd = -1;
    inet::RealTimeScheduler *rts = nullptr;
    TwinRealTimeScheduler *twinRts = nullptr;

    double originLat = 0, originLon = 0, originAlt = 0;
    omnetpp::simtime_t lostTimeout, positionsMaxAge;
    double lagBoundMs = 5;
    int maxSniffFrames = 500;
    bool haveOffset = false;
    double offset = 0;              // simulation time minus hdsim's t
    std::set<std::string> errors;   // sticky protocol errors (unknown names, bad requests)
    long requests = 0, answers = 0, lost = 0, framesSent = 0, framesLost = 0;
    omnetpp::cMessage *closeMsg = nullptr;

    virtual int numInitStages() const override { return inet::NUM_INIT_STAGES; }
    virtual void initialize(int stage) override;
    virtual void handleMessage(omnetpp::cMessage *msg) override;
    virtual void finish() override;

    void collectHosts();
    void openServer();
    void handleLine(int fd, const std::string& line);
    void send(int fd, const std::string& json);
    Host& host(const std::string& name);
    bool knownHost(const std::string& name) const { return hosts.count(name) > 0; }
    std::vector<Leg> plan(const std::string& src, const std::string& dst);
    void startLeg(uint32_t key);
    void startFrameLeg(uint32_t key, size_t i);
    void frameDone(uint32_t key, size_t i, bool arrived);
    inet::L3Address teleAddrTowards(const Host& from, const Host& to) const;
    void finishPending(uint32_t key, bool isLost);

    void onProbe(int fd, long id, const JVal& m, const std::string& answer);
    void onScan(int fd, long id, const JVal& m);
    void onSniff(int fd, long id, const JVal& m);
    void onPositions(int fd, long id, const JVal& m);
    void onHealth(int fd, long id);
    void noteT(const JVal& m);
    double positionsAge(bool& never) const;
    inet::Coord toLocal(double lat, double lon, double alt) const;

  public:
    virtual ~TwinGateway();
    virtual bool notify(int fd) override;
    /** Called by a TwinProbeApp when a leg's packet arrives at `at`. */
    void legArrived(uint32_t key, omnetpp::cModule *at, int hops);
    std::string nameOfMac(const inet::MacAddress& mac) const;
};

}  // namespace twin

#endif
